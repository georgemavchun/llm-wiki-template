#!/usr/bin/env python3
"""Page reviews bound to the exact bytes that were reviewed.

When a page is checked against its sources and found still right, the check is
recorded as a receipt in a ``LOG.md`` entry::

    <!-- wiki-review YYYY-MM-DD <wiki-relative path> <sha256 of the page file> -->

A receipt renews the cold-page timer for that exact version of the page and
acknowledges any change language on it. Any edit to the page changes its
SHA-256, so the receipt no longer applies to the edited version.

Usage::

    python3 scripts/wiki_review.py receipt <page> [--date YYYY-MM-DD]
    python3 scripts/wiki_review.py queue [--limit N] [--today YYYY-MM-DD] [--format text|json]

``receipt`` prints the marker line for a page as it is now. ``queue`` ranks
the pages lint says need a look: stale low-reliability pages, stale Pending
Review sections, claims due for review, unstructured change language, cold
pages and oversized pages. Exit ``0`` on success, ``1`` when the wiki, the page
or the configuration cannot be read.

Python 3.9+ standard library only.
"""

from __future__ import annotations

import argparse
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

MARKER_PREFIX = "<!-- wiki-review"
RECEIPT = re.compile(r"<!-- wiki-review ([0-9]{4}-[0-9]{2}-[0-9]{2}) (\S+) ([0-9a-f]{64}) -->")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")

# Prose that describes a change of state. A match is a prompt to check whether
# the change belongs in a dated claim (docs/claims.md); it proves nothing.
# English, per the schema's language policy; extend it in a copy that writes
# pages in another language and record that in CUSTOMIZATIONS.md.
CHANGE_CUES = re.compile(
    r"\b(?:supersedes|superseded|replaced by|replaced with|no longer|switched from|"
    r"changed from|used to be|formerly)\b",
    re.IGNORECASE,
)

# Lint warning keys that put a page in the review queue, in priority order.
QUEUE_REASONS = (
    "stale_low_reliability",
    "stale_pending_review",
    "claims_need_review",
    "possible_unstructured_change",
    "cold_pages",
    "soft_cap_exceeded",
)


def _lines_outside_fences(text: str):
    fence = ""
    for number, line in enumerate(text.splitlines(), 1):
        match = FENCE.match(line)
        if match:
            if not fence:
                fence = match.group(1)
                continue
            if match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not match.group(2).strip():
                fence = ""
                continue
        if not fence:
            yield number, line


def _valid_page_path(path: str) -> bool:
    parts = path.split("/")
    return path.endswith(".md") and not path.startswith("/") and all(part not in ("", ".", "..") for part in parts)


def read_receipts(log_text: str, today: date) -> tuple:
    """Return ``(receipts, errors)``.

    ``receipts`` maps ``(path, sha256)`` to the latest receipt date on or before
    ``today``; ``errors`` lists ``{"path": "LOG.md", "line", "detail"}``.
    """
    receipts = {}
    errors = []
    for number, line in _lines_outside_fences(log_text):
        stripped = line.strip()
        if not stripped.startswith(MARKER_PREFIX):
            continue
        match = RECEIPT.fullmatch(stripped)
        detail = None
        if not match:
            detail = "malformed review receipt: expected <!-- wiki-review YYYY-MM-DD <page path> <sha256> -->"
        else:
            day, path, digest = match.groups()
            try:
                reviewed_on = date.fromisoformat(day)
            except ValueError:
                detail = f"invalid review date {day}"
            else:
                if not _valid_page_path(path):
                    detail = f"invalid page path {path}"
        if detail:
            errors.append({"path": "LOG.md", "line": number, "detail": detail})
            continue
        if reviewed_on <= today:
            key = (path, digest)
            receipts[key] = max(reviewed_on, receipts.get(key, reviewed_on))
    return receipts, errors


def change_cue_line(text: str):
    """Line number of the first change cue in the page body, or None."""
    lines = list(_lines_outside_fences(text))
    start = 0
    if lines and lines[0] == (1, "---"):
        for index, (_, line) in enumerate(lines[1:], 1):
            if line.strip() == "---":
                start = index + 1
                break
    for number, line in lines[start:]:
        if CHANGE_CUES.search(line):
            return number
    return None


def page_digest(path: Path) -> str:
    return sha256(Path(path).read_bytes()).hexdigest()


