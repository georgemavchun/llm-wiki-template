from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import wiki_claims  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "wiki_claims.py"
TODAY = date(2026, 12, 1)


def record(identifier, effective="2026-10-01", **extra):
    return {
        "id": identifier, "text": "The team reviews the queue.", "confidence": "medium",
        "evidence": ["decision"], "valid_from": effective, "confirmed_on": "2026-10-01",
        **extra,
    }


def block(*records):
    lines = [json.dumps(row, ensure_ascii=False) for row in records]
    return "\n".join(["```wiki-claims", *lines, "```"])


def documents(*records):
    return {"sources/decision.md": "# Evidence", "concepts/procedure.md": block(*records)}


def read(docs):
    return wiki_claims.read_claims(docs, TODAY)


def states(claims, on):
    return {row["ref"]: row for row in wiki_claims.snapshot(claims, date.fromisoformat(on))}


class ClaimLifecycleTest(unittest.TestCase):
    def test_second_page_can_supersede_on_its_effective_date(self):
        docs = documents(record("initial", review_on="2026-11-03"))
        docs["concepts/update.md"] = block(record(
            "weekly", "2026-11-04", supersedes=["procedure#initial"], depends_on=["procedure"],
        ))
        claims, errors = read(docs)
        self.assertEqual(errors, [])
        before = states(claims, "2026-11-03")
        self.assertEqual(before["procedure#initial"]["state"], "current")
        self.assertEqual(before["procedure#initial"]["review"], ["review_due"])
        self.assertEqual(before["update#weekly"]["state"], "future")
        after = states(claims, "2026-11-04")
        self.assertEqual(after["procedure#initial"]["state"], "superseded")
        self.assertEqual(after["procedure#initial"]["replaced_by"], ["update#weekly"])
        self.assertEqual(after["procedure#initial"]["review"], [])
        self.assertEqual(after["update#weekly"]["state"], "current")

    def test_conflicts_flag_both_active_sides_until_one_is_replaced(self):
        docs = documents(
            record("first"), record("second", confidence="low", contradicts=["procedure#first"]),
            record("settled", "2026-11-04", supersedes=["procedure#second"]),
        )
        claims, errors = read(docs)
        self.assertEqual(errors, [])
        earlier = states(claims, "2026-10-22")
        self.assertEqual(earlier["procedure#second"]["review"], ["low_confidence", "conflict"])
        self.assertEqual(earlier["procedure#first"]["conflicts_with"], ["procedure#second"])
        self.assertEqual(states(claims, "2026-11-04")["procedure#first"]["review"], [])

    def test_expiry_without_successor_never_revives_a_predecessor(self):
        claims, errors = read(documents(
            record("old"), record("trial", "2026-11-01", valid_until="2026-11-04", supersedes=["procedure#old"]),
        ))
        self.assertEqual(errors, [])
        self.assertEqual(states(claims, "2026-11-03")["procedure#trial"]["state"], "current")
        after = states(claims, "2026-11-04")
        self.assertEqual(after["procedure#trial"]["state"], "expired")
        self.assertEqual(after["procedure#old"]["state"], "superseded")

    def test_concurrent_replacements_are_flagged_without_picking_a_winner(self):
        claims, errors = read(documents(
            record("first"), record("a", supersedes=["procedure#first"]),
            record("b", supersedes=["procedure#first"]),
            record("a-next", "2026-11-05", supersedes=["procedure#a"]),
            record("merged", "2026-11-06", supersedes=["procedure#a-next", "procedure#b"]),
        ))
        self.assertEqual(errors, [])
        view = states(claims, "2026-11-04")
        for ref in ("procedure#a", "procedure#b"):
            self.assertEqual(view[ref]["review"], ["parallel_replacements"])
        later = states(claims, "2026-11-05")
        for ref in ("procedure#a-next", "procedure#b"):
            self.assertEqual(later[ref]["review"], ["parallel_replacements"])
        self.assertEqual(states(claims, "2026-11-06")["procedure#merged"]["review"], [])

    def test_pages_without_claims_and_nested_examples_are_ignored(self):
        example = "````markdown\n```wiki-claims\nexample, not json\n```\n````"
        self.assertEqual(read({"entities/legacy.md": example, "entities/plain.md": "# Plain"}), ({}, []))

    def test_malformed_records_are_reported_at_their_line(self):
        for extra in (
            {"evidence": []}, {"evidence": ["decision", "decision"]}, {"evidence": ["procedure"]},
            {"evidence": ["missing"]}, {"evidence": ["conversation:2026-02-30"]},
            {"confidence": ["high"]}, {"confirmed_on": "2026-22-01"}, {"valid_from": "20261104"},
            {"confirmed_on": "2026-12-02"}, {"evidence": ["conversation:2026-12-02"]},
            {"review_on": "2026-09-30"}, {"valid_until": "2026-10-01"},
            {"uses": ["missing"]}, {"uses": "decision"},
            {"mispelled_field": True}, {"supersedes": ["procedure#missing"]},
            {"contradicts": ["procedure#initial"]}, {"confidence": "low", "supersedes": ["procedure#prior"]},
            {"id": "Not Kebab"}, {"text": "  "},
        ):
            with self.subTest(extra=extra):
                _, errors = read(documents(record("initial", **extra), record("prior")))
                self.assertTrue(errors)
                self.assertEqual(errors[0]["path"], "concepts/procedure.md")
                self.assertEqual(errors[0]["line"], 2)

    def test_non_json_and_repeated_fields_are_errors_not_crashes(self):
        for line in ("not json", '{"id":"a","id":"b"}', "[1, 2]"):
            with self.subTest(line=line):
                _, errors = read({"concepts/procedure.md": f"```wiki-claims\n{line}\n```"})
                self.assertEqual([e["line"] for e in errors], [2])

    def test_unclosed_fence_is_an_error(self):
        _, errors = read({"concepts/procedure.md": "intro\n```wiki-claims\n"})
        self.assertEqual(errors, [{"path": "concepts/procedure.md", "line": 2, "detail": "unclosed wiki-claims fence"}])

    def test_retrograde_or_cyclic_replacement_and_duplicate_ids_block(self):
        for entries, expected in (
            ((record("x", supersedes=["procedure#y"]), record("y", "2026-11-01")), "predates"),
            ((record("x", supersedes=["procedure#y"]), record("y", supersedes=["procedure#x"])), "cycle"),
            ((record("x"), record("x")), "ambiguous"),
        ):
            with self.subTest(expected=expected):
                _, errors = read(documents(*entries))
                self.assertTrue(any(expected in item["detail"] for item in errors), errors)

    def test_duplicate_page_slugs_make_references_ambiguous(self):
        docs = documents(record("a"))
        docs["entities/procedure.md"] = "# Same slug elsewhere"
        _, errors = read(docs)
        self.assertTrue(any("ambiguous" in item["detail"] for item in errors))


    def test_a_cleared_raw_file_can_be_evidence(self):
        raw = frozenset({"raw/2026-11-02-standup-note.md"})
        ok = documents(record("a", evidence=["raw/2026-11-02-standup-note.md"]))
        self.assertEqual(wiki_claims.read_claims(ok, TODAY, raw)[1], [])
        self.assertEqual(read(ok)[1], [])  # without the file list, only the form is checked
        for bad in ("raw/missing.md", "raw/inbox/2026-11-02-standup-note.md", "raw/../sources/decision.md", "raw/"):
            with self.subTest(bad=bad):
                _, errors = wiki_claims.read_claims(documents(record("a", evidence=[bad])), TODAY, raw)
                self.assertEqual([e["detail"] for e in errors], [f"missing or uncleared raw evidence: {bad}"])


