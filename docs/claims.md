# Dated claims and typed links

Most facts in the wiki live in cited prose, and that stays the default. A **dated claim** is for the facts whose earlier version someone may still ask about: a decision, a policy, a configuration, a practice, a price that changes. It records when the assertion took effect, what evidence supports it, and what it replaced, so "what is true now?" and "what was true on 3 March?" both have an answer, and the history is never overwritten.

`scripts/wiki_claims.py` reads and checks them; `scripts/wiki_lint.py` runs the same checks on every lint.

## Format

A fenced `wiki-claims` block holds one JSON object per line. Put it next to the passage it records, in an existing section. The readable statement and its normal citation stay in the prose; the block is the machine-readable record of it.

````markdown
The team moved the queue review from daily to weekly on 10 November; see [[november-review-decision]].

```wiki-claims
{"id":"daily-review","text":"The team reviews the queue daily.","confidence":"medium","evidence":["october-review-decision"],"valid_from":"2026-10-01","confirmed_on":"2026-10-01"}
{"id":"weekly-review","text":"The team reviews the queue weekly.","confidence":"medium","evidence":["november-review-decision"],"valid_from":"2026-11-10","confirmed_on":"2026-11-06","supersedes":["queue-review#daily-review"]}
```
````

Here the block sits on `concepts/queue-review.md`, so its claims are `queue-review#daily-review` and `queue-review#weekly-review`. A claim is addressed as `page-slug#id`; the slug is the filename stem, also for nested pages. One page owns a claim; related pages link to that page in prose. The page's `sources:` list still names every source.

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | Lowercase kebab-case, unique on the page. Keep it when you reword `text`. |
| `text` | yes | One scoped assertion. |
| `confidence` | yes | `low`, `medium` or `high`, with the same bar as page `reliability`: `high` needs two independent sources or one primary authoritative source. |
| `evidence` | yes | Non-empty list of page slugs (usually source pages), `conversation:YYYY-MM-DD`, or a cleared raw file as `raw/<file>` (a fragment filed by `wiki-ingest-light` has no source page). Not the claim's own page; a raw file must exist and must not be in `raw/inbox/`. |
| `valid_from` | yes | The date the assertion takes effect, as the evidence states it. If the effective date is unknown, keep the fact in prose. |
| `confirmed_on` | yes | The date of the latest evidence that confirms it. Not after today; a `conversation:` date may not be later than it. |
| `valid_until` | no | Exclusive end date. An arrangement that lasts through 30 June ends on `2026-07-01`. |
| `review_on` | no | Inclusive date to check the claim again, chosen for a real reason (an expiry, a scheduled decision). Not before `confirmed_on`. |
| `supersedes` | no | `page-slug#id` claims this one replaces for the same scope. Its `valid_from` closes theirs; it may not predate them. A `low` claim cannot supersede. |
| `contradicts` | no | `page-slug#id` claims that disagree about the same time and scope. Describe the disagreement under `## Pending Review`. |
| `uses`, `depends_on` | no | Page slugs this assertion relies on, only when the evidence says so. A mention or a backlink is not a dependency. |

No other field is allowed, and no field may repeat.

## Time semantics

On a given date each claim has one state:

- `future`: its `valid_from` is later.
- `superseded`: a replacement with `valid_from` on or before the date exists. A superseded claim stays superseded even after its replacement expires; an expiry does not restore the old rule.
- `expired`: its `valid_until` is on or before the date.
- `current`: none of the above. A claim with no known end stays current until an evidenced successor takes effect.

A current claim may still need attention. The review reasons are:

- `low_confidence`: it rests on weak evidence.
- `review_due`: its `review_on` date has arrived.
- `conflict`: it and another current claim contradict each other.
- `parallel_replacements`: two current claims both descend from the same superseded claim, and nothing yet says which one wins.

The date filters when an assertion applied, judged by today's evidence. What people *knew* on that date is a different question: check the sources and the page's git history for that.

## Recording a change

- **Confirmation.** New evidence that the same assertion still holds updates `confirmed_on` and adds the evidence. A re-read, a newer file date, a second summary of the same meeting or another model repeating it confirms nothing.
- **Change.** A real change of state is a new claim with `supersedes`. Keep the old record, its text and its evidence.
- **Disagreement.** Add the second claim with `contradicts`, put the open question under `## Pending Review`, and say what would settle it. When it is settled, supersede the claim that lost.
- **Correction of a wrong record.** If the record itself was wrong (a typo in a date, the wrong evidence slug), fix it in place and say so in the `LOG.md` entry; it was never true, so it is not history.

## Commands

```bash
python3 scripts/wiki_claims.py --review                                  # current claims that need attention
python3 scripts/wiki_claims.py --page queue-review --as-of 2026-11-09   # one page's claims on a date
python3 scripts/wiki_claims.py --format json                             # everything, for tools
```

Exit `0`: every record is valid. Exit `2`: at least one record is invalid; the errors name the file and line, and no states are reported until they are fixed. Exit `1`: the wiki, the page or the configuration could not be read.

`wiki_lint.py` reports invalid records as `invalid_claims` errors, current claims with a review reason as `claims_need_review` warnings, and the count of claims per state under info.

## Search

`wiki_search.py` reads claims on one date, `--as-of` (default today). A claim's `text` is searchable while the claim is current on that date and left out otherwise, so a question about 3 March finds the rule that applied then; the record's other fields are never indexed. The pages a current claim names count as links for the link signal, and each hit reports its claims by state.

`--related-to` lists typed links instead of searching text:

```bash
python3 scripts/wiki_search.py "queue review" --as-of 2026-11-09                                    # text, as on a date
python3 scripts/wiki_search.py --related-to queue-review#daily-review --relation supersedes          # what replaced it
python3 scripts/wiki_search.py --related-to rota-tool --relation depends_on                          # current claims that depend on a page
python3 scripts/wiki_search.py --related-to queue-review --relation depends_on --direction outgoing  # what a page's claims depend on
python3 scripts/wiki_search.py --related-to october-meeting --relation cites                         # pages whose sources: list names it
```

Relations: `supersedes`, `contradicts`, `uses`, `depends_on`, `evidence` and `cites`. `incoming` (default) lists the claims that point at the target, a page or a `page#claim`; `outgoing` lists the ones a page's own claims, or one claim, hold. Only claims current on the date count, except that `supersedes` keeps superseded and expired replacements, which stay part of the lineage. `cites` reads `sources:` lists as they are now and refuses `--as-of`. While any record is invalid, search leaves claim text and states out, warns on stderr, and `--related-to` refuses claim relations.
