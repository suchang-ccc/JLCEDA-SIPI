"""B01 offline checks. The fabricated saves here are NOT independent editor evidence."""

import csv
import json
from pathlib import Path
from shutil import copytree
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


HERE = Path(__file__).resolve().parent
PROJECT = "SIPI_A_Uniform"
PUBLIC = HERE.parents[2] / "examples/boards/A" / PROJECT
CHECK = HERE / "check_project.py"
PCB = Path("pcb") / f"{PROJECT}.epcb2"


def simulated_save(project, *, alter_line=False):
    """A different cache ID alone must not change the geometry fingerprint."""
    path = project / PCB
    records = path.read_text(encoding="utf-8").splitlines()
    for i, record in enumerate(records):
        head, data = record.split("||", 1)
        kind = json.loads(head)["type"]
        if kind == "POURED":
            cache = json.loads(data.removesuffix("|"))
            cache["pourFill"][0]["id"] = "1234567890abcdef"
            records[i] = head + "||" + json.dumps(cache) + "|"
        elif alter_line and kind == "LINE":
            value = json.loads(data.removesuffix("|"))
            value["width"] += 1
            records[i] = head + "||" + json.dumps(value) + "|"
    path.write_text("\n".join(records) + "\n", encoding="utf-8", newline="\n")


class RebuildTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def command(self, *args, failure=None):
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", *args], cwd=self.root,
                                capture_output=True, encoding="utf-8", timeout=15)
        if failure is None:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(failure, result.stderr)
        return result.stdout

    def test_same_source_or_unmodified_cache_is_not_rebuild_evidence(self):
        self.command(CHECK, PUBLIC, "--rebuilt", PUBLIC, failure="separate")
        clone = copytree(PUBLIC, self.root / PROJECT)
        self.command(CHECK, PUBLIC, "--rebuilt", clone, failure="unchanged")

    def test_changed_layout_cannot_borrow_matching_copper(self):
        clone = copytree(PUBLIC, self.root / PROJECT)
        simulated_save(clone, alter_line=True)
        self.command(CHECK, PUBLIC, "--rebuilt", clone, failure="layout")
        export = self.root / "export" / PROJECT
        export.parent.mkdir()
        self.command(CHECK, export, "--from-editor", clone, failure="layout")
        self.assertFalse(export.exists())

    def test_changed_copper_is_not_masked_by_a_new_cache_id(self):
        clone = copytree(PUBLIC, self.root / PROJECT)
        simulated_save(clone)
        path = clone / PCB
        records = path.read_text(encoding="utf-8").splitlines()
        head, payload = records[-1].split("||", 1)
        cache = json.loads(payload.removesuffix("|"))
        cache["pourFill"][-1]["strokeWidth"] += 1
        records[-1] = head + "||" + json.dumps(cache) + "|"
        path.write_text("\n".join(records), encoding="utf-8")
        self.command(CHECK, PUBLIC, "--rebuilt", clone, failure="fill paths")
        # A later deletion must also override the matching older cache.
        header = json.loads(head)
        header["ticket"] += 1
        records.append(json.dumps(header) + "||")
        path.write_text("\n".join(records), encoding="utf-8")
        self.command(CHECK, PUBLIC, "--rebuilt", clone, failure="POURED")

    def test_extra_board_cannot_be_ignored(self):
        clone = copytree(PUBLIC, self.root / PROJECT)
        simulated_save(clone)
        (clone / "pcb/second.epcb2").write_bytes((clone / PCB).read_bytes())
        self.command(CHECK, PUBLIC, "--rebuilt", clone, failure="ambiguous")

    def test_verify_project_identity_and_ignore_only_volatile_cache_ids(self):
        clone = copytree(PUBLIC, self.root / PROJECT)
        simulated_save(clone)
        self.assertIn("not independent", self.command(CHECK, PUBLIC, "--rebuilt", clone))
        index = clone / f"{PROJECT}.eprj3"
        data = json.loads(index.read_bytes())
        next(iter(data["profile"]["pcbs"].values()))["board"] = "other"
        index.write_text(json.dumps(data), encoding="utf-8")
        self.command(CHECK, PUBLIC, "--rebuilt", clone, failure="identity")

    def test_repeatable_cold_kit_without_filled_answers_or_previous_cache(self):
        first, second = (self.root / name for name in ("first.zip", "second.zip"))
        for dest in (first, second):
            self.command(CHECK, PUBLIC, "--kit", dest)
        self.command(CHECK, PUBLIC, "--kit", first, failure="exists")
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with ZipFile(first) as archive:
            self.assertEqual(set(archive.namelist()), {
                "START.md", "field-observation.md", "manual-observation-v1.csv",
                "verify_rebuild.py", "reference.json",
                f"{PROJECT}/{PROJECT}.eprj3", f"{PROJECT}/{PCB.as_posix()}",
            })
            archive.extractall(self.root)
        self.assertNotIn(b'"POURED"', (self.root / PROJECT / PCB).read_bytes())
        with (self.root / "manual-observation-v1.csv").open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 44)
        self.assertTrue(all(not row[name] for row in rows
                            for name in ("editor_observed", "design_nominal", "raw_value", "raw_unit")))
        verifier = self.root / "verify_rebuild.py"
        self.command(verifier, "--before")
        self.command(verifier, failure="POURED")
        self.assertFalse((self.root / "rebuild-result.json").exists())
        # Use only the public fixture for this synthetic negative and positive pair.
        copytree(PUBLIC, self.root / PROJECT, dirs_exist_ok=True)
        self.command(verifier, failure="unchanged")
        simulated_save(self.root / PROJECT)
        self.command(verifier, "--before", failure="initial")
        self.command(verifier)
        receipt = self.root / "rebuild-result.json"
        result = json.loads(receipt.read_bytes())
        self.assertEqual(result["status"], "CONTENT_MATCH_ONLY")
        self.assertEqual(set(result), {"status", "reference_sha256", "layout_sha256",
                                       "fill_sha256", "index_sha256", "pcb_sha256"})
        for key, value in result.items():
            if key.endswith("_sha256"):
                self.assertRegex(value, r"^[a-f0-9]{64}$")
        self.command(verifier, failure="exists")


if __name__ == "__main__":
    unittest.main()
