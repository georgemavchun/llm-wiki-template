# Changelog

All notable changes to the template. Copies record their own deviations in `CUSTOMIZATIONS.md`.

## Unreleased

## 0.2.6 — 2026-12-09

Upgrading a copy from 0.2.5: copy `scripts/`, `.claude/`, `tests/`, `docs/` and `.github/workflows/checks.yml` over your own. No schema or page change. Lint may now report links it used to accept (see below).

- Fix: a transcript with CRLF line endings could never pass `validate_privacy_ledger.py`. It hashed the source after turning CRLF into LF, while the ledger binds to the hash `privacy_preflight.py` takes of the exact bytes, so ingest looped on a `source-sha256` error. The validator now hashes the bytes as they are.
- Fix: the pre-commit hook and CI scanned only added and modified wiki files, so a file renamed or copied with new content (`R`/`C` in git) went unscanned. They now scan those too, under the new path.
- Fix: a binary source (PDF, office document, image) passed `privacy_preflight.py` as `pass`, exit `0`, without its text being read, and `raw_move.py admit` moved it into `raw/`. The scanner now reports it as `unscanned`, exit `3`; `raw_move.py admit` refuses it unless `--extracted-text .staging/<file>.txt` names its text, which is scanned in its place (an allowlist entry for it uses that text's sha256). The git hook and CI, which cannot extract text, pass the new `--allow-unscanned`. The `wiki-ingest` skill and `docs/privacy.md` describe the step.
- Fix: lint accepted a bare `[[slug]]` that matched any file's name under the wiki, including a raw source or a template, and ingest names a raw file and its source page alike, so a link to a deleted or renamed source page was never reported. A bare slug now resolves only to a content page; other files resolve by their wiki-relative path (`[[raw/<file>]]`), and attachments also by file name with its extension.
- `raw_move.py admit` refuses `.` as a destination name instead of crashing.

## 0.2.5 — 2026-12-07

Upgrading a copy from 0.2.4: copy `scripts/`, `.claude/`, `tests/` and `docs/` over your own. No schema or page change. A copy that extended `CHANGE_CUES` for another language can drop that line from `CUSTOMIZATIONS.md`.

- Removed the `possible_unstructured_change` lint warning and its English cue list (`CHANGE_CUES` in `wiki_review.py`): it matched words, not changes of state, and dated claims already carry the history. The review queue no longer lists it.
- `wiki-ingest`, `wiki-crystallize` and `wiki-query` no longer run lint a second time after the log write: they act on the post-write hook's report and run `wiki_lint.py` themselves only for the findings, or when no hook report came. `wiki-review` keeps its check, which reads warnings the hook does not report.

## 0.2.4 — 2026-12-07

Upgrading a copy from 0.2.3: copy `scripts/`, `tests/` and `docs/` over your own. No schema or page change.

- A renamed wiki directory (`wiki_root` in `wiki.config.json`) now works end to end: lint and search strip that directory's name, not `wiki/`, from links and `raw/` references written from the repository root, and the session-start reminder names `<wiki_root>/CLAUDE.md`.

## 0.2.3 — 2026-12-05

Upgrading a copy from 0.2.2: copy `scripts/`, `.claude/`, `tests/` and `docs/` over your own, and merge by hand one line in the root `CLAUDE.md` (the post-write rule) and one in `wiki/CLAUDE.md` (the "must not" item on `high`). No page change.

- Schema: `reliability: high` on one source is allowed when that source is primary and authoritative, as the page conventions already said; the "must not" list, the `wiki-ingest` skill and `docs/skills.md` no longer forbid it. Copies merge the `wiki/CLAUDE.md` line by hand.
- A dated claim can cite a cleared raw file, `"evidence": ["raw/<file>"]`, so a fragment filed by `wiki-ingest-light`, which has no source page, can back a claim. Lint, search and `wiki_claims.py` check that the file exists outside `raw/inbox/`.
- The post-write hook splits its error counts between the pages the new log entry links and the rest, and tells the agent to leave the rest alone unless it knows they are its own: with parallel sessions, lint also sees another session's unfinished pages.
- `wiki_lint.py`, `wiki_claims.py` and `wiki_review.py` take `wiki_root` from `wiki.config.json` when `--wiki-root` is omitted, as search already did; the session-start brief reads it too (it always used `wiki/`).

## 0.2.2 — 2026-12-05

Upgrading a copy from 0.2.1: copy `scripts/`, `.claude/`, `tests/` and `docs/` over your own, and add the `--related-to` line to the commands in the root `CLAUDE.md` by hand. No schema or page change. If a page you keep was named `index-*`, lint now checks it for the first time and may report on it.

- Search reads dated claims. `wiki_search.py --as-of DATE` (default today) searches a claim's `text` only while the claim is current on that date, never indexes the record's other fields, counts the pages a current claim names as links, and reports each hit's claims by state. `--related-to SLUG[#CLAIM] --relation supersedes|contradicts|uses|depends_on|evidence|cites [--direction incoming|outgoing]` lists typed links; `supersedes` keeps the replaced lineage. A page with a `wiki-claims` block no longer matches the JSON field names in it. See `docs/claims.md`.
- Fix: the pre-commit hook scanned the working-tree file, not the version being committed, so a secret staged and then removed from disk before the commit went through. It now runs `privacy_preflight.py --staged`, which reads each file from git's index; the allowlist is matched against those bytes too.
- Fix: a review receipt could block its own commit. A card number must now stand alone, so a run of 13 or more Luhn-valid digits inside a hex digest (about one sha256 in 300) is no longer read as one.
- Fix: lint dropped every page whose name began with "index" (`concepts/index-funds.md`), so it was never checked or counted, and search kept a different list. Both now share `wiki_lint.is_content_page`: only `INDEX.md`, `INDEX-*` shards (case-sensitive) and `LOG.md` are left out.
- Fix: a review receipt silenced `cold_pages` but not `stale_low_reliability`, so a low-reliability page reviewed with no second source found stayed at the top of the review queue. A receipt for the current version now renews that timer too.

## 0.2.1 — 2026-12-05

Upgrading a copy from 0.2.0: copy `scripts/`, `.claude/`, `tests/` and `.github/workflows/` over your own, and the root `CLAUDE.md` changes (`raw_move.py` in the scripts list and commands) by hand. No schema or page change.

- Fix: no ingest could complete. Claude Code applies the `Edit(./wiki/raw/**)` deny rule to shell commands, so the documented `mv` into `wiki/raw/` (and out of the inbox to `.staging/blocked/`) was always refused. New `scripts/raw_move.py admit` rescans the exact bytes, honouring the allowlist for the destination, and moves a cleared source from `wiki/raw/inbox/` or `.staging/` into `wiki/raw/` without overwriting; `raw_move.py block` moves a blocked inbox file to `.staging/blocked/`. `wiki-ingest`, `wiki-ingest-light`, the transcript-ledger reference and the write guard's message use it; the unusable `mv` allow entries are gone from `.claude/settings.json` and the inbox-drainer workflow.
- The post-write lint hook also fires when a shell command appends to `wiki/LOG.md` (`printf … >> wiki/LOG.md`, `tee -a`), which agents do; before, only the file tools triggered it.
- Onboarding and bootstrap's next steps say to trust the folder when Claude Code asks: until then it ignores the permissions in `.claude/settings.json`.

## 0.2.0 — 2026-12-04

Upgrading a copy from 0.1.0: copy `scripts/`, `.claude/`, `tests/`, `.gitattributes`, `.github/workflows/`, `AGENTS.md` and `docs/` over your own, merge the root `CLAUDE.md` and `wiki/CLAUDE.md` by hand (new sections: "Dated claims" and the **Review** workflow in the schema, "Parallel sessions" and the post-write rule in the root file), then run the tests and lint. Existing pages need no change: claims, receipts and search variants are opt-in.

- Post-write lint. Every wiki operation ends with its `wiki/LOG.md` entry; a `PostToolUse` hook, `scripts/hooks/after_write.py`, then lints the whole wiki and gives the agent the error counts per lint key (no page paths or text), so a write that breaks links, the index or frontmatter is caught before the commit. Edits to other files are not linted, so a workflow is never checked halfway. It never blocks. `AGENTS.md` asks other agents to run `wiki_lint.py --brief` at the same point.
- Search for questions in any language. `wiki_search.py` takes `--variant` wordings of the question (a translation into the pages' language, synonyms), keeps each signal's best rank across them so repetition cannot inflate a page, and fuses BM25 with exact title or slug matches and pages one link away from a keyword hit. Text is case-folded (`ё` as `е`), `term*` matches prefixes, English function words are ignored, `--type` limits a page family, and results carry their signals and matching line numbers. New `scripts/search_eval.py` reports Recall@k on an evaluation set, with and without variants, and classifies misses; `tests/fixtures/search/` is an example set. `wiki-query` and `wiki-scout` pass variants. The JSON result `score` is now the fused rank score, not the raw BM25 score.
- Parallel sessions. `scripts/git_stage_hunks.py` stages only your own hunks of a file other sessions also changed (a `wiki/LOG.md` entry, split at `## [` headings), refusing a hunk that mixes in lines it cannot attribute. `scripts/ingest_claim.py` claims recordings for one batch-ingest run, re-checks before the first wiki write and releases after marking, so two runs started minutes apart never ingest the same recording; `wiki-ingest-meetings` uses it. Root `CLAUDE.md` gains a "Parallel sessions" section.
- Hash-bound review receipts and a review queue. A page checked against its sources gets a receipt in `LOG.md`, `<!-- wiki-review YYYY-MM-DD <page> <sha256> -->`, which renews its cold-page timer for that exact version only. `scripts/wiki_review.py` prints receipts and ranks the pages to review next; lint flags malformed receipts (error) and change language on pages without dated claims (warning). New skill `wiki-review`. Schema: a **Review** workflow, the `review` log entry, and the rule that a check which changes nothing is a receipt, not an `updated` bump; copies merge these by hand.
- Dated claims and typed links. A page can record a fact that changes over time as a `wiki-claims` block: effective date, evidence, confidence, and `supersedes` / `contradicts` / `uses` / `depends_on` links. `scripts/wiki_claims.py` reports each claim's state on any date and the claims due for review; `wiki_lint.py` reports invalid records as errors and due reviews as warnings. Contract: `docs/claims.md`. Schema: new "Dated claims" section in `wiki/CLAUDE.md`; copies merge it by hand.
- CI: `actions/checkout@v7` and `actions/setup-python@v7`, which run on Node 24; the v4/v5 pins ran on deprecated Node 20.
- `bootstrap.py` stops before changing any file when Python is older than 3.9, instead of reporting the failure and carrying on.
- The test suite passes in a bootstrapped copy: the bootstrap tests restore placeholders in their fixture, and the shipped-placeholder check skips in a copy (the template's CI keeps it strict via `WIKI_TEMPLATE_CHECKS`). Before, every copy's first bootstrap run and its CI reported 6 failures.
- Windows: `.gitattributes` checks text out with LF so the POSIX hook works on every platform, and stores `wiki/raw/` byte for byte (`-text`) so raw sources stay verbatim and their allowlist and ledger hashes match everywhere, CRLF files included; tests write sources byte-exact and read child output as UTF-8; the hook step reports `[already]` on a re-run; CI runs the tests and lint on `windows-latest`.

## 0.1.0 — 2026-09-10

First release.

- Three-layer wiki layout under `wiki/` with schema (`wiki/CLAUDE.md`), templates, index and log.
- Skills: `wiki-setup`, `wiki-ingest`, `wiki-ingest-light`, `wiki-ingest-meetings` (Jamie adapter), `wiki-crystallize`, `wiki-query`, `wiki-lint`, `wiki-evolve`, `wiki-share`.
- Deterministic tooling (Python 3.9+, stdlib only): `wiki_lint.py`, `wiki_search.py`, `new_page.py`, `bootstrap.py`, `privacy_preflight.py`, `validate_privacy_ledger.py`.
- Guardrails: Claude Code `PreToolUse` write guard, `SessionStart` status, permission deny on `wiki/raw/`, git pre-commit hook (raw add-only, staging never committed, privacy scan, optional gitleaks), CI checks.
- Sensitivity taxonomy with four classes (`quarantine`, `personal`, `restricted`, `shareable`) and a content-free classification ledger for transcripts.
- Owner-approved, hash-bound allowlist (`wiki/privacy-allowlist.json`) for recorded scanner false positives, honoured by the scanner, the write guard, the pre-commit hook and CI.
- `wiki/raw/inbox/` is a drop zone the owner may edit; the add-only rule applies once a file has moved into `wiki/raw/`.
- Documentation: README, onboarding, privacy, skills, customizing, design, FAQ.
