"""Read-only AVFX structural/reference inspection; standard Python only.

This checks known editor layouts and separately scoped native limits for root
groups, curve keys, timeline items and combined emitter rows. It is not native execution, a complete AVFX
schema validator, asset resolver, or visual/stability proof. Defaults preserve
unknown negative special codes as warnings. Dormant references are warnings
unless --strict-disabled is requested. --no-sound is an optional user policy.
"""
from __future__ import annotations
import argparse
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
import hashlib,json,math,struct,sys
from pathlib import Path
from avfx_binary import Node, parse_avfx, walk, container, integer
from avfx_emission import describe_emitter

GROUPS = {"ScCn":"Schd", "TlCn":"TmLn", "EmCn":"Emit", "PrCn":"Ptcl", "EfCn":"Efct", "BdCn":"Bind", "TxCn":"Tex", "MdCn":"Modl"}
TEXTURE_CHANNELS = ("TC1", "TC2", "TC3", "TC4", "TN", "TR", "TD", "TP")
UV_CHANNELS = ("TC1", "TC2", "TC3", "TC4", "TN", "TD")
COUNT_EVIDENCE = {
    "observed_game_version": None,
    "observed_exe_sha256": None,
    "reason": "Observed signed-byte sign extension and non-positive allocation skip in native root count handling",
    "conservative_gate": "All eight full counts 0..127, equal actual nodes; this is not an engine-wide particle budget",
    "version_scope": "Reconfirm against a materially different native parser; do not infer new limits from editor-only success",
}
CURVE_EVIDENCE = {
    "observed_exe_sha256": None,
    "reason": "Observed scalar KeyC parsing uses signed byte counts, so excessive key counts can stall parsing",
    "conservative_gate": "Declared and actual per-curve key counts 0..127; optional/unassigned and zero-key semantics remain schema-dependent",
    "version_scope": "Observed scalar curve parser only. Recheck other builds and curve formats.",
}
EMITTER_EVIDENCE = {
    "observed_exe_sha256": CURVE_EVIDENCE["observed_exe_sha256"],
    "reason": "Observed Point emitters share 64 creation counters across particle and child emitter rows",
    "conservative_gate": "Per-emitter PrCn + EmCn and actual logical rows <=64, including disabled row positions; do not sum cumulative table prefixes",
    "version_scope": "Conservative gate based on the observed Point creation path. Recheck other native layouts.",
}
TIMELINE_CAPACITY = 32
TIMELINE_EVIDENCE = {
    "observed_exe_sha256": None,
    "reason": "An observed client tracked item starts with a 32-bit mask per timeline",
    "conservative_gate": "Per timeline, TICn and final Item rows must each fit 0..32, including disabled rows",
    "version_scope": "Observed start-mask implementation only. Recheck other clients. This is not a file-wide limit.",
}


@dataclass
class LogicalTable:
    declared: int | None
    rows: list[Node]
    path: str
    offset: int

    def entries(self):
        for index, row in enumerate(self.rows, self.offset):
            yield f"{self.path}/row[{index}]", row


def vertex_ranges(data):
    """Read the stored half values. No assumption about UV origin or texture addressing."""
    if not data:
        return None, []
    lower = [math.inf] * 12
    upper = [-math.inf] * 12
    for vertex in struct.iter_unpack("<4e12x8e", data):
        for index, value in enumerate(vertex):
            if not math.isfinite(value):
                raise ValueError("Non-finite draw vertex")
            if value < lower[index]:
                lower[index] = value
            if value > upper[index]:
                upper[index] = value
    xyz = dict(min=lower[:3], max=upper[:3])
    uv = [dict(min=lower[i:i+2], max=upper[i:i+2]) for i in range(4, 12, 2)]
    return xyz, uv


