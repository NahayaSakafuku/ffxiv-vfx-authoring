"""Exercise serialized AVFX data, including the writer's repeated row prefixes."""
import hashlib
import json
from pathlib import Path, PureWindowsPath
import struct
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_avfx import Audit, GROUPS, audit_bytes, audit_file
from avfx_binary import Node, container, floating, integer, parse_sequence


def audit(*groups, **options):
    counts = [integer(key, sum(n.tag == tag for n in groups)) for key, tag in GROUPS.items()]
    data = container("AVFX", counts + list(groups)).to_bytes()
    root, = parse_sequence(data)
    return Audit(root, **options).run()


def cumulative(tag, rows, prefix=()):
    fields = list(prefix)
    for row in rows:
        fields.extend(row)
        yield container(tag, fields.copy())


class TableTests(unittest.TestCase):
    def test_scheduler_does_not_recount_items_for_each_trigger(self):
        item = [integer("bEna", 1), integer("TlNo", 0)]
        blank = [integer("bEna", 0), integer("TlNo", -1)]
        scheduler = container("Schd", [integer("ItCn", 1), integer("TrCn", 12),
            container("Item", item), *cumulative("Trgr", [blank] * 12, item)])
        report = audit(scheduler, container("TmLn", [integer("TICn", 0)]), strict_disabled=True)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["checked_references"], {
            "scheduler.timeline.enabled": 1, "scheduler.timeline.disabled": 12,
            "scheduler.timeline.sentinel": 12})

    def test_existing_trigger_table_needs_all_twelve_slots(self):
        blank = [integer("bEna", 0), integer("TlNo", -1)]
        report = audit(container("Schd", [integer("TrCn", 11), *cumulative("Trgr", [blank] * 11)]))
        self.assertEqual([e["code"] for e in report["errors"]], ["scheduler_trigger_slots"])

    def test_mixed_emitter_rows_keep_their_target_group_and_index(self):
        particle = [integer("bEnb", 1), integer("TgtB", 1)]
        child = [integer("bEnb", 0), integer("TgtB", 1)]
        emitter = container("Emit", [integer("PrCn", 2), integer("EmCn", 1),
            *cumulative("ItPr", [particle] * 2), *cumulative("ItEm", [child], particle * 2)])
        groups = [emitter, container("Ptcl", []), container("Ptcl", [])]
        report = audit(*groups)
        self.assertEqual(report["checked_references"]["emitter.particle.enabled"], 2)
        self.assertEqual(report["checked_references"]["emitter.emitter.disabled"], 1)
        self.assertTrue(report["passed"])
        self.assertEqual([w["path"] for w in report["warnings"]], ["AVFX/Emit[0]/ItEm[0]/row[2]/TgtB"])
        self.assertEqual(audit(*groups, strict_disabled=True)["errors"], report["warnings"])

    def test_changed_prefix_cannot_hide_behind_matching_row_counts(self):
        a = [integer("bEna", 1), integer("EmNo", -1)]
        b = [integer("bEna", 0), integer("EmNo", -1)]
        timeline = container("TmLn", [integer("TICn", 2), container("Item", a), container("Item", b + a)])
        report = audit(timeline)
        self.assertEqual([e["code"] for e in report["errors"]], ["table_prefix_mismatch"])
        self.assertEqual(report["errors"][0]["path"], "AVFX/TmLn[0]/Item[1]/row[0]")

    def test_missing_declaration_and_malformed_table_are_reported_once(self):
        report = audit(container("Emit", [Node("ItPr", b"invalid")]))
        self.assertCountEqual([e["code"] for e in report["errors"]], ["missing_field", "table_layout"])

    def test_condensed_last_table_is_checked_with_a_layout_warning(self):
        row = [integer("bEna", 1), integer("EmNo", 0)]
        timeline = container("TmLn", [integer("TICn", 2), container("Item", row * 2)])
        report = audit(timeline, container("Emit", [integer("PrCn", 0)]))
        self.assertTrue(report["passed"])
        self.assertEqual(report["checked_references"]["timeline.emitter.enabled"], 2)
        self.assertEqual([w["code"] for w in report["warnings"]], ["table_prefix_shape"])


