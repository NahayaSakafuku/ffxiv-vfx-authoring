"""Create every test archive locally. No editor files, game data or external paths required."""
import hashlib
import json
from pathlib import Path, PureWindowsPath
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

    def test_embedded_warnings_reach_the_archive_summary(self):
        counts = [integer(key, int(tag == "Bind")) for key, tag in GROUPS.items()]
        props = container("PrpS", [Node("Name", b"null\0")])
        self.files["VFX/VfxTemp0.avfx"] = container("AVFX", counts + [container("Bind", [props])]).to_bytes()
        self.write_zip(self.files)
        report = audit_package(self.path)
        self.assertTrue(report["passed"])
        self.assertIn(dict(code="avfx_warnings", member="VFX/VfxTemp0.avfx", count=1,
                           codes=["binder_name_layout"]), report["warnings"])

    def test_duplicate_and_unsafe_entries_are_rejected_even_when_unmapped(self):
        drive_path = PureWindowsPath("C:", "/outside")
        for name in ("vfx\\vfxTemp0.avfx", "../escape", "/rooted", str(drive_path), drive_path.as_posix(),
                     "a/../b", r"a\..\b", r"\\server\share\file.avfx"):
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

    def test_directory_entries_must_not_hide_unchecked_content(self):
        self.write_zip({**self.files, "VFX/": b""})
        self.assertTrue(audit_package(self.path)["crc_checked"])
        self.write_zip({**self.files, "VFX/": b"unexpected"})
        report = audit_package(self.path)
        self.assertFalse(report["passed"])
        self.assertFalse(report["crc_checked"])

    def test_rejects_invalid_metadata_without_opening_doc_paths(self):
        for meta in (b'{"Docs": [], "Docs": []}', {"Docs": "{}"}, {"Docs": [None]},
                     {"Tex": [{"RelativeLocation": "../file"}]}, {"Docs": "["}):
            with self.subTest(meta=meta):
                self.write_zip({"vfx_workspace.json": meta})
                self.assertFalse(audit_package(self.path)["passed"])


