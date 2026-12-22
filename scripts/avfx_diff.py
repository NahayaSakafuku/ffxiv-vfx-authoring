"""Read-only AVFX semantic leaf diff, ignoring ordering between different tags.

The same-tag ordinal order remains meaningful. Unknown leaf bytes participate
in comparisons. Container interpretation follows avfx_binary's documented
heuristic; this is not proof of editor/native equivalence. Padding is ignored.
Without --protect or --allow-change, exit 0 means no semantic changes. With --protect alone, exit 0
means all named subtrees exist and remain unchanged; changes elsewhere are
reported but allowed. --allow-change supplies a closed list of permitted
subtrees: any change elsewhere fails, as do violated --protect rules.
Neither AVFX input is modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

from avfx_binary import load, leaf_map, walk


def is_within(path, prefix):
    return prefix == "/" or path == prefix or path.startswith(prefix + "/")


def describe(data):
    if data is None:
        return None
    result = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if len(data) <= 32:
        result["hex"] = data.hex()
    return result


def compare(old_path, new_path, protected=(), allowed=()):
    roots = [load(p) for p in (old_path, new_path)]
    if any(root.children is None for root in roots):
        raise ValueError("AVFX root did not parse as a chunk container")
    maps = [leaf_map(root) for root in roots]
    node_paths = [{p for p, _ in walk(root)} for root in roots]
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
    unexpected = [c["path"] for c in changes if not any(is_within(c["path"],p) for p in allowed)] if allowed else []
    if allowed:
        passed = not unexpected and all(a["exists_in_either"] for a in allowances) and all(p["passed"] for p in protections)
    else:
        passed = all(p["passed"] for p in protections) if protected else not changes
    return dict(
        passed=passed,
        identical_semantic_leaves=not changes,
        comparison="Raw leaf bytes, excluding padding and cross-tag ordering; repeated same-tag order is preserved",
        old=str(Path(old_path).resolve()), new=str(Path(new_path).resolve()),
        changed_leaf_count=len(changes), protections=protections, changes=changes,
        allowed_changes=allowances, unexpected_changed_paths=unexpected,
    )


def prefix_argument(value):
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
        report = compare(args.old, args.new, args.protect, args.allow_change)
    except (OSError, ValueError) as error:
        report = dict(passed=False, error=str(error), old=str(args.old), new=str(args.new))
    encoded = json.dumps(report, indent=2, ensure_ascii=False)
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
