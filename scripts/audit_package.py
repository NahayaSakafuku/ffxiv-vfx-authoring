"""Read a VFXEditor workspace or Penumbra v3/v4 PMP in place, without extracting it.

Check ZIP entries, mapped files and embedded AVFX. Only explicit --expect files
are read outside the archive. An external game resource is not a missing ZIP entry.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
from itertools import product
import json
from lzma import LZMAError
from math import prod
from pathlib import Path
import struct
import sys
import zipfile
import zlib

from audit_avfx import audit_bytes


def relative(value):
    """Normalize separators without resolving untrusted names on the host."""
    if not isinstance(value, str) or not value or not value.isprintable() or ":" in value:
        raise ValueError(f"Invalid relative path: {value!r}")
    path = value.replace("\\", "/")
    if any(p in ("", ".", "..") for p in path.split("/")):
        raise ValueError(f"Expected a relative path without traversal: {value!r}")
    return path


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def read_json(text):
    def invalid_constant(value):
        raise ValueError(f"Invalid JSON number: {value}")
    obj = json.loads(text, object_pairs_hook=unique_object, parse_constant=invalid_constant)
    # Even valid JSON tokens can decode to infinity (1e1000) or a lone
    # surrogate. Reject them before a field makes the UTF-8 report unwritable.
    json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return obj


def require(value, expected, location):
    if not isinstance(value, expected):
        raise ValueError(f"{location}: expected {expected.__name__}")
    return value


def digest(stream):
    hasher = hashlib.sha256()
    for data in iter(lambda: stream.read(1024 * 1024), b""):
        hasher.update(data)
    return hasher.hexdigest()


class Package:
    def __init__(self, archive, report):
        self.archive = archive
        self.report = report
        self.entries = {}
        self.hashes = {}
        self.avfx = {}
        seen = set()
        for info in archive.infolist():
            name = info.orig_filename
            if info.is_dir():
                if info.file_size:
                    raise ValueError(f"ZIP directory contains file data: {name}")
                name = name[:-1]
            key = relative(name).casefold()
            if key in seen:
                raise ValueError(f"Duplicate ZIP path: {name}")
            seen.add(key)
            if info.is_dir():
                archive.read(info)  # Validate the header and CRC of an empty directory too.
            else:
                self.entries[key] = info

    def metadata(self, name):
        key = name.casefold()
        if key not in self.entries:
            raise ValueError(f"Missing metadata: {name}")
        raw = self.archive.read(self.entries[key])
        self.hashes[key] = hashlib.sha256(raw).hexdigest()
        obj = read_json(raw.decode("utf-8-sig"))
        return require(obj, dict, name)

    def add_mapping(self, location, member, game_path, *, enabled=True, **details):
        key = relative(member).casefold()
        if game_path is not None:
            require(game_path, str, location + ".game_path")
        if game_path:
            game_path = relative(game_path)
        elif enabled:
            self.report["warnings"].append(dict(code="missing_replace", location=location))
        mapping = dict(location=location, member=member, game_path=game_path, enabled=enabled, **details)
        self.report["mappings"].append(mapping)
        if key not in self.entries:
            self.report["errors"].append(dict(code="missing_member", location=location, member=member))
            return
        info = self.entries[key]
        mapping["member"] = info.filename
        if location.startswith("Docs[") or key.endswith(".avfx") or (game_path or "").casefold().endswith(".avfx"):
            if key not in self.avfx:
                result = audit_bytes(self.archive.read(info), info.filename)
                self.avfx[key] = result
                self.hashes[key] = result["sha256"]
        elif key not in self.hashes:
            with self.archive.open(info) as stream:
                self.hashes[key] = digest(stream)
        mapping["sha256"] = self.hashes[key]

    def workspace(self):
        self.report["format"] = "vfxworkspace"
        meta = self.metadata("vfx_workspace.json")
        # Other editor document managers use the same key and folder name.
        folders = {"Docs": "VFX", "Tex": "Tex"}
        for key in ("Scd", "Tmb", "Pap", "Mdl", "Mtrl", "Eid", "Atch", "Kdb", "Pbd",
                    "Phyb", "Shcd", "Shpk", "Sklb", "Skp", "Uld"):
            folders[key] = key
        if not folders.keys() & meta.keys():
            raise ValueError("No recognized workspace document lists")
        for key, folder in folders.items():
            items = meta.get(key, [])
            if isinstance(items, str):
                items = read_json(items)
            self.documents(key, folder, require(items, list, key))

    def documents(self, location, folder, items):
        for index, item in enumerate(items):
            where = f"{location}[{index}]"
            require(item, dict, where)
            if folder == "Tex" and require(item.get("IsFolder", False), bool, where + ".IsFolder"):
                children = require(item.get("Children"), list, where + ".Children")
                self.documents(where + ".Children", folder, children)
                continue
            name = relative(item.get("RelativeLocation"))
            disabled = require(item.get("Disabled", False), bool, where + ".Disabled")
            source = item.get("Source")
            replace = item.get("Replace")
            if source is not None:
                require(source, dict, where + ".Source")
            if replace is not None:
                require(replace, dict, where + ".Replace")
            # Source.Path can be stale, local, or point to a different machine.
            target = item.get("ReplacePath") if folder == "Tex" else (replace or {}).get("Path")
            self.add_mapping(where, f"{folder}/{name}", target, enabled=not disabled,
                             name=item.get("Name"), source_path=(source or {}).get("Path"),
                             replace_type=(replace or {}).get("Type"))

    def pmp(self):
        meta = self.metadata("meta.json")
        version = meta.get("FileVersion")
        if type(version) is not int:
            raise ValueError("meta.json FileVersion must be an integer")
        self.report.update(format="pmp", file_version=version, identifier=meta.get("Identifier"),
                           groups=[], file_swaps=[], manipulation_count=0)
        split_groups = sorted(k for k in self.entries if "/" not in k and k.startswith("group_") and k.endswith(".json"))
        if version == 3:
            if "DefaultData" in meta or "Groups" in meta:
                raise ValueError("Mixed PMP metadata: v3 expects separate default_mod.json and group files")
            self.redirects("default_mod.json", self.metadata("default_mod.json"))
            groups = [(key, self.metadata(key)) for key in split_groups]
        elif version == 4:
            if "default_mod.json" in self.entries or split_groups:
                raise ValueError("Mixed PMP metadata: v4 expects DefaultData and Groups in meta.json")
            self.redirects("DefaultData", require(meta.get("DefaultData"), dict, "DefaultData"))
            groups = [(f"Groups[{i}]", g) for i, g in enumerate(require(meta.get("Groups", []), list, "Groups"))]
        else:
            raise ValueError(f"Unsupported PMP FileVersion: {version!r}")

        for location, group in groups:
            require(group, dict, location)
            kind = require(group.get("Type"), str, location + ".Type")
            options = require(group.get("Options", []), list, location + ".Options")
            containers = require(group.get("Containers", []), list, location + ".Containers")
            default = group.get("DefaultSettings", 0)
            self.report["groups"].append(dict(location=location, name=group.get("Name"), type=kind,
                                               default=default, options=len(options), containers=len(containers)))
            if kind == "Single" and (type(default) is not int or not 0 <= default < len(options)):
                self.report["errors"].append(dict(code="invalid_default", location=location))
            if kind not in ("Single", "Multi", "Combining", "Imc"):
                self.report["warnings"].append(dict(code="unknown_group_type", location=location))
            for key, entries in (("Options", options), ("Containers", containers)):
                for index, item in enumerate(entries):
                    where = f"{location}.{key}[{index}]"
                    self.redirects(where, require(item, dict, where), group=location)

    def redirects(self, location, data, group=None):
        files = require(data.get("Files", {}), dict, location + ".Files")
        swaps = require(data.get("FileSwaps", {}), dict, location + ".FileSwaps")
        self.report["manipulation_count"] += len(require(data.get("Manipulations", []), list, location + ".Manipulations"))
        seen = set()
        for is_swap, mapping in ((False, files), (True, swaps)):
            for game_path, value in mapping.items():
                key = relative(game_path).casefold()
                if key in seen:
                    raise ValueError(f"{location}: duplicate redirect for {game_path!r}")
                seen.add(key)
                if is_swap:
                    # A swap points at another virtual path, not at a ZIP member.
                    self.report["file_swaps"].append(dict(location=location, game_path=game_path, target=relative(value)))
                else:
                    self.add_mapping(location, value, game_path, enabled=None if group else True,
                                     group=group, name=data.get("Name"))

    def review_resources(self):
        """List potential providers. Never treat the union of options as a loaded collection."""
        providers = defaultdict(list)
        for mapping in self.report["mappings"]:
            if mapping["enabled"] is not False and mapping["game_path"] and "sha256" in mapping:
                providers[mapping["game_path"].casefold()].append(mapping)

        exclusive = {g["location"] for g in self.report.get("groups", []) if g["type"] in ("Single", "Combining")}
        for entries in providers.values():
            if len({m["sha256"] for m in entries}) < 2:
                continue
            groups = {m.get("group") for m in entries}
            if len(groups) == 1 and groups <= exclusive:
                continue
            self.report["warnings"].append(dict(code="overlapping_mappings", game_path=entries[0]["game_path"],
                                                locations=[m["location"] for m in entries]))
        for avfx in self.avfx.values():
            for resource in avfx.get("resources", []):
                key = resource["game_path"].replace("\\", "/").casefold()
                candidates = providers.get(key, [])
                resource["candidate_mappings"] = [m["location"] for m in candidates]
                if not any(m["enabled"] for m in candidates):
                    code = "conditional_resource" if candidates else "external_resource"
                    self.report["warnings"].append(dict(code=code, member=avfx["path"], game_path=resource["game_path"]))

    def finish(self):
        # Reading each remaining entry to EOF also checks its ZIP CRC.
        for key, info in self.entries.items():
            if key not in self.hashes:
                with self.archive.open(info) as stream:
                    digest(stream)
                if key.endswith(".avfx"):
                    self.report["warnings"].append(dict(code="unmapped_avfx", member=info.filename))
        self.report["crc_checked"] = True
        self.review_resources()
        self.report["avfx"] = list(self.avfx.values())
        for item in self.avfx.values():
            if not item["passed"]:
                self.report["errors"].append(dict(code="avfx_audit", member=item["path"]))
            if item["warnings"]:
                self.report["warnings"].append(dict(code="avfx_warnings", member=item["path"],
                    count=len(item["warnings"]), codes=sorted({w["code"] for w in item["warnings"]})))

    def expect(self, game_path, source):
        key = relative(game_path).casefold()
        with Path(source).open("rb") as stream:
            expected = digest(stream)
        matches = [m for m in self.report["mappings"]
                   if m["enabled"] is not False and (m["game_path"] or "").casefold() == key]
        passed = bool(matches) and all(m.get("sha256") == expected for m in matches)
        self.report["expectations"].append(dict(game_path=game_path, sha256=expected, passed=passed,
                                                locations=[m["location"] for m in matches]))
        if not passed:
            code = "content_mismatch" if matches else "no_active_mapping"
            self.report["errors"].append(dict(code=code, game_path=game_path))

    def check_options(self, external, limit):
        """Exhaustively check the explicit Single-group Files subset, not Penumbra priority."""
        if self.report["format"] != "pmp":
            raise ValueError("--check-options requires a PMP")
        groups = self.report["groups"]
        if self.report["file_swaps"] or any(g["type"] != "Single" or g["containers"] for g in groups):
            raise ValueError("--check-options supports only Single groups and Files without FileSwaps")
        total = prod(g["options"] for g in groups)
        allowed = {relative(path).casefold() for path in external}
        summary = dict(total=total, checked=0, failed=0, external=sorted(allowed))
        self.report["option_check"] = summary
        if total > limit:
            raise ValueError(f"{total} combinations exceed --max-combinations {limit}; none checked")
        base = {}
        by_option = defaultdict(dict)
        for mapping in self.report["mappings"]:
            target = base if mapping["group"] is None else by_option[mapping["location"]]
            target[mapping["game_path"].casefold()] = mapping
        choices = [[f"{g['location']}.Options[{i}]" for i in range(g["options"])] for g in groups]
        problems = {}
        for selection in product(*choices):
            selected = {}
            issues = set()
            for location in selection:
                for path, candidate in by_option[location].items():
                    if path in selected and selected[path]["sha256"] != candidate["sha256"]:
                        issues.add(("option_conflict", path, None))
                    selected[path] = candidate
            effective = {**base, **selected}
            for mapping in effective.values():
                key = relative(mapping["member"]).casefold()
                if key not in self.avfx:
                    continue
                for resource in self.avfx[key]["resources"]:
                    path = relative(resource["game_path"]).casefold()
                    if path not in effective and path not in allowed:
                        issues.add(("unresolved_resource", path, mapping["member"]))
            summary["checked"] += 1
            if issues:
                summary["failed"] += 1
            for code, path, member in sorted(issues):
                problem = problems.setdefault((code, path, member), dict(
                    code=code, game_path=path, member=member, example=list(selection), combinations=0))
                problem["combinations"] += 1
        self.report["errors"].extend(problems.values())


def audit_package(path, expectations=(), *, check_options=False, external=(), max_combinations=4096):
    report = dict(path=str(path), passed=False, crc_checked=False, mappings=[], avfx=[],
                  expectations=[], errors=[], warnings=[],
                  scope="ZIP integrity, mapped files and static AVFX. No option priority, FileSwaps, IMC, external resolution or game execution.")
    try:
        with zipfile.ZipFile(path) as archive:
            package = Package(archive, report)
            if "vfx_workspace.json" in package.entries and "meta.json" in package.entries:
                raise ValueError("Ambiguous archive: both workspace and PMP metadata are present")
            if "vfx_workspace.json" in package.entries:
                package.workspace()
            else:
                package.pmp()
            package.finish()
            if check_options and not report["errors"]:
                package.check_options(external, max_combinations)
            for game_path, source in expectations:
                package.expect(game_path, source)
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error, LZMAError, struct.error) as exc:
        report["errors"].append(dict(code="package_error", message=str(exc)))
    report["passed"] = not report["errors"]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--expect", nargs=2, action="append", default=[], metavar=("GAME_PATH", "FILE"),
                        help="Require matching bytes for all candidates including PMP options, excluding disabled workspace docs. Repeatable.")
    parser.add_argument("--check-options", action="store_true",
                        help="Check Files conflicts and AVFX texture/sound coverage for every Single-group combination")
    parser.add_argument("--external", action="append", default=[], metavar="GAME_PATH",
                        help="Allow this exact external resource during --check-options. Repeatable; does not verify it.")
    parser.add_argument("--max-combinations", type=int, default=4096,
                        help="Refuse an exhaustive check above this many choices (default: 4096)")
    parser.add_argument("--output-json", type=Path)
    args = parser.parse_args()
    if args.external and not args.check_options:
        parser.error("--external applies only with --check-options")
    if args.max_combinations < 1:
        parser.error("--max-combinations must be positive")
    output = args.output_json
    try:
        if output:
            for source in [args.package, *(Path(file) for _, file in args.expect)]:
                if output.resolve() == source.resolve() or (output.exists() and source.exists() and output.samefile(source)):
                    parser.error("report output must not overwrite an input")
        report = audit_package(args.package, args.expect, check_options=args.check_options,
                               external=args.external, max_combinations=args.max_combinations)
        encoded = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
        if output:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(encoded + "\n", encoding="utf-8")
            print(f"{'PASS' if report['passed'] else 'FAIL'} {output}: "
                  f"{len(report['errors'])} errors, {len(report['warnings'])} warnings")
        else:
            print(encoded)
    except OSError as exc:
        print(f"Cannot write report: {exc}", file=sys.stderr)
        return 1
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
