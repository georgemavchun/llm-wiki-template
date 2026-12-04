from __future__ import annotations

from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import wiki_lint  # noqa: E402
import wiki_review  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "wiki_review.py"
DIGEST = "a" * 64
TODAY = date(2026, 12, 1)


def marker(day: str, path: str = "concepts/procedure.md", digest: str = DIGEST) -> str:
    return f"<!-- wiki-review {day} {path} {digest} -->"


class ReceiptParsingTest(unittest.TestCase):
    def test_latest_receipt_per_page_version_up_to_today(self):
        log = "\n".join([
            "# Wiki Log", "",
            "## [2026-06-01] review | Procedure", marker("2026-06-01"),
            "## [2026-09-01] review | Procedure", marker("2026-09-01"),
            "## [2026-12-05] review | Procedure", marker("2026-12-05"),
            marker("2026-10-01", digest="b" * 64),
        ])
        receipts, errors = wiki_review.read_receipts(log, TODAY)
        self.assertEqual(errors, [])
        self.assertEqual(receipts, {
            ("concepts/procedure.md", DIGEST): date(2026, 9, 1),
            ("concepts/procedure.md", "b" * 64): date(2026, 10, 1),
        })

    def test_malformed_receipts_are_errors_at_their_line(self):
        for bad in (
            "<!-- wiki-review 2026-13-01 concepts/procedure.md " + DIGEST + " -->",
            "<!-- wiki-review 2026-10-01 concepts/procedure.md " + DIGEST.upper() + " -->",
            "<!-- wiki-review 2026-10-01 concepts/procedure.md abc -->",
            "<!-- wiki-review 2026-10-01 ../outside.md " + DIGEST + " -->",
            "<!-- wiki-review 2026-10-01 /abs/page.md " + DIGEST + " -->",
            "<!-- wiki-review 2026-10-01 concepts/procedure.txt " + DIGEST + " -->",
            "<!-- wiki-review 2026-10-01 concepts/procedure.md -->",
        ):
            with self.subTest(bad=bad):
                receipts, errors = wiki_review.read_receipts(f"# Log\n\n{bad}\n", TODAY)
                self.assertEqual(receipts, {})
                self.assertEqual([e["line"] for e in errors], [3])

    def test_markers_inside_code_fences_are_examples(self):
        log = "# Log\n\n```text\n" + marker("2026-10-01") + "\n<!-- wiki-review broken -->\n```\n"
        self.assertEqual(wiki_review.read_receipts(log, TODAY), ({}, []))


class ChangeCueTest(unittest.TestCase):
    def test_finds_first_cue_outside_frontmatter_and_fences(self):
        text = "\n".join([
            "---", 'title: "Superseded plan"', "---", "", "# Plan", "",
            "```text", "This was replaced by a newer plan.", "```", "",
            "The daily review was replaced by a weekly one in November.",
            "It is no longer daily.",
        ])
        self.assertEqual(wiki_review.change_cue_line(text), 11)

    def test_no_cue(self):
        self.assertIsNone(wiki_review.change_cue_line("---\ntitle: x\n---\n\nThe team reviews weekly.\n"))

    def test_cues_are_whole_words(self):
        self.assertIsNone(wiki_review.change_cue_line("A replacement part, not replaced-byproduct.\n"))
        self.assertEqual(wiki_review.change_cue_line("Old rule.\nThis supersedes the old rule.\n"), 2)


class WikiReviewCliTest(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.wiki = self.root / "wiki"
        for name in ("sources", "entities", "concepts", "synthesis"):
            (self.wiki / name).mkdir(parents=True)
        (self.root / "wiki.config.json").write_text(json.dumps(wiki_lint.DEFAULT_CONFIG), encoding="utf-8")
        (self.wiki / "LOG.md").write_text("# Wiki Log\n\n## [2026-01-01] bootstrap | created\n", encoding="utf-8")
        (self.wiki / "INDEX.md").write_text("# Index\n\n- [[old]]\n- [[fresh]]\n- [[shaky]]\n", encoding="utf-8")

    def tearDown(self):
        self.tempdir.cleanup()

    def page(self, rel: str, page_type: str, updated: str, reliability: str = "medium", body: str = "Body.\n") -> Path:
        path = self.wiki / rel
        path.write_text(
            f'---\ntitle: "{path.stem}"\npage_type: {page_type}\nreliability: {reliability}\n'
            f'sensitivity: personal\nsources: ["conversation:2026-01-01"]\ncreated: 2026-01-01\n'
            f"updated: {updated}\ntags: []\n---\n\n# {path.stem}\n\n{body}",
            encoding="utf-8",
        )
        return path

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--wiki-root", str(self.wiki), *args],
            capture_output=True, text=True, encoding="utf-8",
        )

    def test_receipt_prints_a_marker_for_the_exact_page_bytes(self):
        path = self.page("concepts/old.md", "concept", "2026-01-01")
        result = self.run_cli("receipt", "concepts/old.md", "--date", "2026-11-30")
        self.assertEqual(result.returncode, 0, result.stderr)
        digest = sha256(path.read_bytes()).hexdigest()
        self.assertEqual(result.stdout.strip(), f"<!-- wiki-review 2026-11-30 concepts/old.md {digest} -->")
        also = self.run_cli("receipt", str(path), "--date", "2026-11-30")
        self.assertEqual(also.stdout, result.stdout)

    def test_receipt_refuses_anything_but_a_content_page(self):
        self.page("concepts/old.md", "concept", "2026-01-01")
        for target in ("LOG.md", "concepts/missing.md", "../wiki.config.json"):
            with self.subTest(target=target):
                self.assertEqual(self.run_cli("receipt", target).returncode, 1)
        self.assertEqual(self.run_cli("receipt", "concepts/old.md", "--date", "2026-02-30").returncode, 1)

    def test_queue_ranks_pages_and_a_receipt_removes_a_cold_page(self):
        self.page("concepts/old.md", "concept", "2026-01-01", body="See [[fresh]] and [[shaky]].\n")
        self.page("concepts/fresh.md", "concept", "2026-11-20", body="See [[old]].\n")
        self.page("entities/shaky.md", "entity", "2026-01-01", reliability="low", body="See [[old]].\n")
        result = self.run_cli("queue", "--today", "2026-12-01", "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual([item["path"] for item in payload["candidates"]], ["entities/shaky.md", "concepts/old.md"])
        self.assertEqual(payload["candidates"][0]["reasons"], ["stale_low_reliability", "cold_pages"])

        receipt = self.run_cli("receipt", "concepts/old.md", "--date", "2026-11-30").stdout
        log = self.wiki / "LOG.md"
        log.write_text(log.read_text(encoding="utf-8") + "\n## [2026-11-30] review | old\n\n" + receipt, encoding="utf-8")
        again = json.loads(self.run_cli("queue", "--today", "2026-12-01", "--format", "json").stdout)
        self.assertEqual([item["path"] for item in again["candidates"]], ["entities/shaky.md"])

        text = self.run_cli("queue", "--today", "2026-12-01", "--limit", "1")
        self.assertIn("1 page needs review", text.stdout)
        self.assertIn("entities/shaky.md", text.stdout)

    def test_queue_on_the_shipped_wiki_is_empty(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--wiki-root", str(REPO_ROOT / "wiki"), "queue"],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0 pages need review", result.stdout)


if __name__ == "__main__":
    unittest.main()