class Audit:
    def __init__(self, root: Node, strict_disabled: bool = False, no_sound: bool = False, *, explain_emission=False):
        self.root = root
        self.strict_disabled = strict_disabled
        self.no_sound = no_sound
        self.explain_emission = explain_emission
        self.errors: list[dict] = []
        self.warnings: list[dict] = []
        self.stats = Counter()
        self.counts = {tag: len(root.all(tag)) for tag in GROUPS.values()}
        self.declared_counts = {}
        self.special_references = Counter()
        self.emitter_summary = []
        self.timeline_summary = []
        self.draw_particles = {}
        self.resources = []

    def issue(self, code, path, message, *, active=True, **details):
        issue = dict(code=code, path=path, message=message, active=active, **details)
        (self.errors if active or self.strict_disabled else self.warnings).append(issue)

    def integer(self, node, tag, path, default=None, *, required=False, active=True):
        leaves = node.all(tag)
        if not leaves:
            if required:
                self.issue("missing_field", path + "/" + tag,
                           "Required known-layout field is absent", active=active)
            return default
        if len(leaves) != 1:
            self.issue("duplicate_field", path + "/" + tag,
                       "Known scalar field occurs more than once", active=active,
                       occurrences=len(leaves))
        leaf = leaves[-1]
        if len(leaf.data) != 4:
            self.issue("scalar_size", path + "/" + tag,
                       "Expected an int32 payload", active=active, bytes=len(leaf.data))
            return default
        return struct.unpack("<i", leaf.data)[0]

    def enabled(self, node, tag, path, default=False):
        value = self.integer(node, tag, path, int(default))
        return bool(value)

    def ref(self, value, count, path, kind, *, active=True, sentinel=-1,
            negative_special=()):
        self.stats[kind + (".enabled" if active else ".disabled")] += 1
        if value == sentinel:
            self.stats[kind + ".sentinel"] += 1
            return
        if value in negative_special:
            self.special_references[f"{kind}:{value}"] += 1
            return
        if value < 0:
            # Unknown engine-specific negative codes are not invented into
            # hard errors. Only the proven -1 / byte 255 sentinels are assumed.
            self.warnings.append(dict(code="unknown_negative_reference", path=path,
                                      message="Unknown negative code; no native rule asserted",
                                      active=active, value=value, target_count=count))
        elif value >= count:
            self.issue("reference_bounds", path, "Reference exceeds actual target group",
                       active=active, kind=kind, value=value, target_count=count)

    def scalar_ref(self, node, tag, count, path, kind, *, active=True,
                   negative_special=()):
        if node.get(tag) is None:
            return  # An unassigned optional reference is not a literal zero.
        value = self.integer(node, tag, path, active=active)
        if value is not None:
            self.ref(value, count, path + "/" + tag, kind, active=active,
                     negative_special=negative_special)

    def byte_refs(self, node, tag, count, path, kind, *, active=True):
        for occurrence, leaf in enumerate(node.all(tag)):
            for index, value in enumerate(leaf.data):
                self.ref(value, count, f"{path}/{tag}[{occurrence}][{index}]", kind,
                         active=active, sentinel=255)

    def rows(self, table, start, path):
        """Cumulative Item/ItPr/ItEm tables contain flat, repeated scalar rows."""
        rows = []
        current = []
        if table.children and table.children[0].tag != start:
            self.issue("table_layout", path, "Known table does not start with its row delimiter", expected=start)
        for leaf in table.children or []:
            if leaf.tag == start and current:
                rows.append(Node("row", children=current))
                current = []
            current.append(leaf)
        if current:
            rows.append(Node("row", children=current))
        if table.data and table.children is None:
            self.issue("table_layout", path, "Known item table was not parsed as AVFX chunks")
        return rows

    def read_table(self, node, path, tag, delimiter, count_tag, prefix=()):
        """Check each serialized prefix. Only the new rows in the last table are logical links."""
        tables = node.all(tag)
        count = self.integer(node, count_tag, path, None if tables else 0, required=bool(tables))
        offset = len(prefix)
        table_path = f"{path}/{tag}"
        row_counts = []
        previous = list(prefix)
        for index, table in enumerate(tables):
            current_path = f"{table_path}[{index}]"
            current = self.rows(table, delimiter, current_path)
            row_counts.append(len(current))
            for k, (before, after) in enumerate(zip(previous, current)):
                # Ignore alignment bytes, compare the fields of every repeated row.
                if [(v.tag, v.data) for v in before.children] != [(v.tag, v.data) for v in after.children]:
                    self.issue("table_prefix_mismatch", f"{current_path}/row[{k}]",
                               "A repeated row differs from the preceding cumulative table")
                    break
            previous = current

        actual = len(previous) - offset
        if count is not None:
            if count < 0 or count != actual:
                self.issue("nested_table_count", table_path, "Logical rows differ from declared count",
                           declared=count, row_counts=row_counts, prefix=offset)
            elif len(tables) != count or any(n != offset + i for i, n in enumerate(row_counts, 1)):
                self.warnings.append(dict(code="table_prefix_shape", path=table_path,
                    message="Table prefix layout differs from current editor canonical writer; validate with installed editor",
                    row_counts=row_counts))
        last_path = f"{table_path}[{len(tables)-1}]" if tables else table_path
        return LogicalTable(count, previous[offset:], last_path, offset)

    def top_counts(self):
        for count_tag, node_tag in GROUPS.items():
            for index, node in enumerate(self.root.all(node_tag)):
                path = f"AVFX/{node_tag}[{index}]"
                if node_tag == "Tex":
                    self.resource(node.data, path, "texture")
                elif node.data and node.children is None:
                    self.issue("group_layout", path, "Known node payload did not parse as AVFX chunks")
            value = self.integer(self.root, count_tag, "AVFX", required=True)
            self.declared_counts[count_tag] = value
            if value is None:
                continue
            actual = self.counts[node_tag]
            if not 0 <= value <= 127:
                low = value & 255
                self.issue("native_group_count", "AVFX/" + count_tag,
                           "Conservative compatibility gate: observed parser reads signed byte counts; keep 0..127 unless target evidence changes",
                           declared=value, actual=actual,
                           low_signed_byte=low if low < 128 else low - 256)
            if actual != value:
                self.issue("group_count_mismatch", "AVFX/" + count_tag,
                           "Declared count differs from actual top-level nodes",
                           declared=value, actual=actual)
            if actual > 127 and 0 <= value <= 127:
                self.issue("native_group_count", "AVFX/" + node_tag,
                           "Actual node count exceeds the native table range even though declared count was reduced",
                           declared=value, actual=actual)

    def resource(self, raw, path, kind):
        """Record file references only. Never resolve a game path on the host."""
        name, terminator, trailing = raw.partition(b"\0")
        if not name:
            message = ("Omit the entire optional SdNm chunk to disable sound" if kind == "sound"
                       else "Texture path is empty")
            self.issue(kind + "_resource_empty", path, message, bytes=len(raw))
            return
        if not terminator:
            self.issue(kind + "_resource_unterminated", path, "Expected a NUL inside the resource payload")
            return
        if trailing.strip(b"\0"):
            self.issue(kind + "_resource_trailing", path, "Unexpected data after the first NUL")
            return
        try:
            value = name.decode("utf-8")
        except UnicodeDecodeError:
            self.issue(kind + "_resource_encoding", path, "Expected a UTF-8 game path")
            return
        parts = value.replace("\\", "/").split("/")
        if ":" in value or any(p in ("", ".", "..") for p in parts) or not value.isprintable():
            self.issue(kind + "_resource_path", path, "Expected a relative game path without traversal")
            return
        self.resources.append(dict(kind=kind, path=path, game_path=value))

    def binders(self):
        """Flag editor rewrites without rejecting older, readable Name layouts."""
        for i, binder in enumerate(self.root.all("Bind")):
            for tag in ("PrpS", "Prp1", "Prp2", "PrpG"):
                for j, props in enumerate(binder.all(tag)):
                    for k, leaf in enumerate(props.all("Name")):
                        path = f"AVFX/Bind[{i}]/{tag}[{j}]/Name[{k}]"
                        name, _, tail = leaf.data.partition(b"\0")
                        if not name.isascii() or name != name.strip() or tail.strip(b"\0"):
                            self.warnings.append(dict(code="binder_name_lossy", path=path,
                                message="Editor ASCII conversion, trimming or NUL handling can change the name. Compare the first rewrite"))
                            continue
                        # AvfxBinderPropertiesName includes three reserved bytes and
                        # the final alignment in the payload, unlike a Tex or SdNm.
                        expected = (len(name) + 7) // 4 * 4 if name else 0
                        if len(leaf.data) != expected:
                            self.warnings.append(dict(code="binder_name_layout", path=path,
                                message="Binder Name payload differs from the checked editor writer",
                                bytes=len(leaf.data), expected=expected))

    def schedulers(self):
        for i, scheduler in enumerate(self.root.all("Schd")):
            path = f"AVFX/Schd[{i}]"
            items = self.read_table(scheduler, path, "Item", "bEna", "ItCn")
            triggers = self.read_table(scheduler, path, "Trgr", "bEna", "TrCn", items.rows)
            if scheduler.get("Trgr") and len(triggers.rows) != 12:
                self.issue("scheduler_trigger_slots", triggers.path,
                           "The checked editor reads the last 12 rows of Trgr as trigger slots",
                           actual=len(triggers.rows), expected=12)
            for table in (items, triggers):
                for rp, row in table.entries():
                    active = self.enabled(row, "bEna", rp, default=True)
                    self.scalar_ref(row, "TlNo", self.counts["TmLn"], rp,
                                    "scheduler.timeline", active=active)

    def timelines(self):
        for i, timeline in enumerate(self.root.all("TmLn")):
            path = f"AVFX/TmLn[{i}]"
            items = self.read_table(timeline, path, "Item", "bEna", "TICn")
            declared, actual = items.declared, len(items.rows)
            clips = len(timeline.all("Clip"))
            clip_count = self.integer(timeline, "CpCn", path, required=bool(clips))
            self.timeline_summary.append(dict(index=i, declared_rows=declared, actual_rows=actual,
                                              declared_clips=clip_count, actual_clips=clips))
            if (declared is not None and not 0 <= declared <= TIMELINE_CAPACITY) or actual > TIMELINE_CAPACITY:
                self.issue("native_timeline_item_capacity", path,
                           "Timeline start bits can repeat after row 32. Split items and update Scheduler links",
                           declared=declared, actual=actual, capacity=TIMELINE_CAPACITY)
            if clip_count is not None and clip_count != clips:
                self.issue("clip_count_mismatch", path + "/CpCn", "CpCn differs from actual Clip nodes",
                           declared=clip_count, actual=clips)
            # Binder -2 is present in known-working native samples.
            self.scalar_ref(timeline, "BnNo", self.counts["Bind"], path,
                            "timeline.binder", negative_special=(-2,))
            for rp, row in items.entries():
                active = self.enabled(row, "bEna", rp)
                for field, group, kind in (("EmNo", "Emit", "emitter"),
                                           ("BdNo", "Bind", "binder"),
                                           ("EfNo", "Efct", "effector")):
                    self.scalar_ref(row, field, self.counts[group], rp,
                                    "timeline." + kind, active=active,
                                    negative_special=(-2,) if group == "Bind" else ())
                self.scalar_ref(row, "ClNo", clips, rp, "timeline.clip", active=active)

    def emitters(self):
        targets = {tag: self.root.all(tag) for tag in ("Ptcl", "Emit")}
        for i, emitter in enumerate(targets["Emit"]):
            path = f"AVFX/Emit[{i}]"
            # Optional resource absence differs from an assigned empty string.
            # An empty SdNm crashed the observed native parser.
            for j, sound in enumerate(emitter.all("SdNm")):
                sp = f"{path}/SdNm[{j}]"
                self.stats["emitter.sound.assigned"] += 1
                if self.no_sound:
                    self.issue("sound_policy", sp, "Sound resource is assigned although --no-sound was requested")
                self.resource(sound.data, sp, "sound")
            sound_index = self.integer(emitter, "SdNo", path, -1)
            if self.no_sound and sound_index is not None and sound_index != -1:
                self.issue("sound_index_policy", path + "/SdNo", "--no-sound requires an absent or -1 sound index", value=sound_index)
            self.scalar_ref(emitter, "EfNo", self.counts["Efct"], path, "emitter.effector")
            for data_i, data in enumerate(emitter.all("Data")):
                # Emitter/Data/MdNo is int32, unlike Particle/Data/MdNo.
                self.scalar_ref(data, "MdNo", self.counts["Modl"],
                                f"{path}/Data[{data_i}]", "emitter.model")
            particles = self.read_table(emitter, path, "ItPr", "bEnb", "PrCn")
            children = self.read_table(emitter, path, "ItEm", "bEnb", "EmCn", particles.rows)
            particle_count, emitter_count = particles.declared, children.declared
            actual_combined = len(particles.rows) + len(children.rows)
            declared_combined = (particle_count + emitter_count) if particle_count is not None and emitter_count is not None else None
            summary = dict(index=i, declared_particle_rows=particle_count,
                declared_emitter_rows=emitter_count, declared_combined_rows=declared_combined,
                actual_combined_rows=actual_combined)
            if self.explain_emission:
                summary["emission"] = describe_emitter(emitter, particles, children, targets)
            self.emitter_summary.append(summary)
            if (declared_combined is not None and declared_combined > 64) or actual_combined > 64:
                self.issue("native_emitter_child_capacity", path,
                    "Conservative native gate: particle and emitter rows share 64 creation counters; split links across bounded parent groups",
                    declared_combined=declared_combined, actual_combined=actual_combined, capacity=64)
            for table, target, kind in ((particles, "Ptcl", "particle"), (children, "Emit", "emitter")):
                for rp, row in table.entries():
                    active = self.enabled(row, "bEnb", rp)
                    self.scalar_ref(row, "TgtB", self.counts[target], rp,
                                    "emitter." + kind, active=active)

    def particles(self):
        for i, particle in enumerate(self.root.all("Ptcl")):
            path = f"AVFX/Ptcl[{i}]"
            uv_count = len(particle.all("UvSt"))
            declared_uv = self.integer(particle, "UvSN", path, 0)
            if declared_uv != uv_count:
                self.issue("uv_count_mismatch", path + "/UvSN",
                           "Declared UV count differs from actual UvSt nodes",
                           declared=declared_uv, actual=uv_count)
            for tag in TEXTURE_CHANNELS:
                for j, channel in enumerate(particle.all(tag)):
                    cp = f"{path}/{tag}[{j}]"
                    active = self.enabled(channel, "bEna", cp)
                    self.scalar_ref(channel, "TxNo", self.counts["Tex"], cp,
                                    "particle.texture", active=active)
                    self.byte_refs(channel, "TLst", self.counts["Tex"], cp,
                                   "particle.texture_list", active=active)
                    if tag in UV_CHANNELS or channel.get("UvSN") is not None:
                        index = self.integer(channel, "UvSN", cp, 0, active=active)
                        self.stats["particle.uv" + (".enabled" if active else ".disabled")] += 1
                        if index is not None and not 0 <= index < uv_count:
                            self.issue("uv_reference_bounds", cp + "/UvSN",
                                       "Texture UV index must be within actual UvSt nodes",
                                       active=active, value=index, target_count=uv_count)
            model_particle = self.integer(particle, "PrVT", path) == 5
            assigned = set()
            for j, data in enumerate(particle.all("Data")):
                self.byte_refs(data, "MdNo", self.counts["Modl"],
                               f"{path}/Data[{j}]", "particle.model_list")
                if model_particle:
                    assigned.update(v for field in data.all("MdNo") for v in field.data if v != 255)
            if model_particle and not assigned:
                self.warnings.append(dict(code="model_unassigned", path=path,
                    message="Model particle has no assigned MdNo. Check whether it is intended to draw"))
            for model in assigned:
                self.draw_particles.setdefault(model, []).append(i)
            simple_active = self.enabled(particle, "bSCt", path)
            simples = particle.all("Smpl")
            if simple_active and not simples:
                self.issue("simple_block_required", path + "/Smpl",
                           "bSCt is enabled but Smpl is absent")
            for j, simple in enumerate(simples):
                sp = f"{path}/Smpl[{j}]"
                for tag in ("IJMN", "VBMN"):
                    self.scalar_ref(simple, tag, self.counts["Modl"], sp,
                                    "simple.model", active=simple_active)
                for tag in ("UvCU", "UvCV"):
                    cell = self.integer(simple, tag, sp, 0, active=simple_active)
                    if cell is not None and cell <= 0:
                        self.issue("simple_atlas_cell", sp + "/" + tag,
                                   "Enabled simple animation requires positive UV cell dimensions",
                                   active=simple_active, value=cell)

    def extra_checks(self):
        """Known fixed records; optional/version-dependent semantics stay warnings."""
        self.curve_summary = dict(curves=0, keys=0, max_keys=0)
        for path, node in walk(self.root):
            if node.get("KeyC") is None and node.get("Keys") is None:
                continue
            declared = self.integer(node, "KeyC", path)
            buffers = node.all("Keys")
            if len(buffers) > 1:
                self.issue("duplicate_field", path + "/Keys", "Expected one Keys buffer", occurrences=len(buffers))
            keys = buffers[0] if buffers else None
            self.curve_summary["curves"] += 1
            actual = len(keys.data)//16 if keys is not None else None
            if actual is not None:
                self.curve_summary["max_keys"] = max(self.curve_summary["max_keys"], actual)
            if (declared is not None and not 0 <= declared <= 127) or (actual is not None and actual > 127):
                self.issue("native_curve_key_capacity", path,
                    "Conservative native gate: per-curve keys must fit 0..127; matching KeyC and Keys alone does not prevent a native parse hang",
                    declared=declared, actual=actual, capacity=127)
            if keys is None or len(keys.data) % 16 or declared != len(keys.data)//16:
                self.issue("curve_key_count", path, "KeyC does not match the 16-byte Keys array", declared=declared, bytes=len(keys.data) if keys else None)
                continue
            records = list(struct.iter_unpack("<hHfff", keys.data))
            self.curve_summary["keys"] += len(records)
            if not all(math.isfinite(v) for row in records for v in row[2:]):
                self.issue("nonfinite_curve", path, "Curve key contains a non-finite component")
            unknown = sorted({row[1] for row in records} - {0, 1, 2})
            if unknown:
                self.warnings.append(dict(code="curve_interpolation", path=path, values=unknown,
                    message="Interpolation differs from known Spline/Linear/Step values; check the target schema"))
            if any(a[0] > b[0] for a,b in zip(records,records[1:])):
                self.warnings.append(dict(code="curve_order", path=path, message="Curve key times decrease; inspect intended semantics in the target editor"))

        for i, particle in enumerate(self.root.all("Ptcl")):
            path=f"AVFX/Ptcl[{i}]";active=self.enabled(particle,"bSCt",path)
            for j,simple in enumerate(particle.all("Smpl")):
                sp=path+f"/Smpl[{j}]"
                for tag,expected in [("Cols",16),("Frms",8)]:
                    n=simple.get(tag)
                    if n and len(n.data)!=expected:
                        self.issue("simple_fixed_array",sp+"/"+tag,"Unexpected fixed-array byte size",active=active,bytes=len(n.data),expected=expected)
                frames=simple.get("Frms")
                lifetime=self.integer(simple,"CrIL",sp,active=active)
                if frames and len(frames.data)==8:
                    times=list(struct.unpack("<4h",frames.data))
                    if times!=sorted(times):
                        self.issue("simple_frame_order",sp+"/Frms","Simple frame times decrease",active=active,frames=times)
                    if lifetime is not None and lifetime>0 and (times[0]<0 or times[-1]>lifetime):
                        self.warnings.append(dict(code="simple_frame_lifetime",path=sp,message="Simple frame bounds differ from positive CrIL; inspect native sample semantics",active=active,frames=times,lifetime=lifetime))
                if active and lifetime is not None and lifetime<=0:
                    self.warnings.append(dict(code="simple_lifetime_semantics",path=sp+"/CrIL",message="Enabled Simple Animation has non-positive lifespan; confirm intended native semantics",value=lifetime))
            data=particle.get("Data")
            if data and data.get("MNO"):
                self.byte_refs(data,"MNO",self.counts["Modl"],path+"/Data","particle.light_model")

    def models(self):
        self.model_summary = []
        strides = {"VDrw": 36, "VIdx": 6, "VEmt": 28, "VNum": 2}
        for i, model in enumerate(self.root.all("Modl")):
            path = f"AVFX/Modl[{i}]"
            buffers = {}
            valid = True
            for tag, stride in strides.items():
                fields = model.all(tag)
                if len(fields) > 1:
                    valid = False
                    self.issue("duplicate_field", path + "/" + tag, "Expected one model buffer", occurrences=len(fields))
                blob = fields[0].data if fields else b""
                buffers[tag] = blob
                if len(blob) % stride:
                    valid = False
                    self.issue("model_stride", path + "/" + tag, "Buffer is not a whole number of known records",
                               bytes=len(blob), stride=stride)
            drawn_by = self.draw_particles.get(i, [])
            missing = [tag for tag in ("VDrw", "VIdx") if not buffers[tag]]
            if drawn_by and missing:
                self.issue("model_draw_buffers", path, "Model particles reference a model without draw geometry",
                           missing=missing, particles=drawn_by)
            if not valid:
                continue
            counts = {tag: len(data) // strides[tag] for tag, data in buffers.items()}
            try:
                bounds, uv = vertex_ranges(buffers["VDrw"])
            except ValueError:
                bounds, uv = None, []
                self.issue("model_nonfinite", path + "/VDrw", "Model position or UV component is non-finite")
            emissions = struct.iter_unpack("<6f4x", buffers["VEmt"])
            if not all(math.isfinite(x) for row in emissions for x in row):
                self.issue("model_nonfinite", path + "/VEmt", "Model emission component is non-finite")
            if counts["VEmt"] != counts["VNum"]:
                self.issue("model_emission_count", path, "Emission vertex and order counts differ", counts=counts)
            if any(not 0 <= v < counts["VEmt"] for v, in struct.iter_unpack("<h", buffers["VNum"])):
                self.warnings.append(dict(code="model_emission_order", path=path + "/VNum",
                    message="Emission order value is outside emission buffer; confirm native signed/index semantics"))

            invalid = degenerate = 0
            for tri in struct.iter_unpack("<3h", buffers["VIdx"]):
                if any(not 0 <= v < counts["VDrw"] for v in tri):
                    invalid += 1
                    continue
                # Use the serialized half positions. Tiny but nonzero geometry is legitimate.
                a, b, c = (struct.unpack_from("<3e", buffers["VDrw"], v * 36) for v in tri)
                ux, uy, uz = (q - p for p, q in zip(a, b))
                vx, vy, vz = (q - p for p, q in zip(a, c))
                if uy * vz == uz * vy and uz * vx == ux * vz and ux * vy == uy * vx:
                    degenerate += 1
            if invalid:
                self.issue("model_triangle_bounds", path + "/VIdx", "Triangle references vertices outside draw buffer",
                           triangles=invalid)
            if degenerate:
                self.warnings.append(dict(code="model_degenerate_triangles", path=path + "/VIdx",
                    message="Zero-area triangles in stored XYZ positions. Check the intended mesh and any morph targets",
                    triangles=degenerate, total=counts["VIdx"]))
            self.model_summary.append(dict(index=i, counts=counts, draw_particles=drawn_by,
                                           position_bounds=bounds, uv_ranges=uv,
                                           degenerate_triangles=degenerate, invalid_triangles=invalid))

    def run(self):
        self.top_counts()
        self.binders()
        self.schedulers()
        self.timelines()
        self.emitters()
        self.particles()
        self.extra_checks()
        self.models()
        return dict(passed=not self.errors, declared_counts=self.declared_counts,
                    actual_counts=self.counts, errors=self.errors, warnings=self.warnings,
                    checked_references=dict(sorted(self.stats.items())),
                    special_references=dict(self.special_references),
                    strict_disabled=self.strict_disabled, no_sound_policy=self.no_sound,
                    resources=self.resources, curves=self.curve_summary, timelines=self.timeline_summary,
                    emitters=self.emitter_summary, models=self.model_summary)


def audit_bytes(content, path, strict_disabled=False, no_sound=False, *, explain_emission=False):
    """Keep the fingerprint, diagnostics and round trip tied to one snapshot."""
    try:
        root = parse_avfx(content)
        result = Audit(root, strict_disabled, no_sound, explain_emission=explain_emission).run()
        result["lossless_parse"] = root.to_bytes() == content
        if not result["lossless_parse"]:
            result["errors"].append(dict(code="lossless_parse", path="AVFX",
                                         message="Chunk reader did not preserve the input bytes"))
            result["passed"] = False
    except (ValueError, struct.error) as error:
        result = dict(passed=False, lossless_parse=False,
                      errors=[dict(code="parse_error", path="AVFX", message=str(error))], warnings=[])
    result.update(path=str(path), size=len(content), sha256=hashlib.sha256(content).hexdigest())
    return result


def audit_file(path, strict_disabled=False, no_sound=False, *, explain_emission=False):
    path = Path(path).resolve()
    try:
        return audit_bytes(path.read_bytes(), path, strict_disabled, no_sound, explain_emission=explain_emission)
    except OSError as error:
        return dict(path=str(path), passed=False,
                    errors=[dict(code="parse_error", path="AVFX", message=str(error))], warnings=[])



def self_test():
    """Synthetic controls only; no assets, game, editor, network or project needed."""
    root=container("AVFX",[integer(tag,0) for tag in GROUPS])
    def sync(n):
        for tag,group in GROUPS.items():n.put(integer(tag,len(n.all(group))))
        return n
    uv=container("UvSt",[integer("CUvT",0)])
    tex=container("TC1",[integer("bEna",1),integer("UvSN",0),Node("TLst",b"\x00")])
    simple=container("Smpl",[integer("IJMN",-1),integer("VBMN",-1),integer("UvCU",1),integer("UvCV",1),integer("CrIL",20),Node("Cols",bytes([255]*16)),Node("Frms",struct.pack("<4h",0,2,14,20))])
    particle=container("Ptcl",[integer("UvSN",1),integer("bSCt",1),uv,tex,simple])
    root.children.extend([particle,Node("Tex",b"vfx/example/tex/test.atex\0"),container("Emit",[integer("SdNo",-1)])])
    curve=container("X",[integer("KeyC",1),Node("Keys",struct.pack("<hHfff",0,1,1.,1.,1.))])
    root.children.append(container("Test",[curve]));sync(root)
    results=[]
    def check(name,mutate=None,code=None,strict=False,no_sound=False,warn=False):
        n=deepcopy(root)
        if mutate:mutate(n)
        result=Audit(n,strict,no_sound).run()
        issues=result["warnings"] if warn else result["errors"]
        expected=code is None or warn
        met=result["passed"]==expected and (code is None or any(x["code"]==code for x in issues))
        results.append(dict(name=name,passed=met,errors=result["errors"],warnings=result["warnings"]))
    check("valid_minimal")
    check("optional_no_sound",no_sound=True)
    check("count_overflow",lambda n:n.put(integer("TxCn",128)),"native_group_count")
    check("count_mismatch",lambda n:n.put(integer("PrCn",0)),"group_count_mismatch")
    def badtex(n,enabled):
        c=n.all("Ptcl")[0].get("TC1");c.put(integer("bEna",enabled));c.put(Node("TLst",b"\x7f"))
    check("byte_reference",lambda n:badtex(n,1),"reference_bounds")
    check("dormant_reference_warning",lambda n:badtex(n,0),"reference_bounds",warn=True)
    check("dormant_reference_strict",lambda n:badtex(n,0),"reference_bounds",strict=True)
    check("simple_model_int32",lambda n:n.all("Ptcl")[0].get("Smpl").put(integer("IJMN",4)),"reference_bounds")
    check("simple_array_size",lambda n:n.all("Ptcl")[0].get("Smpl").put(Node("Frms",b"\0")),"simple_fixed_array")
    check("frame_order",lambda n:n.all("Ptcl")[0].get("Smpl").put(Node("Frms",struct.pack("<4h",0,12,3,20))),"simple_frame_order")
    check("empty_sound",lambda n:n.all("Emit")[0].put(Node("SdNm",b"")),"sound_resource_empty")
    check("sound_is_allowed_by_default",lambda n:n.all("Emit")[0].put(Node("SdNm",b"sound/vfx/example.scd\0")))
    check("sound_policy",lambda n:n.all("Emit")[0].put(Node("SdNm",b"sound/vfx/example.scd\0")),"sound_policy",no_sound=True)
    check("curve_nan",lambda n:n.get("Test").get("X").get("Keys").__setattr__("data",struct.pack("<hHfff",0,1,1.,1.,float("nan"))),"nonfinite_curve")
    check("curve_count",lambda n:n.get("Test").get("X").put(integer("KeyC",2)),"curve_key_count")
    def curve_keys(n,count,declared=None):
        c=n.get("Test").get("X")
        c.put(integer("KeyC",count if declared is None else declared))
        c.get("Keys").data=b"".join(struct.pack("<hHfff",i,1,1.,1.,float(i)) for i in range(count))
    check("curve_boundary_127",lambda n:curve_keys(n,127))
    check("curve_zero_not_invented_as_invalid",lambda n:curve_keys(n,0))
    check("curve_native_overflow_128",lambda n:curve_keys(n,128),"native_curve_key_capacity")
    check("curve_native_hang_217",lambda n:curve_keys(n,217),"native_curve_key_capacity")
    check("curve_lowered_declaration_still_unsafe",lambda n:curve_keys(n,128,1),"native_curve_key_capacity")
    def add_timeline(n, count, declared=None, disabled=False):
        timeline = container("TmLn", [integer("TICn", count if declared is None else declared)])
        rows = []
        for _ in range(count):
            rows.extend([integer("bEna", int(not disabled)), integer("EmNo", 0)])
            timeline.children.append(container("Item", rows.copy()))
        n.children.append(timeline)
        sync(n)
        return timeline
    check("timeline_boundary_32", lambda n: add_timeline(n, 32))
    check("timeline_separate_budgets", lambda n: (add_timeline(n, 32), add_timeline(n, 1)))
    check("timeline_overflow_33", lambda n: add_timeline(n, 33), "native_timeline_item_capacity")
    check("timeline_disabled_slots", lambda n: add_timeline(n, 33, disabled=True), "native_timeline_item_capacity")
    check("timeline_lowered_declaration", lambda n: add_timeline(n, 33, 1), "native_timeline_item_capacity")
    check("timeline_inflated_declaration", lambda n: add_timeline(n, 1, 33), "native_timeline_item_capacity")
    check("timeline_clip_count", lambda n: add_timeline(n, 1).put(integer("CpCn", 1)), "clip_count_mismatch")
    def child_rows(n,particles,emitters,declared=None,disabled=False):
        e=n.all("Emit")[0]
        e.put(integer("PrCn",particles if declared is None else declared[0]))
        e.put(integer("EmCn",emitters if declared is None else declared[1]))
        pr=[container("row",[integer("bEnb",int(not disabled)),integer("TgtB",0)]) for _ in range(particles)]
        er=[container("row",[integer("bEnb",int(not disabled)),integer("TgtB",0)]) for _ in range(emitters)]
        for tag,prefix,records in [("ItPr",[],pr),("ItEm",pr,er)]:
            for i in range(len(records)):
                e.children.append(container(tag,[deepcopy(c) for r in prefix+records[:i+1] for c in r.children]))
    check("emitter_particle_boundary_64",lambda n:child_rows(n,64,0))
    check("emitter_child_boundary_64",lambda n:child_rows(n,0,64))
    check("emitter_mixed_boundary_64",lambda n:child_rows(n,32,32))
    check("emitter_particle_overflow_65",lambda n:child_rows(n,65,0),"native_emitter_child_capacity")
    check("emitter_child_overflow_79",lambda n:child_rows(n,0,79),"native_emitter_child_capacity")
    check("emitter_mixed_overflow_65",lambda n:child_rows(n,32,33),"native_emitter_child_capacity")
    check("emitter_lowered_declaration_still_unsafe",lambda n:child_rows(n,0,79,(0,2)),"native_emitter_child_capacity")
    check("emitter_disabled_rows_consume_slots",lambda n:child_rows(n,1,64,disabled=True),"native_emitter_child_capacity")
    def invalid_model(n):
        n.children.append(container("Modl",[Node("VDrw",b"123"),Node("VIdx",b"")]))
        sync(n)
    check("mesh_stride",invalid_model,"model_stride")
    encoded=root.to_bytes()
    from avfx_binary import parse_sequence
    decoded=parse_sequence(encoded)[0]
    results.append(dict(name="lossless_roundtrip",passed=decoded.to_bytes()==encoded))
    return results


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files",nargs="*",type=Path)
    parser.add_argument("--output-json",type=Path)
    parser.add_argument("--strict-disabled",action="store_true")
    parser.add_argument("--explain-emission", action="store_true",
                        help="Show logical links, Point count sources, creation curves, lifetime and space settings. No playback simulation.")
    parser.add_argument("--no-sound",action="store_true",help="Enforce sound-free output only when the user requests it")
    parser.add_argument("--self-test",action="store_true")
    args=parser.parse_args()
    if not args.files and not args.self_test:parser.error("provide AVFX files or --self-test")
    if args.output_json:
        for source in args.files:
            same=args.output_json.resolve()==source.resolve()
            if args.output_json.exists() and source.exists():
                same=same or args.output_json.samefile(source)
            if same:parser.error("report output must not overwrite an AVFX input")
    report=dict(count_profile=COUNT_EVIDENCE, curve_profile=CURVE_EVIDENCE, emitter_profile=EMITTER_EVIDENCE,
        timeline_profile=TIMELINE_EVIDENCE,
        scope="Known static structures/references only; no resource resolution, native execution, Spawn, GPU or visual/stability proof",
        files=[audit_file(p,args.strict_disabled,args.no_sound,explain_emission=args.explain_emission) for p in args.files])
    if args.self_test:report["controls"]=self_test()
    report["passed"]=all(x["passed"] for x in report["files"]+report.get("controls",[]))
    encoded=json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)
    if args.output_json:
        try:
            args.output_json.parent.mkdir(parents=True,exist_ok=True)
            args.output_json.write_text(encoded+"\n",encoding="utf-8")
        except OSError as error:
            print(f"Cannot write report: {error}",file=sys.stderr)
            return 1
        print(args.output_json.resolve())
        for item in report["files"]:
            print(f"{'PASS' if item['passed'] else 'FAIL'} {item['path']}: {len(item['errors'])} errors, {len(item['warnings'])} warnings")
        if args.self_test:print(f"Self-test: {sum(x['passed'] for x in report['controls'])}/{len(report['controls'])} controls passed")
    else:print(encoded)
    return 0 if report["passed"] else 1

if __name__=="__main__":sys.exit(main())
