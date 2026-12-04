# `cursor-review.yml` — label-triggered multi-model code review

Read [the shared caller contract](README.md) first.

## What it does

A 3-lab × 2-review-type `cursor-agent` panel runs adversarial and edge-case
passes over the PR diff. A judge model consolidates them into **one** PR review
with per-finding severity badges. The person who applied the label gets Slack
start/complete DMs.

**Advisory by default, blocking on opt-in.** Out of the box the panel posts the
review and succeeds regardless of what it found. Passing `blocking: true` adds a
fail-closed **Blocking gate** job that goes red while the PR has unresolved,
non-outdated cursor-review finding threads: resolve every thread — or push a fix
and re-review, since a thread whose hunk changed is outdated and stops counting
— and it goes green. Blocking the merge takes **two switches**, because a
workflow cannot set branch protection: the input turns the check on, and marking
`<caller job id> / Blocking gate` (with the caller below, `review / Blocking
gate`) a required status check in your branch-protection / ruleset settings is
what makes red actually block. Until you flip the second switch the red check is
visible but advisory — a deliberate rollout state. Read [the blocking-gate
gotchas](#blocking-gate-gotchas) before requiring the check. (The gate shipped
in [#16](https://github.com/Comfy-Org/github-workflows/pull/16), was dropped by
accident in [#31](https://github.com/Comfy-Org/github-workflows/pull/31), and
was restored by BE-4691.)

Require the **Blocking gate** check and no other. Do **not** try to build a gate
by marking `… / Consolidate panel` a required check. GitHub counts a *skipped*
required check as passing, and that job is `if:`-gated on five conditions — it
skips when the trigger label is absent, when a review already exists for the
head SHA (the dedupe below), when the diff is over `diff_size_cap`, on fork PRs,
and when the panel itself is skipped. So the check goes green in exactly the
cases where no review ran, which is the opposite of a gate. The `… / Post
review` job is no better a candidate: it `needs:` Consolidate panel and runs
only when that job SUCCEEDS, so it skips in every one of those cases and in the
failure cases besides. The Blocking gate does not have this hole: with
`blocking: true` it runs on every event the caller delivers, so its verdict is
always a live query of the PR's thread state, never a skip.

**Panel integrity is its own check, and it is always on.** A reviewer cell that
never submits no longer exits green, and a run whose panel came up short, whose
findings could not be anchored, or whose review never landed publishes a red
`Panel integrity` context. It needs no input and blocks nothing by itself — see
[Panel integrity](#panel-integrity).

Prompts and scripts live in [`.github/cursor-review/`](../../.github/cursor-review)
— the single source of truth, so your repo carries only a thin caller.

## Prerequisites

| | |
|---|---|
| `secrets.CURSOR_API_KEY` | **Required.** Org-level in Comfy-Org. With `byok`, the PR author's own key instead — see [BYOK](#byok). |
| `secrets.OPENAI_API_KEY` | Optional. Only read when `openai_direct_model` is set; use a project-scoped service-account key with a spend limit. |
| `secrets.ANTHROPIC_API_KEY` | Optional. Only used when `anthropic_direct_model` or `judge_direct_model` is set; use a key scoped to its own Anthropic workspace with a spend limit, never a personal key. A key that hits that limit falls back to Cursor for the run (see `anthropic_direct_model`). |
| `secrets.SLACK_BOT_TOKEN` | Optional. Without it the review still posts; only the DMs (and the limit alert) are skipped. |
| `secrets.SLACK_ALERT_CHANNEL` | Optional. A Slack channel id (e.g. `C0123456789`; the bot needs `chat:write`, `channels:read` for a public or `groups:read` for a private channel, and must be in the channel) that gets ONE alert per Cursor usage-limit / billing event, sent with `SLACK_BOT_TOKEN` — never a DM. Deduped through your repo's Actions cache: once per repo per event under `pull_request_target`, once per PR per event under `pull_request`, and two simultaneous first runs can both alert. A `C…`/`G…` channel id only (a DM or user id is refused, and `conversations.info` must confirm it is not a multi-person DM; an unconfirmed channel gets nothing), and skipped under `byok`. Unset → the cause is written to the **Limit alert** job summary only. See [Operator alert](../../.github/cursor-review/README.md#operator-alert-one-notice-per-cursor-limit-event). |
| `vars.REVIEW_BOT_APP_ID` + `secrets.BOT_APP_PRIVATE_KEY` | Optional. Posts the review as your App instead of `github-actions[bot]`. |
| A review label | Default `cursor-review`. Create it in your repo. |

## Caller

`.github/workflows/cursor-review.yml`:

```yaml
name: Cursor Review

on:
  pull_request:
    # Label-gated mode. If you set `run_without_label: true` below, this list
    # must also carry [opened, reopened, ready_for_review, synchronize] — see
    # the gotcha at the bottom.
    types: [labeled, unlabeled]

concurrency:
  # KEEP THIS. The reusable owns a group of its own (see "The reusable owns a
  # group of its own" below), but it refines yours rather than replacing it.
  # Never name a caller group `cursor-review-reusable-*`.
  # NOTE: label.name is part of the key only because this caller is label-only.
  # Drop it if you widen `types:` — see the run_without_label gotcha.
  group: cursor-review-pr-${{ github.event.pull_request.number }}-${{ github.event.label.name }}
  cancel-in-progress: true

jobs:
  review:
    # A no-op while label-gated, but load-bearing the moment you widen `types:`
    # or set `run_without_label` — see the Dependabot gotcha.
    if: github.actor != 'dependabot[bot]'
    permissions:
      contents: read
      pull-requests: write
    uses: Comfy-Org/github-workflows/.github/workflows/cursor-review.yml@<full-commit-sha>
    with:
      workflows_ref: <same-full-commit-sha>
      bot_app_id: ${{ vars.REVIEW_BOT_APP_ID }}
    secrets:
      CURSOR_API_KEY: ${{ secrets.CURSOR_API_KEY }}
      SLACK_BOT_TOKEN: ${{ secrets.SLACK_BOT_TOKEN }}
      SLACK_ALERT_CHANNEL: ${{ secrets.SLACK_ALERT_CHANNEL }}   # optional
      BOT_APP_PRIVATE_KEY: ${{ secrets.BOT_APP_PRIVATE_KEY }}
```

Then ask a maintainer to add your repo to the `CURSOR_REVIEW_CALLERS` roster secret.

## Required permissions

```yaml
contents: read
pull-requests: write   # posting the consolidated review (and, at the round cap, the label + comment)
```

## Inputs

| Input | Default | Notes |
|---|---|---|
| `judge_model` | `claude-opus-5-5-xhigh` | Consolidates the panel into one review. |
| `panel_models` | `''` | JSON array of model ids replacing the built-in panel list (each runs both review types; preflight checks each one exists in the live catalog — existence only, not ZDR). Use for per-repo experiments such as a reasoning-tier A/B — and prefer wiring it to a **variable** rather than a literal, see [Running a model experiment](#running-a-model-experiment). |
| `openai_direct_model` | `''` | Opt-in. An OpenAI model id reviewed directly through the OpenAI API (pinned Codex CLI) as two cells — **adversarial** and **edge-case**, with the same prompts the Cursor cells use — always on GitHub-hosted `ubuntu-latest`. By default they **replace** the Cursor-hosted OpenAI (`gpt-*`) panel cells — see the next row, which also decides whether they gate. Requires `secrets.OPENAI_API_KEY` and a plain id (`[A-Za-z0-9._-]`); without either, preflight warns, the cells stay off and the panel is unchanged. |
| `openai_direct_replaces_cursor_openai` | `true` | Only with `openai_direct_model` (and its key) in effect: drop the Cursor `gpt-*` cell(s) from the panel so the OpenAI lane is reviewed once. The direct cells then **gate** exactly like the Cursor cells they replace: they count toward `Panel integrity` and the auto-approve gate (`approve_max_failed_reviewers`), a failed one turns its leg red, and the review's "did not contribute" line names it, e.g. `gpt-5.6-sol:edge-case (direct, error)`. `false` runs both, for a side-by-side comparison of the two backends; the direct cells are then **advisory** — their findings reach the judge, but they are never counted and their legs never fail the run. Preflight fails rather than leave the Cursor panel empty. |
| `anthropic_direct_model` | `''` | Opt-in. The Anthropic twin of `openai_direct_model`: an Anthropic model id (e.g. `claude-opus-5-5`) reviewed directly through the Anthropic API (pinned Claude Code CLI) as two cells — **adversarial** and **edge-case** — always on GitHub-hosted `ubuntu-latest`, by default **replacing** the Cursor `claude-*` cells. Requires `secrets.ANTHROPIC_API_KEY` and a plain id (`[A-Za-z0-9._-]`) other than `openai_direct_model`'s; without any of those, preflight warns, the cells stay off and the panel is unchanged. **A capped or unusable key falls back to Cursor for that run:** before each round the hosted `gate` job makes one 1-token Anthropic call per configured model; a usage-limit or billing refusal, a 401/403, or a 429/529/5xx still failing after retries makes preflight treat the key as absent — the Cursor `claude-*` cells and the Cursor judge run. You can tell from the run: a `::warning::` per lane on the `preflight` job naming the reason class and, for a usage limit, its reset time (never the API's raw message, which can name the organization), a `fell back to Cursor` line in its job summary, and an italic note under the posted review's header. Any other refusal (an unrecognised 4xx; a redirect, never followed) falls back too. An unknown model id (404) fails the run instead; a typo never falls back. A dash-free Claude Code alias (`opus`, `sonnet`) is not probed — the raw API does not know it — so it runs direct as before. If `panel_models` has no `claude-*` id, there is no Cursor cell to fall back to: the warning, summary and note say no Anthropic review cell ran. Unlike the OpenAI cells, the agent also reads a **read-only PR checkout** with Read, Grep and Glob only — no Bash or code-running tool — and `--restricted` confines those file tools to the checkout (`/proc` and `/sys` are also denied by explicit deny rules). **Private repos:** this panel reviews private-repo diffs and the workflow cannot check the Anthropic organization's data-retention terms, so use a key from an organization with zero data retention. Each cell also uploads a `usage-direct-<review_type>-<model>` artifact (kept 30 days) with the API's token counts for that cell, so cost can be measured without an Admin API key. |
| `anthropic_direct_effort` | `xhigh` | Reasoning effort for the direct Anthropic cells: `low`, `medium`, `high`, `xhigh` or `max`. Any other value warns and falls back to `xhigh`. |
| `anthropic_direct_replaces_cursor_anthropic` | `true` | Same semantics as `openai_direct_replaces_cursor_openai`, for the Cursor `claude-*` cells: `true` drops them and the direct Anthropic cells **gate** in their place; `false` keeps both, with the direct cells **advisory**. Each lab counts by its own flag, so OpenAI and Anthropic may be set differently. The judge (`judge_model`) is never touched. |
| `judge_direct_model` | `''` | Opt-in. An Anthropic model id (e.g. `claude-opus-5-5`) that runs the **judge** directly through the Anthropic API (the same pinned Claude Code CLI and `secrets.ANTHROPIC_API_KEY` as `anthropic_direct_model`) instead of `judge_model` through Cursor. Requires the secret and a plain id (`[A-Za-z0-9._-]`); without either, preflight warns and the Cursor judge runs — and likewise when the key is capped or unusable for the run (see `anthropic_direct_model`). Same prompt, output tool, timeout and degraded panel-union fallback as the Cursor judge; the agent reads the PR checkout with Read, Grep and Glob only — no Bash or code-running tool — confined to it by `--restricted` (`/proc` and `/sys` are also denied by explicit deny rules). It runs in its own `judge-direct` job on GitHub-hosted `ubuntu-latest` regardless of `runs_on`, so the key never reaches `consolidate`. **Private repos:** this judge reads private-repo diffs and the workflow cannot check the Anthropic organization's data-retention terms, so use a key from an organization with zero data retention. The judge also uploads a `usage-direct-judge-<model>` artifact (kept 30 days) with the API's token counts for the judge, the same record the direct cells upload. |
| `judge_direct_effort` | `xhigh` | Reasoning effort for the direct judge: `low`, `medium`, `high`, `xhigh` or `max`. Any other value warns and falls back to `xhigh`. |
| `skip_bot_branch_prefixes` | `ci/bump- chore/refresh- auto/refresh-` | Skip the panel for Bot-authored PRs on these branch prefixes (machine pin bumps / refreshes). `''` to review every bot PR. |
| `cell_timeout_minutes` | `15` | Wall-clock cap on ONE reviewer cell's agent step (`Run cursor review`, or `Run direct-API review` for a direct cell). A cell that runs out of clock exits 130 and uploads `status: error` with no findings, which fails its leg and so fails `Panel integrity` — so this is a guillotine, not a safety net. Raise it when cells are dying at the cap rather than hanging: compare how long the cells that DID submit took, and if a meaningful share finish within a few minutes of the cap you are clipping a tail, not catching hangs. It is also the budget a cell's retries share (`resource_exhausted` is retried in-step), so it bounds attempts plus backoff. Three further caps derive from this one and cannot be set separately — each cell's job cap is this + 15 (checkout, CLI install, artifacts), the judge's `Run judge` step cap is this × 2 but never below 30 (it reads every cell's findings at the same tier, and its workload scales with the panel, not this cap), and the judge's job cap is its step + 10. Bounded 10–45 (the floor leaves a late in-step retry room for a full review); preflight fails loud outside that, before any cell spends. |
| `diff_size_cap` | `5000` | Skip review above this diff size. An over-cap PR is not silent — see the gotcha below. Under `blocking: true` it is also not green: an unreviewed PR cannot pass the gate. |
| `ignore_comments` | `true` | Discount blank/comment-only lines from the size count (count-only — the panel still sees them). |
| `review_label` | `cursor-review` | The label that triggers a run. |
| `extra_generated_globs` | `**/node_modules/**`<br>`**/dist/**`<br>`**/vendor/**`<br>`**/*.generated.*`<br>`**/*.min.js`<br>`**/*.min.css` | Extra globs the shared `check-pr-size` classifier treats as generated — kept out of **both** the size-budget count and the reviewed diff. Passing your own value **replaces** the default list, so re-state the entries you still want — **copy them verbatim**, `**/…/**` and all: a pattern with no `/` matches only the *base name*, so a bare `node_modules` matches a file literally named `node_modules` and excludes nothing under the directory; and conversely a pattern that *does* contain a `/` is anchored to the whole repo-relative path unless it opens with `**/`, so `data/gen.json` matches only the root-level file and misses `packages/x/data/gen.json`. These are plain globs, **not** git pathspecs — never carry a `:!` prefix over from `diff_excludes` (see that row). `.claude` is deliberately **not** in the default: hand-authored agent instructions are prose worth reviewing. A repo whose `.claude/` tree is vendored/tool-installed output (a BMAD-method install, say) should pass the defaults above plus `**/.claude/**` — otherwise that tree now counts toward `diff_size_cap`, and a PR over the cap is skipped silently (no review comment, no Slack notice). |
| `extra_lockfiles` | `''` | Extra dependency-lockfile base names, on top of the classifier's built-ins. |
| `diff_excludes` | `''` | Pathspecs excluded from the reviewed diff **only** (not the size count) — back-compat escape hatch; prefer `extra_generated_globs`. Each entry must carry git pathspec-magic (`:!**/foo/**` or `:(exclude)**/foo/**`); the value is word-split into `git diff … -- . <entries>`, so a plain path is OR'd with `.` and excludes nothing. **Migrating:** this input used to exclude from *both* the count and the diff. If your caller lists generated paths here, move them to `extra_generated_globs` — left here they still leave the reviewed diff but are now counted, which can push the PR over `diff_size_cap`. **Strip the `:!` / `:(exclude)` prefix on the way over:** `extra_generated_globs` takes plain globs, not pathspecs, and the classifier compiles each token literally — a verbatim `:!**/vendor/**` becomes the anchored regexp `^:!(?:.*/)?vendor/.*$`, which matches no repo-relative path, so the exclusion silently vanishes from both the count and the diff (only `extra_lockfiles` validates its entries). Write `**/vendor/**`. |
| `workflows_ref` | — (**required**) | Pin to the SAME full commit SHA as `uses:`. No default on purpose. The review prompts and scripts load from this ref at run time. Each job that checks them out carries its own `Require a pinned workflows_ref` step and fails fast on an empty value **and on a value that differs from the commit `uses:` resolved to** (`job.workflow_sha`, which the runner computes from the `uses:` pin, so a caller cannot set it); a runner too old to supply `job.workflow_sha` warns and skips that comparison rather than failing. But treat the whole step as a backstop, not a guarantee: a job the label gate skips never evaluates it, and the `Prior-review ledger` job is deliberately exempt (it must never fail the run, since the review matrix `needs:` it) — it falls back instead of erroring, and downgrades the same mismatch to a `::warning::`. |
| `bot_app_id` | `''` | Post as your App. |
| `ledger_prior_review` | `true` | Give each round the prior rounds' findings + author replies, so a refuted or deferred finding is not re-litigated. |
| `run_without_label` | `false` | Run on every PR rather than waiting for the label. **Also requires widening your caller's `types:`** — see the gotcha. |
| `blocking` | `false` | Adds the fail-closed **Blocking gate** check: red while any cursor-review finding thread is unresolved and non-outdated, and red when the round that should have produced those threads did not land (including an over-cap skip). Turning red into a merge block is a second, separate switch — see [the blocking-gate gotchas](#blocking-gate-gotchas). |
| `approve_max_severity` | `''` (off) | `medium`, `low` or `nit`: after each round the bot **approves** (pinned to the reviewed commit) when every finding is at or below that severity, and **requests changes** when any is above it. See [auto-approve](#auto-approve). |
| `approve_authors` | `''` (everyone) | Per-author opt-in for auto-approve: a comma- or space-separated list of GitHub logins (case-insensitive, leading `@` ignored). A PR whose author is not listed gets auto-approve **off** — `approve_gate` is `off`, no APPROVE or REQUEST_CHANGES is posted, the decision note says *auto-approve not enabled for author `<login>`* — while the panel still reviews and posts its threads and the approver withdraws its own earlier approvals and dismisses its own REQUEST_CHANGES, since narrowing the list moves no head SHA. Empty means every author; a non-empty list that names nobody (`,`, `@`) fails closed and auto-approves no one. See [auto-approve](#auto-approve). No effect without `approve_max_severity`. |
| `approve_scope` | `delta` | What an auto-approve round after the first gates on. `delta`: a finding above `approve_max_severity` blocks only when it sits inside a hunk of the verified incremental block (the changes since the last reviewed commit), re-raises an earlier finding whose thread is still unresolved (the judge names that thread in `repeat_of`, or the finding sits on the path and line of an earlier round's thread that is still open — so a re-raise of an unanswered thread gates without a `repeat_of`), or is High/Critical anywhere in the reviewed diff. Every other finding is still posted, as a thread marked *Outside this round's changes: not blocking auto-approve*, and is never auto-resolved — it stays open for a human (and still counts for the `blocking` gate). Round 1, an incremental block that was unavailable or discarded, an empty one (a pure rebase, or no new-side hunk), one naming a path that cannot be parsed, an unknown prior-review ledger, and a list of earlier open threads that could not be read all fail closed to `full`; so does an explicitly empty value (only the input's own default picks `delta`). The decision note states the scope used, the gating vs non-gating counts, and why each gating finding gated. `full`: every finding counts wherever it sits (the behaviour before this input). The panel reviews the full diff either way. No effect without `approve_max_severity`. |
| `defer_approval` | `false` | Only for a caller that runs [cursor-approve](cursor-approve.md) after this workflow: a round that would approve still reports `approve_gate` = `pass`, but posts **no** approval and resolves no thread, and withdraws the approver's own earlier auto-approvals and requests for changes instead — so cursor-approve's decide is the only approver. Requests changes as usual. No effect without `approve_max_severity`. |
| `resolve_below_threshold_on_post` | `false` | Opt-in: after every posted round, whatever it decided (approve, request changes, no decision, or deferred), resolve the posting identity's own threads at or below `approve_max_severity` with a "not actioning" reply, instead of waiting for an approving round with nothing above the threshold open. Same per-thread rules as the approve-time sweep; nothing while `needs-human-review` / `skip-cursor-review` is on the PR. Resolves as the `bot_app_id` App first (it posted the threads), then `APPROVER_TOKEN`, then `GITHUB_TOKEN`. See [auto-approve](#auto-approve). No effect without `approve_max_severity`. |
| `approve_max_failed_reviewers` | `0` | How many panel reviewers may **error** (the cell ran but failed, timed out, or never uploaded) before auto-approve withholds its decision. `0` keeps the strict rule: any reviewer that did not complete means no decision. `N` tolerates up to N errored reviewers and names them in the decision (e.g. "approved with 1/6 reviewers errored: `<model>:edge-case`"). See [auto-approve](#auto-approve). No effect without `approve_max_severity`. |
| `rereview_command` | `''` (off) | A comment command, e.g. `/review`, that asks for ANOTHER round on the **same commit**. Empty leaves the same-commit dedupe absolute. Set the same value on [`cursor-review-auto-label.yml`](cursor-review-auto-label.md) — that half turns the comment into the label event, this half stops the dedupe from skipping the round it starts; setting only one is a silent no-op. Authorized = an `OWNER` / `MEMBER` / `COLLABORATOR` association on the comment. One request buys one round, and `max_rounds` still applies. See [below](#asking-for-another-round-on-the-same-commit). |
| `auto_retry_errored_rounds` | `false` | Re-run a round AUTOMATICALLY when it could not decide because **reviewers errored** — provider capacity, a cell timeout — rather than because of anything in the diff. The status card and the standing block say so before it happens, naming the wait. Once per PR (the existing auto-retry ceiling), and `max_rounds` still applies. A round that failed for a structural reason, or that found something above the threshold, is never re-run: the next round would hit the same wall. Needs a token that can relabel — the `bot_app_id` App token or `APPROVER_TOKEN`, not `GITHUB_TOKEN`, whose label edits fire no run. Independent of `rereview_command`: the retry posts no comment and is not authorized by one. No effect without `approve_max_severity`. See [below](#retrying-a-round-the-panel-broke). |
| `auto_retry_delay_minutes` | `0` | How long an automatic retry waits before relabelling, in minutes — provider capacity is the usual cause, and a few minutes is what makes the second attempt different from the first. `0` relabels immediately, which is what every caller had before this input. The wait happens on a runner, so it costs runner-minutes on a private repo; that is the whole cost. Clamped to `30`; anything unparsable waits not at all. No effect without `approve_max_severity`. |
| `auto_rereview_after_dismissal` | `false` | When a push dismisses the approver's approval, start the next round **automatically** after `auto_rereview_delay_minutes` — but only if the head is still the commit whose push dismissed it (so a burst of pushes costs one round, not one per push), the head has no consolidated review yet, the review label has not been applied since the approval the card reports (no round in flight), the PR is open and not a draft, it carries neither `skip-cursor-review` nor `needs-human-review`, and it is under `max_rounds`. Once per head commit, recorded on the status card, so a head that flips back is never re-run twice. With it off, the dismissal still marks the card stale (`no_decision`/`relabel`, or `capped`/`human` at the round cap) and nothing relabels. Needs `bot_app_id` or `APPROVER_TOKEN`. No effect without `approve_max_severity`, for an author `approve_authors` does not list, or under `run_without_label`, where the push already starts the round. See [cursor-approve's card contract](cursor-approve.md#a-push-that-dismisses-the-approval). |
| `auto_rereview_delay_minutes` | `10` | The debounce before `auto_rereview_after_dismissal` relabels, in minutes. A newer push during the wait means no relabel; that push's own dismissal schedules its own wait. The wait happens on a runner, inside the push's run, so a later event in the same concurrency slot cancels it: a `pull_request`/`pull_request_target` event schedules a new one, but a `pull_request_review_thread` run (resolving a thread during the wait) does not, and the card's fallback (re-run by hand) applies. Clamped to `30`; anything unparsable waits not at all. |
| `approve_only_on_push` | `false` | Re-run only the **axes** on a push after a round whose panel passed. On `synchronize`/`reopened`, when the approver's [status card](cursor-approve.md#a-push-re-checked-by-the-axes-alone) shows the last round got past its panel (its axes ran, whatever they said), the reusable runs **no panel** and sets `approve_gate` to `pass`, so the caller's existing cursor-approve jobs judge the pushed head. After `auto_rereview_delay_minutes` (a burst of pushes yields one re-check, on the head still live), and only while the PR is open, not a draft, carries the review label and neither `skip-cursor-review` nor `needs-human-review`, has no approver approval already on that head, no open review thread above `approve_max_severity` (or unbadged), no review label applied since the approver's last decision (a full round in flight), and is under `approve_only_max_runs`. No consolidated review is posted, so it never counts toward `max_rounds`. Needs `max_rounds` > 0 (an uncapped round's card names no round to count re-checks under) and never follows the **last** round of `max_rounds`, which is a human's. A panel round that does not pass leaves the lane: the next push needs a full round, as before — and so, for good, does a status card anyone but the approver identity ever edited (read from the comment's edit history: anyone with write access can edit it). When it re-checks a push, `auto_rereview_after_dismissal` does not relabel for it. Relabelling still runs a full round. Needs `APPROVER_TOKEN`, `approve_max_severity` and a `pull_request_target` caller; no effect under `run_without_label`. With `auto_rereview_after_dismissal` on too, a push on a round whose **panel** blocked (cursor-review's own decide requested changes — not an untrusted or capped round) starts a **full** round by itself through the same debounced relabel, once per head, under the same conditions and `max_rounds`. |
| `approve_only_max_runs` | `10` | Cap on `approve_only_on_push` re-checks per panel round, counted on the status card; a new panel round resets it. At the cap a push is left to a relabel (or `auto_rereview_after_dismissal`). Clamped to `50`, the heads the card's record keeps; unparsable re-checks nothing. |
| `approve_only_paths` | `''` | Opt-in, with `approve_only_on_push`: newline- or space-separated globs that bound an axes-only re-check to pushes that change nothing but these paths. Empty keeps today's behaviour — every eligible push re-checks on the axes alone. When non-empty, the `approve-only` job compares the commit the last panel round reviewed (its round sentinel, read only from reviews the panel's own posting identity left — not the status card's "Reviewed commit", which each axes-only re-check moves forward) to the new head and re-checks **only** when the head is strictly ahead of it (no force-push, no divergence) **and** every file changed since it — a rename's old and new path both — matches a glob **and** the PR's base branch is still the one that round reviewed against (the round records its base ref too). A head-to-head compare never sees the base, so a retarget since the round — base A to base B — could otherwise let a docs-only compare approve a diff against B that no panel read; a retarget, or a round from before the base was recorded, takes the full-round path. So does the base branch rewritten under the same name — the merge base the round recorded is no longer an ancestor of the live base tip, e.g. a stacked PR's lower branch rebased or force-pushed — while the base branch merely fast-forwarding on the **same** ref does not. Any non-matching file, a diverged or force-pushed head, a push that changed too many files to scope (≥ 300), or an unreadable compare or file list means no axes-only re-check, never an unscoped axes pass: the push takes the full-round path, which `auto_rereview_after_dismissal` starts by itself only for a card whose approval went stale — on a round the axes did not approve, relabel for the full round. Glob syntax is `carry_forward_regenerated_globs`' (`*`/`?` stop at a `/`, `**/` spans directories, `**` spans anything). The job summary names the changed-file count and the first path out of scope. Keep the globs to inert content: a broad `**/*.md` also matches agent instruction files (`AGENTS.md`, `CLAUDE.md`, `.cursor/rules/`), and `docs/**` matches build inputs such as `docs/conf.py`. For a docs-drift lane, use `docs/**/*.md`. No effect without `approve_only_on_push`. |
| `carry_forward_unchanged_diff` | `false` | Opt-in, for stacked PRs: when a push or a retarget would dismiss the approver's approval but the PR's **own** changes are identical to the ones a round reviewed (a rebase or re-merge onto a moved base, e.g. a lower PR of the stack changed or landed), re-approve the live head, then dismiss the old approval; the card keeps its approval and no round is scheduled. Identical is the compare API's diff from the merge base the approval recorded to the reviewed commit against the diff from the live base to the live head, file by file, context lines and hunk headings included, hunk line numbers ignored. Anything it cannot vouch for dismisses as before, and an approval that records no merge base (every one an earlier version posted, too) never carries. Only under `pull_request_target`, and only with `approve_max_severity` set and `bot_app_id` posting the rounds (with `defer_approval`, pass cursor-approve that App's `poster_login` too). See [Auto-approve](#auto-approve) for every condition and the [trust model](#trust-model) for what it trusts. |
| `carry_forward_regenerated_globs` | `''` | Opt-in, with `carry_forward_unchanged_diff`: newline- or space-separated globs naming checked-in generated files allowed to differ from what a round reviewed, when the push is nothing but merges from the base. Empty changes nothing. **Their content is not re-reviewed, so a glob must only name files a required CI check regenerates and verifies from code.** See [Auto-approve](#auto-approve) for the conditions and the glob syntax. |
| `max_rounds` | `5` | Cap on review rounds per PR (`0` → no cap). At or over it, no panel runs: the PR is labelled `needs-human-review`, one comment lists the latest round's open findings above the threshold, and the `approve_gate` output is `capped`. A round whose own decision found the PR head had moved (a newer push superseded it) does not count, at most once per reviewed commit and at most `max_rounds` times. Removing the label resets the count. See [round cap](#round-cap-and-the-approve_gate-output). |
| `runs_on` | `'"ubuntu-latest"'` | JSON-encoded `runs-on` for `diff-size`, `preflight`, the `review` panel and `consolidate` only — the jobs that hold no write credential. Every other job stays on GitHub-hosted `ubuntu-latest`. A self-hosted pool is fine only if it is one-job-per-fresh-pod, identity-free and private-network-isolated (those jobs run models with shell over PR code), on linux/x64 with bash, git, curl, jq, python3, gh, tar and GNU coreutils. Empty falls back to the default, so `${{ vars.CURSOR_REVIEW_RUNS_ON }}` is safe while the variable is unset; e.g. `'["self-hosted", "linux", "x64"]'`. |
| `approver_environment` | `''` | The caller-repo environment that holds `APPROVER_TOKEN` (as an environment secret). Declared as `environment:` on the jobs that read the token, only under `pull_request_target`, and on none that checks out PR code. With a deployment-branch policy of the base branch only, the token is unreachable from `pull_request` runs. Use with a `pull_request_target` caller — see the [trust model](#trust-model). Empty = no environment. |
| `axes_alongside_panel` | `false` | Only for a caller that runs [cursor-approve](cursor-approve.md): start its `start` phase and the **correctness** and **conformance** axes as soon as the round cap has run, beside the panel, instead of after this workflow — so an approved round no longer waits ~5 minutes for the axes after the panel. The caller keeps its decide job on `approve_gate == 'pass'` (plus the `axes_ok` term the guide gives) and gates its own start and axes on the `axes_started` output. Needs a `pull_request_target` caller, `defer_approval: true`, `approve_max_severity` and `APPROVER_TOKEN`; a round over the diff-size cap or with a failed preflight runs no axis. Every job it adds is skipped while it is `false`. See [Axes alongside the panel](cursor-approve.md#axes-alongside-the-panel). |
| `axes` | `correctness,conformance` | With `axes_alongside_panel`: the axes the status card lists. A non-empty subset of `correctness` and `conformance`, the only axes run here — anything else fails the start phase (`axes_started` `failure`). Pass the same list to your decide job. |
| `axis_prior_rounds` | `0` | With `axes_alongside_panel`: cursor-approve's `prior_rounds` (0–3) for the start phase and both axes. Pass the same value to your decide job. |
| `axis_direct_model` | `''` | With `axes_alongside_panel`: run the axes on the direct Anthropic API (needs `ANTHROPIC_API_KEY`), as the axis workflows' `axis_direct_model`. |
| `byok` | `false` | Bring-your-own-key: the caller passes the PR **author's** own Cursor key as `CURSOR_API_KEY`, and an empty one means the author has none. On a run that would start a panel, `gate` then skips it (a `::warning::` and a job-summary line) and the `byok-comment` job posts one sticky PR comment telling the author how to add a key; the round after they have one flips it to ✅. Events that start no panel (a push, a retarget, a re-trigger on an already-reviewed head) need no key. With `blocking`, a skipped round holds the Blocking gate red until a round with a key lands. See [BYOK](#byok) for the caller wiring. |
| `byok_help` | `''` | With `byok`: markdown appended to the missing-key comment — who to ask, or a link to your onboarding doc. Empty = the generic text only. |

## BYOK

Run the panel on each PR author's **own** Cursor key instead of a shared one.
The reusable never sees anyone else's key: the caller resolves the author's key
in its `secrets:` mapping, which GitHub evaluates server-side for a `uses:` job,
so only that one value reaches the reusable (and is masked there like any
passed secret). That bounds what the *reusable* holds, not who can read the
roster — see [who can read the roster](#who-can-read-the-roster) below. The
keys live in one JSON secret, login → key:

| | |
|---|---|
| `secrets.CURSOR_BYOK_KEYS` | `{"<github-login>": "<cursor-api-key>", ...}` — a JSON **object**. Malformed JSON makes `fromJSON` fail while GitHub evaluates `secrets:`, which fails the whole call (every job, the stale-approval dismissal included), so validate the value before writing it. Org-level, so adding a person needs no PR. GitHub never shows a secret again, so keep the source of truth elsewhere (e.g. a password-manager item) and re-write the whole value on each change. Logins are matched exactly as GitHub spells them. |
| `vars.CURSOR_REVIEW_BYOK` | `true` turns BYOK on. Org- or repo-level. |
| `vars.CURSOR_BYOK_ORG_KEY_AUTHORS` | Optional JSON **array** of logins that keep the shared key, e.g. `["my-app[bot]"]` for bot-authored PRs. Never a bare JSON string: `contains` on a string is a substring match, so `"bot"` would exempt every login containing it. Malformed JSON fails the call, as above. |

```yaml
    with:
      byok: ${{ vars.CURSOR_REVIEW_BYOK == 'true' }}
      byok_help: "Ask in #your-channel to get your key added."
    secrets:
      # BYOK off → the shared key. On → the shared key for an exempt author,
      # else the author's own key, EMPTY when they have none (the reusable then
      # skips the panel and comments). Each branch repeats its own guard and
      # the chain ends `|| ''`: an `a && b || c` chain falls through to `c`
      # whenever `b` is EMPTY, so without the guards an unset shared key would
      # silently hand the reusable a personal key. Do not "simplify" it.
      CURSOR_API_KEY: ${{ vars.CURSOR_REVIEW_BYOK != 'true' && secrets.CURSOR_API_KEY || vars.CURSOR_REVIEW_BYOK == 'true' && contains(fromJSON(vars.CURSOR_BYOK_ORG_KEY_AUTHORS || '[]'), github.event.pull_request.user.login) && secrets.CURSOR_API_KEY || vars.CURSOR_REVIEW_BYOK == 'true' && !contains(fromJSON(vars.CURSOR_BYOK_ORG_KEY_AUTHORS || '[]'), github.event.pull_request.user.login) && fromJSON(secrets.CURSOR_BYOK_KEYS || '{}')[github.event.pull_request.user.login] || '' }}
```

If you also call the [cursor-approve](cursor-approve.md) axis workflows
directly, pass them the **same** expression, with no `|| secrets.CURSOR_API_KEY`
fallback: under `approve_only_on_push` an axis runs on a push with no panel and
no BYOK check, so a fallback would bill the shared key for exactly the keyless
author BYOK is meant to stop. Without a key the axis fails, and a failed axis
uploads no verdict, so decide does not approve.

### Who can read the roster

The server-side mapping keeps the *reusable* to one key; it does not keep the
*caller* honest. Under `pull_request` GitHub runs
the caller from the PR's head, so a same-repo PR can rewrite its `secrets:`
mapping — or add a step or a new workflow — and dump `CURSOR_BYOK_KEYS`, every
author's key, not just its own. So:

1. Call cursor-review from **`pull_request_target`**, as in the [trust
   model](#trust-model): the caller then comes from the base branch, so a PR
   cannot change which key it is handed. Keep that caller free of any step that
   checks out or runs PR code.
2. That still does not fence the secret itself: Actions secrets have no
   branch policy for a `uses:` job (it cannot declare `environment:`), so a
   workflow pushed on any branch of a repo the secret reaches — `on: push`
   needs no PR — can read it. Grant the org secret only to repos where
   everyone with write access may be trusted with every listed key, and do not
   enable BYOK where that is not true.

What BYOK does change is whose key is exposed. The panel's agents run with
`--trust` and a shell over PR code, and their shell children inherit
`CURSOR_API_KEY`, exactly as with the shared key today — but that code is not
only the author's: a collaborator's push to their branch, base-branch content
and a label any triager can apply all reach those agents. Prompt-injected
content can therefore exfiltrate the author's key or spend on it. A spend cap
bounds the spend, not the key's account-level access, so ask people for a
**dedicated, spend-capped key** they can revoke, never their everyday one. A
fork PR still skips at the gate, before any key matters.

Never use `secrets[...]` with a computed name to look keys up instead: that
provisions the whole secrets context to the runner (zizmor
`overprovisioned-secrets`).

## Running a model experiment

**No caller change is needed.** The reusable reads the variable
`CURSOR_PANEL_MODELS` itself, so setting it is the whole operation:

```bash
# one repo
gh variable set CURSOR_PANEL_MODELS --repo <owner>/<repo> \
  --body '["gpt-5.6-sol-xhigh","claude-opus-5-5-max","kimi-k3-max"]'

# or the whole fleet at once (visibility must include private repos)
gh variable set CURSOR_PANEL_MODELS --org <org> --visibility all \
  --body '["gpt-5.6-sol-xhigh","claude-opus-5-5-max","kimi-k3-max"]'
```

These examples deliberately differ from the built-in list by exactly one axis:
the Anthropic cell at `-max` instead of the pinned `-xhigh`, so pasting one
actually runs an experiment rather than re-stating the default. Both ids are
real catalog entries. Change one axis, not two — see below.

`vars` inside a reusable workflow resolves against the **caller's** repo and
org, so an org-level value reaches every enrolled caller, and a repo-level value
of the same name wins for that repo alone. Unset at both levels, the panel runs
the built-in list — so the mechanism is inert until you use it, and `gh variable
delete` is the revert. The run log names which source is in effect on every
round, so a deletion mid-experiment is visible rather than looking like a round
that was never overridden.

The `panel_models` **input** still exists and takes precedence, for a caller
that wants to pin its own list regardless of what any variable says.

**Any override forfeits drift coverage, variable included.**
`catalog-drift.py` parses the panel pins out of the heredoc in
`cursor-review.yml`, so while `panel_models` is set the weekly check keeps
auditing the built-in list while the panel runs yours. A variable is not in the
tracked tree at all — no review, no grep, no diff. Watch the catalog yourself
for the duration of an experiment.

So treat a set variable as temporary, and once a list has proven itself, move it
into the built-in heredoc and delete the variable — that puts it back under
drift coverage for everyone.

Two further consequences of the variable being caller-side, worth knowing rather
than discovering: an **org** value retargets every enrolled caller at once, and
any caller repo's admin can set a **repo** value to narrow the panel judging
their own PRs — with no PR, no CODEOWNERS review and the run log as the only
record. That write is repo-admin, who can already swap the pin or delete the
caller outright, so it is not a new trust boundary; it is a quieter one.

Two things to get right:

**Use Cursor catalog ids, with the tier suffix.** `claude-opus-5-5-xhigh`,
not `claude-opus-5-5`. If your org keeps model slugs in variables for workflows
that call a model API directly, those are a *different namespace* — an API slug
has no tier and the preflight's live-catalog check will reject it. Keep the two
apart rather than pointing this input at them.

**Change one axis at a time.** A model version and a reasoning tier are separate
variables; moving both at once leaves the result unattributable. Note also that
tier names are not uniform across families — some ship `-thinking-*` tiers and
some do not — so the "same" tier of a newer version may not exist.

Preflight checks that every id **exists** in the live catalog and fails loud
before any cell spends, so a typo or a delisted id costs nothing but the
preflight job. It is an existence check only — it does **not** validate ZDR
eligibility. The match is on the id as a token, so an id whose catalog line
reads `NO ZDR` passes like any other; NO-ZDR detection lives only in
`catalog-drift.py`, which never sees an overridden list. On a panel that reviews
private-repo diffs, confirm ZDR against the catalog yourself before setting the
variable, and re-check it before a long-running experiment — a model can be
reclassified while your override is in force.

`judge_model` is **not** a good fit for the same treatment: its input carries a
real default, and a caller that passes an explicitly-empty value gets `''`
rather than that default — so a variable-wired caller would have to restate the
default and then drift from it. (`catalog-drift.py` also parses that default out
of the workflow.) Overriding the judge is better done with a literal, or by
changing the default in the reusable.

## Asking for another round on the same commit

A round can end with no decision for a reason that has nothing to do with the
code — most often reviewer cells erroring, which `approve_max_failed_reviewers`
counts. The fix is to run it again, and until `rereview_command` there was no
way to: the dedupe keys on the consolidated review for the current HEAD SHA,
dismissing that review is impossible (it is `COMMENTED`), and the code is fine,
so there is nothing to push.

Set the **same** command on both workflows:

```yaml
# CI - Cursor Review
jobs:
  cursor-review:
    uses: Comfy-Org/github-workflows/.github/workflows/cursor-review.yml@<sha>  # v1
    with:
      workflows_ref: <the same sha>
      rereview_command: '/review'

# CI - Cursor Review Auto-Label  — add issue_comment to its triggers
on:
  pull_request:
    types: [assigned, opened, ready_for_review]
  issue_comment:
    types: [created]
jobs:
  auto-label:
    # Widen the canonical guard: `github.event.pull_request` is null on
    # `issue_comment`, so the same-repo check alone skips every `/review`.
    # (A comment event runs in the base repo with its secrets, fork PR or not;
    # the reusable checks the commenter's association itself.)
    if: >-
      github.event_name == 'issue_comment'
      || (github.event.pull_request.head.repo.full_name == github.repository
          && github.actor != 'dependabot[bot]')
    uses: Comfy-Org/github-workflows/.github/workflows/cursor-review-auto-label.yml@<sha>  # v1
    with:
      rereview_command: '/review'
```

Then a maintainer comments `/review` and the next round runs. What that does,
precisely:

- **auto-label** removes and re-adds the review label, which raises the
  `labeled` event cursor-review triggers on. It removes first because adding a
  label that is already present raises no event at all, and after a round the
  label is always already present.
- **the gate** sees the prior review for this SHA, then looks for an authorized
  command comment **newer than that review**. One request therefore buys exactly
  one round: the round it starts posts a newer review, so the next run dedupes
  again and a `/review` from three rounds ago can never re-fire.

Details worth knowing:

- The command must be the **first token of the first line**, so `/review please
  look again` counts and `/reviewer` does not, and quoting someone else's
  `/review` further down a comment does nothing.
- Authorization is the comment's own association, the bar `pr-derisk.yml`
  applies to `/derisk`. The opted-in roster is not consulted — it governs who
  gets labelled automatically, not who may ask for a re-read.
- Comments on plain issues are ignored, and `skip-cursor-review` still wins.
- `max_rounds` still caps completed rounds, but it bounds rather than prevents
  repeat spending: each command cancels an in-flight panel through the
  `trigger` slot, and a cancelled panel posts no review, so it is never counted.
  `MEMBER` / `COLLABORATOR` also do not imply write access (a read-only
  collaborator qualifies) — the same bar, and the same trade, as `/derisk`.
- Only a newly **created** comment counts; editing or deleting an old
  `/review` does nothing.
- The value must be a single token with no whitespace (`/cursor review` can
  never match); both workflows warn if it is not.
- Nothing from the comment reaches a log: a comment body is attacker-authored
  text, and these logs may be public.

## Retrying a round the panel broke

`rereview_command` above is the hand version of this: a maintainer notices the
round failed for a reason that is not about the code, and asks for another. With
`auto_retry_errored_rounds` the workflow asks for itself.

```yaml
jobs:
  cursor-review:
    uses: Comfy-Org/github-workflows/.github/workflows/cursor-review.yml@<sha>  # v1
    with:
      workflows_ref: <the same sha>
      approve_max_severity: low       # the retry is auto-approve's decision: off without it
      bot_app_id: ${{ vars.REVIEW_BOT_APP_ID }}  # a token that can relabel (or set APPROVER_TOKEN)
      auto_retry_errored_rounds: true
      auto_retry_delay_minutes: 5
    secrets: inherit
```

What happens, in order:

1. The round ends with no decision because reviewer cells **errored** — a
   capacity error from a provider, a cell that timed out, an artifact that never
   arrived. Nothing in the diff caused it.
2. `decide` posts its standing block and status card saying the round is being
   re-run automatically, **naming when** (`at 05:42 UTC (5 min after this round ended)`,
   in UTC, with the date only across a UTC midnight). Said in
   advance on purpose: an author who reads "re-run automatically" and then sees
   nothing happen for five minutes re-runs it by hand, which is the work this
   input exists to remove.
3. The `auto-retry` job waits, then removes and re-adds the review label — the
   same relabel the maintainer would have done.
4. The gate lets that round through its same-commit dedupe, because `decide`'s
   block carries the auto-retry marker, is newer than the newest consolidated
   review for this commit, and was posted by a Bot (the App identity) or by the
   identity that applied the label (the `APPROVER_TOKEN` identity, which the
   `auto-retry` job relabels as).

### What bounds it

- **Once per PR.** The retry is counted by the marker on `decide`'s own block,
  the budget the moved-head retry (`BE-19526`) already used — so a PR gets one
  automatic retry across both causes, not one each. If the second round fails
  too, the card goes back to the hand recovery.
- **`max_rounds` still applies**, and a round on the last allowed number is not
  retried at all rather than retried into the cap.
- **Only a cause a retry can fix.** A structural failure (the findings did not
  land as threads, the reviewed diff was empty) or findings above the threshold
  are never retried: the next round would hit the same wall. That includes
  findings above the threshold from the cells that DID complete, and an open
  thread above it from an earlier round. Mixed causes follow the strictest one.
- **A token that can actually relabel.** With the `GITHUB_TOKEN` fallback the
  retry is skipped, because a label applied by `GITHUB_TOKEN` fires no workflow
  run — it would stop the round rather than restart it. Set `bot_app_id` /
  `BOT_APP_PRIVATE_KEY`, or `APPROVER_TOKEN`.
- **No block, no retry.** If the standing block does not land, nothing carries
  the marker, so nothing counts the retry — and it is skipped rather than fired
  uncounted.

### Notes

- It is **independent of `rereview_command`**: the retry posts no comment, and
  the comment path stays authorized by comment association alone. The retry's
  own signal is accepted from a Bot, or from whoever applied the label — so
  beyond the Apps installed on the repo, only someone who can already edit
  labels can use it.
- Under `APPROVER_TOKEN`, a **hand** relabel on the same commit is still
  deduped (the block's author is not the person relabelling); use
  `rereview_command` for that.
- The delay burns runner-minutes while it sleeps — the whole cost of the
  feature, and the reason the input is off by default. Clamped to 30 minutes.
- A push during the wait cancels the retry along with the rest of the run, which
  is correct: the new head starts its own round. But so does **any** event that
  lands in your concurrency group while it waits, if that group is keyed on the
  PR alone with `cancel-in-progress: true` — a label, a title edit, a thread
  event. The card has already said the round is being re-run, so if no new
  round starts, re-run it by hand; keep the delay short, or key the group so
  unrelated events do not cancel it.
- A PR closed, merged or labelled `needs-human-review` during the wait gets no
  retry: the job re-reads the PR before relabelling.

## Gotchas

**The label must be applied by a GitHub App token, not `GITHUB_TOKEN`.** Events
raised by `GITHUB_TOKEN` do not trigger workflow runs, so a label applied by
another workflow using the default token silently fails to start a review. That
is exactly what [`cursor-review-auto-label.yml`](cursor-review-auto-label.md)
exists to handle.

**A direct-API cell that fails says why in its own job log.** The direct
lanes never echo their agent's output — it carries model prose steered by the
PR — so when a cell does not submit, its **Report cell outcome** step prints an
allowlisted summary of the provider's error instead (`type`, `subtype`,
`is_error`, `code`, `param`, `status`, `message`) plus a census of the events it
got that far.

How much that names depends on the lane, because the two CLIs report failures
differently. **OpenAI/codex** puts the cause in a structured error event, so a
quota or rate-limit failure names itself — `type=insufficient_quota
code=credit_balance_exhausted` and the provider's own message.
**Anthropic/claude** reports an API-level failure as a result object whose
`subtype` reads `success` — so `is_error=true` is what tells you it failed —
and whose cause sits in `result`, the same field its review prose uses. The
CLI's own `api_error_status` and `terminal_reason` are printed beside it, and
the cause itself **is** printed, under gates: only from the top-level result
object with `is_error` true; only when the CLI marked it an API failure (a
numeric `api_error_status`, or an `API Error: <status> ` preamble); never when
it contains an Anthropic key or any slice of the step's own; and cut to 120
sanitized characters. A bad key, for example, prints
`api_error_status=401 terminal_reason=api_error` and
`result=Invalid API key ? Fix external API key`.

This is the one place a model-written field reaches the log, and it is a
knowing trade rather than an oversight. A prompt-injected agent *can* forge
the preamble, so treat it as a bounded, documented channel — ~120 sanitized
characters that cannot carry a workflow command or the API key, but can carry
other text — not a safe one. The alternative was the lane reporting
`subtype=success` and naming nothing, since the cause appears nowhere else in
the file and the file is not uploaded. A failure with neither marker prints no
cause rather than a guess, so widen the gate only against a real message.

A cell that ran but submitted nothing prints whatever error objects (and,
on the Anthropic lane, the gated cause) it recognized, plus the census; when
no error object is found, the census is all you get. Nothing else is printed
and the raw output is not uploaded, so that step is the whole diagnosis — if it is not enough, prefer widening the
allowlist to a field the CLI owns over publishing the transcript.

**Applying the label does not guarantee a run.** If the event was swallowed,
remove the label, confirm it is gone, then re-add it.

**One review per commit — re-labeling alone will not re-review.** The gate skips
the panel if a non-dismissed consolidated review already exists for the PR's HEAD
SHA, so a remove-and-re-add on unchanged content no-ops by design.

**Dismissing that review is not actually an option, despite what this page used
to say here.** The consolidated review is posted `COMMENTED`, and GitHub only
dismisses `APPROVED` and `CHANGES_REQUESTED` reviews — so the one remedy this
page prescribed could never be carried out. Set
[`rereview_command`](#asking-for-another-round-on-the-same-commit) to get a
working one; without it, the only way to re-review is to push a commit.

Pushing a commit clears the dedupe (new head SHA), but with the label-gated caller
above it does **not** by itself start a run — `types: [labeled, unlabeled]` omits
`synchronize`, so a push delivers no event at all. After pushing you still toggle
the label. Add `synchronize` to `types:` if you want every push re-reviewed (and
see the spend warning below).

**An over-cap PR gets no review, and now says so.** When the counted diff exceeds `diff_size_cap` the panel is skipped and the run still goes green — nothing about it is a failure. So the skip announces itself in three places instead: a `::warning::` annotation and a step-summary block on the *Diff size check* job (both credential-free, so they still show on Dependabot PRs, whose runs can't read Actions secrets), plus a sticky PR comment naming the counted total and the cap. Get the PR under the cap and **re-apply the label** — with the label-gated caller above a push alone starts no run — and that comment flips to ✅. The comment posts as your bot app when `bot_app_id` + `BOT_APP_PRIVATE_KEY` are set and as `github-actions[bot]` otherwise, so it works out of the box; if the write fails it degrades to the annotation and the summary and the job log says why. The comment path is best-effort throughout — it never reddens the run. Note that **fork PRs get neither half**: the gate skips a cross-repo head before the size check runs, so a fork PR is skipped for being a fork, whatever its size. **Under `blocking: true` an over-cap PR does not go green** — the Blocking gate holds it red, because diff size is author-controlled and "too big to review" is not evidence a PR is clean; see [the blocking-gate gotchas](#blocking-gate-gotchas).

**The "hunks new since round N" block is always a subset of the diff being reviewed.** From round 2 onward the panel prompt carries a second block — the hunks new since the last reviewed commit — introduced as "the subset of the diff above". It is derived from two PR patches — the diff the previous round actually reviewed, taken against the merge base *that* round recorded (see the next note), versus the reviewed diff this round is running on — each of which is a diff against a merge base and so contains only your branch's own changes, and every section it shows is copied verbatim out of the reviewed diff. It can therefore never contain a hunk your PR does not carry — in particular, merging the base branch into your branch no longer drags that branch's commits into the block (BE-15558; the old `git diff LAST_REVIEWED...HEAD` formulation did, because with a merge commit at HEAD the merge base of those two commits *is* `LAST_REVIEWED`). A pure rebase, which shifts line numbers without changing a hunk, produces no block at all rather than re-flagging the whole PR.

**A retargeted PR gets one round with no block, on purpose.** Each consolidated review that actually reviewed something now carries a hidden *round sentinel* recording the commit it reviewed and the merge base it was diffed against (a round that failed outright, or in which every reviewer errored, records none — so the round after it takes the fail-closed path below), and the next round rebuilds the "already reviewed" side against **that recorded merge base** rather than recomputing one from your PR's current base (BE-15598). It has to: change the PR's base branch — or rewrite that branch — and the recomputed merge base moves, so everything your branch inherited from the old base appears on both sides and hunks the panel has never seen are quietly subtracted as already reviewed. That loss is invisible to the subset check below, since a block that is merely too small is still a subset. So the step **fails closed** instead: when there is no usable recorded merge base — the previous round predates this change, its sentinel did not parse, or the recorded commit is unreachable or no longer an ancestor of the reviewed commit — the *Diff size check* job logs which case it hit (`No recorded merge base for round N …` / `Recorded merge base … is unreachable or not an ancestor …`) and the panel simply reviews the full diff with no prioritization block. Nothing is skipped and no finding is suppressed. Every open PR sees exactly one such round after this rolls out, because the round it is comparing against was posted before the sentinel existed; the block comes back on the round after that.

The block is verified after it is built, and **discarded whole if the check fails**. If you see `::warning::Incremental diff discarded: it was not a subset of the reviewed diff (<n> foreign file(s), <a> vs <b> lines).` on the *Diff size check* job, it means some section of the block was not carried **byte for byte** by the reviewed diff — a file it does not have, or a hunk that did not match verbatim — or the block came out longer than it, and the whole thing was thrown away: the panel reviewed the **full diff alone**, which is always correct — it just lost the hint about where to spend budget first. Nothing was skipped and no finding was suppressed. The job also reports this as its `incremental_subset` output, which is `false` only in that discard case.

**Dependabot PRs are not covered by the fork skip.** Dependabot's branches live in
the base repo, so the gate's cross-repo check treats them as ordinary PRs — but
Dependabot-triggered runs read the *Dependabot* secret store, not Actions secrets.
`CURSOR_API_KEY` therefore arrives empty and the token is read-only, so under
`run_without_label: true` (or a `synchronize` trigger) every dependency PR burns
the matrix and fails red. The caller above already carries the guard that keeps
those PRs out — keep it when you widen `types:`:

```yaml
    if: github.actor != 'dependabot[bot]'
```

**Fork PRs are skipped, deliberately.** `pull_request` withholds secrets from
fork-originated runs, so `CURSOR_API_KEY` would be empty (every panel cell
produces nothing) and `GITHUB_TOKEN` read-only (posting the review 403s). The gate
detects the cross-repo head and skips cleanly rather than burning the matrix and
failing red on every external contribution. Do not "fix" this with
`pull_request_target` — that runs privileged against untrusted head code.

**`run_without_label: true` needs a wider trigger, or it never fires.** The input
only tells the reusable's gate to accept `opened` / `reopened` /
`ready_for_review` / `synchronize`; it cannot add those events to *your* `on:`
block. A caller left on `types: [labeled, unlabeled]` therefore still runs only
when a label is toggled — ordinary PRs are silently never reviewed, with nothing
in any log to explain it. Set both together:

```yaml
on:
  pull_request:
    types: [opened, reopened, ready_for_review, synchronize, labeled, unlabeled]

concurrency:
  # KEEP THIS — it is what supersedes a running panel on push; the reusable's
  # own group only does that under `run_without_label: true` (see below). Drop
  # `label.name` from the key, and never name it `cursor-review-reusable-*`.
  group: cursor-review-pr-${{ github.event.pull_request.number }}
  cancel-in-progress: true
# ...
    with:
      run_without_label: true
```

**Drop `github.event.label.name` from the concurrency group when you widen
`types:`.** That expression is empty on `opened`/`synchronize`/`reopened`, so
label events and plain PR events resolve to *different* groups and cannot cancel
each other. A push racing a label toggle then runs two full panels
concurrently — and because the head-SHA dedupe is evaluated before either posts,
both pass it and you get two panels and two reviews. Keying on the PR number
alone keeps every trigger in one group.

Keep `labeled`/`unlabeled` in the list even in label-free mode: the label path
stays live alongside it, and it is how a re-review on an unchanged commit arrives
(see [`rereview_command`](#asking-for-another-round-on-the-same-commit); the
dedupe gotcha below explains why dismissing the review is not the answer).

**The reusable owns a group of its own — it ADDS to your caller group, it does not replace it.** `cursor-review.yml` declares a workflow-level `concurrency: cursor-review-reusable-<pr>-<slot>` with `cancel-in-progress: true`, which reaches you at your next pin bump with no caller edit and no permission change. Its slot rule: the trigger label and `skip-cursor-review` share one `trigger` slot, so **applying `skip-cursor-review` mid-panel cancels the running panel**; every other label gets its own `label-<name>` slot, so an unrelated label add never kills a running review; `pull_request_review_thread` events stay out of `trigger`, so resolving a finding thread on a blocking caller cannot cancel a panel; and under `run_without_label: true` the four plain PR actions the gate accepts (`opened` / `reopened` / `ready_for_review` / `synchronize`) join `trigger` as well, so a push supersedes a running panel and the veto label can still reach it.

What it does **not** do is make your own group redundant. Keep the caller group in every shape above, and know what each side costs:

- **Under the default `run_without_label: false`, the reusable's group does not supersede on push.** That arm of the `trigger` slot is gated on the input, so a `synchronize` event lands in `label-` while the label-triggered panel sits in `trigger`, and the push cancels nothing. `post-review`'s `!cancelled()` guard exists to stop a review pinned to a superseded head SHA and depends on that cancellation — so a widened or blocking caller that drops its PR-number-only group posts reviews against stale diffs, and under `blocking: true` gates red on threads for code that no longer exists.
- **A PR-number-only caller group is coarser than the reusable's, and that is the price of the line above.** It puts *every* event for the PR in one slot, so an unrelated label add — or, on the blocking caller, a `pull_request_review_thread: resolved` — cancels the caller run, and with it the `uses:` panel job, before the reusable's per-slot group can isolate anything. The reusable's slots only refine what your own group has not already cancelled.

**Two hard rules, both of them the ones [`pr-size`](pr-size.md) carries:**

- **Never name a caller group `cursor-review-reusable-*`.** A caller that declares the reusable's own group deadlocks its own run — the caller holds the group while its `uses:` job waits to acquire it.
- **Call cursor-review from a dedicated workflow file, not as one job of a larger `ci.yml`.** Cancellation is run-scoped, so the reusable's group cancels the whole caller *run* — including builds, tests and deploys that have nothing to do with the review. Unlike the deadlock rule this one arrives silently at your next pin bump, with no caller edit to warn you, so check it before you bump.

**`review_label` must match your label's case exactly.** The slot expression compares it with a GitHub expression `==`, which is case-**in**sensitive, while the gate's own decision is a case-**sensitive** shell comparison. A label differing from `review_label` only in case therefore reaches the shared `trigger` slot and cancels a running panel, then no-ops in the gate — a review destroyed with nothing replacing it. GitHub expressions have no case-sensitive string compare, so the caller has to get this right.

**Veto mid-flight: on a pin BELOW that change, `skip-cursor-review` does not stop a running panel.** With only a caller-level group, `labeled: skip-cursor-review` and `labeled: cursor-review` land in *different* groups (the group key carries `label.name`), so the veto starts a run that no-ops in the gate while the panel it was meant to stop keeps going — and still posts its review. Do not try to fix it caller-side by collapsing to a PR-number-only group: that does cancel on the veto, but it also puts *every* label event in one group, so adding an unrelated label kills a running review. Bump your pin past the reusable's own group instead — there is nothing to change in the caller.

**`run_without_label: true` reviews every PR.** On a busy repo that is a large
step up in spend. Start label-gated.

## Panel integrity

`<caller job id> / Panel integrity` (with the caller above, `review / Panel
integrity`) is the context that answers **"was the panel that reviewed this PR a
whole panel?"** — it is the one an automated merge gate should read for that
question, and it runs on every review, with no input to turn on. Read the
**"red, not skipped, when the decision itself failed"** and **"still skips when
no review was warranted"** bullets below before you require it: it is red when
the review ran and came up short *and* when the decision that selects a review
failed, but it is **skipped — and therefore green — on the runs that
deliberately review nothing**.

It is **advisory**: red here fails no other job, and the consolidated review
still posts. Marking it a required status check in your branch-protection /
ruleset settings is what makes red block a merge — the same two-switch shape as
the Blocking gate, and independent of it. The two answer different questions:
Panel integrity asks whether the review was *complete*, the Blocking gate asks
whether its findings were *addressed*.

Red means at least one of these, each named on its own `::error::` annotation in
the job log:

| Cause | What it means |
|---|---|
| Panel incomplete | Fewer cells submitted findings than ran. The consolidated review was adjudicated over a short panel. The individual leg checks (`adversarial (<model>)` / `edge-case (<model>)`) are red for exactly the cells that did not submit — almost always the 15-minute agent cap. |
| Panel inconsistent | A reviewer leg is red although every counted cell's findings artifact reads `ok`, or a record disagrees with the artifact name it sits under (or names no cell the panel runs). A leg reds only when its cell is not `ok`, so this means an artifact under a cell's name was uploaded by something other than that cell (a prompt-injected cell claiming another's name; the honest upload then fails) or the upload failed after the review. Auto-approve withholds (`untrusted`) and does not re-run on it. The leg check is per matrix: any other non-`ok` cell in the same matrix explains a red leg away, so it does not catch every forgery. |
| Unanchored findings | Findings the review could not anchor to a line of the reviewed diff, so they were demoted to the review **body** and have no thread. The Blocking gate cannot see them; read the body. |
| Nothing delivered | No review carrying resolvable finding threads reached the PR — a read-only token, a rejected inline payload, or a post that could not be confirmed. The findings are in the `Post review` job summary. |
| Judge degraded | The judge model never adjudicated; the review is the raw union of the cells' findings, so duplicates and false positives were not filtered out. |
| Panel never adjudicated / Post review failed | `Consolidate panel` or `Post review` did not succeed, so the values the causes above are read from are absent. Reported as its own cause rather than inferred from the empty outputs, because an absent output is not a clean one — and because `delivered=true` is written the moment the POST returns, so it can survive a `Post review` job that dies in a later step. |
| Cell counts missing | `ok_count`/`total` came back empty. Counted as an incomplete panel: unset-vs-unset compares equal, so without this the check would print "whole panel" having counted nothing. |

**Your caller job goes red with a failing leg, and that is the point.** A
reusable workflow's caller job takes the aggregate conclusion of the jobs inside
it, so a cell that did not submit now turns `review` red as well as its own leg
— on a measured ~40% of runs, because a stalled `cursor-agent` is common. That
red is the signal: it is what makes an incomplete panel visible to anything
reading `statusCheckRollup`, which is exactly what used to be impossible. Read
it as "this review is partial", not as "the review failed": the consolidated
review still posts, the Blocking gate is unaffected, and re-running the failed
legs or re-triggering the review is what clears it. If you want a *merge* gate,
require `Panel integrity` — do **not** require the caller job itself, which is
red for every unrelated infrastructure failure too.

**"Re-run failed jobs" posts a second review.** GitHub's re-run-failed-jobs
re-runs every job that *depends* on a failed one, so re-running a red leg also
re-runs `Consolidate panel` and `Post review` — while the green `Gate` is not
re-run and its cached `already_reviewed=false` is reused. `post-review.py`'s
landed-review check only fires when the POST itself *errors*, so a clean re-run
POSTs, and the PR ends up with two consolidated reviews. Prefer **re-running the
whole workflow** (which re-runs `Gate`, whose dup-check sees the review that
already landed) or re-triggering by label. Use re-run-failed-jobs when you
actually want a second, fuller review on the same commit. Both of those
alternatives, though, supersede a red `Panel integrity` with a skip — see the
supersession shape below before you reach for either to clear one.

The remaining shapes to expect before you require it:

* **A cancelled run passes only if the PR head has moved.** The job still
  runs on a cancelled run (`always()`): GitHub counts a *skipped* required
  check as passing, and a cancel is not always a supersede — a manual cancel
  from the UI, the API or `gh run cancel` has no replacement run, and a
  same-SHA replacement can decline to review (the label removed,
  `skip-cursor-review` added). So on a cancelled run it first re-reads the
  PR's live head. If a newer push moved it past the SHA this run was
  reviewing, the check passes without judging: it sits on a head nobody can
  merge, and required checks are read on the new head. If the head did **not** move, or
  cannot be read, the check fails. A decision job that **failed** or timed out
  on a run that was not cancelled still fails the check through the guard. The
  Blocking gate is separate and still goes red on cancellation.

  **That head check did not run at all until recently, so expect older runs to
  contradict this bullet.** A `cancel-in-progress` supersede cancels the queued
  *jobs* without raising the run-level cancellation `cancelled()` reads, and
  `cancelled()` was this step's only trigger — so on a supersede it skipped,
  the fail-closed guard behind it ran instead, and the run published a red
  `Panel integrity` saying the panel decision "did not complete". Measured on
  one consumer repo over its 40 most recent cancelled runs: 26 published that
  red, and the step was skipped in all 5 of those pinned to a ref that had it.
  The trigger now reads the `needs` results alongside `cancelled()`, which is
  the signal a supersede actually produces.

  **A same-SHA supersede still goes red, and that is a known gap.** Two label
  applications landing within a second of each other — which is one dispatcher
  bug away, and was how this was found — mint two runs on one SHA under a
  concurrency group keyed on PR + label; GitHub cancels the first and the
  second reviews the head properly. The head never moved, so the cancelled run
  stays red even though that SHA *was* fully reviewed. Proving the replacement
  exists means reading this repo's workflow runs, which needs `actions: read` —
  a scope the panel job does not hold and the [required
  permissions](#required-permissions) above do not grant, and a called workflow
  that requests more than its caller granted fails at startup with zero jobs.
  Closing it is therefore a caller-permission change, not a workflow fix. Until
  then: **read the newer run's `Panel integrity`, which is the one that judged
  the head**, and clear the stale red with a new commit rather than by
  re-applying the review label — callers that treat that label as one-shot
  cannot, and on a duplicate-label cancel re-applying it repeats the cause.
  Note also that branch protection reads the *latest* check run of a given
  name, so where the replacement published its own `Panel integrity` the red is
  already not the one being gated on; see the supersession bullet below.
* **Do not require a leg check instead.** A panel cell's context name carries
  the model id (`edge-case (kimi-k3-max)`), so it changes whenever the panel
  list does — and a required check whose name no longer exists blocks every PR
  in the repo. `Panel integrity` is stable by design.
* **It is red, not skipped, when the decision itself failed.** Panel integrity
  is gated on the same four conditions the panel is. Three of them read `Gate`'s
  and `Diff size check`'s job *outputs*, which are empty when those jobs
  **failed**; the fourth reads the review matrix's *result*, which is `skipped`
  whenever **any** job the matrix `needs:` did not succeed — `Preflight —
  validate model catalog` or `Prior-review ledger`. Gating on those alone would
  skip this check exactly when a dup-check API call errored, the diff could not
  be built, or a delisted model stopped the panel before a single cell started —
  and GitHub counts a skipped required check as **passing**. So a failed `Gate`,
  `Round cap`, `Diff size check`, `Preflight` **or `Prior-review ledger`** runs
  this job and fails it: an undecided run is not a clean run. (`Round cap` sits
  upstream of `Diff size check`, so a red one skips the panel just the same.) (`Prior-review ledger` is built
  never to fail — every step in it is `continue-on-error` — but a job timeout
  or a lost runner is not a step outcome. GitHub reports both as a `cancelled`
  job result while the workflow itself is still running, and "rare" is the wrong
  bar for something that would otherwise hand you a green merge gate. A
  cancelled workflow is the previous bullet, not this one.)
* **It still skips when no review was warranted, and a skip is green.** The
  deliberate no-panel branches — no trigger label, an already-reviewed commit, a
  PR that hit its `max_rounds` cap, a PR over the diff-size cap, a fork the panel
  cannot run on — are the ones where `Gate`, `Round cap` and `Diff size check`
  *succeeded* and said no panel should run.
  This check stays skipped there, and a required skipped check passes. That is
  the intended shape: it answers **"was the panel that ran whole?"**, not "was
  this PR reviewed at all?" If you need the second question gated too — most
  relevantly, if you do not want an over-cap or round-capped PR merging
  unreviewed — require the Blocking gate, which fails closed on both, and keep your own
  label policy. Do not read a skipped Panel integrity as "the panel was fine".
* **A later no-panel run on the same commit supersedes a red with a skip.**
  That is the previous bullet's sharp edge, and reaching it needs no failure at
  all. Once `Panel integrity` is red on a head SHA, **any** subsequent run on
  that same SHA which takes a deliberate no-panel branch publishes a *newer*
  `Panel integrity` check run in the `skipped` state — and branch protection
  reads the latest check run of a given name, counting a skipped one as
  passing. An unrelated label toggled, `skip-cursor-review` applied, the trigger
  label removed, or the already-reviewed re-trigger all do it — and so does
  **re-running the whole workflow**, the remediation recommended above, whose
  fresh `Gate` dup-check finds the review that already landed and reports
  `already_reviewed=true`. The panel is still short, nothing was re-reviewed,
  and the required check is green. Until this is closed (BE-15604), clear a red
  `Panel integrity` by pushing a **new commit** — a fresh SHA gets its own
  verdict — rather than by re-triggering on the reviewed one, and for a commit
  whose review came up short read the check's *run history* rather than only its
  latest conclusion.
* **It detects a cell that went missing, not a cell that lied.** "Did this cell
  submit" is the `status` field of the artifact the cell itself wrote, and that
  cell's agent runs `--trust` with shell access over attacker-authored diff
  text. A prompt-injected cell can write `{"status": "ok"}` with zero findings
  and green both its own leg and the panel count. That is a real limit, not a
  quibble: this check is an availability signal — it catches the stalls, crashes
  and caps that make up essentially all of the observed failures — and is **not**
  an attestation that six independent reviews happened. Making the count
  forgery-resistant needs the submission recorded outside the cell's own
  writable job; until then, do not treat a green `Panel integrity` as proof
  against an adversarial PR.
* **A discarded incremental block warns, it does not fail the check.** The job
  also reads `diff-size`'s `incremental_subset`, which is `false` when the
  incremental "new since the last reviewed round" block was built and then
  failed its byte-for-byte subset check against the reviewed diff. That reads
  like a scope failure and is not one: the block is **discarded whole**, so the
  panel reviews the **full reviewed diff alone** — the same input it gets on
  round 1, and on every run where no block could be built at all. Nothing is
  skipped and no finding is suppressed, so the panel is exactly as whole as any
  other run's. `Panel integrity` therefore emits a `::warning::` here and stays
  green on this signal alone; the counts are in the `Incremental diff
  discarded` warning on the *Diff size check* job. It is called out because the
  annotation is easy to misread as "the panel reviewed the wrong hunks" when it
  means "the panel lost its budget hint".

## Blocking-gate gotchas

Everything in this section applies only once you pass `blocking: true`.

**A mid-panel veto leaves the check's verdict racy.** Applying `skip-cursor-review`
while a panel is running cancels that run and starts a second one, both on the
same head SHA, and both publish a `Blocking gate` check. The cancelled run trips
the "a fresh review was triggered but did not land" guard (`post-review` is
`cancelled`) and reports **red**; the veto run has `should_run=false`, skips that
guard, falls through to the live thread query and reports **green** unless an
earlier round left unresolved threads. Which one sticks is whichever job finishes
last, and nothing orders them. Treat a red gate straight after a veto as "re-run
it", not as a finding: re-applying the trigger label, resolving the threads, or
re-running the gate job settles it. The `always()` on that job is deliberate and
is not the bug — a cancelled run that *skipped* the gate would mint a green
required check, which is the exact fail-open BE-4691 added the job to close. Which
verdict a vetoed PR *should* get is a policy question and is tracked separately;
until it is settled, do not require the check on a repo where mid-panel vetoes are
routine.

**Widen your triggers before you require the check, or pushes brick the PR.**
A required check that never *reports* on the head SHA blocks merge as
"Expected", and the label-only caller above delivers no event on push — so
after any push the PR stays blocked until someone toggles the label. The
blocking caller shape is:

```yaml
on:
  pull_request:
    types: [opened, reopened, ready_for_review, synchronize, labeled, unlabeled]
  pull_request_review_thread:
    types: [resolved, unresolved]

concurrency:
  # KEEP THIS — with `run_without_label: false` the reusable's own group does
  # not cancel a panel on push, and this gate reports on the head SHA (see
  # "The reusable owns a group of its own"); never name it
  # `cursor-review-reusable-*`. PR number only — label.name is empty on the
  # widened events, and split groups can't cancel each other (see the
  # run_without_label gotcha).
  group: cursor-review-pr-${{ github.event.pull_request.number }}
  cancel-in-progress: true
```

These extra events are cheap: unless you also set `run_without_label: true`,
the gate's trigger step says "don't review" on all of them, so the panel, the
DMs and the over-cap comment all stay skipped — the only thing that runs is the
Blocking gate itself, re-querying live thread state and reporting on the new
SHA. The `pull_request_review_thread` events are what flip the check green the
moment the last thread is resolved, with no label dance.

**The gate enforces "no unresolved findings", not "a review happened".** A PR
that never gets the trigger label has no finding threads, so its gate reports
green. If you want every PR reviewed, pair `blocking: true` with
[`cursor-review-auto-label.yml`](cursor-review-auto-label.md) or
`run_without_label: true` — the gate then binds what those trigger. Fork PRs
are the same story: they can't run the panel (see above), so they never gate
red.

**Neither the skip label nor removing the trigger label waives the gate.**
`skip-cursor-review` stops new panels from running and cancels a running one; it does not resolve the
threads an earlier panel already posted, and neither does taking the trigger
label off. Once findings exist, the ways out are resolving each thread, pushing
a fix that outdates them, or a ruleset bypass. Dismissing the review does not
clear it either — dismissal changes the review's state, not its threads'.

**Anyone with write access — including the PR author — can resolve threads.**
GitHub's thread-resolution permission is what it is: this gate guarantees every
finding was explicitly looked at and closed out, not that a second person
approved the closure. It complements a required human approval; it does not
replace one.

**The fresh-review path is fail-closed.** When a run was supposed to produce a
review and the pipeline broke, the gate refuses to pass rather than reporting
green over a review that never landed. Re-run the failed jobs or re-trigger the
review to clear it. It holds the check red on all of:

* the trigger job itself failing, so whether the PR should have been reviewed is
  unknown;
* the diff-size or post-review job failing;
* a post-review job that *succeeded* without delivering a review to the PR. A
  zero exit is not proof: post-review writes the review to the job summary
  instead when its token is read-only (403), posts a body-only "Review failed"
  review when the judge crashed, and posts a no-findings review when every panel
  cell errored. It reports which of those happened as a job output, and the gate
  requires the positive statement rather than inferring it from the exit code;
* a review that landed but whose findings all went into the review *body* with no
  inline thread (the anchors missed the reviewed diff, or GitHub rejected the
  inline payload) — findings a thread query cannot see;
* **the diff being over `diff_size_cap`.** No panel ran, so nothing was reviewed.
  Get the PR under the cap, or raise the cap on the caller;
* **a [`byok`](#byok) round skipped for a missing key.** No panel ran either.
  Add a key for the author and re-trigger the review;
* being triggered by an event with no pull request in its payload (`merge_group`,
  `push`, `workflow_dispatch`), which the gate cannot judge — use the trigger
  shape above.

Cancelling a run does not waive it either: the gate runs on cancellation too,
because GitHub counts a *skipped* required check as passing.

**Two things the gate still cannot promise.** Both are limits of what review
threads can express, not bugs, and it is worth knowing them before you require
the check:

* **It does not prove the current head SHA was reviewed.** A thread stops
  counting once its hunk changes (`isOutdated`), and with a label-gated caller a
  push runs no new panel — so a cosmetic edit to the flagged lines can outdate
  every finding and turn the check green with no re-review. Pair `blocking: true`
  with [`cursor-review-auto-label.yml`](cursor-review-auto-label.md) or
  `run_without_label: true` if you need every head SHA actually reviewed. (The
  `isOutdated` waiver is deliberate: without it, findings a fix already
  superseded would have to be resolved by hand before the check could ever go
  green.)
* **It gates the findings that got a thread, not every finding.** In a round
  where *some* findings were demoted to the review body, the gate holds red on
  the inline half and is silent about the demoted half — deliberately, since a
  body-only finding has no thread to resolve and failing on it would be a check
  nothing could ever clear. Read the review body, not just the threads. The
  fully-demoted case, where *no* finding got a thread, is caught by the
  fail-closed list above.

## Auto-approve

Opt in with `approve_max_severity` (`medium`, `low` or `nit`; anything else fails
the run). Off by default. Pass a repo variable so an admin can flip or kill it
without a PR:

```yaml
on:
  # `pull_request_target`, not `pull_request`: under `pull_request` the
  # reusable refuses to act as APPROVER_TOKEN — see the trust model below.
  pull_request_target:
    # `synchronize`, `reopened` and `edited` are REQUIRED with auto-approve:
    # they dismiss the bot's earlier approval when new commits land (`reopened`
    # carries a push made while the PR was closed) or the base is retargeted.
    types: [labeled, unlabeled, synchronize, reopened, edited]
jobs:
  cursor-review:
    uses: Comfy-Org/github-workflows/.github/workflows/cursor-review.yml@<sha>  # v1
    with:
      workflows_ref: <same-sha-as-uses>
      approve_max_severity: ${{ vars.CURSOR_APPROVE_MAX_SEVERITY }}
      # Optional: approve as a user account (see below). Store the token as an
      # ENVIRONMENT secret named exactly `APPROVER_TOKEN` in this environment
      # (deployment branches = the base branch only; see the trust model). The
      # jobs that declare the environment read that secret, not the caller's.
      approver_environment: cursor-approver
    secrets:
      CURSOR_API_KEY: ${{ secrets.CURSOR_API_KEY }}
      APPROVER_TOKEN: ${{ secrets.APPROVER_TOKEN }}
```

**Trying it on a few authors first.** `approve_authors` limits auto-approve to
the PR authors it lists (comma- or space-separated logins; empty, the default,
means everyone). Pass it from a repo variable too, e.g.
`approve_authors: ${{ vars.CURSOR_APPROVE_AUTHORS }}`. For anyone else the round
runs and posts its threads exactly as before, but no review event is submitted,
`approve_gate` reports `off`, and the step summary says *auto-approve not enabled
for author `<login>`*. It is read from the caller at the PR's head like
`approve_max_severity`, so it narrows who is approved; it is not a security
boundary (see the trust model below).

After `Post review` lands, `auto-approve.py decide` submits one of:

- **APPROVE**, pinned to the reviewed commit, when every finding is at or below
  the threshold;
- **REQUEST_CHANGES** when any finding is above it, or has an unrecognised
  severity;
- **no decision** when the round can't be trusted: the judge did not adjudicate, a
  panel reviewer did not complete (beyond what `approve_max_failed_reviewers`
  tolerates — see below), a panel cell's artifact may not be its own
  (Panel inconsistent, above), the review did not land as threads (or some
  finding reached the review body only), the head moved or the base was
  retargeted mid-run, the PR state
  could not be read, an earlier round's thread above the threshold is still
  open, or the **reviewed diff is empty** — every changed path was stripped by
  `diff_excludes` or the generated-file classifier (or the change is a pure
  rename / mode / binary change with no content hunk), so zero findings means
  nobody looked, not that the change is clean. A no-decision round also **withdraws** the bot's own earlier approvals, so
  a round-1 approval does not keep counting through a degraded re-run, and
  posts one **standing REQUEST_CHANGES** carrying the reasons verbatim and the
  next step (re-run the round by removing and re-adding the `review_label`
  label — `cursor-review` by default — or — when the cause would recur, e.g. the findings did not land as
  threads or the reviewed diff is empty — a human is needed; when the panel cells
  failed on a Cursor usage limit, billing error or auth failure, it names that
  cause and says to re-run after the reset, or once billing or the API key is
  fixed). Without it, a PR
  whose threads all get resolved would look done although nothing approved it.
  The next no-decision round replaces it (it never stacks); the next round that
  approves — or, under `defer_approval`, that passes, and cursor-approve's
  approval after it — dismisses it. A `capped` round (`needs-human-review`)
  posts none and **withdraws** any earlier one: the label hands the PR to a
  human, no round will approve it, so a human's own review decides it.
  The same holds once auto-approve stops deciding the PR for good — it is
  labelled `skip-cursor-review` or `needs-human-review`, or `approve_max_severity`
  is cleared: the **Dismiss stale auto-approval** job (below) withdraws the
  bot's standing blocks then, so none is left to dismiss by hand.

Whatever the outcome, `decide` then writes the **cursor-approve status card**
(one PR comment, edited in place each round; see
[cursor-approve.md](cursor-approve.md#the-status-card-contract)) — except for
an author `approve_authors` does not list, who gets no card. It is written as
the decide identity (`APPROVER_TOKEN`'s user when set), so pass the same
`APPROVER_TOKEN` to cursor-approve or its phases will start a second card.

Every review `decide` posts (the APPROVE, the REQUEST_CHANGES and the
standing block) carries a link to that card, so whoever opens a review can
reach the live state in one click. The link has to be in the review when it is
posted. Editing a review later would break it: an edited approval is treated as
stale, and the bot never withdraws an edited request for changes. So on a PR's
first round, before any card exists, `decide` creates one just before the
review. That card is pending ("Deciding this round", with the start phase's
`pass` / `none` pair: a round in progress, nothing to do), and the round's
card replaces it in the same step (see
[cursor-approve.md](cursor-approve.md#the-status-card-contract)).

**Tolerating an errored reviewer.** By default a single panel cell that errors
(one model having a bad minute) withholds the whole decision, and since a push
does not start a new round on a label-triggered caller, the PR then waits for a
human. `approve_max_failed_reviewers: N` lets the round be decided with up to N
cells whose status is `error`. It never tolerates more than that, and a round is
still withheld when:

- more than N reviewers errored;
- a cell has any status other than `ok` or `error` (missing, unknown), or is
  not an object at all;
- the panel metadata is missing or empty;
- a review type — `adversarial` or `edge-case` — has **no** reviewer that
  completed (checked whenever N > 0, errors or not). Some cells of one type may
  error within N, but never all of them, so nothing is approved with a whole
  pass missing.

`error` is not purely an infrastructure signal: a cell counts as `error` until
the reviewer reports finishing, so one that the PR's own content stalled or
derailed lands there too. N is therefore also how many reviewers a PR could
silence and still be decided; keep it small relative to the panel.

A decision taken over tolerated errors says so, e.g. ``Approved: every finding is
at or below `low` (approved with 1/6 reviewers errored: gpt-x:edge-case)``. The
same gate feeds `defer_approval`, so cursor-approve's axes see it too.

**Resolving the bot's own nits on approval.** A ruleset that requires every
conversation resolved would otherwise hold an approval hostage to the Low / Nit
threads it approved over. So after an APPROVE is posted **and** the post-write
re-read confirms the head and base did not move (and no `needs-human-review`
label landed), the resolving identity — the `bot_app_id` App when one is
configured, else the approver — resolves a thread when all of these hold:

1. it is unresolved;
2. its first comment was posted by the identity that posts the findings — the
   `bot_app_id` App's `<slug>[bot]`, else `github-actions[bot]` (passed in by the
   workflow, never read from the thread);
3. that comment's severity badge is at or below the threshold — unbadged
   threads are never resolved;
4. no other account has commented in it — any human reply, or another bot's,
   leaves it for a person.

Each thread is re-read just before it is touched (a reply that landed since the
snapshot leaves it for a person), then resolved with `resolveReviewThread`, then
given a reply — ``Resolved by auto-approve: Low finding, at or below the `low`
threshold, on commit abc1234.`` (hidden marker `<!-- cursor-review-auto-resolve -->`).
Resolve comes first so a failed resolve leaves no reply behind to make the
thread look human-touched on every later round.
If **any** live thread is above the threshold or unbadged, nothing is resolved,
not even the eligible ones; a REQUEST_CHANGES or "nothing" round resolves nothing.
A failure on one thread is logged and skipped: it never undoes the approval. A
round resolves at most 30 threads and stops after 3 failures in a row (a missing
permission or a rate limit); the rest wait for the next approving round. The step
summary logs the resolved / skipped-human / skipped-unbadged /
skipped-above-threshold / failed / deferred counts. Resolving a thread needs
**write access** to the repo. This workflow's approve-time sweep (in `Auto-approve
decision`) and `resolve_below_threshold_on_post` resolve (and reply) as the
`bot_app_id` App first — it posted the threads — then `APPROVER_TOKEN`, then
`GITHUB_TOKEN`; the approval itself is still posted as `APPROVER_TOKEN`. The App
comes first because an approver PAT can approve yet be refused
`resolveReviewThread` ("Resource not accessible by personal access token").
Under `defer_approval`, this workflow's decide resolves nothing and the sweep is
[cursor-approve](cursor-approve.md)'s, which has no App token and still resolves
as `APPROVER_TOKEN` — pair it with `resolve_below_threshold_on_post` if that
token cannot resolve. A thread that carries an earlier auto-resolve reply and was
unresolved since is left for a person. Without write access the approval still
lands and each resolve logs a warning. Withdrawing an approval later does not unresolve anything.

**Resolving them as soon as they are posted (`resolve_below_threshold_on_post`).**
The rule above leaves a Low / Nit open on any round that does not approve — a
round with one Medium and three Lows leaves all four for the author (or an
agent) to answer, and a reply in a Low then stops the later approval from ever
resolving it. With `resolve_below_threshold_on_post: true` the **Resolve
below-threshold threads** step runs after every posted round (after `Auto-approve
decision`, whatever it decided, including `defer_approval` rounds) and resolves
the eligible threads right away, replying ``Not actioning: Low finding, at or
below this repo's `medium` blocking threshold …`` with the same
`<!-- cursor-review-auto-resolve -->` marker, so the ledger treats it exactly
like the approve-time reply. Rules 1–4 above still apply per thread, and a
thread a delta round marked non-gating is still left open; what is dropped is
only the all-or-nothing condition and the wait for an APPROVE. Nothing is
resolved while the PR carries `needs-human-review` or `skip-cursor-review`, or
when its labels cannot be read. The finding is still posted, so anyone who wants
it actioned can unresolve it or reply. Same write-access requirement, same caps.

**On the blocking caller, give thread events their own concurrency slot.** A
resolve made with `APPROVER_TOKEN` or the bot App's token (not `GITHUB_TOKEN`)
fires `pull_request_review_thread: resolved`, and under the PR-number-only group
shown above that new run cancels the very run doing the resolving — mid-loop.
Key thread events apart:

```yaml
concurrency:
  group: cursor-review-pr-${{ github.event.pull_request.number }}${{ github.event_name == 'pull_request_review_thread' && format('-thread-{0}', github.run_id) || '' }}
  cancel-in-progress: true
```

Those runs only re-run the Blocking gate against live thread state, so letting
them overlap costs nothing.

How later rounds see such a thread: the blocking gate counts it as resolved, and
the prior-review ledger carries it with `resolved=true` plus the auto-resolve
reply. The ledger never counts that reply as an *answer*, even when the approver
is an OWNER / MEMBER / COLLABORATOR account: it gives no technical reason, so it
neither lets the judge drop the finding nor spends a `repeat_of` slot. In effect
a finding at or below the threshold is treated as addressed, which is the point
of the threshold.

The decision step is `continue-on-error`: a refused approval shows as a red
step with an `::error::`, not as a failed `Post review` job (which the blocking
gate would read as "the review did not land").

The **Dismiss stale auto-approval** job withdraws the bot's own marked
**approvals** when what was reviewed changes. It runs on every event of an open
PR and reads the PR's **live** head and base, not the event, so whichever event
runs next redoes a dismissal that a cancelled run left undone:

- an approval not on the current head — a push (`synchronize`, or `reopened` for
  a push made while the PR was closed);
- an approval recorded against a base other than the current one — a retarget
  (`edited`). The head did not move but the diff did, so the on-head approval
  goes too. Each approval records the base it was reviewed against; one posted
  before that record is reached only by the retarget's own `edited` run;
- the PR carries `skip-cursor-review` — every marked approval, same head or not;
  re-apply the trigger label after removing the veto to earn a fresh one.

If a stale marked approval belongs to a login this run cannot act as — the
approver identity changed, or the approver's secrets are not available to the
run (`APPROVER_TOKEN` / `BOT_APP_PRIVATE_KEY` on a Dependabot PR) — the job goes
**red** rather than passing unchecked; dismiss it by hand.

A request-changes is left in place on a push — a push does not start a new panel
under the label-triggered caller, so only the next round (re-apply the label)
supersedes it. The job withdraws the bot's own marked, unedited request-changes
only once no round is coming to: the PR carries `skip-cursor-review` or
`needs-human-review` (either label also withdraws every one of the bot's
approvals, and is re-read after the reviews are listed), or
`approve_max_severity` is empty (then only once none of the bot's approvals
still stands, which the newer request-changes is outranking). A human's
request-changes, and a bot review someone edited, are never touched; a failed
withdrawal turns the job red.

**The dismissal is not gated on `approve_max_severity`.** Unsetting the variable
is the kill switch for *new* approvals; the next push still withdraws any
approval already on a PR, and the next event of any kind withdraws its standing
request-changes. On a repo that never approved, the job lists the
reviews, finds none of its own, and does nothing. It does key on the approver
identity, though: change `APPROVER_TOKEN` / `bot_app_id` while approvals are
live and the old identity's approvals can no longer be dismissed — the job goes
red on the next stale one until you dismiss it by hand.

**Keeping an approval when only the base moved (`carry_forward_unchanged_diff`).**
On a stack, a change to a lower PR reaches every PR above it as a re-merge or a
rebase, and a partial merge retargets and rebases the rest. Each moves the head
or the base, so the job above withdraws approvals whose PR's own changes are
unchanged, and each costs a full round. With `carry_forward_unchanged_diff:
true` the job first compares, through the compare API, what the approving round
reviewed (the merge base the approval recorded → the reviewed commit) with what
the PR changes now (the live base → the live head). When the two are identical
file by file — names, statuses and patches, context lines and hunk headings
included, hunk line numbers ignored (but not the distance between a file's
hunks) — it posts a new approval on the live head and then dismisses the old
one ("Carried forward to …"). The new approval records the commit and merge
base the round reviewed, so a chain of base-only pushes keeps comparing against
what a round actually read. The card keeps its approval, and no round is
scheduled, while that approval stands.

An approval records that merge base when it is posted — by `decide`, or with
`defer_approval` by cursor-approve's decide phase — and only when two answers
agree: GitHub's (the compare API's merge base of the live base and the approved
commit) and the round's own (the sentinel in the posting identity's latest
consolidated review of that commit, unedited and with no newer edited review by
that identity; cursor-approve finds it through `poster_login`). Without a
`bot_app_id` App posting the rounds there is no such review, so nothing is
recorded. An approval that records no merge base — every one an earlier version
posted, too — never carries; it is dismissed as before. A stacked child
retargeted onto `main` while its parent is still unmerged has the parent's
changes in its own diff, so its approval is dismissed.

It carries only the approver's **latest** verdict, so a newer request for
changes is never overruled, and nothing while an approval of its own already
stands on the head. It dismisses as before on anything it cannot vouch for:
300 or more changed files (the compare API's cap), a file with no or an empty
patch (binary, or too large to return; a pure rename is fine), an empty diff,
any read error, an edited approval, an approval that records no merge base, a
recorded merge base the compare API does not show as an ancestor of the
reviewed commit, an `approve_max_severity` stricter than the one the approval
records it was granted under (every carry copies that forward), a draft or
closed PR, `skip-cursor-review` or `needs-human-review`, an author
`approve_authors` does not list, an empty `approve_max_severity`, approvals
posted as `github-actions[bot]` (set `bot_app_id`), or any event other than
`pull_request_target`. After posting, it re-reads the PR and its
reviews and withdraws the new approval if the head, base, labels or state moved,
the approval it carries was dismissed or edited, or a request for changes landed
meanwhile; a withdrawal that fails turns the
job red. If the post itself fails, the old approval is dismissed as before, and
since a timed-out post may still have landed, it re-lists the reviews and
withdraws any carried approval of the live head it finds (red if it cannot). The
compare reads use the job's own token (`contents: read`), not the approver's. An
approval GitHub already dismissed (a ruleset with `dismiss_stale_reviews_on_push`
can, on the push itself) is never carried.

What it does not see: file modes (the compare API reports none, so a `+x`
riding on an otherwise identical file carries), and what the PR sits on — it
compares the PR's own changes, so a base that lost code they rely on (a lower
PR closed unmerged and this one rebased onto the trunk) still carries. And it
only carries an approval that is still APPROVED: after a lower PR lands by
squash or rebase merge, a run that reads the PR after GitHub's auto-retarget but
before the rebase finds this branch still holding that PR's original commits,
so the diff differs and the approval is dismissed; the rebase push that follows
has nothing left to carry. A run that reads the PR once both have landed
carries it, and a merge-commit merge keeps those commits in the base and
carries.

**Keeping it across a regenerated artifact (`carry_forward_regenerated_globs`).**
When a PR rewrites a checked-in generated file that the base also regenerates,
its lines in that file differ after every merge from the base, so the identity
check above correctly dismisses, though nothing hand-written changed. List such files here and, when the PR's own diff differs, the approval
still carries if all of this holds, on top of every condition above:

- every commit the PR gained since the reviewed commit is a merge with a parent
  on the live base, read from the compare of the live base with the live head —
  an ordinary commit, a merge of another branch, a retarget with no new commit,
  a reviewed commit the head no longer contains (a rebase), or more commits than
  the API returns (250) dismisses;
- the set of changed files (name, previous name, status) is the same, so a merge
  that adds or drops a file, artifact or not, dismisses;
- every file whose patch differs matches a glob, and every other file's patch is
  identical. A matching file must still have a patch: one too large for the
  compare API to return dismisses.

Each glob matches the whole repo-relative path, so a bare `gen.json` means the
file at the root only: `*` and `?` stop at a `/`, `**/` spans directories, `**`
spans anything, and everything else is literal. This differs from
`extra_generated_globs`, where a bare name matches any directory. A path holding
anything but letters, digits and `._/@+-` never matches, since its name goes in
the review body. The carried approval and the log name the files that differed.

**Widened callers: keep `edited` from cancelling a panel.** The label-only
caller above keys its group on `github.event.label.name`, so `edited` never
shares a group with the labelled run. If you dropped the label from the group
(the `run_without_label` / blocking shape), a title edit now cancels a running
panel. Give `edited` its own group:

```yaml
concurrency:
  group: cursor-review-pr-${{ github.event.pull_request.number }}${{ github.event.action == 'edited' && '-edited' || '' }}
  cancel-in-progress: true
```

**Known residual: the caller can drop the trigger.** Under `pull_request`
GitHub runs the caller workflow from the PR's head, so a commit can remove
`synchronize` (or the whole caller) and no dismissal runs for it. Under
`pull_request_target` the caller comes from the BASE branch, so a PR cannot
drop its own dismissal — another reason to use the shape in the trust model below.

**An approver's `APPROVED` review satisfies `detect-unreviewed-merge`.** That
includes the account this lane approves as. List that login in
`ignore-approvers` only when the approval must not count; a caller that
already lists it keeps dropping the review until the login is removed. See
[`detect-unreviewed-merge.md`](detect-unreviewed-merge.md#automated-approvers-ignore-approvers).

### Trust model

Read this before letting the approval count. Call cursor-review (and
cursor-approve) from **`pull_request_target`** and pass
**`approver_environment`**:

1. Create a caller-repo environment (e.g. `cursor-approver`) whose
   deployment-branch policy is the base branch only, and store
   `APPROVER_TOKEN` there as an **environment** secret — delete the repo-level
   secret. Only the jobs that read it (`post-review`, `dismiss-stale-approval`,
   `auto-retry`, `auto-rereview`, `approve-only`, cursor-approve's `approve`) declare that environment, and
   only on `pull_request_target` runs; no job that checks out PR code does.
2. **Public repositories:** check the repo's Actions policy insights first.
   GitHub's default event policy blocks `pull_request_target` in public
   repositories; it runs in evaluate mode today and is enforced for affected
   repositories from November 2, 2026, so configure an Actions event policy
   that allows it before switching.
3. Switch the caller's `pull_request:` trigger to `pull_request_target:` (same
   `types:`) and set `approver_environment: cursor-approver`. Every PR checkout
   pins the PR head SHA, so the panel browses the same tree whose diff it
   reviews (not the base branch, `pull_request_target`'s default).

Why: under `pull_request` GitHub runs the caller workflow from the PR's head,
so any same-repo PR can rewrite it — or add a new workflow — to read
`APPROVER_TOKEN`, or add `approve_max_severity` in the very commit it wants
approved. Under `pull_request_target` the caller comes from the base branch, and
the base-branch-only environment keeps the token out of every `pull_request`
run. With `APPROVER_TOKEN` set, the token steps enforce this: on any event
other than `pull_request_target` (`pull_request`, but also
`pull_request_review_thread`, whose caller likewise comes from the PR) they
print an `::error::` and **approve nothing**. They keep the token's identity
only to withdraw its own earlier approvals and post requests for changes, so
no approval it already posted is stranded. `auto-retry` drops to the fallback
identity; cursor-approve posts no card. Under `pull_request_target` with no
`approver_environment` they warn. Neither turns the posting job red.

**Thread resolution does not approve in this shape.** A
`pull_request_review_thread` run gets no environment (its ref,
`refs/pull/<n>/merge`, would fail the deployment-branch policy), so it posts no
approval, under any identity. The blocking caller still re-checks threads on
resolution, but the approval waits for the next `pull_request_target` event (a
push, or re-applying the review label).

- **Forks.** The `gate` job still skips cross-repo heads. Under
  `pull_request_target` a fork run DOES get secrets, so that skip is
  load-bearing: never remove it or widen it.
- **Dependabot.** `pull_request_target` runs triggered by Dependabot get the
  repo's real secrets (not Dependabot's), so `gate` skips the panel on a
  Dependabot-authored PR under `pull_request_target`. Skipping the job in the
  caller with `if: github.actor != 'dependabot[bot]'` also saves the run.
- **Actions cache scope.** Under `pull_request_target` every job runs in the
  base branch's context, including the `review`, `judge-direct` and
  `consolidate` jobs that run `--trust` agents over PR text. A cache entry such
  a job could write lands in the base branch's cache scope, which
  default-branch workflows (releases, deploys) restore. Under `pull_request` it
  stayed in `refs/pull/<n>/merge`. Do not restore caches in trusted base-branch
  workflows without verifying their contents if this matters to you.
- **Prompt injection still applies.** Every signal `decide` gates on — the
  findings, the panel's status, the judge's status — is model output over the
  PR's own diff. A diff written to steer the panel can produce a clean round,
  and that round approves. No check computed outside those jobs can tell a
  genuinely clean diff from a convincing one.

- **`carry_forward_unchanged_diff` approves without a round, on nothing the
  approval it replaces did not already rest on.** It trusts records the
  approver identity signed and diffs GitHub computes, and no record the bot
  identity posts. The baseline is the merge base the approval itself recorded,
  or the commit and merge base a carried approval copied forward, read from the
  approval's leading marker lines only; every diff is the compare API's, which
  must also show that baseline as an ancestor of the reviewed commit. The round
  sentinel in the posting identity's consolidated review only ever vetoes: the
  merge base is recorded at approval time only when the sentinel names the
  commit the compare API computes, never the sentinel's own value. So a
  sentinel forged with a minted `bot_app_id` token — any `pull_request`
  workflow a PR adds can mint one while `BOT_APP_PRIVATE_KEY` is a repo secret
  — can at most keep an approval from carrying. It never carries an approval
  by `github-actions[bot]`, and like every approval it posts only under
  `pull_request_target`.

- **`carry_forward_regenerated_globs` approves content no round read.** A merge
  can put anything in a file a glob names, by hand as easily as by regenerating
  it, and the carry cannot tell which. So a glob must only name files a
  **required** CI check regenerates from code and fails on any difference; then
  that check, not the approval, vouches for the content. Without one, a glob is a
  path into the repo that needs push access and no review. Set the input in the
  caller, on the base branch: a value a PR could influence defeats this.

So even in this shape the approval is no stronger than **push access** to the
repo. Do not let it be the only review that satisfies a ruleset for code that
needs a human's eyes — think twice before giving it an `APPROVER_TOKEN` that is
a code owner.

**Who approves.** `APPROVER_TOKEN` if set, else the `bot_app_id` App, else
`github-actions[bot]`. A GitHub App cannot be a CODE OWNER, so on a ruleset with
`require_code_owner_review` an App's approval is posted but does not count — use
`APPROVER_TOKEN` from a user account that is a code owner there. GitHub refuses
an approval of the approver's own PR; that is logged and skipped, not failed.

- **`github-actions[bot]` fallback** (no `APPROVER_TOKEN`, no `bot_app_id`) can
  approve only when the repo or org setting *Allow GitHub Actions to create and
  approve pull requests* is on. It is off by default; with it off the approve
  step goes red (the job does not).
- **Dismissal permission.** Where branch protection restricts who may dismiss
  reviews, add the approver identity to the allowed dismissers. Otherwise the
  dismiss job goes red and the stale review stays — `pull-requests: write` alone
  is not enough.

## Round cap and the `approve_gate` output

**`max_rounds`** (default `5`, `0` disables) stops a PR from cycling through
review rounds forever. Before the panel starts, the checkout-free **Round cap**
job counts the consolidated reviews (`## 🔍 Cursor Review — Consolidated panel`)
the posting identity — the `bot_app_id` App, else `github-actions[bot]` — has
already left on the PR. Reviews by anyone else carrying the same heading are not
counted, and neither are rounds that reviewed nothing (a "Review failed" error
review, or one where every panel cell failed). Nor is a round a newer push
superseded: one whose own auto-approve decision (the first unedited one that
same identity posted for the round's commit, before any later round on that
commit) reports that the PR head moved while the review ran. The round's commit
is the one its round sentinel records, not the review's `commit_id`, which
GitHub can move forward. At most one round per reviewed commit is excused, and
at most `max_rounds` in all, so a PR runs at most twice the cap's panels. Still
counted: a round decided by a separate `APPROVER_TOKEN` identity (not read), a
round with no decision, and one whose head moved during the decision's own post
(that follow-up is worded differently). At or over the cap it:

- runs **no panel** (`Diff size check`, and everything after it, is skipped);
- adds the `needs-human-review` label, creating it if the repo lacks it.
  Creating a repo label needs `issues: write`, which the caller's
  `pull-requests: write` does not grant, so **create `needs-human-review` once
  by hand** unless the `bot_app_id` App has Issues write. If the label cannot be
  applied, the cap fails open for that run (the panel runs) with a warning,
  rather than capping a PR it gave no way to reset;
- posts **one** comment listing the latest round's open findings above
  `approve_max_severity` (every open finding when that is empty). A hidden
  `<!-- cursor-review-round-cap -->` marker keeps a re-trigger from posting it
  again for the same cap;
- sets `approve_gate` to `capped`.

While the label is on, auto-approve never approves the PR. **Removing the label
resets the cap**: only rounds after its most recent removal (read from the issue
timeline) count, so a human who has looked at the PR can hand it back to the bot
for another `max_rounds` rounds. A count that cannot be read fails open — the
panel runs, as it did before the cap existed. Under `blocking: true` a capped
head holds **Blocking gate** red, the same as an over-cap diff: no panel looked
at it. With `max_rounds` above 0 the gate reads the live label on every event,
so resolving the old threads cannot turn it green while `needs-human-review` is
on the PR — whoever applied it.

**`approve_gate`** is a workflow-level output for a downstream job that should
run only after a round passed the severity gate:

```yaml
jobs:
  cursor-review:
    uses: Comfy-Org/github-workflows/.github/workflows/cursor-review.yml@<sha>  # v1
    with: { workflows_ref: <same-sha-as-uses>, approve_max_severity: low }
    secrets: { CURSOR_API_KEY: "${{ secrets.CURSOR_API_KEY }}" }
  next:
    needs: cursor-review
    # `!cancelled()`: an errored panel cell turns the called job red even when
    # `approve_max_failed_reviewers` tolerates it, and a bare `if:` is then
    # skipped by GitHub's default `needs:` rule.
    if: ${{ !cancelled() && needs.cursor-review.outputs.approve_gate == 'pass' }}
```

| Value | Meaning |
|---|---|
| `pass` | The auto-approve decision was APPROVE (posted, unless `defer_approval` left it to cursor-approve). |
| `fail` | REQUEST_CHANGES, or an earlier round's open thread above the threshold withheld approval. |
| `untrusted` | The judge was degraded, a panel cell failed (beyond what `approve_max_failed_reviewers` tolerates), a reviewer leg failed although every panel cell reports `ok` (a cell's artifact may not be its own — see Panel integrity), the review was not delivered, or the head moved — and also any run that delivered no round at all (an unrelated event, an already-reviewed head, an over-cap diff). |
| `capped` | The round cap was hit by this run, or the PR carries `needs-human-review` (while `max_rounds` or `approve_max_severity` is set). Wins over `off`. |
| `off` | `approve_max_severity` is empty, or `approve_authors` does not list the PR's author (and the cap was not hit). |

Two more outputs carry the count, for a "round R of M" display:

| Output | Value |
|---|---|
| `round` | The 1-based number of the round this run delivered, counted the way the cap counts (the posting identity's consolidated reviews since `needs-human-review` was last removed; a round that reviewed nothing, or whose decision found the head had moved, is not counted). It is computed before the round runs, so a round its own decision later excuses still reports its number, and the next counted round reports the same number again. If this run hit the cap, it is the number of the last round. It is **empty** when the run delivered no round, the count could not be read, or `max_rounds` is `0`, because nothing is counted then. |
| `max_rounds` | The effective cap: the `max_rounds` input as applied, or `0` for no cap. A value the cap step rejects as not a whole number reports `0`, because it is not applied. |

Three more, for [cursor-approve](cursor-approve.md) (`defer_approval: true`, and `axes_alongside_panel`):

| Output | Value |
|---|---|
| `approve_scope_effective` | The scope this run's auto-approve decision actually gated under: `delta` only when `approve_scope` is `delta` and the round did not fail closed to `full` (round 1, an unavailable, discarded or empty incremental block, an unparseable path, an unknown ledger, an unreadable list of earlier open threads); `full` otherwise, including when no decision ran or the round withdrew it (`untrusted`/`capped`). Pass it as cursor-approve's `approve_scope`, so its deferred approval auto-resolves threads under the same non-gating rule this round's decide used. |
| `axes_started` | With `axes_alongside_panel`: the result of the job that ran cursor-approve's start phase inside this run — `success` (the axes ran here; skip your own start and axes, keep your decide), `failure`, `cancelled`, or `skipped` (off, or not eligible this run: run your own start and axes as before). See [Axes alongside the panel](cursor-approve.md#axes-alongside-the-panel). |
| `axes_ok` | With `axes_alongside_panel`: `true` when every axis job started in this run succeeded (an axis not listed in `axes` counts as fine), else `false`. When `axes_started` is `success`, your decide must run only on `true`: a failed axis job may mean its genuine verdict lost the run-global artifact name to a forgery. See [Axes alongside the panel](cursor-approve.md#axes-alongside-the-panel). |
