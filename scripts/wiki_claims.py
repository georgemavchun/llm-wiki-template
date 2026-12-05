#!/usr/bin/env python3
"""Read dated claims and typed links from wiki pages.

A page may carry fenced ``wiki-claims`` blocks: one JSON object per line, each
a scoped assertion with an effective date, evidence and optional typed links
(``supersedes``, ``contradicts``, ``uses``, ``depends_on``). This script
validates every record and reports each claim's state on a given day:
``future``, ``current``, ``superseded`` or ``expired``. It only reads files.

Usage::

    python3 scripts/wiki_claims.py [--wiki-root wiki] [--config PATH]
        [--as-of YYYY-MM-DD] [--page SLUG] [--review] [--format text|json]

Exit ``0`` when every record validates, ``2`` when a record is invalid, ``1``
when the wiki, the page or the configuration cannot be read.

The format and its time semantics are defined in docs/claims.md.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path
import re
import sys

FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
CLAIM_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
CONFIDENCE_VALUES = ("low", "medium", "high")
CLAIM_EDGES = ("supersedes", "contradicts")
PAGE_EDGES = ("uses", "depends_on")
FIELDS = frozenset({
    "id", "text", "confidence", "evidence", "valid_from", "confirmed_on",
    "valid_until", "review_on", *CLAIM_EDGES, *PAGE_EDGES,
})
STATES = ("future", "current", "superseded", "expired")


def iso_date(value) -> date:
    if not isinstance(value, str) or not ISO_DATE.fullmatch(value):
        raise ValueError("expected YYYY-MM-DD")
    return date.fromisoformat(value)


def _unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"repeated field {key}")
        obj[key] = value
    return obj


def validated_record(line: str, today: date) -> dict:
    """Parse one JSON line and check it against the claim contract."""
    try:
        record = json.loads(line, object_pairs_hook=_unique_fields)
    except json.JSONDecodeError as error:
        raise ValueError(f"not a JSON object: {error.msg}") from error
    if not isinstance(record, dict) or record.keys() - FIELDS:
        raise ValueError("expected a claim object with documented fields only")
    if not isinstance(record.get("id"), str) or not CLAIM_ID.fullmatch(record["id"]):
        raise ValueError("id must be a lowercase kebab-case identifier")
    if not isinstance(record.get("text"), str) or not record["text"].strip():
        raise ValueError("missing claim text")
    if record.get("confidence") not in CONFIDENCE_VALUES:
        raise ValueError("confidence must be low, medium or high")
    for field in ("valid_from", "confirmed_on", "valid_until", "review_on"):
        if field in ("valid_until", "review_on") and field not in record:
            continue
        try:
            iso_date(record.get(field))
        except ValueError as error:
            raise ValueError(f"{field}: expected an ISO calendar date") from error
    if "review_on" in record and record["review_on"] < record["confirmed_on"]:
        raise ValueError("review_on precedes confirmed_on")
    if "valid_until" in record and record["valid_until"] <= record["valid_from"]:
        raise ValueError("valid_until (exclusive) must follow valid_from")
    if record["confirmed_on"] > today.isoformat():
        raise ValueError("confirmed_on is in the future")
    for field in ("evidence", *CLAIM_EDGES, *PAGE_EDGES):
        items = record.get(field, [])
        if not isinstance(items, list) or any(not isinstance(item, str) or not item.strip() for item in items):
            raise ValueError(f"{field} must be a list of nonempty strings")
        if len(set(items)) != len(items):
            raise ValueError(f"duplicate entry in {field}")
    if not record.get("evidence"):
        raise ValueError("at least one evidence reference is required")
    if record["confidence"] == "low" and record.get("supersedes"):
        raise ValueError("a low-confidence claim cannot supersede another claim")
    return record


def records_in_page(path: str, text: str, today: date, errors: list):
    """Yield (line, record) from wiki-claims fences, skipping fences nested in examples."""
    if "wiki-claims" not in text:
        return
    fence = ""
    start = 0
    for number, line in enumerate(text.splitlines(), 1):
        match = FENCE.fullmatch(line)
        if not fence:
            if match:
                fence = match.group(1)
                start = number if match.group(2).strip() == "wiki-claims" else 0
            continue
        closing = match.group(1) if match else ""
        if closing and closing[0] == fence[0] and len(closing) >= len(fence) and not match.group(2).strip():
            fence = ""
            start = 0
            continue
        if start and line.strip():
            try:
                yield number, validated_record(line, today)
            except ValueError as error:
                errors.append({"path": path, "line": number, "detail": str(error)})
    if start:
        errors.append({"path": path, "line": start, "detail": "unclosed wiki-claims fence"})


def raw_sources(wiki_root: Path) -> frozenset:
    """Wiki-relative paths (``raw/<file>``) of the cleared raw files a claim may cite."""
    raw = Path(wiki_root) / "raw"
    if not raw.is_dir():
        return frozenset()
    return frozenset(
        path.relative_to(wiki_root).as_posix()
        for path in raw.rglob("*")
        if path.is_file() and "inbox" not in path.relative_to(raw).parts[:1] and not path.name.startswith(".")
    )


def read_claims(documents: dict, today: date, raw_files=None) -> tuple:
    """Validate claims in a mapping of wiki-relative page paths to Markdown.

    Evidence is a page slug, ``conversation:YYYY-MM-DD`` or a cleared raw file,
    ``raw/<file>`` (a fragment filed by ingest-light has no source page). With
    ``raw_files`` (from ``raw_sources``) a raw reference must name one of them;
    without it only its form is checked.

    Returns ``(claims, errors)``: claims keyed by ``page-slug#id``, and a list
    of ``{"path", "line", "detail"}`` findings.
    """
    page_counts = Counter(Path(path).stem for path in documents)
    errors = []
    claims = {}

    def flag(row, message):
        errors.append({"path": row["path"], "line": row["line"], "detail": message})

    for path, text in sorted(documents.items()):
        page = Path(path).stem
        for line, record in records_in_page(path, text, today, errors):
            ref = f"{page}#{record['id']}"
            row = {**record, "ref": ref, "page": page, "path": path, "line": line}
            if ref in claims or page_counts[page] != 1:
                flag(row, f"ambiguous claim reference {ref}")
            else:
                claims[ref] = row

    for ref, row in claims.items():
        for item in row["evidence"]:
            if item.startswith("conversation:"):
                try:
                    if iso_date(item[len("conversation:"):]).isoformat() > row["confirmed_on"]:
                        flag(row, "conversation evidence postdates confirmed_on")
                except ValueError:
                    flag(row, "invalid conversation evidence date")
            elif item.startswith("raw/"):
                parts = item.split("/")
                if (
                    len(parts) < 2
                    or parts[1] == "inbox"
                    or any(part in ("", ".", "..") for part in parts)
                    or (raw_files is not None and item not in raw_files)
                ):
                    flag(row, f"missing or uncleared raw evidence: {item}")
            elif item == row["page"] or page_counts[item] != 1:
                flag(row, f"missing, ambiguous or self-citing evidence: {item}")
        for field in PAGE_EDGES:
            for target in row.get(field, []):
                if target == row["page"] or page_counts[target] != 1:
                    flag(row, f"{field}: invalid page target {target}")
        for field in CLAIM_EDGES:
            for target in row.get(field, []):
                if target == ref or target not in claims:
                    flag(row, f"{field}: missing or self-referencing claim {target}")
                elif field == "supersedes" and row["valid_from"] < claims[target]["valid_from"]:
                    flag(row, f"replacement predates {target}")
        if set(row.get("contradicts", ())).intersection(row.get("supersedes", ())):
            flag(row, "the same claim is marked both contested and replaced")
    try:
        TopologicalSorter({ref: row.get("supersedes", ()) for ref, row in claims.items()}).prepare()
    except CycleError as error:
        cycle = error.args[1]
        flag(claims[cycle[0]], "supersession cycle: " + " -> ".join(cycle))

    return claims, errors


def snapshot(claims: dict, on: date) -> list:
    """Every claim with its state on ``on`` and any review reasons."""
    cutoff = on.isoformat()
    replacements = defaultdict(list)
    for ref, row in claims.items():
        if row["valid_from"] <= cutoff:
            for target in row.get("supersedes", ()):
                replacements[target].append(ref)
    status = {}
    for ref, row in claims.items():
        if row["valid_from"] > cutoff:
            status[ref] = "future"
        elif ref in replacements:
            status[ref] = "superseded"
        elif row.get("valid_until") and row["valid_until"] <= cutoff:
            status[ref] = "expired"
        else:
            status[ref] = "current"
    active = {ref for ref, state in status.items() if state == "current"}
    contested = defaultdict(set)
    current_versions = defaultdict(set)
    for ref in active:
        for target in claims[ref].get("contradicts", ()):
            if target in active:
                contested[ref].add(target)
                contested[target].add(ref)
        ancestors = list(claims[ref].get("supersedes", ()))
        while ancestors:
            ancestor = ancestors.pop()
            if ref not in current_versions[ancestor]:
                current_versions[ancestor].add(ref)
                ancestors.extend(claims[ancestor].get("supersedes", ()))
    parallel = {ref for tips in current_versions.values() if len(tips) > 1 for ref in tips}
    rows = []
    for ref, row in sorted(claims.items()):
        review = []
        if ref in active:
            if row["confidence"] == "low":
                review.append("low_confidence")
            if row.get("review_on") and row["review_on"] <= cutoff:
                review.append("review_due")
            if contested[ref]:
                review.append("conflict")
            if ref in parallel:
                review.append("parallel_replacements")
        rows.append({
            **row,
            "state": status[ref],
            "replaced_by": sorted(replacements.get(ref, ())),
            "conflicts_with": sorted(contested.get(ref, ())),
            "review": review,
        })
    return rows


def main(argv=None) -> int:
    import wiki_lint

    parser = argparse.ArgumentParser(description="Read dated claims and typed links from wiki pages.")
    parser.add_argument("--wiki-root", default=None, help="default: wiki_root from wiki.config.json, else wiki")
    parser.add_argument("--config", default=None)
    parser.add_argument("--as-of", default=None, help="effective date, inclusive (default: today)")
    parser.add_argument("--page", help="show only this page's claims")
    parser.add_argument("--review", action="store_true", help="show only current claims that need review")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)

    today = date.today()
    try:
        as_of = iso_date(args.as_of) if args.as_of else today
    except ValueError:
        print(f"invalid --as-of value: {args.as_of!r} (expected YYYY-MM-DD)", file=sys.stderr)
        return 1
    wiki_root = wiki_lint.default_wiki_root(args)
    if not wiki_root.is_dir():
        print(f"wiki root does not exist or is not a directory: {wiki_root}", file=sys.stderr)
        return 1
    try:
        config = wiki_lint.load_config(args.config, wiki_root)
        pages = wiki_lint.discover_content_pages(wiki_root, config)
        if args.page and args.page not in {page.slug for page in pages}:
            print(f"page not found: {args.page}", file=sys.stderr)
            return 1
        documents = {
            page.path.relative_to(wiki_root).as_posix(): page.path.read_text(encoding="utf-8")
            for page in pages
        }
    except (wiki_lint.ConfigError, OSError, UnicodeError) as error:
        print(f"could not read wiki: {error}", file=sys.stderr)
        return 1

    claims, errors = read_claims(documents, today, raw_sources(wiki_root))
    rows = [] if errors else snapshot(claims, as_of)
    if args.page:
        rows = [row for row in rows if row["page"] == args.page]
    if args.review:
        rows = [row for row in rows if row["review"]]

    if args.format == "json":
        payload = {"as_of": as_of.isoformat(), "claims": rows, "errors": errors}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for error in errors:
            print(f"{error['path']}:{error['line']} {error['detail']}", file=sys.stderr)
        for row in rows:
            print(f"{row['ref']} [{row['state']}, {row['confidence']}] {row['text']}")
            if row["replaced_by"]:
                print("  Replaced by: " + ", ".join(row["replaced_by"]))
            if row["review"]:
                print("  Review: " + ", ".join(row["review"]))
        if not rows and not errors:
            print("No matching structured claims.")
    return 2 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
