"""Create every test archive locally. No editor files, game data or external paths required."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from audit_avfx import GROUPS
from audit_package import audit_package
from avfx_binary import Node, container, integer


def effect(texture="vfx/sample.atex"):
    root = [integer(key, int(tag == "Tex")) for key, tag in GROUPS.items()]
    return container("AVFX", root + [Node("Tex", texture.encode() + b"\0")]).to_bytes()


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.path = self.directory / "test.vfxworkspace"
        self.current = effect()
        self.old = effect("vfx/old.atex")
        self.sidecar = self.directory / "sidecar.avfx"
        self.sidecar.write_bytes(self.old)

    def write_zip(self, files):
        with zipfile.ZipFile(self.path, "w") as archive:
            for name, data in files.items():
                if isinstance(data, dict):
                    data = json.dumps(data, ensure_ascii=False).encode("utf-8-sig")
                archive.writestr(name, data)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-X", "utf8", "-B", str(SCRIPTS / "audit_package.py"),
                               self.path, *args], capture_output=True, encoding="utf-8")


class WorkspaceTests(ArchiveTest):
    def setUp(self):
        super().setUp()
        document = dict(Name="流光", RelativeLocation="VfxTemp0.avfx", Disabled=False,
                        Source={"Path": str(self.sidecar)}, Replace={"Type": 1, "Path": "vfx/shine.avfx"})
        disabled = dict(document, Disabled=True, RelativeLocation="VfxTemp1.avfx")
        texture = dict(RelativeLocation="tile\\sample.atex", ReplacePath="vfx/sample.atex")
        meta = dict(Docs=json.dumps([document, disabled]), Tex=json.dumps([texture]),
                    Scd=json.dumps([dict(RelativeLocation="ScdTemp0.scd", Disabled=True)]))
        self.files = {"vfx_workspace.json": meta, "VFX/VfxTemp0.avfx": self.current,
                      "VFX/VfxTemp1.avfx": self.old, "Tex/tile/sample.atex": b"snapshot",
                      "Scd/ScdTemp0.scd": b"keep this document"}

    def test_reports_embedded_bytes_instead_of_using_source_path(self):
        self.write_zip(self.files)
        self.sidecar.unlink()
        original = self.path.read_bytes()
        report = audit_package(self.path)
        self.assertTrue(report["passed"], report)
        self.assertTrue(report["crc_checked"])
        self.assertEqual(len(report["mappings"]), 4)
        self.assertEqual([m["enabled"] for m in report["mappings"]], [True, False, True, False])
        self.assertEqual([a["sha256"] for a in report["avfx"]],
                         [hashlib.sha256(data).hexdigest() for data in (self.current, self.old)])
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_explicit_expectation_ignores_disabled_documents(self):
        self.write_zip(self.files)
        args = ["--expect", "vfx/shine.avfx", self.sidecar]
        wrong = self.cli(*args)
        self.assertEqual(wrong.returncode, 1, wrong.stderr)
        self.assertEqual(json.loads(wrong.stdout)["errors"][0]["code"], "content_mismatch")
        self.sidecar.write_bytes(self.current)
        output = self.directory / "reports" / "check.json"
        good = self.cli(*args, "--output-json", output)
        self.assertEqual(good.returncode, 0, good.stderr)
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["expectations"][0]["locations"], ["Docs[0]"])

    def test_avoids_overwriting_either_input_with_the_report(self):
        self.write_zip(self.files)
        for dest in (self.path, self.sidecar):
            before = dest.read_bytes()
            result = self.cli("--expect", "vfx/shine.avfx", self.sidecar, "--output-json", dest)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(dest.read_bytes(), before)

    def test_missing_resource_and_bad_embedded_avfx_are_both_reported(self):
        del self.files["Tex/tile/sample.atex"]
        self.files["VFX/VfxTemp0.avfx"] = b"bad"
        self.write_zip(self.files)
        report = audit_package(self.path)
        self.assertCountEqual([e["code"] for e in report["errors"]], ["missing_member", "avfx_audit"])

    def test_duplicate_and_unsafe_entries_are_rejected_even_when_unmapped(self):
        for name in ("vfx\\vfxTemp0.avfx", "../escape", "/rooted", "C:/outside", "a/../b"):
            with self.subTest(name=name):
                self.write_zip({**self.files, name: b"test"})
                self.assertFalse(audit_package(self.path)["passed"])

    def test_corruption_of_unmapped_bytes_fails_crc(self):
        self.write_zip({**self.files, "extra.bin": b"unique-marker"})
        self.path.write_bytes(self.path.read_bytes().replace(b"unique-marker", b"broken-marker"))
        report = audit_package(self.path)
        self.assertFalse(report["passed"])
        self.assertFalse(report["crc_checked"])
        self.assertIn("CRC", report["errors"][0]["message"])

    def test_rejects_invalid_metadata_without_opening_doc_paths(self):
        for meta in (b'{"Docs": [], "Docs": []}', {"Docs": "{}"}, {"Docs": [None]},
                     {"Tex": [{"RelativeLocation": "../file"}]}, {"Docs": "["}):
            with self.subTest(meta=meta):
                self.write_zip({"vfx_workspace.json": meta})
                self.assertFalse(audit_package(self.path)["passed"])


if __name__ == "__main__":
    unittest.main()