class BinderNameTests(unittest.TestCase):
    def test_editor_padding_is_part_of_the_name_payload_only(self):
        for name, size in [(b"", 0), (b"a", 8), (b"abc", 8), (b"null", 8), (b"abcde", 12)]:
            with self.subTest(name=name):
                props = container("PrpS", [Node("Name", name.ljust(size, b"\0"))])
                report = audit(container("Bind", [props]), Node("Tex", b"vfx/test.atex\0"),
                               container("Emit", [Node("SdNm", b"sound/a.scd\0"), Node("Name", b"a")]))
                self.assertTrue(report["passed"])
                self.assertEqual(report["warnings"], [])

    def test_older_layout_warns_at_the_exact_property(self):
        for tag in ("PrpS", "Prp1", "Prp2", "PrpG"):
            props = container(tag, [Node("Name", b"null\0")])
            report = audit(container("Bind", [props]), strict_disabled=True)
            self.assertTrue(report["passed"])
            warning, = report["warnings"]
            self.assertEqual(warning["code"], "binder_name_layout")
            self.assertEqual(warning["path"], f"AVFX/Bind[0]/{tag}[0]/Name[0]")
            self.assertEqual((warning["bytes"], warning["expected"]), (5, 8))

    def test_lossy_name_is_distinct_from_alignment(self):
        for value in ("挂点".encode(), b" test ", b"abc\0def"):
            report = audit(container("Bind", [container("PrpG", [Node("Name", value + bytes(4))])]))
            self.assertTrue(report["passed"])
            self.assertEqual([w["code"] for w in report["warnings"]], ["binder_name_lossy"])


class EmissionTests(unittest.TestCase):
    def test_explanation_uses_final_mixed_rows_and_the_correct_life(self):
        disabled = [integer("bEnb", 0), integer("TgtB", -1), integer("CrTm", 1)]
        particle = [integer("bEnb", 1), integer("TgtB", 0), integer("CrTm", 0), integer("CrCn", 0),
                    integer("CrPr", 100), integer("PICd", 3), integer("PICo", 0), integer("IPbV", 0), integer("GenD", 7)]
        child = [integer("bEnb", 1), integer("TgtB", 1), integer("CrTm", 2), integer("CrCn", 1),
                 integer("bOvr", 1), integer("OvrV", 36)]
        data = struct.pack("<hHfff", 0, 1, 9., 8., 1.) + struct.pack("<hHfff", 2, 1, 0., 0., 0.)
        count = container("CrC", [integer("KeyC", 2), Node("Keys", data)])
        emitter = container("Emit", [integer("EVT", 0), integer("PrCn", 2), integer("EmCn", 1),
            count, *cumulative("ItPr", [disabled, particle]), *cumulative("ItEm", [child], disabled + particle)])
        groups = [emitter, container("Emit", [integer("Life", -1)]),
                  container("Ptcl", [integer("RBDT", 6), container("Life", [floating("Val", 18.)])])]
        ordinary = audit(*groups)
        detail = audit(*groups, explain_emission=True)
        self.assertTrue(detail["passed"], detail["errors"])
        self.assertNotIn("emission", ordinary["emitters"][0])
        self.assertEqual(ordinary["checked_references"], detail["checked_references"])
        emission = detail["emitters"][0]["emission"]
        self.assertEqual([key["value"] for key in emission["curves"]["CrC"]["keys"]], [1., 0.])
        self.assertIsNone(emission["curves"]["CrI"])
        a, b, c = emission["links"]
        self.assertEqual([x["mode"] for x in (a, b, c)], ["birth", "periodic", "end"])
        self.assertEqual([x["count_source"] for x in (a, b, c)], ["CrCn", "CrC", "CrCn"])
        self.assertIsNone(a["target_life"])
        self.assertEqual((b["fields"]["PICd"], b["fields"]["GenD"], b["RBDT"]), (3, 7, 6))
        self.assertEqual((b["coordinate_mode"], b["color_mode"]), ("AllInitial", "None"))
        self.assertIsNone(a["coordinate_mode"])
        self.assertIsNone(a["color_mode"])
        self.assertEqual(b["target_life"]["Val"], 18.)
        self.assertEqual(c["path"], "AVFX/Emit[0]/ItEm[0]/row[2]")
        self.assertEqual(c["fields"]["OvrV"], 36)
        self.assertEqual(c["target_life"], {"raw": -1})

    def test_unknown_layout_does_not_claim_point_timing_or_serialize_nan(self):
        row = [integer("bEnb", 1), integer("TgtB", 0), integer("CrTm", 0)]
        data = struct.pack("<hHfff", 0, 1, 0., 0., float("nan"))
        emitter = container("Emit", [integer("EVT", 1), integer("PrCn", 1), container("ItPr", row),
            container("Life", [floating("Val", float("inf"))]),
            container("CrI", [integer("KeyC", 1), Node("Keys", data)])])
        result = audit(emitter, container("Ptcl", []), explain_emission=True)
        self.assertFalse(result["passed"])
        json.dumps(result, allow_nan=False)
        emission = result["emitters"][0]["emission"]
        self.assertIsNone(emission["links"][0]["mode"])
        self.assertIsNone(emission["links"][0]["count_source"])
        self.assertIsNone(emission["curves"]["CrI"])
        self.assertIsNone(emission["Life"]["Val"])


