# `scripts/linear-ticket/` — the linked-Linear-ticket gate

The scripts behind [`linear-ticket.yml`](../../.github/workflows/linear-ticket.yml). A
consumer repo runs the reusable workflow via a thin two-workflow caller (signal + validate)
and keeps no logic of its own; this directory holds the decision path, loaded from the
`workflows_ref` SHA the caller pins. Standard-library Python only (no third-party deps),
matching this repo's Python convention.

| File | Role |
|---|---|
| `lib.py` | Pure, network-free core — candidate extraction, `team-keys` validation, the attachment **policy gate** (`filter_issues`), Linear error classification, failure-category selection, failure copy, and the batched diagnostic-query builder. Imported by `validate.py` and by the test suite. |
| `validate.py` | The side-effecting orchestration: resolve the PR from the `workflow_run` event, skip unprotected base branches, refetch it, publish the `Linear ticket` commit status, query `attachmentsForURL`, apply the gate, run one batched diagnostic query, and maintain the single marker PR comment. GitHub via the `gh` CLI (`subprocess`), Linear via `urllib`. Imports `lib.py`. |
| `tests/` | Hermetic `unittest` suites over the pure core and protected-branch orchestration — no network. |

## The invariant

The **only** thing that turns the check green is an attachment Linear returns for the PR's
canonical `html_url` (`attachmentsForURL`) whose issue satisfies policy — `filter_issues`.
This invariant applies when the PR targets a protected branch; an unprotected target is outside
the gate and publishes no `Linear ticket` status or Linear query. A `TEAM-123`-shaped string an
author types is not a link. So:

- The PR URL is passed to Linear as a **GraphQL variable**, never interpolated into the query.
- The policy reads the resolved issue's **API `team.key`** and **`state.type`**, never a
  prefix or a state *name* the author controls.
- Candidate identifiers extracted from branch/title/body (`extract_candidates`) are
  **diagnostics only** — capped at 20, resolved in one batched query — and can turn a red
  check's *message* from "no candidate found" into "referenced but not linked", never turn it
  green.
- "Any issue remains" is the pass rule: a PR linked to several tickets passes when at least
  one linked issue satisfies policy.

The three **exemptions** (`exempt-label`, `exempt-actors`, `exempt-paths`, all opt-in and all
empty by default) are the only other way to a green check. They short-circuit *before* the
Linear query — so an exempt PR spends no token budget and does not depend on Linear being
reachable — and every one of them exits through the shared `finish_exempt()`, which PUBLISHES a
green `Linear ticket` status rather than skipping it. That is the whole point of doing the path
exemption here instead of as a `paths-ignore:` on the consumer's signal workflow: a filtered-out
signal publishes no status at all, and a required context that is never published leaves the PR
pending forever.

`exempt-paths` specifically (`lib.parse_path_list` / `lib.all_paths_exempt`):

- Exempt only when **every** changed path matches at least one pattern — `paths-ignore`
  semantics. One config file plus one Go file is not exempt.
- **Zero** changed paths is NOT exempt: "every path matches" is vacuously true over an empty
  list, and that list is reachable (an empty or fully-reverted branch).
- The pattern grammar is a deliberate SUBSET of GitHub's: `**` crosses `/`, `*` does not,
  everything else is literal. `!` negation and empty/duplicate/absolute/`..` entries fail the
  run. Every limitation under-matches, and under-matching leaves the requirement in force.
- The changed-file list comes from `GET /repos/{owner}/{repo}/pulls/{number}/files`
  (GitHub-owned metadata, paginated at 100/page; no PR branch is checked out). Filenames are
  author-controlled strings and are only ever pattern-matched. A **rename** contributes both
  its new path and its `previous_filename`, so code cannot be moved into an exempt directory to
  buy the exemption.