class PmpTests(ArchiveTest):
    def setUp(self):
        super().setUp()
        self.path = self.directory / "test.pmp"
        self.base = {"Files": {"vfx/sample.atex": "shared\\sample.atex"}}
        self.group = {"Name": "颜色", "Type": "Single", "Options": [
            {"Name": "蓝", "Files": {"vfx/demo.avfx": "blue.avfx"}},
            {"Name": "金", "Files": {"vfx/demo.avfx": "gold.avfx"}}]}
        self.content = {"blue.avfx": self.old, "gold.avfx": self.current, "shared/sample.atex": b"mask"}

    def write_pmp(self, version, groups):
        if version == 3:
            meta = {"meta.json": {"FileVersion": 3}, "default_mod.json": self.base}
            meta.update({f"group_{i:03d}_example.json": group for i, group in enumerate(groups)})
        else:
            meta = {"meta.json": {"FileVersion": version, "DefaultData": self.base, "Groups": groups}}
        self.write_zip({**meta, **self.content})

    def test_split_and_combined_pmp_read_all_options_without_selecting_one(self):
        for version in (3, 4):
            with self.subTest(version=version):
                self.write_pmp(version, [self.group])
                result = self.cli()
                self.assertEqual(result.returncode, 0, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report["file_version"], version)
                self.assertEqual([m.get("name") for m in report["mappings"]], [None, "蓝", "金"])
                self.assertEqual([m["enabled"] for m in report["mappings"]], [True, None, None])
                self.assertEqual([m["path"] for m in report["avfx"]], ["blue.avfx", "gold.avfx"])
                self.assertEqual(report["warnings"], [dict(code="external_resource", member="blue.avfx",
                                                           game_path="vfx/old.atex")])
                # An expectation must not pass just because the first option matches.
                failed = audit_package(self.path, [("vfx/demo.avfx", self.sidecar)])
                self.assertEqual(failed["errors"][0]["code"], "content_mismatch")

    def test_embedded_but_unmapped_effect_does_not_meet_an_expectation(self):
        self.write_pmp(3, [])
        report = audit_package(self.path, [("vfx/demo.avfx", self.sidecar)])
        self.assertEqual(report["errors"][0]["code"], "no_active_mapping")
        self.assertEqual([w["code"] for w in report["warnings"]], ["unmapped_avfx"] * 2)

    def test_shared_files_are_audited_once_and_swaps_stay_virtual(self):
        self.base["Files"].update({"vfx/a.avfx": "gold.avfx", "vfx/b.avfx": "gold.avfx"})
        self.base["FileSwaps"] = {"vfx/a.atex": "vfx/original.atex"}
        self.base["Manipulations"] = [{"Type": "Imc"}]
        self.write_pmp(4, [])
        report = audit_package(self.path)
        self.assertTrue(report["passed"])
        self.assertEqual(len(report["avfx"]), 1)
        self.assertEqual(report["file_swaps"][0]["target"], "vfx/original.atex")
        self.assertEqual(report["manipulation_count"], 1)

    def test_combining_container_is_not_skipped(self):
        group = {"Type": "Combining", "Options": [{"Name": "亮点"}],
                 "Containers": [{}, {"Files": {"vfx/demo.avfx": "missing.avfx"}}]}
        self.write_pmp(4, [group])
        report = audit_package(self.path)
        self.assertEqual(report["errors"], [dict(code="missing_member", location="Groups[0].Containers[1]",
                                                  member="missing.avfx")])

    def test_paths_shared_by_independent_groups_are_distinguished_from_single_choices(self):
        other = {"Type": "Multi", "Options": [{"Files": {"VFX/demo.avfx": "blue.avfx"}}]}
        self.write_pmp(4, [self.group, other])
        report = audit_package(self.path)
        self.assertIn("overlapping_mappings", [w["code"] for w in report["warnings"]])

    def test_another_option_is_only_a_possible_texture_provider(self):
        self.group["Options"][1]["Files"]["vfx/old.atex"] = "shared/sample.atex"
        self.write_pmp(4, [self.group])
        report = audit_package(self.path)
        self.assertEqual(report["warnings"][0]["code"], "conditional_resource")
        checked = audit_package(self.path, check_options=True)
        self.assertEqual(checked["option_check"], dict(total=2, checked=2, failed=1, external=[]))
        self.assertEqual(checked["errors"], [dict(code="unresolved_resource", game_path="vfx/old.atex",
            member="blue.avfx", example=["Groups[0].Options[0]"], combinations=1)])

    def test_known_external_texture_is_allowed_only_by_exact_path(self):
        self.write_pmp(3, [self.group])
        wrong = self.cli("--check-options", "--external", "vfx/*.atex")
        self.assertEqual(wrong.returncode, 1)
        right = self.cli("--check-options", "--external", "vfx/old.atex")
        self.assertEqual(right.returncode, 0, right.stderr)
        report = json.loads(right.stdout)
        self.assertEqual(report["option_check"]["checked"], 2)
        self.assertEqual(report["option_check"]["external"], ["vfx/old.atex"])

    def test_two_groups_and_identical_file_aliases(self):
        self.content["copy.avfx"] = self.old
        other = {"Type": "Single", "Options": [{}, {"Files": {"vfx/demo.avfx": "copy.avfx"}}]}
        self.write_pmp(4, [self.group, other])
        report = audit_package(self.path, check_options=True, external=["vfx/old.atex"])
        self.assertEqual(report["option_check"]["checked"], 4)
        self.assertEqual(report["option_check"]["failed"], 1)
        self.assertEqual(report["errors"][0]["code"], "option_conflict")
        self.assertEqual(report["errors"][0]["example"], ["Groups[0].Options[1]", "Groups[1].Options[1]"])

    def test_only_the_effective_avfx_contributes_dependencies(self):
        self.base["Files"]["vfx/demo.avfx"] = "blue.avfx"
        self.group["Options"] = self.group["Options"][1:]
        self.write_pmp(4, [self.group])
        report = audit_package(self.path, check_options=True)
        self.assertTrue(report["passed"], report["errors"])
        self.assertEqual(report["option_check"]["checked"], 1)

    def test_a_package_without_groups_still_checks_sound_paths(self):
        counts = [integer(key, int(tag == "Emit")) for key, tag in GROUPS.items()]
        emitter = container("Emit", [Node("SdNm", b"sound/one.scd\0"), integer("SdNo", 0)])
        self.content["sound.avfx"] = container("AVFX", counts + [emitter]).to_bytes()
        self.base["Files"]["vfx/sound.avfx"] = "sound.avfx"
        self.write_pmp(4, [])
        report = audit_package(self.path, check_options=True)
        self.assertEqual(report["option_check"]["failed"], 1)
        self.assertEqual(report["errors"][0]["game_path"], "sound/one.scd")

    def test_limit_or_unsupported_group_never_reports_a_partial_success(self):
        self.write_pmp(4, [self.group])
        report = audit_package(self.path, check_options=True, max_combinations=1)
        self.assertFalse(report["passed"])
        self.assertEqual(report["option_check"]["checked"], 0)
        self.group["Type"] = "Multi"
        self.write_pmp(4, [self.group])
        self.assertTrue(audit_package(self.path)["passed"])
        self.assertFalse(audit_package(self.path, check_options=True)["passed"])

    def test_invalid_default_and_mixed_metadata_fail(self):
        self.group["DefaultSettings"] = 2
        self.write_pmp(4, [self.group])
        self.assertEqual(audit_package(self.path)["errors"][0]["code"], "invalid_default")
        self.write_pmp(5, [])
        self.assertFalse(audit_package(self.path)["passed"])
        self.content["default_mod.json"] = self.base
        self.write_pmp(4, [])
        self.assertFalse(audit_package(self.path)["passed"])

    def test_bad_numbers_and_unicode_still_produce_a_readable_failure_report(self):
        for bad in (b'{"FileVersion":4.0,"DefaultData":{}}',
                    b'{"FileVersion":4,"DefaultData":{},"Identifier":1e1000}',
                    br'{"FileVersion":4,"DefaultData":{},"Identifier":"\ud800"}'):
            with self.subTest(bad=bad):
                self.write_zip({"meta.json": bad})
                result = self.cli()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stderr, "")
                self.assertEqual(json.loads(result.stdout)["errors"][0]["code"], "package_error")

    def test_ambiguous_and_traversing_mappings_are_rejected(self):
        for files in ({"vfx/a": "a", "VFX/a": "b"}, {"../tex": "data"}, {"vfx/a": "..\\bad"}):
            with self.subTest(files=files):
                self.base["Files"] = files
                self.write_pmp(4, [])
                self.assertIn("package_error", [e["code"] for e in audit_package(self.path)["errors"]])


if __name__ == "__main__":
    unittest.main()