def build_queue(report: dict) -> list:
    """Rank pages from a wiki_lint report by their review reasons."""
    by_path = {}
    for reason in QUEUE_REASONS:
        for finding in report["warnings"].get(reason, []):
            entry = by_path.setdefault(finding["path"], {"path": finding["path"], "reasons": [], "findings": []})
            if reason not in entry["reasons"]:
                entry["reasons"].append(reason)
            entry["findings"].append({"reason": reason, **{k: v for k, v in finding.items() if k != "path"}})
    ages = {page["path"]: page.get("updated") or "" for page in report["pages"]}

    def priority(entry):
        ranks = sorted(QUEUE_REASONS.index(reason) for reason in entry["reasons"])
        return (ranks, -len(entry["reasons"]), ages.get(entry["path"], ""), entry["path"])

    return sorted(by_path.values(), key=priority)


def _resolve_page(argument: str, wiki_root: Path, pages) -> tuple:
    candidate = Path(argument)
    if candidate.is_absolute() or candidate.exists():
        try:
            relative = candidate.resolve().relative_to(wiki_root.resolve()).as_posix()
        except ValueError:
            return None, None
    else:
        relative = candidate.as_posix()
    for page in pages:
        if page.path.relative_to(wiki_root).as_posix() == relative:
            return relative, page.path
    return None, None


def _parse_date(value: str, flag: str) -> date:
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError:
        raise SystemExit(f"invalid {flag} value: {value!r} (expected YYYY-MM-DD)") from None


def main(argv=None) -> int:
    import wiki_lint

    parser = argparse.ArgumentParser(description="Page reviews bound to the exact bytes that were reviewed.")
    parser.add_argument("--wiki-root", default=None, help="default: wiki_root from wiki.config.json, else wiki")
    parser.add_argument("--config", default=None)
    commands = parser.add_subparsers(dest="command", required=True)
    receipt = commands.add_parser("receipt", help="print the review receipt line for a page as it is now")
    receipt.add_argument("page", help="path relative to the wiki root, or a filesystem path")
    receipt.add_argument("--date", default=None, help="date the page was checked (default: today)")
    queue = commands.add_parser("queue", help="rank the pages that need review")
    queue.add_argument("--limit", type=int, default=10)
    queue.add_argument("--today", default=None)
    queue.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)

    wiki_root = wiki_lint.default_wiki_root(args)
    if not wiki_root.is_dir():
        print(f"wiki root does not exist or is not a directory: {wiki_root}", file=sys.stderr)
        return 1
    try:
        config = wiki_lint.load_config(args.config, wiki_root)
    except wiki_lint.ConfigError as error:
        print(f"invalid configuration: {error}", file=sys.stderr)
        return 1

    if args.command == "receipt":
        try:
            day = _parse_date(args.date, "--date") if args.date else date.today()
        except SystemExit as error:
            print(error, file=sys.stderr)
            return 1
        relative, path = _resolve_page(args.page, wiki_root, wiki_lint.discover_content_pages(wiki_root, config))
        if path is None:
            print(f"not a content page under {wiki_root}: {args.page}", file=sys.stderr)
            return 1
        try:
            digest = page_digest(path)
        except OSError as error:
            print(f"could not read {relative}: {error}", file=sys.stderr)
            return 1
        print(f"<!-- wiki-review {day.isoformat()} {relative} {digest} -->")
        return 0

    try:
        today = _parse_date(args.today, "--today") if args.today else date.today()
    except SystemExit as error:
        print(error, file=sys.stderr)
        return 1
    if args.limit < 0:
        print("--limit must be zero or more", file=sys.stderr)
        return 1
    try:
        report = wiki_lint.build_report(wiki_root, config, today)
    except OSError as error:
        print(f"could not scan wiki: {error}", file=sys.stderr)
        return 1
    ranked = build_queue(report)
    lint_errors = sum(len(items) for items in report["errors"].values())
    if args.format == "json":
        payload = {
            "today": today.isoformat(),
            "candidate_count": len(ranked),
            "lint_errors": lint_errors,
            "candidates": ranked[: args.limit],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    noun = "page needs" if len(ranked) == 1 else "pages need"
    print(f"{len(ranked)} {noun} review")
    if lint_errors:
        print(f"Lint also reports {lint_errors} error(s); fix those first (python3 scripts/wiki_lint.py).")
    for entry in ranked[: args.limit]:
        print(f"{entry['path']}  {', '.join(entry['reasons'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