class ModelTests(unittest.TestCase):
    @staticmethod
    def particle(indices):
        return container("Ptcl", [integer("PrVT", 5), container("Data", [Node("MdNo", indices)])])

    @staticmethod
    def model(height=1., indices=(0, 1, 2)):
        xyz = [(0., 0., 0.), (1., 0., 0.), (2., height, 0.)]
        vertices = b"".join(struct.pack("<4e28x", *p, 1.) for p in xyz)
        return container("Modl", [Node("VDrw", vertices), Node("VIdx", struct.pack("<3h", *indices))])

    def test_emission_only_buffer_does_not_supply_draw_geometry(self):
        shape = container("Modl", [Node("VEmt", bytes(28)), Node("VNum", bytes(2))])
        emitter = container("Emit", [container("Data", [integer("MdNo", 0)])])
        self.assertTrue(audit(shape, emitter)["passed"])
        particle = self.particle(bytes([1, 0, 255]))
        report = audit(shape, self.model(), particle, self.particle(bytes([0])))
        error, = report["errors"]
        self.assertEqual(error["code"], "model_draw_buffers")
        self.assertEqual(error["particles"], [0, 1])
        self.assertEqual(error["missing"], ["VDrw", "VIdx"])
        self.assertEqual(report["models"][1]["draw_particles"], [0])

    def test_missing_or_duplicate_indices(self):
        model = self.model()
        model.children.append(model.get("VIdx"))
        self.assertEqual(audit(model)["errors"][0]["code"], "duplicate_field")
        report = audit(model.remove("VIdx"), self.particle(bytes([0])))
        self.assertEqual(report["errors"][0]["missing"], ["VIdx"])
        unassigned = audit(self.particle(bytes([255])))
        self.assertTrue(unassigned["passed"])
        self.assertEqual(unassigned["warnings"][0]["code"], "model_unassigned")

    def test_degeneracy_is_measured_after_half_precision_rounding(self):
        for height, count in [(1., 0), (2**-24, 0), (2**-26, 1), (0., 1)]:
            with self.subTest(height=height):
                report = audit(self.model(height), self.particle(bytes([0])))
                self.assertTrue(report["passed"])
                self.assertEqual(report["models"][0]["degenerate_triangles"], count)
                self.assertEqual([w["code"] for w in report["warnings"]], ["model_degenerate_triangles"] * count)

    def test_bad_signed_indices_never_select_a_vertex_from_the_end(self):
        for value in (-1, 3):
            report = audit(self.model(indices=(0, 1, value)))
            self.assertEqual(report["errors"][0]["code"], "model_triangle_bounds")
            self.assertEqual(report["models"][0]["invalid_triangles"], 1)
            self.assertEqual(report["models"][0]["degenerate_triangles"], 0)

    def test_uv_ranges_read_all_four_channels_at_the_stored_offsets(self):
        model = self.model()
        raw = bytearray(model.get("VDrw").data)
        struct.pack_into("<8e", raw, 20, -.375, -.25, 1., .5, 0., 1.25, .75, -.5)
        model.get("VDrw").data = bytes(raw)
        summary, = audit(model)["models"]
        self.assertEqual(summary["position_bounds"], dict(min=[0., 0., 0.], max=[2., 1., 0.]))
        self.assertEqual(summary["uv_ranges"], [dict(min=[-.375, -.25], max=[0., 0.]),
            dict(min=[0., 0.], max=[1., .5]), dict(min=[0., 0.], max=[0., 1.25]),
            dict(min=[0., -.5], max=[.75, 0.])])
        struct.pack_into("<e", raw, 34, float("inf"))
        model.get("VDrw").data = bytes(raw)
        report = audit(model)
        self.assertEqual(report["errors"][0]["path"], "AVFX/Modl[0]/VDrw")
        self.assertEqual(report["models"][0]["uv_ranges"], [])
        json.dumps(report, allow_nan=False)


