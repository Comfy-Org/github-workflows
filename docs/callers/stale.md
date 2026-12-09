# `stale.yml` — stale-PR (and opt-in stale-issue) sweeper + Slack digest

Read [the shared caller contract](README.md) first.

## What it does

Closes PRs by one of two rules, chosen by `close_mode`, then posts a Slack
digest of what it touched.

- **`inactivity`** (default, unchanged): [`actions/stale`](https://github.com/actions/stale)
  labels a PR `stale` after `days_before_pr_stale` days without updates and
  closes it `days_before_pr_close` days later. Any commit or comment resets the
  clock.
- **`age`**: any open PR created more than `max_pr_age_days` (default `14`)
  days ago is closed with `age_close_pr_message`, **even if it was updated
  recently**. Agent loops can keep pushing to a PR that nobody merges or
  reviews, so an inactivity clock never runs out for it. actions/stale measures
  `updated_at`, so this mode is a separate `github-script` step. There is no
  warning label first: the close comment explains the rule and the opt-out,
  and a PR can be reopened with the opt-out label. `days_before_pr_*` are
  ignored in this mode.

Both modes honour the same exemptions: `opt_out_label`, `exempt_pr_labels`,
drafts (when `exempt_draft_pr: true`), milestones, assignees. Both respect
`operations_per_run` (oldest PRs first; the rest wait for the next run) and
`dry_run`. In age mode a dry run lists the would-close PRs in the job log and
the run's job summary. Issues follow `days_before_issue_*` in either mode.

The digest names the source repo in the header **and on every PR line**
(`your-org/your-repo#123`), so batches from different repos posted to the same
channel stay unambiguous line by line.

Issues are never marked or closed while `days_before_issue_stale` and
`days_before_issue_close` are both `-1` (the default). Keep both at `-1` to
disable automatic marking and closing: `-1` on the stale threshold only stops
new marking, so an issue already labelled stale still closes if the close
threshold is `0` or more. Activity on an issue that already carries the stale
label still removes that label either way.

Anything labelled `keep-open` (the `opt_out_label` input) is never marked stale
and never closed. See [How to opt out](#how-to-opt-out).

Inactivity mode:

```mermaid
flowchart TD
  A[Open PR / issue] --> B{Has opt_out_label<br/>or an exempt label?}
  B -- yes --> S[Skipped: never marked, never closed]
  B -- no --> C{Inactive ≥ days_before_*_stale?}
  C -- no --> A
  C -- yes --> D[Label stale + comment]
  D --> E{Activity before<br/>days_before_*_close?}
  E -- yes --> F[stale label removed, clock resets] --> A
  E -- "opt-out label added" --> S
  E -- no --> G[Closed + comment]
```

Age mode (PRs only):

```mermaid
flowchart TD
  A[Open PR] --> B{Has opt_out_label, exempt label,<br/>exempt milestone/assignee,<br/>or draft with exempt_draft_pr?}
  B -- yes --> S[Skipped: never closed]
  B -- no --> C{created_at older than<br/>max_pr_age_days?}
  C -- no --> K[Left open; recent activity is irrelevant]
  C -- yes --> D{dry_run?}
  D -- yes --> R[Listed as 'would close' in log + job summary]
  D -- no --> G[Closed + comment explaining the rule<br/>and how to opt out; Slack digest]
  G -. "add opt_out_label, reopen" .-> S
```

## Prerequisites

`secrets.SLACK_BOT_TOKEN` is optional. Without it the sweep still runs and only
the Slack heads-up is skipped.

## Caller

`.github/workflows/stale.yml`:

```yaml
name: Stale PRs

on:
  schedule:
    - cron: '0 3 * * *'
  workflow_dispatch:
    inputs:
      dry-run:
        description: Preview without applying
        type: boolean
        default: false

permissions:
  pull-requests: write
  issues: write            # required by actions/stale even for PR-only runs

concurrency:
  # stale.yml declares no group of its own, so a caller-level group is safe.
  group: stale
  cancel-in-progress: false

jobs:
  stale:
    uses: Comfy-Org/github-workflows/.github/workflows/stale.yml@<full-commit-sha>
    with:
      slack_channel: <YOUR_CHANNEL_ID>     # see the gotcha below
      dry_run: ${{ inputs.dry-run || false }}
    secrets:
      SLACK_BOT_TOKEN: ${{ secrets.SLACK_BOT_TOKEN }}
```

### Example: age-based closing, replacing a hand-rolled `actions/stale` copy

Some Comfy-Org repos carry their own copy of this sweep (daily 03:00 UTC, 14 + 14
days of inactivity, drafts **included**, a `#proj-cloud` digest). This caller
moves them to **age-based** closing: any PR open longer than 14 days is closed
regardless of activity, unless it carries `keep-open` or another exempt label.
That is a deliberate policy change, so manual runs default to a dry run. Do the
first scheduled run only after a dry run's job summary has been checked.

Drafts count: `exempt_draft_pr: false`, as in the hand-rolled copies. The
reusable's default is `true`.

```yaml
name: Stale PRs

on:
  schedule:
    - cron: '0 3 * * *'   # daily 03:00 UTC
  workflow_dispatch:
    inputs:
      dry-run:
        description: Preview without applying
        type: boolean
        default: true      # manual runs preview by default

permissions:
  pull-requests: write
  issues: write

concurrency:
  group: stale
  cancel-in-progress: false

jobs:
  stale:
    uses: Comfy-Org/github-workflows/.github/workflows/stale.yml@<full-commit-sha> # v1
    with:
      slack_channel: C08V9NDB3B4           # #proj-cloud
      close_mode: age                      # close by created_at, not inactivity
      max_pr_age_days: 14
      exempt_draft_pr: false               # drafts count
      # Copies that never listed do-not-merge should pass the list without it:
      # exempt_pr_labels: pinned,security,work-in-progress,wip,dependencies
      dry_run: ${{ inputs.dry-run || false }}
    secrets:
      SLACK_BOT_TOKEN: ${{ secrets.SLACK_BOT_TOKEN }}
```

Everything else (`operations_per_run: 30`, issues disabled, all milestones
exempt) is already the default.

Two things to check before the first live run. First, the default
`exempt_pr_labels` includes `wip` and `work-in-progress`, so a PR carrying
either one is never closed by age. If agent-generated PRs apply those labels,
pass a list without them. Second, the first live run on a repo with a backlog
closes every non-exempt PR older than 14 days, up to `operations_per_run`
(30 operations, about 14 PRs) per run, and the rest on later days. To keep the
old inactivity policy instead, drop `close_mode` (it defaults to `inactivity`).

## Required permissions

```yaml
pull-requests: write
issues: write
```

`issues: write` is required by `actions/stale` itself even on a PR-only run.

The workflow never deletes the head branch of a closed PR. That needs
`contents: write`, which this workflow does not request: a reusable workflow
cannot ask for more than its caller grants, so requesting it would fail every
caller that grants only the two scopes above.

## Inputs

| Input | Default | Notes |
|---|---|---|
| `slack_channel` | an internal Comfy-Org channel id | **Set this explicitly.** See below. |
| `days_before_pr_stale` | `14` | Inactivity before labeling. |
| `days_before_pr_close` | `14` | Further inactivity before closing. |
| `stale_pr_label` | `stale` | The label applied. |
| `exempt_pr_labels` | `pinned,security,work-in-progress,wip,dependencies,do-not-merge` | Never swept. Passing your own value **replaces** this list — re-state the entries you still want. `opt_out_label` is always added on top. |
| `opt_out_label` | `keep-open` | Never marked or closed, PR or issue. Always appended to both exempt lists. Must be one non-empty label name; an empty or comma-containing value fails the run. |
| `close_mode` | `inactivity` | `inactivity` (actions/stale, updated_at clock) or `age` (close PRs older than `max_pr_age_days` by created_at, regardless of activity). Any other value fails the run. |
| `max_pr_age_days` | `14` | Age mode only. Positive whole number. |
| `age_close_pr_message` | *(see workflow)* | Age mode only. `{days}` and `{opt_out_label}` are substituted. |
| `exempt_draft_pr` | `true` | `false` sweeps drafts like ready PRs. |
| `exempt_all_milestones` | `true` | Skip anything with a milestone. |
| `exempt_milestones` | `''` | Comma-separated milestone titles to skip (when `exempt_all_milestones: false`). |
| `exempt_assignees` | `''` | Comma-separated logins; anything assigned to one is skipped. |
| `operations_per_run` | `30` | API-operation cap per run; the rest waits for the next run. |
| `days_before_issue_stale` | `-1` | `-1` stops new stale marking only. An issue already labelled stale still closes per `days_before_issue_close`; set both to `-1` to disable automatic marking and closing (activity still removes an existing stale label). |
| `days_before_issue_close` | `-1` | `-1` never closes issues; `0` closes an issue in the same run that marks it stale. |
| `stale_issue_label` | `stale` | Label applied to a stale issue. |
| `exempt_issue_labels` | `pinned,security` | Like `exempt_pr_labels`, for issues. `opt_out_label` is always added. |
| `stale_pr_message` | *(see workflow)* | Comment posted when labeling. |
| `close_pr_message` | *(see workflow)* | Comment posted when closing. |
| `stale_issue_message` | *(see workflow)* | Comment posted when labeling an issue. |
| `close_issue_message` | *(see workflow)* | Comment posted when closing an issue. |
| `dry_run` | `false` | Report without labeling or closing. In age mode the would-close list goes to the job log and job summary. No Slack digest. |

Every input added after the first release defaults to the behavior from before
it became an input. An existing caller sees one change only: PRs labelled
`keep-open` are now skipped.

## How to opt out

Add the **`keep-open`** label (or whatever the caller set as `opt_out_label`) to
the PR or issue. From the next run on it is never marked stale and never closed.
That includes a PR already labelled `stale`: the exempt check runs before the
close check. You can remove the `stale` label yourself; the label is harmless
once the PR is exempt.

In age mode the label is the only way for a PR older than `max_pr_age_days` to
stay open: commits and comments do not count. If a PR was already closed for
age, add the label and reopen it. The next run skips it.

The label has to exist in the repo before anyone can apply it. Create it once
(`gh label create keep-open --description "Never auto-close as stale"`), and say
in your CONTRIBUTING how to use it.

To exempt more labels, add them to `exempt_pr_labels` / `exempt_issue_labels`.
The opt-out label is appended to those lists automatically, so overriding them
cannot drop it.

**Exempting authors (e.g. `dependabot[bot]`).** `actions/stale` has no author
filter, so this workflow has none either. Dependabot labels its PRs
`dependencies`, which is already in the default `exempt_pr_labels`. For other
bots, have them apply a label and list it there.

## Gotchas

**Always set `slack_channel` explicitly.** The default is Comfy-Org's internal
channel id. A caller outside that workspace inherits it, tries to post somewhere
it has no business posting, and gets a confusing Slack API error rather than a
clear misconfiguration.

**Dry-run first, on a repo with a backlog.** `dry_run: true` shows you the set it
would label and close. On a repo with old open PRs, the first live run can close a
lot at once — and closing someone's six-month-old PR without warning is a people
problem, not a CI problem.

**`exempt_pr_labels` is your safety valve.** Add whatever your repo uses for
long-lived work before the first live run, not after.
