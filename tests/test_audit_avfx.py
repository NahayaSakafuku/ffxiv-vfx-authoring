"""Exercise serialized AVFX data, including the writer's repeated row prefixes."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_avfx import Audit, GROUPS
from avfx_binary import Node, container, integer, parse_sequence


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


if __name__ == "__main__":
    unittest.main()
