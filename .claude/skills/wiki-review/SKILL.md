---
name: wiki-review
description: Use when the user asks to review wiki pages against their sources — "review the wiki", "work through the review queue", "recheck the cold pages", "is this page still right", "resolve the pending reviews" — or after lint reports cold pages, stale Pending Review sections, claims due for review or unstructured change language and the user wants them handled. Checks each page against its evidence, edits what changed, and records a hash-bound review receipt. For a health report only, use `wiki-lint`.
---

# Wiki Review

Check pages against their sources and record the result. Lint finds what needs a look; this skill does the looking. A review either changes a page (because the evidence moved) or records a receipt that this exact version was checked and is still right.

## Always do this first

1. Read `wiki/CLAUDE.md` (page conventions, dated claims, log format).
2. Read [docs/claims.md](../../../docs/claims.md) if a page to review has a `wiki-claims` block or change language.

## Workflow

### 1. Pick the pages

```bash
python3 scripts/wiki_review.py queue --limit 5
```

The queue ranks pages by reason: `stale_low_reliability`, `stale_pending_review`, `claims_need_review`, `possible_unstructured_change`, `cold_pages`, `soft_cap_exceeded`. Show the top of it and agree with the owner which pages to take; a handful per session is plenty. If the owner named pages, take those instead. If lint reports errors, say so first: errors come before reviews.

### 2. Check each page against its evidence

Read the page in full, then the sources it cites (its `sources:` list, the source pages it links, and through them the files in `raw/`). For each reason:

- **stale_low_reliability**: look for a second, independent source in the wiki. Found → raise `reliability` and cite it. Not found → leave it `low`; the receipt records that it was looked at.
- **stale_pending_review**: resolve each item the evidence now settles; keep the rest, with a dated note of what is still missing.
- **claims_need_review**: follow `docs/claims.md`: confirm with new evidence (`confirmed_on`), record a change as a new claim that `supersedes`, or resolve a conflict.
- **possible_unstructured_change**: the prose says something changed ("replaced by", "no longer"). If the change has an effective date and someone may ask what held before, record it as dated claims. If it is history that needs no claim, leave the prose.
- **cold_pages**: confirm the content still matches its sources and the world as far as the wiki knows it.
- **soft_cap_exceeded**: propose a split along a natural seam; split only with the owner's yes.

Before an edit that changes what a page asserts, say in one or two sentences what changed and why, and wait for course-correction, as in ingest. Edit surgically and bump `updated`.

### 3. Record the receipt last

When the page is right (whether you edited it or not), print its receipt after its final edit:

```bash
python3 scripts/wiki_review.py receipt <page path>
```

The receipt binds the review to the page's SHA-256, so it must be taken from the final bytes; an edit after it voids it. It renews the cold-page timer for this version and acknowledges its change language. It does not raise reliability or close Pending Review items; only edits do that.

### 4. Log and verify

Append one entry to `wiki/LOG.md` with the receipt lines:

```markdown
## [YYYY-MM-DD] review | <N> pages

Reviewed: [[slug-1]], [[slug-2]]
Updated: [[slug-2]]
Flagged for review: <count>

<!-- wiki-review YYYY-MM-DD concepts/slug-1.md <sha256> -->
<!-- wiki-review YYYY-MM-DD entities/slug-2.md <sha256> -->
```

Run `python3 scripts/wiki_lint.py --wiki-root wiki --brief`: the reviewed pages should be gone from the warnings they were queued for, and there should be no `invalid_review_receipts` error. Then report: pages reviewed, what changed, what stays open and why.

## Do not

- Write a receipt for a page you did not check against its sources in this session. A receipt is evidence of a review, not a way to silence a warning.
- Bump `updated` for a check that changed nothing; that is what the receipt is for.
- Take the receipt before the last edit, or edit a receipt line by hand.
- Edit anything under `wiki/raw/`. A wrong source claim goes under `## Pending Review` on the page that summarizes it.
- Delete or rewrite a superseded dated claim.
