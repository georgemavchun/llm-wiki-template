from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "wiki_search.py"

sys.path.insert(0, str(REPO_ROOT / "scripts"))

import wiki_search  # noqa: E402

CONFIG = {
    "wiki_root": "wiki",
    "page_families": {
        "sources": "source",
        "entities": "entity",
        "concepts": "concept",
        "synthesis": "synthesis",
    },
}


def _page(title: str, page_type: str, tags, headings, body: str) -> str:
    tags_str = "[" + ", ".join(tags) + "]"
    heading_lines = "\n\n".join(f"## {h}\n\n{body}" for h in headings) if headings else body
    return (
        "---\n"
        f'title: "{title}"\n'
        f"page_type: {page_type}\n"
        "reliability: medium\n"
        "sensitivity: personal\n"
        'sources: ["sources/x.md"]\n'
        "created: 2026-01-01\n"
        "updated: 2026-01-01\n"
        f"tags: {tags_str}\n"
        "---\n\n"
        f"# {title}\n\n{heading_lines}\n"
    )


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class WikiSearchIndexTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.wiki_root = Path(self.tempdir.name) / "wiki"
        for family in ("sources", "entities", "concepts", "synthesis"):
            (self.wiki_root / family).mkdir(parents=True, exist_ok=True)
        (self.wiki_root / "raw").mkdir(parents=True, exist_ok=True)
        (self.wiki_root / "_templates").mkdir(parents=True, exist_ok=True)

    def test_empty_wiki_has_no_docs_and_no_matches(self):
        index = wiki_search.build_index(self.wiki_root, CONFIG)
        self.assertEqual(index.n_docs, 0)
        self.assertEqual(wiki_search.search(index, "anything"), [])

    def test_finds_page_by_title_term(self):
        _write(
            self.wiki_root / "entities" / "karpathy.md",
            _page("Andrej Karpathy", "entity", ["ai"], [], "A researcher known for neural networks."),
        )
        index = wiki_search.build_index(self.wiki_root, CONFIG)
        self.assertEqual(index.n_docs, 1)
        results = wiki_search.search(index, "karpathy")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["slug"], "karpathy")
        self.assertIn("karpathy", results[0]["matched_terms"])

    def test_title_weighted_above_body_only_mention(self):
        _write(
            self.wiki_root / "entities" / "title-match.md",
            _page("Compounding Knowledge Base", "entity", [], [], "Nothing else notable."),
        )
        _write(
            self.wiki_root / "concepts" / "body-match.md",
            _page("Other Concept", "concept", [], [], "This page briefly mentions compounding effects."),
        )
        index = wiki_search.build_index(self.wiki_root, CONFIG)
        results = wiki_search.search(index, "compounding")
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["slug"], "title-match")
        self.assertGreater(results[0]["score"], results[1]["score"])

    def test_excludes_support_and_raw_and_template_files(self):
        _write(self.wiki_root / "entities" / "README.md", "not a real page")
        _write(self.wiki_root / "entities" / "CLAUDE.md", "not a real page")
        _write(self.wiki_root / "raw" / "inbox" / "note.md", "raw content karpathy")
        _write(self.wiki_root / "_templates" / "entity.md", "template karpathy placeholder")
        _write(self.wiki_root / "INDEX.md", "index karpathy")
        _write(self.wiki_root / "LOG.md", "log karpathy")
        index = wiki_search.build_index(self.wiki_root, CONFIG)
        self.assertEqual(index.n_docs, 0)

    def test_cyrillic_query_matches_cyrillic_content(self):
        _write(
            self.wiki_root / "entities" / "orienteering.md",
            _page("Ориентирование", "entity", [], [], "Клуб Фарум Тисвильде проводит тренировки."),
        )
        index = wiki_search.build_index(self.wiki_root, CONFIG)
        results = wiki_search.search(index, "ориентирование")
        self.assertEqual(len(results), 1)

    def test_stemming_strips_trailing_s_for_long_tokens(self):
        self.assertEqual(wiki_search.tokenize("wikis"), ["wiki"])
        self.assertEqual(wiki_search.tokenize("cats"), ["cats"])  # len 4, not stemmed

    def test_short_tokens_dropped(self):
        self.assertNotIn("a", wiki_search.tokenize("a an the wiki"))


class MultilingualSearchTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.wiki_root = Path(self.tempdir.name) / "wiki"

    def write(self, rel: str, text: str) -> None:
        _write(self.wiki_root / rel, text)

    def index(self):
        return wiki_search.build_index(self.wiki_root, CONFIG)

    def test_normalization_prefixes_and_matching_lines(self):
        self.write("concepts/blini.md", _page("Блины", "concept", [], [], "Используем тёрку и сковороду."))
        self.write("sources/note.md", _page("Boligkøbet", "source", [], [], "Mit hus."))
        index = self.index()
        self.assertEqual(wiki_search.query_terms("ТЁРКУ терк* the and"), ["терку", "терк*"])
        hit = wiki_search.search(index, "терк*")[0]
        self.assertEqual(hit["slug"], "blini")
        self.assertEqual(hit["lines"], [14])
        self.assertEqual(hit["matched_terms"], ["терк*"])
        self.assertEqual(wiki_search.search(index, "boligkøb*")[0]["slug"], "note")
        self.assertEqual(wiki_search.search(index, "* OR AND the"), [])

    def test_variants_find_pages_in_another_language_without_inflating_scores(self):
        self.write("concepts/wheel-truing.md", _page("Wheel Truing", "concept", [], [], "Adjust spoke tension."))
        self.write("concepts/other.md", _page("Other", "concept", [], [], "Spoke once."))
        index = self.index()
        self.assertEqual(wiki_search.search(index, "как подтянуть спицы"), [])
        hits = wiki_search.search(index, "как подтянуть спицы", variants=["spoke tension"])
        self.assertEqual(hits[0]["slug"], "wheel-truing")
        once = wiki_search.search(index, "spoke tension")
        repeated = wiki_search.search(index, "spoke tension", variants=["spoke tension", "Spoke  TENSION"])
        self.assertEqual([(h["slug"], h["score"]) for h in once], [(h["slug"], h["score"]) for h in repeated])

    def test_exact_title_slug_or_path_is_its_own_signal(self):
        self.write("entities/ada.md", _page("Ada Lovelace", "entity", [], [], "Mathematician."))
        self.write("concepts/notes.md", _page("Notes", "concept", [], [], "Ada Lovelace wrote the notes. Ada."))
        index = self.index()
        for query in ("Ada Lovelace", "[[ada]]", "entities/ada.md", "wiki/entities/ada"):
            with self.subTest(query=query):
                hit = wiki_search.search(index, query)[0]
                self.assertEqual(hit["slug"], "ada")
                self.assertIn("exact", hit["signals"])

    def test_link_signal_reaches_pages_without_shared_words(self):
        self.write("entities/liaison.md", _page("Copenhagen liaison", "entity", [], [], "Contact person."))
        self.write("sources/account.md", _page("Account", "source", [], [], "Uniqueword. See [[liaison#Intro|the liaison]]."))
        self.write(
            "concepts/cited.md",
            "---\ntitle: Cited\nsources:\n  - \"sources/account.md\"\n---\n\n# Cited\n\nNothing shared.\n",
        )
        self.write("concepts/fenced.md", _page("Fenced", "concept", [], [], "```\n[[account]]\n```"))
        by_slug = {hit["slug"]: hit for hit in wiki_search.search(self.index(), "uniqueword")}
        self.assertEqual(by_slug["account"]["signals"], ["bm25"])
        self.assertEqual(by_slug["liaison"]["signals"], ["link"])
        self.assertEqual(by_slug["liaison"]["lines"], [])
        self.assertEqual(by_slug["cited"]["signals"], ["link"])
        self.assertNotIn("fenced", by_slug)
        lexical = wiki_search.search(self.index(), "uniqueword", lexical_only=True)
        self.assertEqual([hit["slug"] for hit in lexical], ["account"])

    def test_ambiguous_links_never_choose_an_arbitrary_page(self):
        self.write("sources/a.md", _page("A", "source", [], [], "Somethingrare [[repeated]]"))
        self.write("entities/repeated.md", _page("First", "entity", [], [], "One."))
        self.write("concepts/sub/repeated.md", _page("Second", "concept", [], [], "Two."))
        self.assertEqual([hit["slug"] for hit in wiki_search.search(self.index(), "somethingrare")], ["a"])

    def test_page_type_filter(self):
        self.write("entities/x.md", _page("Shared term", "entity", [], [], "Body."))
        self.write("concepts/y.md", _page("Shared term", "concept", [], [], "Body."))
        hits = wiki_search.search(self.index(), "shared term", page_type="concept")
        self.assertEqual([(hit["slug"], hit["page_type"]) for hit in hits], [("y", "concept")])


class WikiSearchCliTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.wiki_root = self.root / "wiki"
        for family in ("sources", "entities", "concepts", "synthesis"):
            (self.wiki_root / family).mkdir(parents=True, exist_ok=True)
        (self.root / "wiki.config.json").write_text(json.dumps(CONFIG), encoding="utf-8")

    def _run(self, args):
        return subprocess.run(
            [sys.executable, str(SCRIPT)] + args,
            cwd=str(self.root),
            capture_output=True,
            # The text output contains "—"; pin both ends to UTF-8 so the
            # result does not depend on the platform's locale encoding.
            encoding="utf-8",
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        )

    def test_no_matches_on_empty_wiki(self):
        result = self._run(["nonexistent query terms"])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "no matches")

    def test_text_output_format(self):
        _write(
            self.wiki_root / "entities" / "karpathy.md",
            _page("Andrej Karpathy", "entity", ["ai"], [], "LLM wiki pattern."),
        )
        result = self._run(["karpathy", "--format", "text"])
        self.assertEqual(result.returncode, 0)
        line = result.stdout.strip().splitlines()[0]
        self.assertIn("karpathy.md", line)
        self.assertIn("— Andrej Karpathy", line)

    def test_json_output_format(self):
        _write(
            self.wiki_root / "entities" / "karpathy.md",
            _page("Andrej Karpathy", "entity", ["ai"], [], "LLM wiki pattern."),
        )
        result = self._run(["karpathy", "--format", "json"])
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["slug"], "karpathy")
        self.assertIn("score", payload[0])
        self.assertIn("matched_terms", payload[0])
        self.assertEqual(payload[0]["signals"], ["bm25", "exact"])  # "karpathy" is the slug
        self.assertEqual(payload[0]["page_type"], "entity")

    def test_variant_and_type_flags(self):
        _write(
            self.wiki_root / "concepts" / "wheel-truing.md",
            _page("Wheel Truing", "concept", [], [], "Spoke tension."),
        )
        _write(self.wiki_root / "entities" / "spokes.md", _page("Spoke shop", "entity", [], [], "Sells spokes."))
        result = self._run(["спицы", "--variant", "spoke", "--type", "concept", "--format", "json"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([hit["slug"] for hit in json.loads(result.stdout)], ["wheel-truing"])
        text = self._run(["спицы", "--variant", "spoke tension"])
        self.assertIn("[bm25; lines ", text.stdout.splitlines()[0])
        self.assertEqual(self._run(["x", "--type", "nonsense"]).returncode, 2)
        self.assertEqual(self._run(["x", "--top", "0"]).returncode, 2)

    def test_top_limits_results(self):
        for i in range(5):
            _write(
                self.wiki_root / "entities" / f"page-{i}.md",
                _page(f"Karpathy Page {i}", "entity", [], [], "karpathy karpathy karpathy"),
            )
        result = self._run(["karpathy", "--top", "2", "--format", "json"])
        payload = json.loads(result.stdout)
        self.assertEqual(len(payload), 2)


if __name__ == "__main__":
    unittest.main()