- That endpoint caps at **3000 files and truncates silently**, so a read at or past the cap —
  or a failed/malformed one — raises `ChangedFilesUnavailable` and fails the check closed as
  `changed_files_unavailable`, never as a partial list declared fully matched. "Malformed"
  includes a length that **disagrees with the PR payload's own `changed_files` count** (a list
  that is merely short reads exactly like a complete one once the dropped entry is the
  non-exempt path) and any entry that is not an object carrying string paths.

## Security & failure model

- Runs in the **privileged `workflow_run` job**; every PR-derived value is untrusted DATA
  passed through `gh api` argument lists / stdin and GraphQL variables. No PR code is checked
  out or executed.
- The PR is resolved from **GitHub-owned** `workflow_run.pull_requests` (same-repo) or the
  commit→PR association (fork), requiring **exactly one open PR**; ambiguous associations are
  refused. A PR that **already merged or closed** before the validator ran (every associated
  PR read back as `closed`) is a no-op: the run exits 0 with a notice and publishes no status
  or comment, so a late run does not turn the default branch red. An associated PR whose state
  cannot be read still fails closed.
- The PR's current base branch is read from GitHub and its `protected` property determines
  whether the ticket gate applies. This covers any number of branches protected by classic
  branch protection or rulesets without a caller-maintained branch list. An unreadable
  protection state fails closed. An unprotected target publishes no commit status because
  statuses are SHA-scoped rather than PR-scoped; publishing success could overwrite a protected
  PR's failure when both PRs share a commit.
- Before every terminal status write, the PR head SHA and base branch are **refetched**; if
  either changed, the run exits without publishing so a superseded validation can't overwrite
  a newer result. The base check matters when a retarget keeps the same head commit.
- **Fails closed**: auth, schema, malformed-response, timeout, and rate-limit-exhaustion are
  reported as an *infrastructure* error (red in enforce mode), never as an invalid ticket.
  Linear signals rate limiting as HTTP 400 + GraphQL `RATELIMITED`, which is retried within a
  bounded budget (2s, 4s, 8s, 16s over five attempts).
- Comment I/O is **best-effort**: a comment failure is warned, never changes the verdict.
- **Reporting mode is not the verdict.** `failure_outcome()` maps (category, mode) to the
  status state, comment headline, and exit code; the diagnosis is identical in every mode.
  `enforce: true` → red status + nonzero exit. `enforce: false` (warn-only) never exits
  nonzero *on a verdict* and, with `soft-fail: true`, still publishes a **red** status — loud
  on the PR but blocking nothing while `Linear ticket` is not a required context, with a
  category-aware advisory note on the comment. `soft-fail: false` restores the silent
  always-green warn-only behaviour, and so does an **absent** `SOFT_FAIL` env: the workflow
  always passes it, so absent means a skewed `workflows_ref`/`uses:` pin, and a caller that
  cannot express the input is never silently upgraded to red (`lib.soft_fail_enabled`).
- The advisory note is **hedged on purpose**: the validator never reads the caller's ruleset,
  so it cannot claim "this does not block the merge" — in the documented footgun (warn-only +
  the context already required) that claim would be false and would misdirect the author. It
  names what actually blocks (your ruleset) and the misconfiguration to report.
- Status **descriptions are category-aware**: `infra_error` means Linear could not be queried,
  so the status must not read "no linked Linear issue" — a diagnosis the run never made.
- A failed **terminal status write** is exit 1 even in warn-only: soft-fail's whole point is
  that the red status lands, and a missing write leaves the previous status standing. This is
  one of the run-level exits that warn-only does *not* suppress.

## Running the tests

```bash
python3 -m unittest discover -s scripts/linear-ticket/tests -p 'test_*.py' -v
python3 -m py_compile scripts/linear-ticket/lib.py scripts/linear-ticket/validate.py
```

The hermetic suite covers the design's acceptance cases that live in pure functions
(extraction/dedup/cap, `team-keys` validation, the policy gate incl. multi-link and
state/team handling, error classification, category selection, the diagnostic-query
builder, and the reporting-mode table). The **real-Linear behaviours** — URL canonicalization and attachment timing — are
proven in the pilot, not by mocks (design §11).
