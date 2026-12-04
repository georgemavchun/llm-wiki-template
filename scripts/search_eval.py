#!/usr/bin/env python3
"""Measure how well wiki search finds the page each question expects.

An evaluation set is a JSON Lines file, one question per line::

    {"question": "как подтянуть спицы", "variants": ["wheel truing spoke tension"],
     "expected": "wheel-truing", "language": "ru"}

``expected`` is the slug or wiki-relative path (without ``.md``) of the one
page that answers the question; write it before you look at search results.
``variants`` are the other wordings an agent would pass as ``--variant``.
``language`` is optional and only groups the report.

For each question the page's rank is taken in four modes: ``bm25_raw`` (the
question alone, keywords only), ``bm25_variants`` (plus variants, keywords
only), ``raw`` (the question alone, every signal) and ``variants`` (plus
variants, every signal). The report gives Recall@k per language and mode, and
classifies each question still missed with variants:

- ``gap``: no page has the expected slug or path;
- ``vocabulary``: no wording shares a word with the expected page;
- ``ranking``: the page matches but ranks below ``k``.

Usage::

    python3 scripts/search_eval.py [--cases evals/search.jsonl] [--k 10]
        [--wiki-root wiki] [--config PATH] [--format text|json]

Exit ``0`` with a report, ``1`` when the cases or the wiki cannot be read.

Python 3.9+ standard library only.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import wiki_search  # noqa: E402

MODES = (
    ("bm25_raw", False, True),
    ("bm25_variants", True, True),
    ("raw", False, False),
    ("variants", True, False),
)
DEFAULT_CASES = Path("evals") / "search.jsonl"


class CaseError(ValueError):
    pass


def read_cases(text: str) -> list[dict]:
    cases = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as error:
            raise CaseError(f"line {number}: not JSON ({error})") from None
        if not isinstance(row, dict):
            raise CaseError(f"line {number}: expected a JSON object")
        question, expected = row.get("question"), row.get("expected")
        variants, language = row.get("variants", []), row.get("language", "-")
        if not isinstance(question, str) or not question.strip():
            raise CaseError(f"line {number}: question must be a non-empty string")
        if not isinstance(expected, str) or not expected.strip():
            raise CaseError(f"line {number}: expected must be a page slug or path")
        if not isinstance(variants, list) or not all(isinstance(v, str) for v in variants):
            raise CaseError(f"line {number}: variants must be a list of strings")
        if not isinstance(language, str) or not language:
            raise CaseError(f"line {number}: language must be a non-empty string")
        cases.append({"question": question, "variants": variants, "expected": expected, "language": language})
    if not cases:
        raise CaseError("the evaluation set is empty")
    return cases


def _page_number(index: wiki_search.Index, expected: str):
    key = wiki_search._link_key(expected)
    for number, doc in enumerate(index.docs):
        if key in (wiki_search.normalize(doc.slug), wiki_search.normalize(doc.path[:-3])):
            return number
    return None


def score(index: wiki_search.Index, cases: list[dict], k: int = 10) -> list[dict]:
    results = []
    for case in cases:
        target = _page_number(index, case["expected"])
        ranks = {}
        for mode, with_variants, lexical_only in MODES:
            variants = case["variants"] if with_variants else []
            hits = wiki_search.search(
                index, case["question"], top=k, variants=variants,
                lexical_only=lexical_only, include_lines=False,
            )
            ranks[mode] = None
            if target is not None:
                path = index.docs[target].path
                ranks[mode] = next((i for i, hit in enumerate(hits, 1) if hit["path"] == path), None)
        miss = None
        if ranks["variants"] is None:
            if target is None:
                miss = "gap"
            else:
                wordings = [case["question"], *case["variants"]]
                reachable = any(
                    target in wiki_search.bm25_ranking(index, terms)[0]
                    for terms in (wiki_search.query_terms(w) for w in wordings) if terms
                )
                miss = "ranking" if reachable else "vocabulary"
        results.append({"expected": case["expected"], "language": case["language"], **ranks, "miss": miss})
    return results


def report(results: list[dict], k: int) -> str:
    lines = []
    for language in ["all", *sorted({row["language"] for row in results})]:
        subset = [row for row in results if language == "all" or row["language"] == language]
        cells = " | ".join(
            f"{mode} {sum(row[mode] is not None for row in subset)}/{len(subset)}" for mode, _, _ in MODES
        )
        lines.append(f"{language} | n={len(subset)} | Recall@{k}: {cells}")
    misses = Counter(row["miss"] for row in results if row["miss"])
    lines.append("Misses with variants: " + (", ".join(f"{n} {kind}" for kind, n in sorted(misses.items())) or "none"))
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Recall@k of wiki search on an evaluation set.")
    parser.add_argument("--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--wiki-root", default=None)
    parser.add_argument("--config", default=None)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    if args.k < 1:
        parser.error("--k must be positive")

    wiki_root, config = wiki_search.resolve_wiki(args.wiki_root, args.config, Path.cwd())
    if not wiki_root.is_dir():
        print(f"search eval: wiki root does not exist: {wiki_root}", file=sys.stderr)
        return 1
    try:
        cases = read_cases(Path(args.cases).read_text(encoding="utf-8"))
    except OSError as error:
        print(f"search eval: cannot read {args.cases}: {error.strerror or error}", file=sys.stderr)
        return 1
    except CaseError as error:
        print(f"search eval: {args.cases}: {error}", file=sys.stderr)
        return 1

    results = score(wiki_search.build_index(wiki_root, config), cases, args.k)
    if args.format == "json":
        print(json.dumps({"k": args.k, "results": results}, ensure_ascii=False, indent=2))
    else:
        print(report(results, args.k))
    return 0


if __name__ == "__main__":
    sys.exit(main())