class SnapshotTests(unittest.TestCase):
    def test_audit_never_reopens_the_file_to_parse_it(self):
        raw = container("AVFX", [integer(key, 0) for key in GROUPS]).to_bytes()
        with patch.object(Path, "read_bytes", side_effect=[raw, b"changed"]) as read:
            report = audit_file("effect.avfx")
        read.assert_called_once()
        self.assertTrue(report["passed"])
        self.assertEqual(report["sha256"], hashlib.sha256(raw).hexdigest())

    def test_malformed_bytes_still_have_an_identifiable_hash(self):
        raw = Node("AVFX", b"bad").to_bytes()
        result = audit_bytes(raw, "VFX/broken.avfx")
        self.assertEqual(result["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(result["errors"][0]["code"], "parse_error")
        self.assertFalse(result["passed"])

    def test_unreadable_group_is_not_an_empty_container(self):
        report = audit(Node("Emit", b"broken"))
        self.assertEqual(report["errors"][0]["code"], "group_layout")

    def test_resource_inventory_preserves_the_original_game_paths(self):
        report = audit(Node("Tex", b"vfx/a.atex\0"),
                       container("Emit", [Node("SdNm", b"sound/fx.scd\0"), integer("SdNo", 0)]))
        self.assertTrue(report["passed"])
        self.assertEqual([(r["path"], r["game_path"]) for r in report["resources"]],
                         [("AVFX/Tex[0]", "vfx/a.atex"), ("AVFX/Emit[0]/SdNm[0]", "sound/fx.scd")])

    def test_padding_does_not_count_as_a_resource_terminator(self):
        drive_path = PureWindowsPath("D:", "/file")
        for raw, reason in [(b"", "empty"), (b"tex", "unterminated"), (b"tex\0tail\0", "trailing"),
                            (b"../tex\0", "path"), (b"\xff\0", "encoding"),
                            (bytes(drive_path) + b"\0", "path"), (drive_path.as_posix().encode() + b"\0", "path")]:
            for kind in ("texture", "sound"):
                with self.subTest(kind=kind, raw=raw):
                    target = Node("Tex", raw) if kind == "texture" else container("Emit", [Node("SdNm", raw)])
                    report = audit(target)
                    self.assertEqual(report["errors"][0]["code"], kind + "_resource_" + reason)
                    self.assertEqual(report["resources"], [])

    def test_fixed_clip_bytes_are_not_mistaken_for_another_curve(self):
        payload = Node("Keys", bytes(156)).to_bytes()
        self.assertEqual(len(payload), 164)
        report = audit(container("TmLn", [integer("CpCn", 1), Node("Clip", payload)]))
        self.assertEqual(report["curves"]["curves"], 0)
        self.assertTrue(report["passed"])

    def test_duplicate_curve_buffers_fail_and_unknown_interpolation_is_reported(self):
        keys = Node("Keys", struct.pack("<hHfff", 0, 42, 0., 0., 1.))
        curve = container("X", [integer("KeyC", 1), keys])
        report = audit(container("Emit", [curve]))
        self.assertTrue(report["passed"])
        self.assertEqual(report["warnings"][0]["code"], "curve_interpolation")
        curve.children.append(keys)
        self.assertEqual(audit(container("Emit", [curve]))["errors"][0]["code"], "duplicate_field")


if __name__ == "__main__":
    unittest.main()