class ClaimsCliTest(unittest.TestCase):
    def _wiki(self, root: Path, docs: dict) -> None:
        for path, text in docs.items():
            file = root / "wiki" / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding="utf-8")

    def _run(self, root: Path, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--wiki-root", str(root / "wiki"), "--format", "json", *args],
            capture_output=True, text=True, encoding="utf-8",
        )

    def test_page_filter_still_resolves_replacements_from_other_pages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            docs = documents(record("first"))
            docs["concepts/change.md"] = block(record("next", "2026-10-02", supersedes=["procedure#first"]))
            self._wiki(root, docs)
            result = self._run(root, "--page", "procedure", "--as-of", "2026-11-01")
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["as_of"], "2026-11-01")
            self.assertEqual([row["state"] for row in payload["claims"]], ["superseded"])
            earlier = json.loads(self._run(root, "--page", "procedure", "--as-of", "2026-10-01").stdout)
            self.assertEqual([row["state"] for row in earlier["claims"]], ["current"])

    def test_review_lists_only_claims_that_need_attention(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._wiki(root, documents(record("due", review_on="2026-10-15"), record("fine")))
            payload = json.loads(self._run(root, "--review", "--as-of", "2026-11-01").stdout)
            self.assertEqual([(r["ref"], r["review"]) for r in payload["claims"]], [("procedure#due", ["review_due"])])

    def test_raw_evidence_must_exist_on_disk(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._wiki(root, documents(record("a", evidence=["raw/note.md"])))
            self.assertEqual(self._run(root).returncode, 2)
            self._wiki(root, {"raw/note.md": "captured: 2026-10-01\n"})
            self.assertEqual(self._run(root).returncode, 0)

    def test_invalid_records_exit_2_with_no_claims(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._wiki(root, {"concepts/procedure.md": "```wiki-claims\ninvalid\n```"})
            result = self._run(root)
            self.assertEqual(result.returncode, 2, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["claims"], [])
            self.assertEqual(payload["errors"][0]["line"], 2)

    def test_unknown_page_or_missing_wiki_exit_1(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._wiki(root, documents(record("a")))
            self.assertEqual(self._run(root, "--page", "nope").returncode, 1)
            missing = subprocess.run(
                [sys.executable, str(SCRIPT), "--wiki-root", str(root / "absent")],
                capture_output=True, text=True,
            )
            self.assertEqual(missing.returncode, 1)

    def test_text_output_on_the_shipped_wiki(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--wiki-root", str(REPO_ROOT / "wiki")],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No matching structured claims.", result.stdout)


if __name__ == "__main__":
    unittest.main()
