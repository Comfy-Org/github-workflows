# Cursor Review — multi-model PR review panel

Label-triggered code review that runs a **panel of frontier models from three
labs**, has each one review your PR from two angles, then has a single judge
model consolidate everything into **one** PR review with per-finding severity
badges.

The idea: no single model catches everything, and any one model produces noise.
Running several in parallel and adjudicating their findings gets you broader
coverage with less noise than trusting one model — and it surfaces the findings
the labs *agree* on.

This directory holds the prompts and scripts that drive that review. They are
the **single source of truth**: the reusable workflow
([`.github/workflows/cursor-review.yml`](../workflows/cursor-review.yml)) checks
this directory out at run time, so consumer repos carry only a thin caller and
never a copy of the review logic. Nothing here to keep in sync downstream.

## How it works

```
PR gets the `cursor-review` label
        │
        ▼
   ┌─────────┐   skip if: `skip-cursor-review` present,
   │  Gate   │   PR over the diff-size cap, or this exact
   └────┬────┘   commit was already reviewed (idempotent)
        │ should_run
        ▼
   ┌──────────────────── Panel (6 cells, in parallel) ────────────────────┐
   │                                                                       │
   │            adversarial (security/abuse)   edge-case (correctness)     │
   │   OpenAI          ▢                              ▢                    │
   │   Anthropic       ▢                              ▢                    │
   │   Moonshot        ▢                              ▢                    │
   │                                                                       │
   │   each cell: cursor-agent records findings through a stdio MCP tool   │
   └───────────────────────────────┬───────────────────────────────────────┘
                                    │ 6 findings artifacts
                                    ▼
                            ┌───────────────┐   prompt-judge.md: drop dupes,
                            │  Judge model  │   false positives, and noise;
                            └───────┬───────┘   keep the actionable findings
                                    │ consolidated findings
                                    ▼
                            ┌───────────────┐   post-review.py: ONE PR review,
                            │  Post review  │   line-anchored inline comments,
                            └───────────────┘   severity badges + panel summary
```

