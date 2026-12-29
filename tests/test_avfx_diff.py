import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from avfx_binary import Node, container, integer
from avfx_diff import compare


RGB = "/Ptcl[0]/Col[0]/RGB[0]/Keys[0]"
ALPHA = "/Ptcl[0]/Col[0]/A[0]"


def sample(time=0, mode=1, red=1., alpha=1., count=2, duplicate=False, flip=False):
    keys = Node("Keys", struct.pack("<hHfff", time, mode, red, 0., .5) +
                struct.pack("<hHfff", 15, 2, 1., 1., 1.))
    rgb = container("RGB", [integer("KeyC", count), keys] + ([keys] if duplicate else []))
    opacity = container("A", [integer("KeyC", 1), Node("Keys", struct.pack("<hHfff", 0, 1, 0., 0., alpha))])
    color = container("Col", [opacity, rgb] if flip else [rgb, opacity])
    return container("AVFX", [container("Ptcl", [color])]).to_bytes()


class DiffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.old = Path(temp.name) / "old.avfx"
        self.new = Path(temp.name) / "new.avfx"
        self.old.write_bytes(sample())

    def cli(self, *rules):
        return subprocess.run([sys.executable, "-X", "utf8", "-B", str(SCRIPTS / "avfx_diff.py"),
                               self.old, self.new, *rules], capture_output=True, encoding="utf-8")

    def test_non_color_changes_are_closed_by_default_with_rgb(self):
        self.new.write_bytes(sample(red=3., alpha=.75))
        report = compare(self.old, self.new, rgb=[RGB])
        self.assertFalse(report["passed"])
        self.assertEqual(report["unexpected_changed_paths"], [ALPHA + "/Keys[0]"])
        self.assertTrue(compare(self.old, self.new, allowed=[ALPHA], rgb=[RGB])["passed"])
        self.assertFalse(compare(self.old, self.new, protected=[ALPHA], allowed=[ALPHA], rgb=[RGB])["passed"])

    def test_cli_reports_changed_keys_and_accepts_finite_hdr(self):
        self.new.write_bytes(sample(red=4.5))
        proc = self.cli("--allow-rgb", RGB, "--protect", ALPHA)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["rgb_checks"][0]["changed_keys"], [dict(index=0, time=0,
                         old=[1., 0., .5], new=[4.5, 0., .5])])
        self.assertEqual(report["old_sha256"], hashlib.sha256(sample()).hexdigest())
        self.assertEqual(report["new_sha256"], hashlib.sha256(sample(red=4.5)).hexdigest())

    def test_rgb_rejects_timing_and_layout_changes_inside_the_same_leaf(self):
        for change, code in [({"time": -2}, "rgb_time_changed"), ({"mode": 2}, "rgb_interpolation_changed"),
                             ({"count": 3}, "rgb_key_count"), ({"duplicate": True}, "missing_or_duplicate_rgb_fields"),
                             ({"red": float("nan")}, "nonfinite_rgb"), ({"red": float("inf")}, "nonfinite_rgb")]:
            with self.subTest(change=change):
                self.new.write_bytes(sample(**change))
                report = compare(self.old, self.new, rgb=[RGB])
                self.assertFalse(report["passed"])
                self.assertEqual(report["rgb_checks"][0]["errors"][0]["code"], code)
                json.dumps(report, allow_nan=False)

    def test_invalid_or_missing_rgb_paths_cannot_pass_on_identical_input(self):
        self.new.write_bytes(sample())
        for path in ("/", ALPHA + "/Keys[0]", RGB.replace("Ptcl[0]", "Ptcl[1]")):
            self.assertFalse(compare(self.old, self.new, rgb=[path])["passed"])

    def test_general_rules_keep_their_original_meaning(self):
        self.new.write_bytes(sample(time=2))
        self.assertFalse(compare(self.old, self.new)["passed"])
        self.assertTrue(compare(self.old, self.new, allowed=[RGB])["passed"])
        self.assertTrue(compare(self.old, self.new, protected=[ALPHA])["passed"])
        self.assertFalse(compare(self.old, self.new, protected=[RGB])["passed"])
        self.assertFalse(compare(self.old, self.new, protected=["/Ptcl[1]"])["passed"])
        self.assertEqual(self.cli("--allow-change", "").returncode, 2)

    def test_hash_changes_when_only_cross_tag_order_changes(self):
        self.new.write_bytes(sample(flip=True))
        report = compare(self.old, self.new)
        self.assertTrue(report["identical_semantic_leaves"])
        self.assertNotEqual(report["old_sha256"], report["new_sha256"])


if __name__ == "__main__":
    unittest.main()
