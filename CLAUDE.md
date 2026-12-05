# Agent Guide

This repository is a personal LLM wiki built from `llm-wiki-template`. The knowledge base lives in `wiki/`; everything else is tooling that keeps it healthy and private.

@wiki/CLAUDE.md

## Operating rules

- The wiki schema above is binding. When a skill and the schema disagree, the schema wins.
- Every wiki operation is a skill under `.claude/skills/wiki-*/`. Invoke the matching skill instead of improvising: `wiki-ingest`, `wiki-ingest-light`, `wiki-ingest-meetings`, `wiki-crystallize`, `wiki-query`, `wiki-lint`, `wiki-review`, `wiki-evolve`, `wiki-share`, `wiki-setup`.
- Nothing enters `wiki/raw/` without `python3 scripts/privacy_preflight.py`. A `PreToolUse` hook and a git pre-commit hook enforce this; do not work around them.
- Each write to `wiki/LOG.md` closes a wiki operation, and a `PostToolUse` hook then runs lint and reports its error counts, split between the pages your log entry names and the rest. Fix the errors on your entry's pages before committing; leave the rest unless you know they are yours. Run `python3 scripts/wiki_lint.py` for the findings.
- Prefer deterministic scripts over judgment for anything mechanically checkable: `scripts/wiki_lint.py`, `scripts/wiki_search.py`, `scripts/search_eval.py`, `scripts/wiki_claims.py`, `scripts/wiki_review.py`, `scripts/new_page.py`, `scripts/raw_move.py`, `scripts/git_stage_hunks.py`, `scripts/ingest_claim.py`.
- Durable knowledge belongs in the wiki, not in agent memory. If asked to remember something, file it with `wiki-crystallize` and say where it went.

## Commands

```bash
python3 scripts/wiki_lint.py --wiki-root wiki            # integrity report (exit 2 on errors)
python3 scripts/wiki_search.py "query" --variant "…"     # search pages; variants add wordings or translations
python3 scripts/wiki_search.py --related-to SLUG --relation supersedes  # typed links (--as-of, --direction)
python3 scripts/search_eval.py --cases evals/search.jsonl # Recall@k of search on your own question set
python3 scripts/wiki_claims.py --review                   # dated claims that need review (--as-of, --page)
python3 scripts/wiki_review.py queue                      # pages to review next; `receipt <page>` prints a review receipt
python3 scripts/privacy_preflight.py <file>              # scan before anything enters wiki/raw/
python3 scripts/raw_move.py admit <file> [<name>]       # rescan and move a cleared source into wiki/raw/
python3 scripts/new_page.py entities <slug> --title "…"  # scaffold a page from wiki/_templates/
python3 -m unittest discover -s tests -v                 # tooling tests
```

## Git

- Small, semantic commits: `ingest: <source>`, `crystallize: <topic>`, `lint: <date>`, `schema: <change>`.
- Never commit `.staging/`. Never force-push. Do not rewrite history to remove sensitive data without the owner; follow `docs/privacy.md`.
- Personal permission overrides go in `.claude/settings.local.json` (gitignored), not in the shared `settings.json`.

## Parallel sessions

Several agent sessions may share this working tree and its index. A file that is already modified when your session starts belongs to another session unless you know otherwise.

- In a file that also holds another session's changes, typically `wiki/LOG.md` or `wiki/INDEX.md`, stage only your own hunks: `python3 scripts/git_stage_hunks.py FILE --match TEXT [--match TEXT ...] [--section-start REGEX]`. Run the dry run first, then add `--apply`. For `wiki/LOG.md` use `--section-start '^## \['` with a `--match` only your entry holds, such as its heading. Read the `unmatched` lines and any note that one `--match` selects several units before `--apply`. Exit `0` selected (staged only with `--apply`), `1` nothing matched, `2` refused or error.
- Commit staged hunks with plain `git commit -m …`. A pathspec, `-a`, `-o` or `-i` commits the whole working-tree file, other sessions' hunks included.
- Check `git diff --cached --stat` before committing. If it lists changes that are not yours, do not commit and do not unstage them; ask the owner.
- Never stage, revert or reformat another session's hunks.
- Batch meeting ingests claim their recordings first (`scripts/ingest_claim.py`, see `wiki-ingest-meetings`), so two runs never ingest the same recording.
