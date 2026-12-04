#!/usr/bin/env python3
"""Stdlib search over wiki content pages, for questions in any language.

Indexes every ``*.md`` file under the configured page-family directories
(``sources``, ``entities``, ``concepts``, ``synthesis`` by default),
excluding support files (``README.md``, ``CLAUDE.md``, ``AGENTS.md``),
``INDEX*``/``LOG*`` files and anything under ``raw/`` or ``_templates/``.

A page can be found through three signals, fused by reciprocal rank:

- ``bm25``: keyword relevance. Field weighting (title x3, tags x2, headings x2,
  body x1) repeats each field's tokens before counting term frequencies, so
  BM25 runs over one combined bag of words per page.
- ``exact``: the query, or a variant, is a page's title, slug or wiki-relative
  path, with or without ``[[ ]]``.
- ``link``: the page is one wikilink or one ``sources:`` entry away from one of
  the top five keyword hits.

Keywords only match words a page shares with the question. A question in
another language than the page, or in other words, needs ``--variant``: each
variant is another wording of the same question (a translation, a synonym, an
abbreviation spelled out). Every wording is searched, and each signal keeps its
best rank across wordings, so repeating a wording cannot inflate a page.

Text is case-folded with ``ё`` read as ``е``; a trailing ``s`` is dropped from
words longer than four letters; ``term*`` matches every word that starts with
``term``. Query words in ``STOPWORDS`` (English function words) are ignored.

CLI::

    python3 scripts/wiki_search.py "query" [--variant "other wording" ...]
        [--type source|entity|concept|synthesis] [--top 10]
        [--wiki-root wiki] [--config PATH] [--format text|json]

Prints ``no matches`` and exits ``0`` when the wiki is empty or nothing
matches. Public API: ``build_index(wiki_root, config) -> Index``,
``search(index, query, top, variants, page_type) -> list[dict]`` and
``query_terms(text) -> list[str]``.

Python 3.9+ standard library only.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

K1 = 1.5
B = 0.75

# Reciprocal-rank fusion: a page at rank r of a signal earns weight / (RANK_OFFSET + r).
RANK_OFFSET = 8
SIGNAL_WEIGHTS = {"exact": 1.0, "bm25": 1.0, "link": 0.25}
LINK_SEEDS = 5
MIN_RANK_DEPTH = 30

SUPPORT_BASENAMES = {"README.md", "CLAUDE.md", "AGENTS.md"}
EXCLUDED_DIR_PARTS = {"raw", "_templates"}

DEFAULT_PAGE_FAMILIES = {
    "sources": "source",
    "entities": "entity",
    "concepts": "concept",
    "synthesis": "synthesis",
}

# Function words ignored in queries. English, per the schema's language policy;
# a copy that writes pages in another language extends this set and records
# that in CUSTOMIZATIONS.md.
STOPWORDS = frozenset(
    """
    an and are as at be by can did do does for from has have how in into is it its me my of on or our
    should that the their them there this to was we were what when where which who whom why will with
    """.split()
)

WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
QUERY_WORD_RE = re.compile(r"[^\W_]+\*?", re.UNICODE)
HEADING_RE = re.compile(r"(?m)^#{1,6}\s+(.*)$")
WIKILINK_RE = re.compile(r"\[\[([^\[\]\n]+)\]\]")
FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
FRONTMATTER_KEY_RE = re.compile(r"^(\w+):\s*(.*)$")
BLOCK_ITEM_RE = re.compile(r"^\s+-\s+(.*)$")


@dataclass
class Doc:
    path: str
    slug: str
    title: str
    term_freqs: dict = field(default_factory=dict)
    length: int = 0
    page_type: str = ""
    text: str = ""
    body_line: int = 0
    links: set = field(default_factory=set)


@dataclass
class Index:
    docs: list = field(default_factory=list)
    doc_freq: dict = field(default_factory=dict)
    avg_doc_length: float = 0.0
    n_docs: int = 0
    names: dict = field(default_factory=dict)
    neighbors: dict = field(default_factory=dict)


def normalize(text: str) -> str:
    return text.casefold().replace("ё", "е")


def _fold(token: str) -> str:
    return token[:-1] if len(token) > 4 and token.endswith("s") else token


def tokenize(text: str) -> list[str]:
    return [_fold(t) for t in WORD_RE.findall(normalize(text)) if len(t) >= 2]


def query_terms(text: str) -> list[str]:
    """Distinct query terms in order; a prefix term keeps its trailing ``*``."""
    terms: list[str] = []
    for raw in QUERY_WORD_RE.findall(normalize(text)):
        word = raw.rstrip("*")
        if len(word) < 2 or word in STOPWORDS:
            continue
        term = word + "*" if raw.endswith("*") else _fold(word)
        if term not in terms:
            terms.append(term)
    return terms


def _load_config(config_path: Path | None, repo_root: Path) -> dict:
    path = config_path if config_path is not None else repo_root / "wiki.config.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def parse_page(text: str) -> tuple[dict, str]:
    """Split a page into (frontmatter dict, body text).

    A block list (``key:`` followed by ``  - item`` lines) is returned as an
    inline list string, ``[item, item]``.
    """
    frontmatter, body, _ = _split_page(text)
    return frontmatter, body


def _split_page(text: str) -> tuple[dict, str, int]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text, 0
    frontmatter: dict = {}
    body_start = len(lines)
    block_key = None
    block_items: list[str] = []
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            body_start = i + 1
            break
        item = BLOCK_ITEM_RE.match(lines[i])
        if block_key and item:
            block_items.append(item.group(1).strip())
            frontmatter[block_key] = "[" + ", ".join(block_items) + "]"
            continue
        m = FRONTMATTER_KEY_RE.match(lines[i])
        block_key = None
        if m:
            frontmatter[m.group(1)] = m.group(2).strip()
            if not m.group(2).strip():
                block_key, block_items = m.group(1), []
    body = "\n".join(lines[body_start:])
    return frontmatter, body, body_start


def parse_tags(raw: str) -> list[str]:
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    if not raw.strip():
        return []
    parts = [p.strip().strip('"').strip("'") for p in raw.split(",")]
    return [p for p in parts if p]


def _iter_pages(wiki_root: Path, page_families: dict) -> list[tuple[str, Path]]:
    pages = []
    for family in sorted(page_families):
        family_dir = wiki_root / family
        if not family_dir.is_dir():
            continue
        for path in sorted(family_dir.rglob("*.md")):
            if path.name in SUPPORT_BASENAMES:
                continue
            if path.name.startswith("INDEX") or path.name.startswith("LOG"):
                continue
            if EXCLUDED_DIR_PARTS.intersection(path.relative_to(wiki_root).parts):
                continue
            pages.append((family, path))
    return pages


def _body_wikilinks(body: str) -> set:
    targets = set()
    fence = ""
    for line in body.splitlines():
        match = FENCE_RE.match(line)
        if match:
            marker = match.group(1)
            if not fence:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = ""
            continue
        if fence:
            continue
        for link in WIKILINK_RE.finditer(line):
            targets.add(link.group(1))
    return targets


def _link_key(target: str) -> str:
    """``[[people/ada#Intro|Ada]]`` and ``wiki/sources/x.md`` reduce to a lookup key."""
    key = target.split("|", 1)[0].split("#", 1)[0].strip().strip('"').strip("'")
    for prefix in ("./", "wiki/"):
        if key.startswith(prefix):
            key = key[len(prefix):]
    if key.endswith(".md"):
        key = key[:-3]
    return normalize(key)


def _name_key(text: str) -> str:
    key = text.strip()
    if key.startswith("[[") and key.endswith("]]"):
        key = key[2:-2]
    return _link_key(key)


def build_index(wiki_root: Path, config: dict) -> Index:
    page_families = config.get("page_families") or DEFAULT_PAGE_FAMILIES

    docs: list[Doc] = []
    doc_freq: dict = {}
    total_length = 0

    for family, path in _iter_pages(wiki_root, page_families):
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue

        frontmatter, body, body_line = _split_page(text)
        title = frontmatter.get("title", "").strip().strip('"').strip("'") or path.stem
        tags = parse_tags(frontmatter.get("tags", "[]"))
        headings = HEADING_RE.findall(body)

        weighted_tokens: list[str] = []
        weighted_tokens += tokenize(title) * 3
        weighted_tokens += tokenize(" ".join(tags)) * 2
        weighted_tokens += tokenize(" ".join(headings)) * 2
        weighted_tokens += tokenize(body) * 1

        term_freqs: dict = {}
        for tok in weighted_tokens:
            term_freqs[tok] = term_freqs.get(tok, 0) + 1

        length = len(weighted_tokens)
        total_length += length

        family_dir = wiki_root / family
        slug = path.relative_to(family_dir).with_suffix("").as_posix()
        links = _body_wikilinks(body) | set(parse_tags(frontmatter.get("sources", "[]")))

        docs.append(
            Doc(
                path=path.relative_to(wiki_root).as_posix(),
                slug=slug,
                title=title,
                term_freqs=term_freqs,
                length=length,
                page_type=page_families[family],
                text=text,
                body_line=body_line,
                links=links,
            )
        )
        for term in term_freqs:
            doc_freq[term] = doc_freq.get(term, 0) + 1

    n_docs = len(docs)
    avg_doc_length = (total_length / n_docs) if n_docs else 0.0
    index = Index(docs=docs, doc_freq=doc_freq, avg_doc_length=avg_doc_length, n_docs=n_docs)
    _link_pages(index)
    return index


def _link_pages(index: Index) -> None:
    """Exact-name lookup, and an undirected one-hop graph of unambiguous links."""
    names: dict = defaultdict(set)
    aliases: dict = defaultdict(set)
    for number, doc in enumerate(index.docs):
        path_key = normalize(doc.path[:-3])
        for name in (doc.title, doc.slug, doc.path, doc.path[:-3]):
            names[normalize(name)].add(number)
        for alias in {path_key, normalize(doc.slug), normalize(Path(doc.path).stem)}:
            aliases[alias].add(number)
    neighbors: dict = defaultdict(set)
    for number, doc in enumerate(index.docs):
        for target in doc.links:
            matching = aliases.get(_link_key(target), set())
            if len(matching) != 1:
                continue  # missing or ambiguous: never pick an arbitrary page
            other = next(iter(matching))
            if other != number:
                neighbors[number].add(other)
                neighbors[other].add(number)
    index.names = dict(names)
    index.neighbors = dict(neighbors)


def _expand(index: Index, term: str) -> list[str]:
    if term.endswith("*"):
        stem = term[:-1]
        return sorted(t for t in index.doc_freq if t.startswith(stem))
    return [term] if term in index.doc_freq else []


def bm25_ranking(index: Index, terms: list[str]) -> tuple[list[int], dict]:
    """Page numbers ranked by BM25 over ``terms``, and the terms each matched."""
    scores: dict = defaultdict(float)
    matched: dict = defaultdict(list)
    if not index.n_docs:
        return [], {}
    for term in terms:
        expansions = _expand(index, term)
        if not expansions:
            continue
        freqs = {}
        for number, doc in enumerate(index.docs):
            tf = sum(doc.term_freqs.get(t, 0) for t in expansions)
            if tf:
                freqs[number] = tf
        df = len(freqs)
        idf = math.log(1 + (index.n_docs - df + 0.5) / (df + 0.5))
        for number, tf in freqs.items():
            doc = index.docs[number]
            norm_len = (doc.length / index.avg_doc_length) if index.avg_doc_length else 1.0
            scores[number] += idf * (tf * (K1 + 1)) / (tf + K1 * (1 - B + B * norm_len))
            matched[number].append(term)
    ranking = sorted(scores, key=lambda n: (-scores[n], index.docs[n].path))
    return ranking, dict(matched)


def matching_lines(doc: Doc, forms: list, limit: int = 3) -> list[int]:
    """Up to ``limit`` line numbers (1-based) holding a query term, body first."""
    terms = {term for terms in forms for term in terms}
    exact = {term for term in terms if not term.endswith("*")}
    prefixes = tuple(term[:-1] for term in terms if term.endswith("*"))
    lines = doc.text.splitlines()
    found = []
    for i in (*range(doc.body_line, len(lines)), *range(doc.body_line)):
        words = tokenize(lines[i])
        if any(word in exact or (prefixes and word.startswith(prefixes)) for word in words):
            found.append(i + 1)
            if len(found) == limit:
                break
    return found


def search(
    index: Index,
    query: str,
    top: int = 10,
    variants=(),
    page_type: str | None = None,
    lexical_only: bool = False,
    include_lines: bool = True,
) -> list[dict]:
    """Rank pages for a question and its variants.

    ``lexical_only`` keeps only the ``bm25`` signal (used by the evaluation).
    """
    wordings = [w for w in dict.fromkeys((query, *variants)) if w and w.strip()]
    forms = [list(t) for t in dict.fromkeys(tuple(query_terms(w)) for w in wordings) if t]
    if not index.n_docs or not wordings:
        return []

    def allowed(number: int) -> bool:
        return page_type is None or index.docs[number].page_type == page_type

    signals: dict = defaultdict(dict)
    matched: dict = defaultdict(list)
    depth = max(MIN_RANK_DEPTH, top)
    if not lexical_only:
        for wording in wordings:
            keys = {normalize(wording.strip()), _name_key(wording)}
            for number in set().union(*(index.names.get(key, set()) for key in keys)):
                if allowed(number):
                    signals[number]["exact"] = SIGNAL_WEIGHTS["exact"]
    for terms in forms:
        lexical, hit_terms = bm25_ranking(index, terms)
        for number, hits in hit_terms.items():
            matched[number].extend(t for t in hits if t not in matched[number])
        graph: Counter = Counter()
        if not lexical_only:
            for rank, number in enumerate(lexical[:LINK_SEEDS], 1):
                neighbors = index.neighbors.get(number, set())
                for neighbor in neighbors:
                    graph[neighbor] += 1 / (rank * math.sqrt(len(neighbors)))
        linked = sorted(graph, key=lambda n: (-graph[n], index.docs[n].path))
        for name, ranking in (("bm25", lexical), ("link", linked)):
            kept = [number for number in ranking if allowed(number)][:depth]
            for rank, number in enumerate(kept, 1):
                contribution = SIGNAL_WEIGHTS[name] / (RANK_OFFSET + rank)
                if contribution > signals[number].get(name, 0.0):
                    signals[number][name] = contribution

    scores = {number: sum(parts.values()) for number, parts in signals.items()}
    results = []
    for number in sorted(scores, key=lambda n: (-scores[n], index.docs[n].path))[:top]:
        doc = index.docs[number]
        hit = {
            "path": doc.path,
            "slug": doc.slug,
            "title": doc.title,
            "page_type": doc.page_type,
            "score": round(scores[number], 5),
            "signals": sorted(signals[number]),
            "matched_terms": matched.get(number, []),
        }
        if include_lines:
            hit["lines"] = matching_lines(doc, forms)
        results.append(hit)
    return results


def resolve_wiki(wiki_root_arg, config_arg, repo_root: Path) -> tuple[Path, dict]:
    config = _load_config(Path(config_arg) if config_arg else None, repo_root)
    wiki_root = Path(wiki_root_arg or config.get("wiki_root", "wiki"))
    if not wiki_root.is_absolute():
        wiki_root = repo_root / wiki_root
    return wiki_root, config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Search wiki content pages (BM25, exact names, one-hop links).")
    parser.add_argument("query")
    parser.add_argument(
        "--variant", action="append", default=[],
        help="another wording of the question: a translation, synonym or expansion; repeatable",
    )
    parser.add_argument("--type", dest="page_type", default=None, help="only pages of this page_type")
    parser.add_argument("--wiki-root", default=None)
    parser.add_argument("--config", default=None)
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    if args.top < 1:
        parser.error("--top must be positive")

    wiki_root, config = resolve_wiki(args.wiki_root, args.config, Path.cwd())
    page_types = sorted(set((config.get("page_families") or DEFAULT_PAGE_FAMILIES).values()))
    if args.page_type and args.page_type not in page_types:
        parser.error(f"--type must be one of: {', '.join(page_types)}")

    index = build_index(wiki_root, config)
    results = search(index, args.query, top=args.top, variants=args.variant, page_type=args.page_type)

    if not results:
        print("no matches")
        return 0

    if args.format == "json":
        print(json.dumps(results, ensure_ascii=False))
    else:
        for r in results:
            lines = ",".join(map(str, r["lines"])) or "-"
            print(f"{r['score']:6.3f}  {r['path']}  — {r['title']}  [{', '.join(r['signals'])}; lines {lines}]")

    return 0


if __name__ == "__main__":
    sys.exit(main())
