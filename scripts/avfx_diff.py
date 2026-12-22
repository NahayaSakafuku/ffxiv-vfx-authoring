"""Read-only AVFX semantic leaf diff, ignoring ordering between different tags.

The same-tag ordinal order remains meaningful. Unknown leaf bytes participate
in comparisons. Container interpretation follows avfx_binary's documented
heuristic; this is not proof of editor/native equivalence. Padding is ignored.
Without rules, exit 0 means no semantic changes. With --protect alone, exit 0
means all named subtrees exist and remain unchanged; changes elsewhere are
reported but allowed. --allow-change supplies a closed list of permitted
subtrees. --allow-rgb permits only RGB values in the named Keys leaf, keeping
times and interpolation intact. Both allowances can be combined; --protect wins.
Neither AVFX input is modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys

from avfx_binary import parse_avfx, leaf_map, walk


def is_within(path, prefix):
    return prefix == "/" or path == prefix or path.startswith(prefix + "/")


def describe(data):
    if data is None:
        return None
    result = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if len(data) <= 32:
        result["hex"] = data.hex()
    return result


def check_rgb(path, nodes):
    """An RGB record has two timing fields and three color components, no scalar handles."""
    result = dict(path=path, passed=False, errors=[], changed_keys=[])
    if not re.search(r"/RGB\[[0-9]+\]/Keys\[0\]$", path):
        result["errors"].append(dict(code="not_rgb_keys"))
        return result
    records = []
    for side, tree in zip(("old", "new"), nodes):
        curve = tree.get(path.rsplit("/", 1)[0])
        if curve is None or len(curve.all("Keys")) != 1 or len(curve.all("KeyC")) != 1:
            result["errors"].append(dict(code="missing_or_duplicate_rgb_fields", side=side))
            continue
        data = curve.get("Keys").data
        count = curve.get("KeyC")
        if len(count.data) != 4 or count.value() * 16 != len(data):
            result["errors"].append(dict(code="rgb_key_count", side=side))
            continue
        rows = list(struct.iter_unpack("<hHfff", data))
        for index, row in enumerate(rows):
            if not all(math.isfinite(value) for value in row[2:]):
                result["errors"].append(dict(code="nonfinite_rgb", side=side, index=index))
        records.append(rows)
    if result["errors"]:
        return result
    old, new = records
    if len(old) != len(new):
        result["errors"].append(dict(code="rgb_key_count_changed", old=len(old), new=len(new)))
    for index, (a, b) in enumerate(zip(old, new)):
        if a[0] != b[0]:
            result["errors"].append(dict(code="rgb_time_changed", index=index, old=a[0], new=b[0]))
        if a[1] != b[1]:
            result["errors"].append(dict(code="rgb_interpolation_changed", index=index, old=a[1], new=b[1]))
        if a[2:] != b[2:]:
            result["changed_keys"].append(dict(index=index, time=b[0], old=a[2:], new=b[2:]))
    result["passed"] = not result["errors"]
    return result


def compare(old_path, new_path, protected=(), allowed=(), rgb=()):
    snapshots = [Path(p).read_bytes() for p in (old_path, new_path)]
    roots = [parse_avfx(data) for data in snapshots]
    maps = [leaf_map(root) for root in roots]
    node_paths = [dict(walk(root)) for root in roots]
    changes = []
    for path in sorted(maps[0].keys() | maps[1].keys()):
        old, new = maps[0].get(path), maps[1].get(path)
        if old == new:
            continue
        changes.append(dict(
            path=path,
            change="added" if old is None else "removed" if new is None else "modified",
            old=describe(old), new=describe(new),
            protected_by=[p for p in protected if is_within(path, p)],
        ))
    protections = []
    for prefix in protected:
        exists = [prefix == "/" or prefix in paths for paths in node_paths]
        changed = [c["path"] for c in changes if is_within(c["path"], prefix)]
        protections.append(dict(path=prefix, exists_in_old=exists[0],
                                exists_in_new=exists[1], changed_paths=changed,
                                passed=all(exists) and not changed))
    allowances = [dict(path=p, exists_in_either=any(p == "/" or p in paths for paths in node_paths)) for p in allowed]
    rgb_checks = [check_rgb(path, node_paths) for path in rgb]
    unexpected = []
    if allowed or rgb:
        unexpected = [c["path"] for c in changes if c["path"] not in rgb
                      and not any(is_within(c["path"], p) for p in allowed)]
        passed = (not unexpected and all(a["exists_in_either"] for a in allowances)
                  and all(p["passed"] for p in protections) and all(r["passed"] for r in rgb_checks))
    else:
        passed = all(p["passed"] for p in protections) if protected else not changes
    return dict(
        passed=passed,
        identical_semantic_leaves=not changes,
        comparison="Raw leaf bytes, excluding padding and cross-tag ordering; repeated same-tag order is preserved",
        old=str(Path(old_path).resolve()), new=str(Path(new_path).resolve()),
        old_sha256=hashlib.sha256(snapshots[0]).hexdigest(), new_sha256=hashlib.sha256(snapshots[1]).hexdigest(),
        changed_leaf_count=len(changes), protections=protections, changes=changes,
        allowed_changes=allowances, rgb_checks=rgb_checks, unexpected_changed_paths=unexpected,
    )


def prefix_argument(value):
    if not value:
        raise argparse.ArgumentTypeError("an empty path is not an explicit root rule")
    value = value.rstrip("/") or "/"
    if value != "/" and not re.fullmatch(r"(?:/[^/\[\]\r\n]{1,4}\[[0-9]+\])+", value):
        raise argparse.ArgumentTypeError("use root-relative ordinal paths, e.g. /Emit[20] or /Ptcl[3]/Smpl[0]")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--protect", action="append", type=prefix_argument, default=[],
                        help="Require this subtree to exist in both files and remain unchanged; repeatable")
    parser.add_argument("--allow-change", action="append", type=prefix_argument, default=[],
                        help="Fail on changes outside these existing subtrees; repeatable, exact ordinal prefixes without wildcards")
    parser.add_argument("--allow-rgb", action="append", type=prefix_argument, default=[], metavar="KEYS_PATH",
                        help="Allow only finite color edits at an existing .../RGB[0]/Keys[0] leaf; repeatable")
    parser.add_argument("--output-json", type=Path)
    args = parser.parse_args()
    if args.output_json:
        for source in (args.old, args.new):
            same = args.output_json.resolve() == source.resolve()
            if args.output_json.exists() and source.exists():
                same = same or args.output_json.samefile(source)
            if same:
                parser.error("report output must not overwrite either AVFX input")
    try:
        report = compare(args.old, args.new, args.protect, args.allow_change, args.allow_rgb)
    except (OSError, ValueError) as error:
        report = dict(passed=False, error=str(error), old=str(args.old), new=str(args.new))
    encoded = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
    if args.output_json:
        try:
            args.output_json.parent.mkdir(parents=True, exist_ok=True)
            args.output_json.write_text(encoded + "\n", encoding="utf-8")
        except OSError as error:
            print(f"Cannot write report: {error}", file=sys.stderr)
            return 1
        print(args.output_json.resolve())
        print(f"{'PASS' if report['passed'] else 'FAIL'}: "
              f"{report.get('changed_leaf_count', 'unknown')} changed leaves, "
              f"{len(args.protect)} protected subtrees")
        if "error" in report:
            print(report["error"], file=sys.stderr)
    else:
        print(encoded)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
