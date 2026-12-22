"""Read a VFXEditor workspace in place. No extraction, game access or sidecar discovery.

Check ZIP entries, mapped files and embedded AVFX. Only explicit --expect files
are read outside the archive. An external game resource is not a missing ZIP entry.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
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
                name = name[:-1]
            key = relative(name).casefold()
            if key in seen:
                raise ValueError(f"Duplicate ZIP path: {name}")
            seen.add(key)
            if not info.is_dir():
                self.entries[key] = info

    def metadata(self, name):
        key = name.casefold()
        if key not in self.entries:
            raise ValueError(f"Missing metadata: {name}")
        raw = self.archive.read(self.entries[key])
        self.hashes[key] = hashlib.sha256(raw).hexdigest()
        obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object)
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
                items = json.loads(items, object_pairs_hook=unique_object)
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

    def finish(self):
        # Reading each remaining entry to EOF also checks its ZIP CRC.
        for key, info in self.entries.items():
            if key not in self.hashes:
                with self.archive.open(info) as stream:
                    digest(stream)
                if key.endswith(".avfx"):
                    self.report["warnings"].append(dict(code="unmapped_avfx", member=info.filename))
        self.report["crc_checked"] = True
        self.report["avfx"] = list(self.avfx.values())
        for item in self.avfx.values():
            if not item["passed"]:
                self.report["errors"].append(dict(code="avfx_audit", member=item["path"]))

    def expect(self, game_path, source):
        key = relative(game_path).casefold()
        with Path(source).open("rb") as stream:
            expected = digest(stream)
        matches = [m for m in self.report["mappings"]
                   if m["enabled"] and (m["game_path"] or "").casefold() == key]
        passed = bool(matches) and all(m.get("sha256") == expected for m in matches)
        self.report["expectations"].append(dict(game_path=game_path, sha256=expected, passed=passed,
                                                locations=[m["location"] for m in matches]))
        if not passed:
            code = "content_mismatch" if matches else "no_active_mapping"
            self.report["errors"].append(dict(code=code, game_path=game_path))


def audit_package(path, expectations=()):
    report = dict(path=str(path), passed=False, crc_checked=False, mappings=[], avfx=[],
                  expectations=[], errors=[], warnings=[],
                  scope="ZIP integrity, mapped files and static AVFX. No game, external dependency or runtime checks.")
    try:
        with zipfile.ZipFile(path) as archive:
            package = Package(archive, report)
            package.workspace()
            package.finish()
            for game_path, source in expectations:
                package.expect(game_path, source)
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error) as exc:
        report["errors"].append(dict(code="package_error", message=str(exc)))
    report["passed"] = not report["errors"]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--expect", nargs=2, action="append", default=[], metavar=("GAME_PATH", "FILE"),
                        help="Require at least one active mapping and identical bytes for all its candidates. Repeatable.")
    parser.add_argument("--output-json", type=Path)
    args = parser.parse_args()
    output = args.output_json
    try:
        if output:
            for source in [args.package, *(Path(file) for _, file in args.expect)]:
                if output.resolve() == source.resolve() or (output.exists() and source.exists() and output.samefile(source)):
                    parser.error("report output must not overwrite an input")
        report = audit_package(args.package, args.expect)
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