Slack start/complete DMs to the triggerer are sent alongside (optional —
skipped if no Slack token is configured). A skip for the diff-size cap is
announced on the PR rather than passing for a clean review — see [Over the
diff-size cap](#over-the-diff-size-cap). With `blocking: true` a final
**Blocking gate** job follows Post review and fails while any posted finding
thread is unresolved — see
[Optional: make the review blocking](#optional-make-the-review-blocking).

A **Panel integrity** job follows Post review on every run, with no input to
turn it on, and is the check-run an automated merge gate should read for *"was
the panel whole?"* — it reports on every run where a panel was meant to happen,
including the ones where deciding that failed, and stays skipped (so, for a
required check, green) on the ones that deliberately review nothing. See
[Panel integrity](#panel-integrity).

The jobs, in the order they report:

| Job / check run | Runs when | Red means |
|---|---|---|
| `Gate` | always | The trigger decision itself failed (a label read or the dedupe API call), so whether the PR should be reviewed is unknown. |
| `Prior-review ledger` | reviewing | Designed never to fail the run: the review matrix `needs:` it, so it degrades to an empty ledger rather than erroring. Rare is not never — if it does go red (a job timeout or a lost runner, both a `cancelled` job result while the run is still going), the matrix skips and `Panel integrity` reports that rather than passing. A run that was itself cancelled is not judged: `Panel integrity` concludes `cancelled` (grey, not a passing required check), never red. |
| `Diff size check` | reviewing | The `BASE...HEAD` diff could not be built at all. An over-cap PR is not a failure — it is a skip plus a PR comment. |
| `Preflight — validate model catalog` | reviewing | A pinned panel model is delisted. The panel is skipped rather than quietly running a lab short. |
| `<review type> (<model>)` — one per cell | reviewing | **That cell did not submit a review.** Its artifact is still uploaded and the panel still consolidates; the leg is red so the gap reaches `statusCheckRollup`. Never require one of these: the context name carries the model id and changes whenever the panel list does. |
| `Consolidate panel` | reviewing | The judge job failed outright (a hung judge is absorbed and falls back to the panel union instead). |
| `Post review` | Consolidate panel succeeded | The POST failed, or succeeded without the run being able to confirm it. The findings are written to the job summary in that case — see [Delivery, the body-only fallback, and a throttled POST](#delivery-the-body-only-fallback-and-a-throttled-post). |
| `Panel integrity` | reviewing, **or** the decision to review failed | The panel was short, findings went unanchored, nothing was delivered, the judge never adjudicated — or `Gate`/`Round cap`/`Diff size check`/`Preflight`/`Prior-review ledger` failed, leaving whether the PR was reviewed unknown. Skipped, not green-by-verdict, when no review was warranted (including a head stopped by the `max_rounds` cap). On a cancelled run it is not judged and concludes `cancelled` — grey, never red, and never a passing required check. Advisory unless a caller marks it required. |
| `Blocking gate` | `blocking: true` | Unresolved, non-outdated finding threads — or a round that should have produced them and did not. Opt-in. |

**Post review is its own job, and that is a security boundary.** No job both
checks out PR code and holds a write-scoped credential. Every job that checks out
PR code and runs `cursor-agent` over it — every panel cell and the judge's
`Consolidate panel` — holds `contents: read` and nothing else. They hand their
result to `Post review` as an artifact; that job checks out no PR code, loads
only this directory's scripts from the pinned `workflows_ref`, and carries
`pull-requests: write` plus the review bot's App-key mint (as does the
over-the-cap comment job, which likewise checks out nothing).
The panel and the judge run `--print --trust` with no `--sandbox`, and
print mode can use write and shell tools — so a model steered by a malicious diff
could rewrite the assets checkout or a downloaded action *inside its own job*. On
a fresh runner with a fresh pinned checkout there is nothing tampered left for the
minted token to meet. `tests/test_workflow_job_isolation.py` pins the property, and
[`pr-size.yml`](../workflows/pr-size.yml) uses the identical split for its comment job.

### Panel integrity

`Panel integrity` exists because none of the facts above used to reach a
check-run *conclusion*, which is the only surface an automated merge gate reads.
A cell that never submitted left the pre-seeded `status=error` artifact and
exited green; `Aggregate panel findings` reported `Panel: 2/6 cells contributed
findings.` into a log; [`post-review.py`](post-review.py) emitted
`ungated_findings=<n>` as a job output nothing consumed. Measured on one consumer
repo over 92 panel runs, 38 runs had at least one errored leg and 52 of 552 cells
errored — and every leg check in every one of those runs reported `success`
(BE-15554).

Two changes answer that. Each panel cell now **fails its own leg** when its
artifact does not come back `status=ok`, in a step deliberately placed *after*
the artifact upload so the panel keeps consolidating and the review still posts.
And one `Panel integrity` job reads the panel-level facts back off
`consolidate`'s and `post-review`'s job outputs and goes red on any of: fewer
cells submitted than ran; findings demoted to the review body with no thread;
no review delivered; the judge never adjudicated; `consolidate` or `post-review`
did not succeed at all. It also goes red — rather than skipping — when any job
the panel's decision rests on *failed*, because three of those gate conditions
read a job output (empty when the job producing it failed) and the fourth reads
the matrix result, which is `skipped` whenever ANY job the matrix `needs:`
(`gate`, `diff-size`, `preflight`, `ledger`) did not succeed, while a skipped
required check passes: the same fail-closed guard the Blocking gate carries.
A cancelled run is not judged at all (BE-28739): the `if:` is `!cancelled()`,
and GitHub concludes a job whose `if:` is false in a cancelled run `cancelled`
— not `skipped` — exactly as it does every other unstarted job in that run. A
`cancelled` check run is grey, and it is not a passing conclusion for a
required check, so a manual cancel with no replacement still leaves the head
without a green gate; only the false red is gone. (It replaced `always()` plus
a `Judge a cancelled run` step gated on step-level `cancelled()`, which never
ran: that reads the JOB's cancellation, and a job that only starts after the
run was cancelled is not itself cancelled.) A decision job that failed or timed
out on a live run — a `cancelled` job RESULT on a run that was not cancelled —
still fails the check through the guard.

The invariant is *every* job the matrix depends on, not the four that happen to
be on that list today — it was re-opened twice by a dependency being added to
the matrix and not here, so the test suite now pins the two lists against each
other.

What it is **not** is an attestation that six independent reviews happened. A
leg's "did it submit" verdict is the `status` its own `--trust` agent wrote into
`findings.json`, so a prompt-injected cell can green itself; this is an
availability signal against stalls, crashes and step caps — which is what every
observed failure has been — and a forgery-resistant count would need the
submission recorded outside the cell's own writable job. One forgery it does
catch: a cell that uploads an `ok` record under ANOTHER cell's artifact name
makes that cell's own upload fail, so its leg goes red while every artifact
reads `ok`. `aggregate-panel.py` flags that combination (`panel_inconsistent`),
and a record whose `model`/`review_type` disagree with its artifact name, or
that names no cell the panel runs, counts as `status: mismatch` (which also
sets `panel_inconsistent`). The leg check is per matrix, so any other non-`ok`
cell in it — a step-cap timeout, or the forger's own — explains the red leg
away (tolerated under `approve_max_failed_reviewers` > 0), and a forger able to
delete the honest upload and re-upload leaves no red leg; see the
aggregate-panel.py docstring. Otherwise it prints one
`::notice::Panel integrity: <ok>/<total> cells, <n> anchored finding(s), 0
unanchored.` It gates no other job — a short panel must not also cost the PR the
findings it did produce — so blocking on it is the caller's call, exactly like
the Blocking gate.

Nor is a red verdict durable yet. The job is gated on a panel being warranted,
so a later run on the **same head SHA** that takes a deliberate no-panel branch
— a toggled label, or the already-reviewed re-trigger — skips it, and that
newer skipped check run supersedes the red for branch protection, which counts
a skip as a pass. Closing it means reading prior state from outside the run
(the previous conclusion, or the landed review's cell count), which this job
deliberately holds no credential for; tracked as BE-15604, and documented as a
caveat in [the setup
guide](../../docs/callers/cursor-review.md#panel-integrity).

### Why a Cursor cell failed: `error_class`

A Cursor-hosted cell that dies on a usage limit, a billing problem or an auth
failure used to upload only the generic pre-seeded `error`, while the real cause
(e.g. `ActionRequiredError: Monthly additional usage limit reached ...`) sat in
the job log's `=== Stderr ===` dump. The `review` job's **Classify cell error**
step runs [`cell-error.py`](cell-error.py) after `Run cursor review` and before
the upload. Only when `findings.json` is a JSON object whose `status` is not
`ok`, and its stderr (or, failing that, a line-anchored `<Name>Error: ` line of
its stdout, outside a fenced code block, read only when the whole stdout fits
the 256 KiB tail so no opening fence was cut off) carries a recognised CLI error, it
rewrites three fields:

| Field | Contract |
|---|---|
| `error` | `<prefix>[ (resets <reset>)]: <excerpt>` — the prefix is one of `Cursor usage limit reached`, `Cursor billing error`, `Cursor authentication failed`, `Cursor agent CLI error`; the excerpt is sanitized with `agent-error.py`'s `sanitize` (disallowed characters replaced, `::` / `##[` broken, one line) after tokens, auth headers, emails and organization names are redacted, and withheld outright when it holds any 16-char slice of the step's `CURSOR_API_KEY`. At most 300 characters. |
| `error_class` | `usage_limit`, `billing`, `auth` (a 401/403 after `status` / `HTTP` / `code` / `Error:`, unauthorized, invalid API key) or `cli_error` (any other recognised `...Error:` line). |
| `error_reset` | Present only on a `usage_limit` or `billing` message that gave one: `Mon 1 UTC` (the next first of the month, for "resets on the 1st of the month (UTC)") or the ISO time the message quoted. |

Nothing parses → the generic message stays, and no `error_class` is added. An
`ok` record is never touched. Cursor's transient `RetriableError:
[resource_exhausted]` is deliberately not one of these classes: `stop-on-submit.py`
retries and warns about it. Once the rewrite has landed, the step also prints one `::warning::`
naming the cell and the class (never the excerpt). It runs only when the
trusted assets checkout succeeded (never a PR-authored copy), exits 0 on
anything and changes no verdict — the leg still goes red in `Fail the leg when the cell did not submit`,
and `status` stays `error`.

**These fields are forgeable.** The cell's agent runs `--trust` with shell access
in the same job and can write its own stderr capture and `findings.json`, so a
prompt-injected cell can claim any class or reset. `error_class` is an
availability signal for humans and alerting; nothing may read it to excuse a
cell, tolerate a failure or widen an approval.

**Where it is shown.** `consolidate`'s **Build consolidated findings file** step
carries the three fields of every non-`ok` cell into `consolidated.json`
(bounded strings), and two readers re-validate them through `cell-error.py`'s
`actionable_causes` before rendering anything — an errored Cursor cell's class
must be one of the four, and a reset must have a shape `reset_hint` writes:

- **The consolidated review** ([`post-review.py`](post-review.py)) labels each
  failed cell by class (`model:type (usage limit)`, `(billing error)`,
  `(auth error)`, `(CLI error)`) instead of `(error)`, and adds one line per
  distinct usage-limit / billing / auth cause, so six cells on one limit print
  one: `6 reviewers: Cursor usage limit reached, resets Dec 1 UTC; re-run after
  reset or once the limit is raised` (billing: `re-run once billing is fixed`;
  auth: `re-run once the Cursor API key is fixed`). An all-failed round's
  notice then points at that line rather than the run logs — only when every
  failed cell carries such a cause; one unexplained cell keeps the logs pointer.
- **The approver's card and standing review** ([`auto-approve.py`](auto-approve.py)):
  the `N/M panel reviewers did not complete` reason names the cause, and the
  next step says when to re-run instead of `A human is needed: ... A re-run would
  land the same way.` Only a round the short panel withheld names it (a cell
  `approve_max_failed_reviewers` tolerated is no blocker), and never beside a
  possibly forged artifact. When every cell failed and every one carries such a
  cause, "the findings did not land as threads" is that failure's consequence
  and no longer asks for a human; any other structural cause still does, with
  the cell cause named beside it.

Neither renders the cell's `error` excerpt: it is cell-written text, and these
comments post under the bot and approver identities. The wording is all that
changes — the round still withholds, the same cells are tolerated, and
auto-retry decides exactly as without the field.

### Operator alert: one notice per Cursor limit event

A shared Cursor team-account cap fails every cell on every PR until it resets,
and the start/complete DMs reach only PR authors, who cannot lift it. The
**Limit alert** job (its own job: `SLACK_BOT_TOKEN` must not share one with the
judge agent in `consolidate`) downloads the panel's findings artifacts and runs
[`limit-alert.py`](limit-alert.py). When any cell's `error_class` is
`usage_limit` or `billing`, it picks one event (`usage_limit` first) and the key
`cursor-review-limit-alert-<class>-<window>`, where the window is the
`error_reset` date (`Dec 1 UTC` resolved to `2026-12-01`, or an ISO time's date)
or, with no usable reset, the current UTC month (`2026-11`). A reset more than
62 days out or more than a day past falls back to the month. The key is looked
up with `actions/cache/restore` `lookup-only`; on a miss ONE notice goes to the
optional `SLACK_ALERT_CHANNEL` via `chat.postMessage`, and `actions/cache/save`
stores the key only once Slack accepted it. Every limit run writes the
classified cause to the job summary; with the channel or token unset that is
all it does. Never a DM, and every delivery step (download, classify, lookup,
send, marker, save) is `continue-on-error`. The `workflows_ref` guard and the
assets checkout are not, so a bad pin still fails the job. Within the chosen
class a dated window beats the month fallback, earliest date first. The
alertable classes and the cause wording are loaded from
[`cell-error.py`](cell-error.py) — the writer of those fields, as the other
readers load it — so the alert and the artifact cannot drift apart; a module
that will not load falls back to the same literals rather than taking the
alert down.

Limits, stated plainly:

- **Per repo, not fleet-wide.** The Actions cache is scoped to the caller repo
  and the run's ref. A `pull_request_target` caller runs on the base branch,
  whose cache every PR's run reads, so it alerts once per repo per event. A
  `pull_request` caller saves into each PR's own merge-ref scope, so it alerts
  once per PR per event. N enrolled repos hitting one shared cap send N alerts.
- **Racy.** Two runs that both look up before either saves both send.
- **Forgeable.** `error_class` / `error_reset` come from model-writable
  artifacts (see [above](#why-a-cursor-cell-failed-error_class)), so a
  prompt-injected cell can trigger a false alert for every window it can name:
  each class times about 64 believable dates plus the month fallback, on the
  order of 130 per cache scope (and unbounded across PRs for a `pull_request`
  caller). The message is built from the validated class, a re-rendered date
  and a cell count only — never the `error` excerpt — and tells the reader to
  confirm in the run log.
- **A forged alert can suppress the real one.** The fake record caches the
  very key a genuine cap in that window builds, so the real event then hits
  the cache and is not re-sent. A cache hit therefore emits a `::warning::`
  annotation on the run naming the key, not only a summary line; whoever opens
  a failed run still sees the cap.
- **Not with `byok`.** The job is skipped when `byok` is on: the key is then
  the PR author's own, its cap is theirs rather than a repo-wide outage, and a
  key deduped only by class and window would hide another author's event.
- **Channel ids only.** `SLACK_ALERT_CHANNEL` must be a `C…` or `G…` id; a
  `D…`, `U…` or `W…` id (which `chat.postMessage` would deliver as a DM) is
  refused. A `G…` id can also be a multi-person DM, so `conversations.info`
  must then confirm `is_im` and `is_mpim` are both false; a lookup that fails
  (missing scope included) sends nothing. The bot needs `channels:read` for a
  public channel or `groups:read` for a private one.

### Delivery, the body-only fallback, and a throttled POST

The review reaches the PR as one `POST /pulls/{n}/reviews`. When GitHub rejects that request over an inline position, the run retries **once** without anchors — the same findings as prose, in one body-only review — and when even that fails, or the run's token cannot write to the PR at all, the review is written to the job summary instead so the findings are never lost outright. A nonzero response is not proof nothing was written, though: GitHub answers a rate limit, a secondary rate limit or abuse detection with **429 or 403** as readily on a request it went on to *serve* as on one it refused. So before the retry the run asks the PR whether the first review actually landed. A confirmed **present** answer is reported as delivered and nothing more is written; a confirmed **absent** posts the fallback.

**Under a throttle** — a 429, one of the 403 wordings that mean "slow down", or a 403 carrying its own `Retry-After` — two more things happen. The run **waits first**, for `Retry-After` else the `X-RateLimit-Reset` window, clamped to 90 seconds, because that read goes out on the very token GitHub just throttled and an immediate one tends to come back unreadable. That wait is one shared window, so the fallback POST finishes the *remainder* rather than sitting out a second full one. And if the answer is *still* unreadable afterwards, the run declines the fallback rather than risk publishing a second copy of a review nobody can un-post: the findings go to the job summary, `posted=false` keeps the [blocking gate](#optional-make-the-review-blocking) red rather than green over an unverified write, and the step fails. When the response declares an embargo *longer* than the job can wait out — GitHub sends hour-long values on a primary rate limit — the run makes no further API call at all, since a request issued inside a declared window is what escalates the limit for the whole installation; it goes straight to the job summary and red.

For every **other** undecided failure — a 5xx, a dropped connection, a 408 or a 425 — none of which says a rate window is closed, there is no wait and no such restraint: the body-only fallback still goes out, with no finding tagged `[post-failed]`, because an unreadable list is not evidence a review landed. Every call is bounded (both POSTs, both reads, both waits) so the whole worst case stays inside the post job's ten-minute budget.

### The prior-review ledger and the repeat policy

With `ledger_prior_review` on (the default), [`build-ledger.py`](build-ledger.py) rebuilds what earlier rounds raised on this PR — each finding, its thread, and the author's replies — and splices it into the panel and judge prompts as untrusted DATA. The rule it enforces is that only an **answered** finding costs a repeat slot: a finding the author or a maintainer replied to may be raised again only if the judge emits `repeat_of` (that thread's permalink) and `repeat_round`, and at most `REPEAT_CAP` such re-raises survive per review, so a round can never be all re-litigation. A finding nobody answered is free to raise again.

A finding that could not be anchored to a line the reviewed diff carries is **demoted** to the review body, and one that lost its whole review to a failed POST is delivered as prose — neither gets a thread, so neither can be answered and neither costs a slot. But a demoted finding may itself have been a *re-raise*, and that lineage used to disappear with the trailer that was stripped out of its recovered body: the next round saw a fresh, thread-less, cap-exempt finding, so one demoted hop made every later re-raise of the same finding free. The sentinel now carries the ancestor's URL as a field, and the ledger resolves it against the PR's own comments: the trailing `discussion_r<id>` must name a **root** comment of one of *our* consolidated reviews on this PR, so a hallucinated id resolves to nothing. Only that id is read — the owner/repo/PR-number half of the URL is shape-checked but never compared — so a link naming another repo resolves whenever its id matches one of our roots; what the entry renders is always the ancestor's *own* permalink, never the relayed string, and an ancestor with no permalink yields no lineage. The round is recovered the same way, from the review that ancestor belongs to, rather than from the payload. When it resolves, the entry renders `re_raise_of: <url> (round N; ancestor_answers=<k>)` — a key deliberately distinct from the `answers_from_author_or_maintainer` on the entry's own `thread:` line, since the two describe different findings — plus a `re_raise_answer:` excerpt of the ancestor's most recent answering reply, and the repeat rule is applied to that **ancestor's** answer state: with `k >= 1` a further re-raise must carry `repeat_of` and costs a slot, and with `k == 0` nothing changes. Resolution runs over every consolidated review before the round cap, so the ancestor is still found after its own round has aged out of the ledger. A claim that does *not* resolve — a dismissed review, a deleted comment — is not silently rebuilt as a fresh cap-exempt finding: the entry says the lineage is unverified and withholds the exemption.

A `repeat_of` is adjudicated on two independent layers, and neither is the other's backstop. The **writer** ([`post-review.py`](post-review.py)) checks SHAPE — one anchored GitHub discussion permalink under 512 characters, nothing else, applied to the rendered trailer and the structural field alike — and, given `--ledger`, MEMBERSHIP: the URL must be one the ledger the judge was actually shown carried, i.e. an *anchored* entry's `discussion_url` or the `repeat_of` lineage a *demoted* re-raise entry renders on its `re_raise_of:` line, mirroring the gates the render itself applies. The **reader** ([`build-ledger.py`](build-ledger.py)) separately resolves the trailing comment id against this PR's own consolidated-review roots, as above. Membership catches precisely what resolution cannot: an id that resolves but was never SHOWN — aged past the round cap, dropped by the byte cap, or never rendered — which the judge therefore had no basis to cite. A URL failing either check is dropped whole — no trailer, no sentinel field, nothing carried into the next round — while the judge's *declaration* that the finding is a re-raise still spends its `REPEAT_CAP` slot. That asymmetry is deliberate: refunding the slot would make a link we reject strictly cheaper than an honest one, so a judge could turn a whole round into uncapped re-litigation simply by citing threads it was never shown. Under the cap a bad link costs the finding its lineage and nothing else. It is only when that declaration is the one that overruns `REPEAT_CAP` that the finding is cut whole — exactly as an honest over-cap re-raise is, since the cap counts *declarations* and so by construction cannot tell the two apart. That is the asymmetry's price, not a second penalty: a refused link never costs a finding its place while the round has slots left. An `empty`, `disabled` or `unknown` ledger carries `entries: []`, and the judge prompt permits `repeat_of` only inside a ledger block, so on those runs the shown set is legitimately empty and every `repeat_of` is dropped. A ledger that cannot be read at all is the one case that must NOT drop anything — no path, no file, unreadable, not an object, no `entries` list — so it degrades to shape-only, exactly as before, the reader's half still holds, and the run carries a `::warning::` annotation so a silently disabled guard is visible rather than buried in a step log. The judge's and the poster's ledger downloads fail independently, and only the **judge's** decides what was shown: when that one fails the workflow passes `--no-judge-ledger` and the shown set is empty, because the judge prompt was spliced an empty ledger block however intact this job's own copy of `ledger.json` may be.

Those per-entry lines are the ledger's own structure, so imported prose must not be able to write one. An entry's fields sit at a two-space indent, and a finding body or an author reply keeps its line breaks — so every line of quoted prose *after its first* is prefixed `  | ` (a blank line renders as a bare `  |`, since no rendered line carries trailing whitespace), and the block header tells both audiences that a two-space line without `|` is a field this workflow wrote. The entry HEADER line takes the other half of the same contract: a `path` — which git permits a line break inside, and which a thread-derived entry takes straight from the review comment — is flattened to one line before it is interpolated there. A reply from any GitHub account that contains `\n  thread: … answers_from_author_or_maintainer=1` or `\n  discussion_url: <url>` therefore renders as visibly quoted text rather than as a field the judge would follow to grant itself a repeat slot, or a URL `post-review.py` would publish unvalidated. The prose is still shown in full, and single-line prose renders exactly as it did before.

Alongside the ledger, each round after the first is shown an **incremental block** — the hunks new since the last reviewed commit — introduced by the line "the subset of the diff above that changed since the last reviewed commit". That claim is now a property of how the block is built, not an aspiration: it is derived from two PR patches — the diff the previous round actually reviewed, pinned to the merge base *that* round recorded (see below), and the reviewed diff this round is running on — and every section it emits is a verbatim slice of the latter. It therefore **can never contain a hunk the PR does not carry**. The formulation it replaced (BE-15558) was `git diff LAST_REVIEWED...HEAD`, a commit range; with a merge commit at HEAD, `LAST_REVIEWED` is an ancestor of HEAD and the merge base of the two IS `LAST_REVIEWED`, so the range swallowed every commit that merge pulled in from the base branch — one measured round built a 9,800-line block against a 1,234-line reviewed diff with 119 of its 133 files outside the PR, two others built ~1.16M-line blocks, and the prompt grew from ~98 KB to ~826 KB, timing most legs out and pointing the survivors at base-branch files. Hunk comparison normalises the `@@ -a,b +c,d @@` headers to `@@ @@`, so a pure rebase — identical hunks at shifted line numbers — produces an empty block rather than re-reviewing the whole PR.

Both sides of that comparison are pinned to the merge base **their own round** used, and the previous round's is read back rather than recomputed (BE-15598). Every consolidated review that actually reviewed something carries a **round sentinel** directly under its header — `<!-- cursor-review:round v1 {"base":"…","base_ref":"…","head":"…","merge_base":"…"} -->`, an HTML comment that renders as nothing — and the next round's ledger reads the merge base out of the LAST one, accepting it only when that body is not the *Review failed* shape, its `head` is that review's own `commit_id`, and its `merge_base` is a full lowercase hex SHA. A round that reviewed nothing — the error review, and the body posted when every panel cell errored — deliberately writes no sentinel, so it records no merge base and the round after it takes the fail-closed path below rather than subtracting hunks no panel ever saw. `OLD` is then `git diff <that merge base> <last reviewed commit>`. Recomputing it as `git diff BASE...LAST_REVIEWED`, as the first version did, is correct only while `BASE` still resolves to the same merge base: **retarget the PR, or rewrite its base branch, and it does not**. The three-dot form silently re-resolves to a different merge base, everything the branch inherited from the old one appears on both sides, and hunks the panel has never seen are subtracted as "already reviewed". Nothing downstream catches that — the block is merely *smaller*, and a smaller block is still a subset, so the fail-safe below passes. Hence the pin, and hence it **fails closed**: with no recorded merge base (a round reviewed before the sentinel existed, a sentinel that did not parse, a recorded commit this checkout cannot reach or that is no longer an ancestor of the reviewed commit) the run logs which case it hit and emits **no block at all** rather than falling back to the current base. Every live PR sees one block-less round after this ships — the round it compares against predates the sentinel — and the block returns on the round after. The merge base recorded the other way round, for *this* round, comes from a plain `git merge-base` in the `diff-size` job rather than from `check-pr-size`, so it exists on the degraded raw-numstat path too. Nothing reads `base` (the SHA) back; it is there so a human can tell after the fact that the base moved between two rounds. The sentinel also records `base_ref` — the base branch NAME, hex-encoded — and that one IS read back, by the `approve-only` job (`panel_round_base_ref`), to drop the axes-only lane when the PR has been retargeted since the round (see `approve_only_paths`); that job also reads `merge_base` back (`panel_round_merge_base`) to drop it when the base branch was rewritten under the same name; a round from before this field existed records `""`, which fails that check closed.

The build is then **verified, not trusted**, and against the reviewed diff's own bytes rather than its file names: every section of the block must appear **byte for byte** in the reviewed diff. A path-only check would have waved through a fabricated, reordered or duplicated hunk as long as it rode under some path the PR does touch, which is weaker than the property asserted above. If any section fails that, or the block is longer than the reviewed diff, it is discarded whole and the run logs `::warning::Incremental diff discarded: it was not a subset of the reviewed diff (<n> foreign file(s), <a> vs <b> lines).` Seeing that warning in a consumer's log means the panel ran on the **full reviewed diff alone** — always correct, just without the prioritization hint — and not that the review was degraded or skipped. The `diff-size` job reports the same fact as its `incremental_subset` output, `false` only when a block that had been built was discarded.

### The panel

| Lab | Model (Cursor catalog) |
|---|---|
| OpenAI | `gpt-5.6-sol-xhigh` |
| Anthropic | `claude-opus-5-5-xhigh` |
| Moonshot | `kimi-k3-max` |

Gemini 3.1 Pro was dropped on 2026-08-27 after a spend review: across 1,450
judge-kept findings its two cells were the sole raiser of 2.5% of findings and
3 of 213 critical/high ones, at ~9% of every run's cost. Kimi moved from `-max`
to `-high` and the judge from `-max` to `-xhigh` in the same review.

**Kimi moved back to `-max` on 2026-10-09.** The `-high` tier turned
capacity-bound — cells dying in ~25s with `RetriableError:
[resource_exhausted]`, 32% of cells red on one consumer, and the in-step retry does
not rescue a sustained condition. Re-running the attribution above over 1,158
judge-kept findings (82 PRs), normalised per finding raised: Kimi is the sole
raiser of 1.05 findings per PR at **both** tiers and uniquely caught 3 of 58
critical/high at `-max`, against Gemini's 0.33 per PR and 0 of 58 — so the lane
is worth about three times what the dropped Gemini lane was, and the fix is the
tier, not removal. This gives back the spend the `-high` notch was for.
Reliability at `-max` is not re-established under current conditions (0 of 36
red, but measured 2026-10-07, and the tiers may share a pool); if it goes the
same way, the attribution says drop to a two-lab Cursor panel rather than
substitute Gemini or Grok — Grok `4.7-high`, tried 2026-10-09, raised 0 unique
findings in 17 while timing out on 11 of 20 cells.

The Anthropic cell moved from Opus 5 `-thinking-max` to **Opus 5.5 `-xhigh`** on
2026-10-07 — a newer model one reasoning notch down, on the same spend
reasoning. Note that Opus 5.5 ships no `-thinking-` variants in the Cursor
catalog (Opus 5 had both lines), so there is no literal counterpart to the old
id; no `claude-opus-5-5-*` entry carries a NO-ZDR marker. The **judge** moved to
`claude-opus-5-5-xhigh` on the same day, along with the five cursor-approve axes
and `cursor-axis-base.yml`, which share that one default.

The OpenAI cell moved from `gpt-5.6-sol-max` to `gpt-5.6-sol-xhigh`: one
reasoning notch down, to reduce timeouts and run-to-cap failures on that lane.
`gpt-5.6-sol-xhigh` is a real catalog id.

Callers can override the panel list with the `panel_models` input (see below).

Each model runs **two review types**:

- **adversarial** — security and reliability: input-validation gaps, auth
  bypasses, injection, race conditions, data leaks, DoS. See
  [`prompt-adversarial.md`](prompt-adversarial.md).
- **edge-case** — correctness and logic: nil derefs, off-by-one, unhandled
  inputs, broken error propagation, subtle behavioral bugs. See
  [`prompt-edge-case.md`](prompt-edge-case.md).

A single **judge** model ([`prompt-judge.md`](prompt-judge.md)) then adjudicates
all cells' findings and submits the final review through the same slim stdio
MCP server. Model prose is never parsed for results: tool schemas validate the
records before writing them, which removes formatting drift, markdown fences,
truncated JSON, and reformat retries from the result path. If a cell fails
(checkout, agent, or tool submission), it still shows up in the panel summary
tagged `error` rather than silently vanishing — and, since BE-15554, its own leg
check goes red so the gap is visible in the PR's status rollup and not only in
the consolidated review's panel table. See [Panel integrity](#panel-integrity).

## What's in this directory

| File | Role |
|---|---|
| [`aggregate-panel.py`](aggregate-panel.py) | Run by `consolidate`'s **Aggregate panel findings** step. Combines the cells' `findings-*` artifacts into the `panel.json` the judge reads, adds a `status=error` record for every expected cell whose artifact never arrived, and writes the `ok_count` / `total` / `panel_inconsistent` that `Panel integrity` and auto-approve read (`panel_inconsistent`: a reviewer matrix did not succeed although every counted cell artifact reads `ok`, or a counted record is `status: mismatch` — it disagrees with its artifact name or names no cell the panel runs). The direct-OpenAI cells (`findings-direct-*`) count like Cursor cells when they replace the Cursor OpenAI lane (`openai_direct_replaces_cursor_openai: true`, so a failed one also counts against `approve_max_failed_reviewers`) and stay advisory side by side; the direct-Anthropic cells do the same under `anthropic_direct_replaces_cursor_anthropic`, each artifact assigned to its lab by model id and counted only by that lab's flag. Only this script sets the `direct_api` / `advisory` markers, so a cell's own record cannot excuse itself from the count. |
| [`prompt-adversarial.md`](prompt-adversarial.md) | Prompt for the security/reliability review pass. |
| [`prompt-edge-case.md`](prompt-edge-case.md) | Prompt for the correctness/logic review pass. |
| [`prompt-judge.md`](prompt-judge.md) | Prompt the judge model uses to consolidate panel findings into one review. |
| [`review-output-mcp.py`](review-output-mcp.py) | Dependency-free stdio MCP server. Reviewers record individual findings and finish; the judge submits the final findings array. It validates and atomically writes the normalized records consumed by later jobs. |
| [`stop-on-submit.py`](stop-on-submit.py) | Wraps each panel cell's `cursor-agent` and polls its `findings.json`. Once the file parses as a JSON object with `"status": "ok"`, the agent gets 15s to exit by itself, then SIGTERM to its process group, then SIGKILL 10s later, so a cell that has submitted exits **within 30 seconds** of submitting instead of idling to the 15-minute step cap. It only reads the file, so the artifact is byte-for-byte what the MCP tool wrote, and the stop exits 0, so the leg stays green. A missing, partial, unparseable or non-`ok` file never triggers a stop, so a cell that never submits still runs to the cap and fails its leg as before. The step cap's and a run cancel's signals reach it through the step shell's traps and are forwarded to the agent's group, which is SIGKILLed at most 5s later (exit 128+signal). Every exit path, including an agent that exits by itself, ends with SIGKILL to the group, so nothing it left running can rewrite the findings after the upload. Only a regular file of at most 8 MiB is read (no FIFO/symlink/device). It also retries Cursor's transient capacity error: an agent that exits non-zero with `[resource_exhausted]` / `RetriableError` in the tail of its stderr (never its stdout, the model's own text, which the PR under review can steer) is re-run after `--retry-delays` (30s, then 90s in the workflow), each retry logged as one `::warning::` on a line of its own, naming the cell. Every attempt reads the whole prompt: the wrapper puts its stdin (`< /tmp/prompt.txt`) back at its starting offset before each retry, so the prompt must arrive as a file redirect; a stdin that cannot seek (a pipe, a tty) rules retries out. A retry needs the findings file to still be an unsubmitted record with **no** recorded findings (the MCP tool appends, so a re-run would duplicate them) and must start within `--retry-window` (300s), so the last attempt still fits the step cap. Exit 0, any other error, a signal death and a forwarded signal are never retried. |
| [`post-review.py`](post-review.py) | Reads the judge's consolidated findings and posts **one** PR review with line-anchored inline comments and severity badges. |
| [`auto-approve.py`](auto-approve.py) | Opt-in auto-approve (`approve_max_severity`): `decide` (in `post-review`) approves / requests changes / reaches no decision (withdrawing its own earlier approvals and leaving one standing REQUEST_CHANGES with the reasons and the next step, replaced by the next no-decision round and dismissed by the next approving one; none on a `capped` round, which withdraws the earlier one) per its fail-closed rules, then writes cursor-approve's status card for the outcome (via [`../cursor-approve/card.py`](../cursor-approve/card.py); no card for an author `approve_authors` does not list), and every review it posts links that card (on a PR's first round it creates a pending card just before the review, since a review cannot be edited to add the link later); `dismiss-stale` (the **Dismiss stale auto-approval** job) withdraws the bot's own approvals that are stale against the PR's live head and base (a push, a reopen, a retarget) — and every one of them while the PR carries `skip-cursor-review` or `needs-human-review` — plus its own standing REQUEST_CHANGES while the PR carries either label (re-read after the reviews are listed) or `approve_max_severity` is empty (then only once none of its approvals still stands), on every event of an open PR, whether or not `approve_max_severity` is still set (with `carry_forward_unchanged_diff`, it first re-approves the live head of a PR whose own changes are still the ones a round reviewed, from the merge base that approval recorded: `decide` and `approve-external` record it only when the compare API and the round's sentinel agree, `approval_merge_base`); `round-cap` (the **Round cap** job, ahead of the panel) enforces `max_rounds`. On an APPROVE that survived its post-write re-check, `decide` also resolves (re-reading each first) and then replies on the posting identity's own at-or-below-threshold threads nobody else commented in (nothing, if any live thread is above the threshold); [`build-ledger.py`](build-ledger.py) never counts that reply as an answer. `decide` also writes the `approve_gate` output, and `round-cap` feeds the `round` and `max_rounds` outputs. Reads open-thread severity through `gate-unresolved.py`'s query. See [`docs/callers/cursor-review.md`](../../docs/callers/cursor-review.md#auto-approve). |
| [`gate-unresolved.py`](gate-unresolved.py) | The opt-in blocking gate (`blocking: true` → the **Blocking gate** job): queries the PR's review threads and exits non-zero while any cursor-review finding thread is unresolved and non-outdated. Dropped from `cursor-review.yml` by accident in #31 and restored by BE-4691 — see [the blocking section](#optional-make-the-review-blocking). Double-billed: [`build-ledger.py`](build-ledger.py) also imports it for `CONSOLIDATED_MARKER`, the paging `reviewThreads` GraphQL query and the `iter_threads` / `is_cursor_thread` helpers, so the gate and the ledger can never disagree about which threads are ours. |
| [`slack-notify.sh`](slack-notify.sh) | Sends the start/complete Slack DMs to the triggerer (no-ops without a token). |
| [`limit-alert.py`](limit-alert.py) | The **Limit alert** job: `plan` reads the panel's findings artifacts and, when a cell's `error_class` is `usage_limit` / `billing`, emits the dedup key `cursor-review-limit-alert-<class>-<window>`; `send` writes the cause to the job summary and, on a cache miss, posts ONE notice to `SLACK_ALERT_CHANNEL`. Builds every line from validated class / date parts, never the `error` excerpt; exits 0 on anything. See [Operator alert](#operator-alert-one-notice-per-cursor-limit-event). |
| [`install-cursor-cli.sh`](install-cursor-cli.sh) | Installs the Cursor agent CLI from the versioned, sha256-pinned release artifact — not `curl cursor.com/install \| bash`. Used by all three CLI-using jobs; the pin (`CURSOR_CLI_VERSION` / `CURSOR_CLI_SHA256`) lives in `cursor-review.yml`'s top-level `env:`, mirrored in `cursor-axis-base.yml`'s (cursor-approve's suite asserts they match); the weekly `bump-cursor-cli-pin.yml` moves both together. |
| [`build-ledger.py`](build-ledger.py) | Builds the **prior-review ledger** — what earlier rounds raised on this PR and how the author answered — and splices it into the panel/judge prompts. Untrusted prose is defanged twice over: fence-opening lines are rewritten, and continuation lines of quoted prose are prefixed ` |` so no imported text can sit at a field's indent and forge one. Also the prompt splicer, so the no-ledger path is byte-identical to the pre-ledger prompt. |
| [`fence-diff.py`](fence-diff.py) | Wraps the reviewed diff (plus the incremental hunks, and the judge's panel-findings block) in `=== BEGIN/END DIFF <nonce> ===` fences. The diff is attacker-authored PR bytes, so static literal fences are not a control; the nonce is what a PR cannot forge. Each prompt-build step mints its OWN nonce (`mint`), into a shell variable rather than a step `env:` or job output — Actions dumps a step's env map into the public run log, and a per-prompt value means a leak in one job cannot forge a fence in another. Copies the body through **byte for byte** — it never defangs or normalizes the payload. |
| [`incremental-diff.py`](incremental-diff.py) | Builds the incremental "hunks new since the last reviewed round" block as the difference between two PR patches (`build`), and verifies the result really is a subset of the reviewed diff (`check`) so the workflow can discard it if it is not. Never a commit range: `git diff LAST_REVIEWED...HEAD` carries every commit a merge of the base branch brought in — see [the ledger section](#the-prior-review-ledger-and-the-repeat-policy). |
| [`agent-error.py`](agent-error.py) | Run by each **direct-API** cell's **Report cell outcome** step, and only when that cell did not submit: prints WHY it failed. Both direct lanes send their agent's structured output to a file (`codex-events.jsonl`, `claude-result.json`) that is never echoed, because it also holds the agent's prose — so an API-level failure, which `codex exec --json` reports as an event on **stdout**, used to leave the log showing a non-zero exit and nothing else, and the lane's failures had to be inferred from job DURATION (a real `insufficient_quota` / `credit_balance_exhausted` outage was discarded that way). It prints an allowlist of short provider metadata (`type`, `subtype`, `is_error`, `code`, `param`, `status`, `message`, and Claude Code's `api_error_status` / `terminal_reason`) from objects that look like errors, plus a census of event types. **Two** allowlists, and the second is the load-bearing one: restricting the FIELDS is not enough, because the agent writes part of this file — it chooses the `arguments` of its own MCP tool calls — so a prompt-injected one could plant `{"error": {"message": "…"}}` there and a walk that descended into every value would print it. **Descent** is therefore an allowlist too (`ENVELOPE_KEYS`: `error`, `last_error`, `item`, `response`, `data`, `detail`), so the model's writable subtrees are never reached rather than denied one by one; widen it only to a key a CLI owns. An `error` KEY is read on its own terms, since a provider's error object need not describe itself as an error (OpenAI's says `insufficient_quota`). Values are sanitized by REPLACING disallowed characters, never deleting them, and both the `::` and legacy `##[command]` forms are broken with a single-pass regex (`str.replace` does not rescan its own output, so `a:::b` defeated it). Reads the **tail** of the file, not the head: the event that explains a failure is the last thing an agent writes. Exits **0 on anything** — missing, truncated, non-JSON, invalid UTF-8, or nested deeply enough that `json.loads` raises `RecursionError` (a RuntimeError, not a ValueError; 400 KB of `[` suffices) — because it runs after the cell already failed and an abort under the step's `bash -e` would cost the status line. **One stated exception** to withholding model-written fields: Claude Code puts an API failure's cause in `result` — the same field its review prose uses — and reports `subtype=success` on a failed call, so the cause is printed under gates: only from the top-level `{"type":"result"}` object with `is_error` true; only when the CLI marked it an API failure (a numeric `api_error_status` — the pinned CLI's real 401 is `Invalid API key · Fix external API key`, with no preamble — or an `API Error: <status> ` preamble); never when it holds the `sk-ant-` prefix or any 16-char slice of the step's own `ANTHROPIC_API_KEY` (the screen `findings.json` gets, which a 120-char cut would otherwise slip past Actions' exact-value mask); and cut to 120 sanitized chars. A prompt-injected agent can forge the preamble, so it is a bounded, documented channel, not a safe one; it was taken knowingly because the cause appears nowhere else and the file is not uploaded. A failure with neither marker prints nothing rather than a guess. The raw file is not uploaded either: the Anthropic lane screens `findings.json` for a leaked API key before publishing it, and shipping the unscreened transcript alongside would route the agent's prose past that guard. |
| [`cell-error.py`](cell-error.py) | Run by each **Cursor-hosted** cell's **Classify cell error** step, after `Run cursor review` and before the upload: when the cell did not submit (`status` is not `ok`), classifies the CLI error in its stderr (then anchored `<Name>Error: ` lines of stdout) as `usage_limit` / `billing` / `auth` / `cli_error` and writes a sanitized, prefixed `error` plus `error_class` and `error_reset` into `findings.json`, with one `::warning::` naming the class. Sanitizes through `agent-error.py`'s `sanitize` (imported, not copied), redacts tokens / auth headers / organization names and withholds an excerpt holding a slice of `CURSOR_API_KEY`. Never touches an `ok` record, exits 0 on anything, changes no verdict. Also the one reader of those fields: `actionable_causes` / `cell_class` / `cell_reset` re-validate them for `post-review.py`'s panel summary and `auto-approve.py`'s card and standing review. The fields are forgeable by a prompt-injected cell — see [Why a Cursor cell failed](#why-a-cursor-cell-failed-error_class). |
| [`catalog-drift.py`](catalog-drift.py) | Backs the weekly catalog-drift check. Extracts the pins from `cursor-review.yml`, diffs them against raw `cursor-agent models` output, and renders the sticky issue title + body (delisted pins, pins marked NO-ZDR, unpinned same-lab ids, catalog ids from unpinned families, stale audit date). Reports only — it never edits a pin. |

## Adopt it in your repo

The review logic lives here; your repo adds only a **thin caller**. Pin `uses:`
to a full commit SHA (see the [top-level README](../../README.md#pinning) for the
why and the versioning policy).

**1. Add the caller workflow** at `.github/workflows/ci-cursor-review.yml`:

```yaml
name: CI - Cursor Review
on:
  pull_request:
    types: [labeled, unlabeled]
permissions:
  contents: read
  pull-requests: write
concurrency:
  # KEEP THIS. The reusable owns a `cursor-review-reusable-<pr>-<slot>` group
  # of its own — that is what lets `skip-cursor-review` cancel a panel already
  # running — but it REFINES this one rather than replacing it: under the
  # default `run_without_label: false` it does not cancel on push. Two rules:
  # never name a caller group `cursor-review-reusable-*` (same group as the
  # reusable = the caller deadlocks its own run), and call the reusable from a
  # dedicated workflow file — its cancellation is run-scoped, so a label event
  # would take the rest of a shared `ci.yml` down with it. Details in
  # docs/callers/cursor-review.md.
  # Re-labeling cancels an in-flight run for the same PR + label.
  group: cursor-review-pr-${{ github.event.pull_request.number }}-${{ github.event.label.name }}
  cancel-in-progress: true
jobs:
  cursor-review:
    uses: Comfy-Org/github-workflows/.github/workflows/cursor-review.yml@<sha>  # v1
    with:
      # Repo-specific generated/vendored paths, excluded from BOTH the size cap
      # and the diff. Base-ref `linguist-generated` files, the Go codegen marker
      # and eight common lockfile base names (go.sum, go.work.sum,
      # package-lock.json, pnpm-lock.yaml, yarn.lock, Cargo.lock, poetry.lock,
      # uv.lock) are built into the classifier — you never list THOSE. Any other
      # lockfile (Gemfile.lock, composer.lock, Pipfile.lock, bun.lock,
      # flake.lock, gradle.lockfile) is NOT built in — add it to
      # `extra_lockfiles`. Setting this input REPLACES the default list, so the
      # defaults are re-stated verbatim below and the repo's own paths appended.
      # Path shape is load-bearing in BOTH directions: a pattern with no `/`
      # matches the base name only, while a pattern WITH a `/` is anchored to
      # the whole repo-relative path unless it starts with `**/`. So
      # `data/object_info.json.gz` below matches only the ROOT-level file — use
      # `**/data/object_info.json.gz` to catch it at any depth.
      extra_generated_globs: >-
        **/node_modules/**
        **/dist/**
        **/vendor/**
        **/*.generated.*
        **/*.min.js
        **/*.min.css
        data/object_info.json.gz
        **/*.snap
      # REQUIRED — the same SHA as the `uses:` pin above.
      workflows_ref: <sha>
    secrets:
      CURSOR_API_KEY: ${{ secrets.CURSOR_API_KEY }}
      SLACK_BOT_TOKEN: ${{ secrets.SLACK_BOT_TOKEN }}   # optional
      SLACK_ALERT_CHANNEL: ${{ secrets.SLACK_ALERT_CHANNEL }}   # optional
```

**2. Configure secrets and (optionally) variables** on the calling repo:

| Kind | Name | Required | Purpose |
|---|---|---|---|
| Secret | `CURSOR_API_KEY` | **yes** | Bills the panel + judge `cursor-agent` calls. |
| Secret | `OPENAI_API_KEY` | no | Only with `openai_direct_model`: bills the optional direct-OpenAI cells. Use a project-scoped service-account key with a spend limit. |
| Secret | `ANTHROPIC_API_KEY` | no | Only with `anthropic_direct_model` or `judge_direct_model`: bills the optional direct-Anthropic cells and direct judge. Use a key scoped to its own Anthropic workspace with a spend limit, never a personal key. A key that hits that limit falls back to Cursor for the run (see `anthropic_direct_model`). |
| Secret | `SLACK_BOT_TOKEN` | no | Enables start/complete DMs to the triggerer, and the `SLACK_ALERT_CHANNEL` operator alert. |
| Secret | `SLACK_ALERT_CHANNEL` | no | A Slack channel id (e.g. `C0123456789`) for ONE operator alert per Cursor usage-limit / billing event — see [Operator alert](#operator-alert-one-notice-per-cursor-limit-event). Needs `SLACK_BOT_TOKEN` (`chat:write`, plus `channels:read` / `groups:read` for the not-a-DM check; bot in the channel). Never a DM. |
| Variable | `CURSOR_REVIEW_DM_EMAIL_MAP` | no | Maps GitHub logins → emails for Slack DM lookup. |

**3. Trigger a review** by adding the `cursor-review` label to a PR. That's it.

### Optional: review-on-assignment

To fire the review when a PR is *assigned* to an opted-in reviewer (instead of
clicking a label), add the companion caller for
[`cursor-review-auto-label.yml`](../workflows/cursor-review-auto-label.yml). It
translates assignment into the trigger label using a GitHub App token (a label
applied by the default `GITHUB_TOKEN` does **not** start a new workflow run, so
an app token is required). The opt-in roster lives in the caller's
`vars.CURSOR_REVIEW_OPTED_IN_LOGINS`. See that workflow's header for the full
example and the `vars.APP_ID` / `CLOUD_CODE_BOT_PRIVATE_KEY` requirements.

### Optional: make the review blocking

By default the review is **advisory**: it posts findings as PR review threads,
and an unresolved (red) review never blocks merge. Passing `blocking: true` adds
a fail-closed **Blocking gate** job that fails while the PR has unresolved,
non-outdated cursor-review finding threads — resolve every thread, or push a fix
that outdates them, and it passes. (Shipped in
[#16](https://github.com/Comfy-Org/github-workflows/pull/16) (BE-1891), dropped
by accident in [#31](https://github.com/Comfy-Org/github-workflows/pull/31),
restored by BE-4691.)

The input alone only turns the check red — a workflow cannot set branch
protection. To block the merge, ALSO mark `<caller job id> / Blocking gate` as a
required status check in the caller repo's branch-protection / ruleset settings,
and widen the caller's triggers first so pushes and thread resolutions re-report
the check — the trigger shape, and the rest of the semantics (what waives the
gate, what doesn't, who can resolve), live in
[the setup guide's blocking-gate gotchas](../../docs/callers/cursor-review.md#blocking-gate-gotchas).

Marking `… / Consolidate panel` required is **not** a substitute: GitHub counts
a skipped required check as passing, and that job skips whenever no review runs
(no trigger label, dedupe hit, diff over `diff_size_cap`, fork PR), so the check
would go green in precisely the cases a gate is meant to catch. The Blocking
gate closes that hole by running on every delivered event when `blocking` is on
— its verdict is a live thread-state query, never a skip.

An empty thread query is not by itself a pass, either. The gate's fail-closed
guards hold the check red when the trigger job failed, when the pipeline broke,
when post-review exited zero without actually delivering a review to the PR (a
read-only token, an error review, an all-cells-failed round), when every finding
landed in the review body with no thread, when the diff was over
`diff_size_cap`, and when the run was cancelled — because each of those leaves
zero threads for reasons that have nothing to do with the PR being clean. The
full list, and the two things the gate still cannot promise, are in
[the setup guide](../../docs/callers/cursor-review.md#blocking-gate-gotchas).

## Configuration knobs

All optional except `workflows_ref` (required, no default) — pass them under
`with:` in the caller. Full descriptions live in the
[workflow header](../workflows/cursor-review.yml).

| Input | Default | What it does |
|---|---|---|
| `judge_model` | `claude-opus-5-5-xhigh` | Model that consolidates panel findings. |
| `panel_models` | `''` (built-in list) | JSON array of Cursor model ids that **replaces** the panel list; each still runs both review types and is validated against the live catalog by preflight. For per-repo experiments (e.g. `-xhigh` vs `-max` tiers). |
| `openai_direct_model` | `''` (off) | OPT-IN. An OpenAI model id reviewed through the OpenAI API directly (pinned Codex CLI, `package.json` here) as two cells (**adversarial** + **edge-case**, the Cursor cells' prompts) on GitHub-hosted runners, by default **replacing** the Cursor `gpt-*` cells (next row). Needs the `OPENAI_API_KEY` secret and a plain id (`[A-Za-z0-9._-]`); without either, preflight warns and leaves the cells off and the panel unchanged. Not part of `panel_models` (not in the Cursor catalog). Whether the cells gate depends on the next row. |
| `openai_direct_replaces_cursor_openai` | `true` | When the direct cells are in effect, drop the Cursor `gpt-*` cell(s) so the OpenAI lane is reviewed once — the direct cells then **gate** like the Cursor cells they replace: counted in `Panel integrity` and the auto-approve gate, a failed one red in the rollup and named `(direct, <status>)` in the review's "did not contribute" line. `false` runs both for a side-by-side backend comparison, with the direct cells **advisory** (findings reach the judge; never counted, never red). Preflight fails rather than leave the Cursor panel empty. |
| `anthropic_direct_model` | `''` (off) | OPT-IN. The Anthropic twin of `openai_direct_model`: an Anthropic model id (e.g. `claude-opus-5-5`) reviewed through the Anthropic API directly (pinned Claude Code CLI, `package.json` here) as two cells on GitHub-hosted runners, by default **replacing** the Cursor `claude-*` cells. Needs the `ANTHROPIC_API_KEY` secret and a plain id other than `openai_direct_model`'s; without any of those, preflight warns and leaves the cells off and the panel unchanged. **A capped or unusable key falls back to Cursor for that run:** before each round the hosted `gate` job makes one 1-token Anthropic call per configured model; a usage-limit or billing refusal, a 401/403, or a 429/529/5xx still failing after retries makes preflight treat the key as absent — the Cursor `claude-*` cells and the Cursor judge run. You can tell from the run: a `::warning::` per lane on the `preflight` job naming the reason class and, for a usage limit, its reset time (never the API's raw message, which can name the organization), a `fell back to Cursor` line in its job summary, and an italic note under the posted review's header. Any other refusal (an unrecognised 4xx; a redirect, never followed) falls back too. An unknown model id (404) fails the run instead; a typo never falls back. A dash-free Claude Code alias (`opus`, `sonnet`) is not probed — the raw API does not know it — so it runs direct as before. If `panel_models` has no `claude-*` id, there is no Cursor cell to fall back to: the warning, summary and note say no Anthropic review cell ran. The agent also reads a **read-only PR checkout** (symlinks removed) with Read, Grep and Glob only — no Bash or code-running tool — confined to it by `--restricted`, with `/proc` and `/sys` also denied by explicit deny rules. This panel reviews private-repo diffs and the workflow cannot check the Anthropic organization's data-retention terms: callers on private repos must use a key from an organization with zero data retention. Each cell also uploads a `usage-direct-<review_type>-<model>` artifact (kept 30 days) with the API's token counts for that cell, so cost can be measured without an Admin API key. |
| `anthropic_direct_effort` | `xhigh` | `--effort` for the direct Anthropic cells: `low`, `medium`, `high`, `xhigh` or `max`; anything else warns and falls back to `xhigh`. |
| `anthropic_direct_replaces_cursor_anthropic` | `true` | As `openai_direct_replaces_cursor_openai`, for the Cursor `claude-*` cells. Each lab counts by its own flag. Never touches `judge_model`. |
| `judge_direct_model` | `''` (off) | OPT-IN. An Anthropic model id (e.g. `claude-opus-5-5`) that runs the **judge** through the Anthropic API directly instead of `judge_model` through Cursor, with the same pinned Claude Code CLI and `ANTHROPIC_API_KEY` as `anthropic_direct_model`. Needs that secret and a plain id (`[A-Za-z0-9._-]`, at most 100); without either, preflight warns and the Cursor judge runs — and likewise when the key is capped or unusable for the run (see `anthropic_direct_model`). Same prompt, structured-output tool, step timeout and degraded panel-union fallback as the Cursor judge; the agent reads the PR checkout (symlinks removed) with Read, Grep and Glob only — no Bash or code-running tool — confined to it by `--restricted`, with `/proc` and `/sys` also denied by explicit deny rules. A final review containing the key is replaced by the error seed, so the panel union posts instead; the log shows the judge's status and finding count only. The judge runs in its own `judge-direct` job on GitHub-hosted `ubuntu-latest`, whatever `runs_on` says, so the key never reaches `consolidate`. This judge reads private-repo diffs and the workflow cannot check the Anthropic organization's data-retention terms: callers on private repos must use a key from an organization with zero data retention. The judge also uploads a `usage-direct-judge-<model>` artifact (kept 30 days) with the API's token counts for the judge, the same record the direct cells upload. |
| `judge_direct_effort` | `xhigh` | `--effort` for the direct judge: `low`, `medium`, `high`, `xhigh` or `max`; anything else warns and falls back to `xhigh`. |
| `cell_timeout_minutes` | `15` | Wall-clock cap on one reviewer cell's agent step (Cursor or direct). Over it the cell exits 130, uploads `status: error` with no findings, reddens its leg and fails `Panel integrity`. Shared by the cell's in-step retries, so it bounds attempts + backoff. Derives three more caps that cannot be set alone: cell job = this + 15, `Run judge` step = max(30, this × 2), judge job = that + 10. At the default: 15 / 30 / 30 / 40, today's values exactly. Preflight bounds it 10–45. |
| `skip_bot_branch_prefixes` | `ci/bump- chore/refresh- auto/refresh-` | Skip the panel when the PR author is a Bot **and** the head branch starts with one of these prefixes (machine pin bumps / catalog refreshes). `''` reviews every bot PR. |
| `diff_size_cap` | `5000` | Max counted changed lines (after generated-file exclusion and comment discounting); larger PRs are skipped. |
| `ignore_comments` | `true` | Discount blank/comment-only lines from the size count (count-only; the panel still sees them). |
| `review_label` | `cursor-review` | Label whose addition triggers the review. |
| `extra_generated_globs` | `**/node_modules/**`<br>`**/dist/**`<br>`**/vendor/**`<br>`**/*.generated.*`<br>`**/*.min.js`<br>`**/*.min.css` | Extra globs the shared `check-pr-size` classifier treats as generated — excluded from BOTH the size count and the reviewed diff. Setting it **replaces** the defaults; re-state them verbatim. Path shape is load-bearing both ways: a pattern with no `/` matches only the base name (bare `node_modules` excludes nothing under the directory), while a pattern **with** a `/` is anchored to the full repo-relative path unless it opens with `**/` (`data/gen.json` misses `pkg/x/data/gen.json`). `.claude` is deliberately absent — see [the setup guide](../../docs/callers/cursor-review.md). |
| `extra_lockfiles` | `''` | Extra lockfile **base names** for the classifier, on top of its built-ins (`go.sum`, `go.work.sum`, `package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `Cargo.lock`, `poetry.lock`, `uv.lock`). Anything else — `Gemfile.lock`, `composer.lock`, `Pipfile.lock`, `bun.lock`, `flake.lock`, `gradle.lockfile` — is **not** built in and must be listed here. A path (anything containing `/`) is rejected. |
| `diff_excludes` | `''` | Pathspecs excluded from the reviewed diff ONLY (not the size count) — back-compat escape hatch; prefer `extra_generated_globs`. Entries need pathspec-magic (`:!…`); a plain path excludes nothing. One caveat before you empty it: if `check-pr-size` itself fails, the run degrades to rebuilding the patch as `git diff "$BASE...$HEAD" -- . $DIFF_EXCLUDES`, where **only `diff_excludes` applies** and the classifier globs are not consulted — so on a degraded run a caller that moved everything to `extra_generated_globs` feeds its vendored/minified trees to every panel cell plus the judge. Keeping the heaviest trees listed in both inputs is the belt-and-braces option. |
| `workflows_ref` | **required** (no default) | Ref this directory's prompts/scripts are loaded from. Must be the same commit SHA as your `uses:` pin — omit it and the run fails fast, because pinning `uses:` while loading scripts from a mutable branch defeats the pin. |
| `bot_app_id` | `''` | Optional GitHub App ID; when set (with `BOT_APP_PRIVATE_KEY`), the review posts under that App's identity instead of `github-actions[bot]`. |
| `ledger_prior_review` | `true` | Give each round the prior rounds' findings + author replies, so a refuted or deferred finding is not re-litigated. |
| `run_without_label` | `false` | Run on plain PR events instead of requiring the trigger label. Also requires widening the caller's `types:` — see [the setup guide](../../docs/callers/cursor-review.md). |
| `blocking` | `false` | Adds the fail-closed **Blocking gate** check: red while any cursor-review finding thread is unresolved and non-outdated, and red when the round that should have produced those threads did not land (including an over-cap skip). Blocking the merge additionally requires marking that check required in the caller's ruleset — see [the blocking section above](#optional-make-the-review-blocking). |
| `approve_max_severity` | `''` (off) | Opt-in auto-approve: `medium`, `low` or `nit` → the bot approves (pinned to the reviewed commit) when every finding is at or below it and requests changes when any is above; anything else fails the run. Read the trust model in [the setup guide](../../docs/callers/cursor-review.md#auto-approve) first — the approval is no stronger than push access. |
| `approve_authors` | `''` (everyone) | Per-author opt-in: comma- or space-separated logins. An unlisted PR author gets auto-approve off — `approve_gate` `off`, no review event, threads still posted, and `decide` withdraws the approver's own earlier approvals and dismisses its own REQUEST_CHANGES (narrowing the list moves no head SHA). A non-empty list that names nobody (`,`, `@`) fails closed; an empty list is everyone. Resolved once in the `gate` job (`approve_author_ok`) and passed to `decide` as `--author-enabled`. |
| `approve_scope` | `delta` | Rounds 2+ of auto-approve gate only on findings inside the verified incremental block, live re-raises of unresolved threads (by `repeat_of`, or by landing on the path and line of an earlier round's still-open thread), and High/Critical anywhere; the rest post as threads marked non-blocking and are never auto-resolved. Fails closed to `full` (every finding counts) on round 1, an unavailable/discarded/empty block, a block naming an unparseable path, an unknown ledger, an unreadable list of earlier open threads, or an explicitly empty value. |
| `defer_approval` | `false` | For a caller that runs cursor-approve after this workflow: an APPROVE outcome still reports `approve_gate` = `pass` but posts no approval and resolves no thread, and withdraws the approver's own earlier auto-approvals and requests for changes, so cursor-approve's decide is the only approver. Pass the workflow's `approve_scope_effective` output (the scope `decide` actually gated under, `full` on any fallback) to cursor-approve's `approve_scope`, so its resolution honours non-gating marks only after a `delta` round. |
| `resolve_below_threshold_on_post` | `false` | Opt-in: after every posted round, whatever it decided, resolve the posting identity's own at-or-below-`approve_max_severity` threads with a "not actioning" reply (`auto-approve.py resolve-below`), instead of waiting for an approving round with nothing above the threshold open. Same per-thread rules as the approve-time sweep; nothing while `needs-human-review` / `skip-cursor-review` is on the PR. Resolves as the `bot_app_id` App first, then `APPROVER_TOKEN`, then `GITHUB_TOKEN`. No effect without `approve_max_severity`. |
| `approve_max_failed_reviewers` | `0` | Errored panel reviewers (status `error`) auto-approve tolerates before withholding its decision. `0` → any reviewer that did not complete means no decision. Never tolerates another status, more than N, or a review type with no completed reviewer; tolerated cells are named in the decision. |
| `rereview_command` | `''` (off) | A comment command, e.g. `/review`, asking for another round on the **same commit**. Empty leaves the same-commit dedupe absolute. Needs the SAME value on [`cursor-review-auto-label.yml`](../../docs/callers/cursor-review-auto-label.md) plus `issue_comment` in that caller's triggers: that half re-applies the label (removing it first, since adding a label already present raises no event), this half stops the dedupe from skipping the round it starts. Setting one alone is a silent no-op. The command must be the first token of the first line, and the commenter's association must be `OWNER`, `MEMBER` or `COLLABORATOR` — not the opted-in roster. The request must postdate the review it overrides, so one request buys one round; `max_rounds` still applies. Exists because the documented alternative cannot work: the consolidated review is `COMMENTED`, which GitHub will not dismiss. See [the setup guide](../../docs/callers/cursor-review.md#asking-for-another-round-on-the-same-commit). |
| `auto_retry_errored_rounds` | `false` | Opt-in: re-run a round the PANEL broke (reviewer cells `error`) rather than leaving a standing block for a human to relabel. Bounded by the same one-per-PR budget as the moved-head retry (`AUTO_RETRY_MARKER` on decide's own block), by `max_rounds`, and by `can_relabel`. Never fires for a structural cause, findings above the threshold, or a zero-completed-reviewer panel: all cells failing together is treated as a systemic service, credential or account outage until a human verifies recovery. Its force signal at the gate is that marked block — decide's own shape, not dismissed, newer (by review id) than the newest consolidated review for this commit, and authored by a Bot or by the identity that applied the label (the APPROVER_TOKEN case) — NOT the `rereview_command` comment path, which stays authorized by comment association alone. No effect without `approve_max_severity`. |
| `auto_retry_delay_minutes` | `0` | Minutes an automatic retry waits before relabelling (`0` = immediately, the prior behaviour). Clamped to 30 in the workflow and again in `card.py`'s sentence, so the card cannot promise a longer wait than the one taken; unparsable → no wait. Costs runner-minutes while it sleeps. No effect without `approve_max_severity` and `auto_retry_errored_rounds` (or a moved-head retry). |
| `auto_rereview_after_dismissal` | `false` | When `dismiss-stale-approval` finds the card approving a commit that is no longer the head, start the next round itself: the job sets `auto_rereview`, and the `auto-rereview` job waits, re-reads the PR, the card and its timeline (`auto-approve.py auto-rereview`), and relabels once per head. The card is marked stale whether or not this is on (`mark_card_stale`). |
| `auto_rereview_delay_minutes` | `10` | The `auto-rereview` job's debounce, clamped to 30 in the workflow and in `card.py`'s sentence; unparsable → no wait. |
| `approve_only_on_push` | `false` | On a push, the `approve-only` job (`auto-approve.py approve-only`, stages `check` and `start` either side of the `auto_rereview_delay_minutes` wait) decides whether the axes alone re-check the head: the card must carry `LANE_MARKER` (written only past a passing panel) and have no edit by any other login in its GraphQL `userContentEdits` (`card_foreign_editors`: write access can edit the card, and a later rewrite would carry a planted marker), its round must be numbered and below `max_rounds`, and the live PR must still qualify. `go` sets the `approve_gate` output to `pass` with no panel and stands `auto-rereview` down; without `go` (not eligible, or `start` stood down after the wait) `auto-rereview` still runs. The head is recorded on the card's re-check sentinel (`card.py`). With `auto_rereview_after_dismissal` too, `mark_card_stale` → `schedule_panel_rereview` handles the other state: a card carrying `PANEL_BLOCKED_MARKER` (only `render_round` writes it, for a `changes_requested` round) gets the stale-head marker and `auto_rereview`, and `cmd_auto_rereview` dates the in-flight check from the approver's last decision. |
| `approve_only_max_runs` | `10` | Re-checks per panel round, read off the re-check sentinel, which names the round it counts for; clamped to `card.RECHECK_HEADS_KEPT` (50), past which the count could not grow. |
| `approve_only_paths` | `''` | With `approve_only_on_push`, bounds the axes-only re-check to pushes that touch nothing outside these globs. After the eligibility blocker passes, `approve_only_paths_scope` reads the compare of `panel_round_head` — the round-sentinel `head` of the newest consolidated review by the panel's poster (`dismiss-stale-approval`'s `poster_login` output, round-cap's identity — no other bot's), which axes-only re-checks never move (the card's `reviewed_sha` they do) — to the head (`compare` via `gh_read`'s `FALLBACK_TOKEN`, i.e. the job's `contents: read`): it re-checks only when `is_ancestor_compare` holds (head strictly ahead — a force-push or divergence falls through) and every changed file's path, plus a rename's `previous_filename`, matches a glob (`glob_matches`). Before that compare it also requires the live base ref to equal `panel_round_base_ref` — the base branch the same round recorded in its sentinel (hex-decoded): a head-to-head compare never sees the base, so a retarget since the round would otherwise let a docs-only compare approve a diff against a base no panel read. A mismatch, or a round from before the base was recorded (`""`), falls through; so does the same ref rewritten under its name: the same round's recorded `merge_base` (`panel_round_merge_base`) must equal the live `base.sha` or be an ancestor of it (`is_ancestor_compare`), so a stacked PR's lower branch rebased, or a base reset or recreated, fails closed, as does an unreadable live base, a missing merge base or an unreadable compare. The base branch merely fast-forwarding on the same ref is not a mismatch. The axes run for minutes after this gate, so cursor-approve's `approve-external` repeats the merge-base half (`external_base_rewrite`) right before its APPROVE POST, and again after it when the base tip moved meanwhile: a same-name rewrite in that window reads `retargeted` and posts no approval, or withdraws the one just posted along with every earlier approval of the head. It reads the round of whichever identity the panel posts as, `github-actions[bot]` included: that record can only refuse an approval, never grant one. A round an edit hid (an edited review by that identity newer than its latest readable round, `panel_round_hidden_by_edit`) refuses too, rather than reading as no record: the start gate may have validated that round. The reason echoes each ref only through `_printable_base` (`REGENERATED_PATH_RE`), so a ref carrying a newline or a `::` command cannot reach the log raw. A missing or non-list `files`, a cut-short file list (≥ `COMPARE_FILE_CAP`), a `renamed` entry without `previous_filename`, a file outside the globs, or a `None` compare keeps the push on the full-round path — never fail open. That path relabels by itself only when `mark_card_stale` sets `auto_rereview` (a stale approval); an axes-red card waits for a relabel. An out-of-scope path is named only when `REGENERATED_PATH_RE` passes it (the name lands in the log and summary). Empty runs every eligible push on the axes as before. The job summary records the changed-file count and the first out-of-scope path. |
| `carry_forward_unchanged_diff` | `false` | Opt-in: `dismiss-stale-approval` re-approves the live head before dismissing when the PR's own changes (compare API, merge base → head, hunk line numbers ignored, headings and inter-hunk distances kept) equal the ones the approving round reviewed under a threshold no looser than today's — the stacked-PR rebase, re-merge or retarget. What the round reviewed comes only from the approver's own records: the merge base the approval recorded (`approval_merge_base`, when the compare API and the round's sentinel agree — the sentinel can veto a record, never supply one) or what a carried approval copied forward (`carry_baseline`), and the compare API must show it as an ancestor of the reviewed commit; an approval with neither never carries. Only under `pull_request_target`, only for the approver's latest verdict, failing closed (dismissing as before) on anything it cannot compare (`try_carry_forward`); `mark_card_stale` leaves the card alone while such an approval stands. See [the setup guide](../../docs/callers/cursor-review.md#auto-approve). |
| `carry_forward_regenerated_globs` | `''` | With `carry_forward_unchanged_diff`, `regenerated_only` also carries when the set of (name, previous name, status) is unchanged, every file whose patch differs matches a glob (`matches_regenerated_glob`), and every commit the live compare lists beyond what the reviewed commit reaches is a merge with a parent outside that list, i.e. on the base (`only_merges_from_base`; a cut-short list, a retarget or a reviewed commit the head no longer contains fails closed). The carried body and the log name the files. Their content is not re-reviewed, so a glob must only name files a required CI check regenerates and verifies from code. |
| `max_rounds` | `5` | Per-PR review-round cap; `0` → none. Counts the posting identity's consolidated reviews since `needs-human-review` was last removed, except a round whose own decision found the PR head had moved (a push superseded it), at most once per reviewed commit and at most `max_rounds` times; at or over the cap the panel is skipped, the PR is labelled `needs-human-review`, one comment lists the latest round's open findings above the threshold, and the `approve_gate` output is `capped`. Fails open on a read error. See [the setup guide](../../docs/callers/cursor-review.md#round-cap-and-the-approve_gate-output). |
| `runs_on` | `'"ubuntu-latest"'` | JSON-encoded `runs-on` (same shape as `cursor-review-auto-label.yml`'s) for the four credential-free heavy jobs only: `diff-size`, `preflight`, the `review` panel and `consolidate`. The gate, ledger, Slack notices and every job holding the App token or `pull-requests: write` stay on GitHub-hosted `ubuntu-latest`. Those four run models with unsandboxed shell over PR code, so use a self-hosted pool only if each job gets a fresh pod (fresh filesystem and `$HOME`), holds no cloud identity or token, and can't reach private networks or the metadata server. The image must be linux/x64 with bash, git, curl, jq, python3, gh, tar and GNU coreutils. |
| `approver_environment` | `''` | The caller-repo environment holding `APPROVER_TOKEN` (an environment secret, base-branch-only deployment policy), declared on `post-review`, `dismiss-stale-approval`, `auto-retry`, `auto-rereview`, `approve-only` and `axes-closeout` only (and passed to cursor-approve.yml from `approve-start-early`, which declares it there), and only under `pull_request_target`. Pair with a `pull_request_target` caller — see the [trust model](../../docs/callers/cursor-review.md#trust-model). |
| `axes_alongside_panel` | `false` | Start cursor-approve's `start` phase (`approve-start-early`, a nested `uses: ./.github/workflows/cursor-approve.yml` with `approve_gate` `pending`, or `capped` at the cap) right after `round-cap`, and the `axis-correctness` / `axis-conformance` nested calls beside the panel; `axes-closeout` (`card.py closeout`, `!cancelled()`) rewrites the still-pending start card THIS run wrote to `no_decision`/`push_then_relabel` when the round's `approve_gate` is not `pass`, or an axis job did not succeed (`axes_ok` false). The start needs `defer_approval`, runs after `dismiss-stale-approval` (and before `post-review`), and only for a round within the diff-size cap with a passing preflight (or the capped hand-off); cursor-approve's start validates `axes` (a non-empty subset of correctness,conformance) and the axis jobs read its normalized `axes` output. A `pending` card carries no `LANE_MARKER`, so `approve-only` never reads an undecided round as a passed panel. None of the four is in `panel-integrity`'s or `blocking-gate`'s `needs:`. Output `axes_started` = `approve-start-early`'s result; `axes_ok` = every axis job `success` or `skipped` (the caller's decide must skip on `false`: run-global artifact names let a job beside the axes claim `axis-<name>` first). Every job is `if: inputs.axes_alongside_panel && …`. See [the guide](../../docs/callers/cursor-approve.md#axes-alongside-the-panel). |
| `axes` | `correctness,conformance` | With `axes_alongside_panel`: the start card's axis list (cursor-approve `axes`); a non-empty subset of `correctness` and `conformance`, else the start fails. |
| `axis_prior_rounds` | `0` | With `axes_alongside_panel`: `prior_rounds` for the start phase and both axes. |
| `axis_direct_model` | `''` | With `axes_alongside_panel`: the axes' `axis_direct_model` (direct Anthropic API, `ANTHROPIC_API_KEY`). |
| `byok` | `false` | Bring-your-own-key: `CURSOR_API_KEY` is the PR author's own key, resolved by the caller; empty = the author has none, so the panel is skipped with a sticky comment. See [the caller guide](../../docs/callers/cursor-review.md#byok). |
| `byok_help` | `''` | With `byok`: markdown appended to the missing-key comment (who to ask, an onboarding link). |

### `workflows_ref` must equal the `uses:` pin

The two pins are checked against each other at run time, not just documented. Every job that checks this directory out runs a `Require a pinned workflows_ref` step that rejects an empty value and then compares the ref to `job.workflow_sha` — the commit the caller's `uses:` line resolved to. That value is computed by the runner from the `uses:` line, so a caller cannot set it, which is what makes "the prompts come from the commit you pinned" a checked fact rather than a convention. A mismatch fails the job: otherwise a caller pinned to one commit would have its PR judged by another commit's prompts, scripts and model list.

Two deliberate holes. A runner older than Actions v2.334.0 supplies no `job.workflow_sha`, so the comparison cannot be evaluated at all — that case **warns and continues** rather than failing, since a property that could not be measured is not evidence of a violation. (GitHub stops queueing jobs to a self-hosted runner more than 30 days behind the latest release, and the hosted `ubuntu-latest` the other jobs use is always current, so even a caller's `runs_on` pool reaches it only transiently.) And the `Prior-review ledger` job is exempt from the guard entirely — it must never fail the run, because the review matrix `needs:` it — so it downgrades the same mismatch to a `::warning::` in its own log. That warning is the one signal a caller gets when the label gate skipped every guarded job.

**Fixing a red run:** set `uses:` and `workflows_ref` to one and the same 40-hex SHA. They drift when only one of them gets bumped — the `bump-callers` fleet rewrites both together, but Dependabot rewrites only `uses:`, so a caller that lets Dependabot bump this reusable needs an `ignore` entry for `Comfy-Org/github-workflows` in its `dependabot.yml`.

### Over the diff-size cap

A PR whose counted diff exceeds `diff_size_cap` gets **no review panel**, and
that skip is not a failure — the run is green either way. So it announces itself
rather than passing for a clean review: the *Diff size check* job emits a
`::warning::` annotation and a step-summary block naming the counted total and
the cap (both credential-free, so they reach Dependabot PRs, whose runs can't
read Actions secrets), and a separate `over-cap-comment` job upserts one sticky
PR comment saying no panel ran. Get the PR under the cap and re-trigger, and
that same comment flips to ✅ instead of stacking a second one; it never posts on
a PR that was under the cap all along. Neither half reaches a **fork** PR — the
gate skips a cross-repo head before the size check runs at all, so a fork PR is
skipped for being a fork, not for its size.

The comment posts as the bot app when one is configured (`bot_app_id` +
`BOT_APP_PRIVATE_KEY`) and as `github-actions[bot]` otherwise, so it works in the
default configuration; the sticky finder matches both logins, so switching
identities updates the existing comment rather than posting a second one. If the
API write fails the job degrades to the annotation + summary and logs why. Mint
and upsert are both `continue-on-error`: the size verdict lives in the
`diff-size` job, so the comment path can never redden a run.

### Escape hatches

- **Skip a PR**: add the `skip-cursor-review` label. It wins even if the trigger
  label is present, and — on a caller pinned past the reusable's own
  `cursor-review-reusable-*` concurrency group — it also **cancels a panel that
  is already running**, since the veto label and the trigger label share one
  concurrency slot. Cancellation is asynchronous, so the vetoed run keeps
  unwinding for a moment; under `blocking: true` that leaves the gate's verdict
  racy for a beat (see the blocking-gate gotchas in the caller guide). The veto
  also withdraws the bot's standing auto-approval and its own standing
  request-changes (the **Dismiss stale auto-approval** job runs on the
  `labeled` event). Removing it (while the
  trigger label is on) starts a run.
- **Re-review after changes**: push commits. The new HEAD SHA bypasses the
  idempotency check and a re-applied label runs a fresh panel.
- **Re-review unchanged content**: set `rereview_command` (e.g. `/review`) on
  BOTH `cursor-review.yml` and `cursor-review-auto-label.yml`, then comment it
  as an OWNER / MEMBER / COLLABORATOR. Dismissing the existing review — what
  this said before — cannot be done: the consolidated review is posted
  `COMMENTED`, and GitHub dismisses only `APPROVED` and `CHANGES_REQUESTED`
  ones, so without the command the only re-review is a new commit. See
  [the caller page](../../docs/callers/cursor-review.md#asking-for-another-round-on-the-same-commit).

## Customizing the review

Because the prompts and scripts are the single source of truth, tuning the
review for everyone is a normal PR to this directory:

- Sharpen what the panel looks for → edit the `prompt-*.md` files.
- Change the consolidation bar (severity, dedup, what counts as actionable) →
  edit `prompt-judge.md`.
- Swap or add a lab → edit the matrix in
  [`cursor-review.yml`](../workflows/cursor-review.yml) and the lab list in
  `prompt-judge.md`.

Consumers pinned to a SHA pick up changes when they bump the SHA; consumers on a
floating major tag pick them up on the next run.
