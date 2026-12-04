from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "search_eval.py"
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "search"

sys.path.insert(0, str(REPO_ROOT / "scripts"))

import search_eval  # noqa: E402
import wiki_search  # noqa: E402

CONFIG = {"page_families": dict(wiki_search.DEFAULT_PAGE_FAMILIES)}


def run(*args, cwd=REPO_ROOT):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
    )


class FixtureEvaluationTest(unittest.TestCase):
    """The shipped fixture is a regression bar: variants must keep finding every expected page first."""

    def test_variants_reach_every_expected_page_at_rank_one(self):
        index = wiki_search.build_index(FIXTURE / "wiki", CONFIG)
        cases = search_eval.read_cases((FIXTURE / "cases.jsonl").read_text(encoding="utf-8"))
        results = search_eval.score(index, cases, k=1)
        self.assertEqual([row["variants"] for row in results], [1] * len(cases))
        self.assertEqual([row["miss"] for row in results], [None] * len(cases))
        found_raw = {row["language"]: 0 for row in results}
        for row in results:
            found_raw[row["language"]] += row["bm25_raw"] is not None
        self.assertEqual(found_raw, {"en": 3, "ru": 0, "da": 0})

    def test_cli_text_and_json(self):
        args = ["--cases", str(FIXTURE / "cases.jsonl"), "--wiki-root", str(FIXTURE / "wiki")]
        text = run(*args)
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("all | n=9 | Recall@10: bm25_raw 3/9 | bm25_variants 9/9 | raw 3/9 | variants 9/9", text.stdout)
        self.assertIn("Misses with variants: none", text.stdout)
        payload = json.loads(run(*args, "--format", "json", "--k", "3").stdout)
        self.assertEqual(payload["k"], 3)
        self.assertEqual(len(payload["results"]), 9)


class MissClassificationTest(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.wiki = Path(self.tempdir.name) / "wiki"
        for rel, text in {
            "entities/bike.md": "# Bicycle\n\nA bicycle with brakes.\n",
            "concepts/brakes.md": "# Brakes\n\nBrakes, brakes and brake pads.\n",
        }.items():
            path = self.wiki / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def test_gap_vocabulary_and_ranking(self):
        index = wiki_search.build_index(self.wiki, CONFIG)
        cases = search_eval.read_cases("\n".join(json.dumps(row, ensure_ascii=False) for row in (
            {"question": "велосипед", "variants": ["bicycle"], "expected": "bike", "language": "ru"},
            {"question": "unicycle", "expected": "missing-page"},
            {"question": "велосипед", "variants": ["pedals"], "expected": "entities/bike"},
            {"question": "brakes", "expected": "bike"},
        )))
        rows = search_eval.score(index, cases, k=1)
        self.assertEqual((rows[0]["raw"], rows[0]["variants"], rows[0]["miss"]), (None, 1, None))
        self.assertEqual([row["miss"] for row in rows[1:]], ["gap", "vocabulary", "ranking"])
        self.assertEqual(rows[1]["language"], "-")

    def test_invalid_cases_exit_1_at_their_line(self):
        for bad, detail in (
            ("", "empty"),
            ('{"question": "x", "expected": "y"}\nnot json', "line 2"),
            ('{"question": " ", "expected": "y"}', "question"),
            ('{"question": "x"}', "expected"),
            ('{"question": "x", "expected": "y", "variants": "z"}', "variants"),
            ("[1]", "object"),
        ):
            with self.subTest(bad=bad):
                cases = Path(self.tempdir.name) / "cases.jsonl"
                cases.write_text(bad, encoding="utf-8")
                result = run("--cases", str(cases), "--wiki-root", str(self.wiki))
                self.assertEqual(result.returncode, 1)
                self.assertIn(detail, result.stderr)

    def test_missing_cases_or_wiki_exit_1(self):
        self.assertEqual(run("--cases", str(Path(self.tempdir.name) / "absent.jsonl"), "--wiki-root", str(self.wiki)).returncode, 1)
        self.assertEqual(run("--cases", str(FIXTURE / "cases.jsonl"), "--wiki-root", str(self.wiki / "absent")).returncode, 1)


if __name__ == "__main__":
    unittest.main()
