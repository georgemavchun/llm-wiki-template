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

    def test_pages_named_like_index_or_log_are_searched(self):
        for slug in ("index-funds", "logistics"):
            _write(self.wiki_root / "concepts" / f"{slug}.md", _page(slug, "concept", [], [], "Karpathy wrote here."))
        _write(self.wiki_root / "entities" / "INDEX-people.md", "index karpathy")
        index = wiki_search.build_index(self.wiki_root, CONFIG)
        self.assertEqual(sorted(hit["slug"] for hit in wiki_search.search(index, "karpathy")), ["index-funds", "logistics"])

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


def _claim(claim_id, text, valid_from, evidence, **links):
    record = {"id": claim_id, "text": text, "confidence": "medium", "evidence": evidence,
              "valid_from": valid_from, "confirmed_on": valid_from, **links}
    return json.dumps(record)


def _plain(title, page_type, sources, body):
    return (
        f'---\ntitle: "{title}"\npage_type: {page_type}\nreliability: medium\nsensitivity: personal\n'
        f"sources: {json.dumps(sources)}\ncreated: 2026-10-01\nupdated: 2026-11-20\ntags: []\n---\n\n"
        f"# {title}\n\n{body}\n"
    )


class ClaimsSearchTests(unittest.TestCase):
    """Claims read on one date: daily review (Oct 1), then weekly (Nov 10), then twice a week (Nov 20)."""

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.wiki_root = self.root / "wiki"
        (self.root / "wiki.config.json").write_text(json.dumps(CONFIG), encoding="utf-8")
        _write(self.wiki_root / "sources" / "october-meeting.md",
               _plain("October meeting", "source", ["raw/october.md"], "Coordinators met."))
        _write(self.wiki_root / "sources" / "november-meeting.md",
               _plain("November meeting", "source", ["raw/november.md"], "Coordinators met again."))
        _write(self.wiki_root / "entities" / "rota-tool.md",
               _plain("Rota tool", "entity", ["conversation:2026-11-20"], "Spreadsheet listing who is on duty."))
        block = "\n".join([
            "```wiki-claims",
            _claim("daily-review", "The team reviews the queue daily.", "2026-10-01", ["october-meeting"]),
            _claim("weekly-review", "The team reviews the queue weekly.", "2026-11-10", ["november-meeting"],
                   supersedes=["queue-review#daily-review"]),
            _claim("twice-weekly", "The team reviews the queue twice a week.", "2026-11-20", ["november-meeting"],
                   supersedes=["queue-review#weekly-review"], depends_on=["rota-tool"]),
            "```",
        ])
        _write(self.wiki_root / "concepts" / "queue-review.md",
               _plain("Queue review", "concept", ["sources/october-meeting.md", "sources/november-meeting.md"],
                      "How the team checks its queue.\n\n" + block))

    def index(self, day):
        return wiki_search.build_index(self.wiki_root, CONFIG, wiki_search.date.fromisoformat(day))

    def _run(self, args):
        return subprocess.run(
            [sys.executable, str(SCRIPT)] + args, cwd=str(self.root), capture_output=True,
            encoding="utf-8", env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        )

    def test_claim_text_is_searched_only_while_current(self):
        expectations = {
            "2026-10-15": ({"daily"}, {"current": 1, "future": 2}),
            "2026-11-15": ({"weekly"}, {"current": 1, "superseded": 1, "future": 1}),
            "2026-12-01": ({"twice"}, {"current": 1, "superseded": 2}),
        }
        for day, (found, states) in expectations.items():
            index = self.index(day)
            for word in ("daily", "weekly", "twice"):
                with self.subTest(day=day, word=word):
                    hits = wiki_search.search(index, word, lexical_only=True)
                    self.assertEqual([h["slug"] for h in hits], ["queue-review"] if word in found else [])
                    if hits:
                        self.assertEqual(hits[0]["claims"], states)

    def test_record_fields_are_not_indexed_and_lines_keep_their_numbers(self):
        index = self.index("2026-12-01")
        self.assertEqual(wiki_search.search(index, "confidence evidence valid_from", lexical_only=True), [])
        hit, = wiki_search.search(index, "twice", lexical_only=True)
        text = (self.wiki_root / "concepts" / "queue-review.md").read_text(encoding="utf-8").splitlines()
        self.assertIn("twice-weekly", text[hit["lines"][0] - 1])

    def test_current_claims_add_links(self):
        for day, linked in (("2026-11-15", False), ("2026-12-01", True)):
            with self.subTest(day=day):
                hits = {h["slug"]: h for h in wiki_search.search(self.index(day), "spreadsheet duty")}
                self.assertEqual("queue-review" in hits and "link" in hits["queue-review"]["signals"], linked)

    def test_related_follows_typed_links_on_the_date(self):
        def edges(day, target, relation, direction="incoming"):
            rows = wiki_search.related(self.index(day), target, relation, direction)
            return [(row["subject"], row["target"]) for row in rows]

        self.assertEqual(edges("2026-10-15", "queue-review#daily-review", "supersedes"), [])
        self.assertEqual(edges("2026-12-01", "queue-review#daily-review", "supersedes"),
                         [("queue-review#weekly-review", "queue-review#daily-review")])
        self.assertEqual(edges("2026-12-01", "rota-tool", "depends_on"),
                         [("queue-review#twice-weekly", "rota-tool")])
        self.assertEqual(edges("2026-11-15", "rota-tool", "depends_on"), [])
        self.assertEqual(edges("2026-11-15", "november-meeting", "evidence"),
                         [("queue-review#weekly-review", "november-meeting")])
        self.assertEqual(edges("2026-12-01", "queue-review", "depends_on", "outgoing"),
                         [("queue-review#twice-weekly", "rota-tool")])
        self.assertEqual(edges("2026-12-01", "october-meeting", "cites"),
                         [("queue-review", "sources/october-meeting.md")])
        self.assertEqual(edges("2026-12-01", "rota-tool", "cites", "outgoing"),
                         [("rota-tool", "conversation:2026-11-20")])
        with self.assertRaisesRegex(ValueError, "unknown page or claim"):
            edges("2026-12-01", "queue-review#missing", "supersedes")

    def test_related_resolves_nested_slugs_and_never_lists_self_citations(self):
        _write(self.wiki_root / "entities" / "tools" / "label-printer.md",
               _plain("Label printer", "entity", ["sources/november-meeting.md"], "Prints shelf labels."))
        _write(self.wiki_root / "sources" / "repair-night.md",
               _plain("Repair night", "source", ["raw/repair-night.md"], "Six wheels trued."))
        index = self.index("2026-12-01")
        for target in ("tools/label-printer", "entities/tools/label-printer", "label-printer", "[[label-printer]]"):
            with self.subTest(target=target):
                rows = wiki_search.related(index, target, "cites", "outgoing")
                self.assertEqual([(r["subject"], r["target"]) for r in rows],
                                 [("label-printer", "sources/november-meeting.md")])
        self.assertEqual(wiki_search.related(index, "repair-night", "cites"), [])
        self.assertEqual(
            sorted(r["subject"] for r in wiki_search.related(index, "sources/november-meeting", "cites")),
            ["label-printer", "queue-review"],
        )

    def test_prefix_terms_reach_words_whose_trailing_s_was_folded(self):
        _write(self.wiki_root / "concepts" / "status.md",
               _plain("Ticket status", "concept", ["conversation:2026-11-20"], "Every ticket has a status."))
        index = self.index("2026-12-01")
        for query in ("status", "status*", "statu*"):
            with self.subTest(query=query):
                hit = wiki_search.search(index, query, lexical_only=True)[0]
                self.assertEqual(hit["slug"], "status")
                self.assertTrue(hit["lines"])

    def test_invalid_claims_leave_claim_text_and_states_out(self):
        page = self.wiki_root / "concepts" / "queue-review.md"
        page.write_text(page.read_text(encoding="utf-8").replace('"medium"', '"certain"', 1), encoding="utf-8")
        index = self.index("2026-10-15")
        self.assertTrue(index.claim_errors)
        self.assertEqual(wiki_search.search(index, "daily"), [])
        self.assertNotIn("claims", wiki_search.search(index, "queue review")[0])
        for target in ("rota-tool", "queue-review#daily-review"):
            with self.assertRaisesRegex(ValueError, "invalid wiki-claims"):
                wiki_search.related(index, target, "depends_on")
        self.assertEqual(len(wiki_search.related(index, "october-meeting", "cites")), 1)
        result = self._run(["queue review", "--as-of", "2026-10-15"])
        self.assertEqual(result.returncode, 0)
        self.assertIn("invalid wiki-claims records", result.stderr)

    def test_cli(self):
        text = self._run(["weekly", "--as-of", "2026-11-15"])
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("concepts/queue-review.md", text.stdout)
        self.assertIn("; 1 future; 1 current; 1 superseded]", text.stdout)

        lineage = self._run(["--related-to", "queue-review#daily-review", "--relation", "supersedes",
                             "--as-of", "2026-12-01"])
        self.assertEqual(lineage.returncode, 0, lineage.stderr)
        self.assertEqual(lineage.stdout.strip(),
                         "queue-review#weekly-review supersedes queue-review#daily-review [superseded]  "
                         "(concepts/queue-review.md:18)")
        payload = json.loads(self._run(["--related-to", "rota-tool", "--relation", "depends_on",
                                        "--format", "json"]).stdout)
        self.assertEqual([row["subject"] for row in payload], ["queue-review#twice-weekly"])
        none = self._run(["--related-to", "rota-tool", "--relation", "uses"])
        self.assertEqual(none.stdout.strip(), "no matching typed links")

        unknown = self._run(["--related-to", "nowhere", "--relation", "uses"])
        self.assertEqual(unknown.returncode, 1)
        self.assertIn("unknown page or claim: nowhere", unknown.stderr)
        for bad in (
            ["--related-to", "rota-tool"],
            ["weekly", "--relation", "uses"],
            ["weekly", "--related-to", "rota-tool", "--relation", "uses"],
            ["--related-to", "rota-tool", "--relation", "cites", "--as-of", "2026-11-15"],
            ["--related-to", "rota-tool", "--relation", "uses", "--type", "entity"],
            ["weekly", "--as-of", "2026-02-30"],
            [],
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self._run(bad).returncode, 2)


if __name__ == "__main__":
    unittest.main()
