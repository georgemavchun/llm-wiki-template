from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
# Built at runtime so this file itself does not trip the scanner.
FAKE_TOKEN = "Bear" + "er " + "ZZtestFAKEtokenNOTreal0123456789"


class RawMoveTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name).resolve()
        shutil.copytree(REPO_ROOT / "scripts", self.root / "scripts")
        shutil.copy(REPO_ROOT / "wiki.config.json", self.root / "wiki.config.json")
        self.inbox = self.root / "wiki" / "raw" / "inbox"
        self.inbox.mkdir(parents=True)
        (self.root / ".staging").mkdir()

    def run_move(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(self.root / "scripts" / "raw_move.py"), *args],
            capture_output=True, text=True, encoding="utf-8", cwd=cwd or self.root,
        )

    def write(self, path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path

    def test_admit_moves_a_clean_inbox_file_under_a_new_name(self):
        self.write(self.inbox / "notes.md", "We trued six wheels.\n")
        result = self.run_move("--format", "json", "admit", "wiki/raw/inbox/notes.md", "2026-12-04-repair-night.md")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "moved")
        self.assertEqual(payload["destination"], "wiki/raw/2026-12-04-repair-night.md")
        self.assertEqual(payload["sha256"], hashlib.sha256(b"We trued six wheels.\n").hexdigest())
        self.assertFalse((self.inbox / "notes.md").exists())
        self.assertEqual((self.root / "wiki/raw/2026-12-04-repair-night.md").read_bytes(), b"We trued six wheels.\n")

    def test_admit_from_staging_keeps_the_name_and_accepts_a_subfolder_and_absolute_path(self):
        source = self.write(self.root / ".staging" / "call.md", "Plain notes.\n")
        result = self.run_move("admit", str(source), "calls/2026-12-04-call.md", cwd=self.root / "scripts")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-> wiki/raw/calls/2026-12-04-call.md (sha256 ", result.stdout)
        self.write(self.root / ".staging" / "other.md", "More notes.\n")
        self.assertEqual(self.run_move("admit", ".staging/other.md").returncode, 0)
        self.assertTrue((self.root / "wiki/raw/other.md").is_file())

    def test_a_blocked_source_stays_put_and_its_value_is_never_printed(self):
        self.write(self.inbox / "leak.md", f"Header: {FAKE_TOKEN}\n")
        result = self.run_move("admit", "wiki/raw/inbox/leak.md")
        self.assertEqual(result.returncode, 2)
        self.assertIn("line 1: ", result.stdout)
        self.assertNotIn("ZZtest", result.stdout + result.stderr)
        self.assertTrue((self.inbox / "leak.md").exists())
        self.assertFalse((self.root / "wiki/raw/leak.md").exists())

    def test_the_allowlist_entry_for_the_destination_lets_a_false_positive_through(self):
        text = f"Header: {FAKE_TOKEN}\n"
        self.write(self.inbox / "leak.md", text)
        record = json.loads(self.run_move("--format", "json", "admit", "wiki/raw/inbox/leak.md").stdout)
        allowlist = {"schema_version": 1, "entries": [{
            "path": "wiki/raw/leak.md",
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "reason_codes": [f["reason_code"] for f in record["findings"]],
            "approved_by": "owner", "date": "2026-12-04",
        }]}
        self.write(self.root / "wiki" / "privacy-allowlist.json", json.dumps(allowlist))
        result = self.run_move("admit", "wiki/raw/inbox/leak.md")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.root / "wiki/raw/leak.md").exists())

    def test_refusals_move_nothing(self):
        self.write(self.inbox / "a.md", "Plain.\n")
        self.write(self.root / "wiki/raw/taken.md", "Already here.\n")
        self.write(self.root / "elsewhere.md", "Plain.\n")
        self.write(self.root / ".staging/blocked/held.md", "Plain.\n")
        self.write(self.inbox / "empty.md", "  \n")
        for args in (
            ("admit", "wiki/raw/inbox/a.md", "taken.md"),
            ("admit", "wiki/raw/inbox/a.md", "../a.md"),
            ("admit", "wiki/raw/inbox/a.md", "inbox/a.md"),
            ("admit", "wiki/raw/inbox/a.md", "."),
            ("admit", "wiki/raw/inbox/a.md", "/tmp/a.md"),
            ("admit", "elsewhere.md"),
            ("admit", "wiki/raw/taken.md", "copy.md"),
            ("admit", ".staging/blocked/held.md"),
            ("admit", "wiki/raw/inbox/missing.md"),
            ("admit", "wiki/raw/inbox/empty.md"),
            ("block", ".staging/blocked/held.md"),
        ):
            with self.subTest(args=args):
                result = self.run_move(*args)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("raw move: refused", result.stderr)
        self.assertTrue((self.inbox / "a.md").exists())
        self.assertEqual((self.root / "wiki/raw/taken.md").read_text(encoding="utf-8"), "Already here.\n")

    def test_block_moves_an_inbox_file_out_of_git_reach_once(self):
        self.write(self.inbox / "leak.md", f"Header: {FAKE_TOKEN}\n")
        result = self.run_move("block", "wiki/raw/inbox/leak.md")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "raw move: wiki/raw/inbox/leak.md -> .staging/blocked/leak.md")
        self.assertTrue((self.root / ".staging/blocked/leak.md").exists())
        self.write(self.inbox / "leak.md", "again\n")
        self.assertEqual(self.run_move("block", "wiki/raw/inbox/leak.md").returncode, 1)

    def test_a_binary_source_needs_its_extracted_text_and_moves_only_when_it_is_clear(self):
        pdf = self.inbox / "scan.pdf"
        pdf.write_bytes(b"%PDF-1.7\x00binary")
        refused = self.run_move("admit", "wiki/raw/inbox/scan.pdf")
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn("--extracted-text", refused.stderr)
        self.assertTrue(pdf.exists())

        self.write(self.root / ".staging" / "scan.txt", f"Header: {FAKE_TOKEN}\n")
        blocked = self.run_move("admit", "wiki/raw/inbox/scan.pdf", "--extracted-text", ".staging/scan.txt")
        self.assertEqual(blocked.returncode, 2, blocked.stdout + blocked.stderr)
        self.assertNotIn("ZZtest", blocked.stdout + blocked.stderr)
        self.assertTrue(pdf.exists())

        text = "We trued six wheels.\n"
        self.write(self.root / ".staging" / "scan.txt", text)
        result = self.run_move(
            "--format", "json", "admit", "wiki/raw/inbox/scan.pdf", "2026-12-04-scan.pdf",
            "--extracted-text", ".staging/scan.txt",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "moved")
        self.assertEqual(payload["extracted_text"], ".staging/scan.txt")
        self.assertEqual(payload["text_sha256"], hashlib.sha256(text.encode("utf-8")).hexdigest())
        self.assertEqual(payload["sha256"], hashlib.sha256(b"%PDF-1.7\x00binary").hexdigest())
        self.assertEqual((self.root / "wiki/raw/2026-12-04-scan.pdf").read_bytes(), b"%PDF-1.7\x00binary")

    def test_extracted_text_is_refused_for_a_text_source_or_from_outside_staging(self):
        self.write(self.inbox / "notes.md", "Plain.\n")
        self.write(self.root / ".staging" / "notes.txt", "Plain.\n")
        (self.inbox / "scan.pdf").write_bytes(b"%PDF-1.7\x00binary")
        self.write(self.root / "elsewhere.txt", "Plain.\n")
        for args in (
            ("admit", "wiki/raw/inbox/notes.md", "--extracted-text", ".staging/notes.txt"),
            ("admit", "wiki/raw/inbox/scan.pdf", "--extracted-text", "elsewhere.txt"),
            ("admit", "wiki/raw/inbox/scan.pdf", "--extracted-text", "wiki/raw/inbox/notes.md"),
        ):
            with self.subTest(args=args):
                result = self.run_move(*args)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("raw move: refused", result.stderr)
        self.assertTrue((self.inbox / "notes.md").exists())
        self.assertTrue((self.inbox / "scan.pdf").exists())


if __name__ == "__main__":
    unittest.main()
