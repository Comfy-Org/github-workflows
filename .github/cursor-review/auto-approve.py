#!/usr/bin/env python3
"""Opt-in auto-approve: turn a cursor-review round into an approval decision.

Used by cursor-review.yml when the caller sets `approve_max_severity` (and,
for ``round-cap``, `max_rounds`), and by cursor-approve.yml (``approve-external``).
Eight subcommands, each run from a job that checks out NO PR code:

``decide`` (in `post-review`, after the consolidated review is posted)
    APPROVE when every finding of this round is at or below the threshold and
    nothing below says "don't trust this round"; REQUEST_CHANGES when any finding
    is above it; otherwise no decision, which leaves a standing REQUEST_CHANGES
    (see below). The review is pinned (`commit_id`) to the commit the panel
    reviewed. With ``--card true`` it then writes cursor-approve's status card
    (``.github/cursor-approve/card.py``) for the outcome — every outcome except
    an author ``approve_authors`` does not list. Every review it posts links
    that card (BE-20246). On a PR's first round there is no card yet, so it
    creates a pending one just before the review (``review_card_url``): a
    review edited afterwards to add the link would read as stale, or never be
    withdrawn. An APPROVE (here or in ``approve-external``) also records the
    merge base its round diffed against, once GitHub's compare API and the
    round's sentinel agree on it (``approval_merge_base``, BE-20585): the only
    baseline ``dismiss-stale`` will carry it forward from.

``dismiss-stale`` (in `dismiss-stale-approval`, on every same-repo
`pull_request` event of an open PR; ``--all-approvals`` on a base retarget)
    Dismiss this identity's own auto-approve APPROVALS that are stale against
    the PR's LIVE state: not on its current head, or recorded (``BASE_MARKER``)
    against a base other than its current one — and, on a retarget, every one
    of them, for approvals posted before the base was recorded. Staleness is
    read from the PR, not from the event payload, so whichever event runs next
    redoes a dismissal a cancelled run left undone. (Only when the PR cannot be
    read does it fall back to the event's head, skipping the base check.) A stale marked approval by
    ANY OTHER login — one this run cannot act as (a rotated identity, or a run
    without the approver's secrets) — turns the job red rather than passing
    unchecked. The caller's ruleset may keep an
    approval valid across pushes (`dismiss_stale_reviews_on_push: false`), so the
    bot has to withdraw its own. The job runs whether or not
    `approve_max_severity` is still set: unsetting it is the kill switch for NEW
    approvals, and must not also stop old ones from being withdrawn.
    CHANGES_REQUESTED is deliberately NOT dismissed on a push: under the
    label-triggered caller a push starts no new round, so dismissing it would let
    any trivial push clear the bot's veto. Only a later round's own review event
    supersedes it (GitHub counts a reviewer's most recent review) — unless no
    round is coming: on a PR labelled ``skip-cursor-review`` or
    ``needs-human-review``, or with ``--threshold ''`` (the caller's
    ``approve_max_severity`` is empty), this identity's own marked, unedited
    REQUEST_CHANGES are dismissed too (``withdraw_handed_off_blocks``).
    With ``--carry-forward true`` (the workflow's `carry_forward_unchanged_diff`,
    BE-20585) this identity's latest verdict, when it is a stale approval, is
    first offered to ``try_carry_forward``: when the PR's own changes are
    identical to the ones a round reviewed (from the merge base that approval
    recorded) — a rebase or re-merge onto a moved base, or a retarget once a
    lower stacked PR landed — the approval is re-posted on the live head, and
    only then is the stale one dismissed. Only under ``--event-name
    pull_request_target``; the carry-forward section below lists every
    condition. ``--carry-forward-regenerated-globs`` (the workflow's
    `carry_forward_regenerated_globs`, empty by default) lets a push of nothing
    but merges from the base carry when only files those globs name differ.

``round-cap`` (in `round-cap`, before the panel starts)
    Count the consolidated reviews the posting identity has already left on
    this PR — only those after the most recent removal of ``needs-human-review``,
    so removing the label resets the cap. At or over `max_rounds`, label the PR
    ``needs-human-review`` (creating the label if missing), post ONE comment
    listing the latest round's open findings above the threshold (at most once
    per cap, keyed on ``ROUND_CAP_MARKER``), and tell the workflow to skip the
    panel. A read failure fails OPEN — the panel runs, as it did before the cap
    existed — because a cap nobody can count is not evidence of a runaway loop.
    So does a label that cannot be applied: the label is the only reset, and a
    cap with nothing for a human to remove would never lift.

``approve-external`` (in cursor-approve.yml's decide phase)
    Post an APPROVE decided outside cursor-review (by
    ``.github/cursor-approve/aggregate.py``) under the same protections — see
    ``cmd_approve_external``. Given ``--threshold`` and ``--poster-login``, an
    APPROVE that survives the re-check auto-resolves threads exactly as
    ``decide`` does (below). ``--approve-scope`` carries the round's
    ``approve_scope_effective``: only ``delta`` lets a marked non-gating thread
    above the threshold stop blocking that resolution; empty or absent is ``full``.
    An outcome that withholds (``EXTERNAL_BLOCK_OUTCOMES``) leaves the same
    standing REQUEST_CHANGES a no-decision ``decide`` does (BE-19489); one that
    hands the PR to a human (``needs_human``, ``vetoed``) withdraws it instead.
    The approval and that block both link the card ``--card-url`` names.
    Nothing here knows whether the round's PANEL passed: the caller's
    ``approve_gate == 'pass'`` ``if:`` on its decide job is the ONLY
    panel-pass guard, and it must stay on that job in every mode — under
    cursor-review's ``axes_alongside_panel`` the axes (and their artifacts)
    exist before the panel has decided, so a decide that ran on any other
    gate would approve on the axes alone.

``auto-rereview`` (in `auto-rereview`, after the dismissal's debounce)
    Start the round a dismissal left wanting, once per head — see
    ``cmd_auto_rereview``. Everything is re-read live after the wait, and
    anything unreadable stands down: the head must still be the dismissed one,
    the PR open, not a draft, carrying no veto label and under `max_rounds`,
    the approver's card must still be the stale card for that head with no
    automatic round recorded against it, and no round may have started since
    the approval that card reports. The head goes on the card BEFORE the
    relabel, so a later waiter reads that record and never starts a second
    round for the same head.

``approve-only`` (in `approve-only`, stage ``check`` before the debounce,
``start`` after it)
    `approve_only_on_push`: on a push past a round whose panel passed, hand the
    new head to the axes alone — see ``cmd_approve_only`` and the block comment
    above it. ``check`` answers only whether the push is eligible (the
    `eligible` output, which gates the debounce and ``start``) and announces
    the re-check on the card; ``start`` re-reads everything live and writes
    `go`, which sets cursor-review's ``approve_gate`` to ``pass`` with no panel,
    so the caller's existing cursor-approve jobs judge the pushed commit, and
    which alone stands ``auto-rereview`` down — not `eligible`, so a ``start``
    that stands down after the debounce still leaves the full round. It
    records the head on the card's re-check sentinel first — the record that
    stops a second re-check of the same head. No consolidated review is posted,
    so such a push never consumes `max_rounds`. Eligibility is read from the
    approver identity's own card and the live PR only, never from PR content,
    and anything unreadable is "not eligible".

``auto-retry`` (in `auto-retry`, last, after every job that reports on the round)
    Re-run a round the head outran, or (with ``--retry-errored-rounds true``)
    a same-head round whose reviewers ERRORED: take the review label off the
    PR and put it back — see ``cmd_auto_retry`` and ``auto_retry_eligible``. Only ``decide`` asks for it (`auto_retry`),
    and only once its marked standing block is on the PR. The relabel fires
    ``unlabeled``/``labeled`` events that land in the caller's
    ``cancel-in-progress`` group, cancelling whatever of this run is still
    going, which is why the job runs last. The write must come from
    APPROVER_TOKEN or the bot App token — a GITHUB_TOKEN-applied label fires no
    run — and the PR is re-read first, so one closed, merged or handed to a
    human during the wait gets no new round. That guard is best-effort: if the
    re-read fails, it warns and relabels anyway.

``withdraw`` (in cursor-approve.yml's start phase)
    Withdraw this identity's own marked approvals while the axes run — see
    ``cmd_withdraw``. ``--approve-gate pending`` (cursor-review's
    ``axes_alongside_panel`` start, its panel still running) is ``pass``.

``decide`` also emits ``approve_gate`` (one of ``APPROVE_GATE_VALUES``) as a
step output, for a downstream workflow that should run only after a round
passed the severity gate:

* ``pass`` — decide() returned APPROVE;
* ``fail`` — REQUEST_CHANGES, or an open thread above the threshold withheld
  approval;
* ``untrusted`` — any trust check below failed, the PR could not be read, or
  the head moved while the review was being posted;
* ``capped`` — the PR carries ``needs-human-review`` (set by ``round-cap``, or
  by a human): it is never approved;
* ``off`` — set by the workflow itself when `approve_max_severity` is empty, and
  by ``decide`` (``--author-enabled false``) when `approve_authors` does not list
  the PR's author: no review event is posted, though the findings still are.

It also emits ``approve_scope_effective`` — the scope the round gated under after
``resolve_scope`` and the open-thread snapshot (``delta``, or ``full`` on every fail-closed fallback and
whenever no decision stands: an exit before the gate decides, a ``none`` decision,
and every later downgrade to ``untrusted`` or ``capped``) — for cursor-approve's ``--approve-scope``.

Fail-closed rules for ``decide``:

* the threshold is not one of ``medium``, ``low``, ``nit`` → exit 2, red;
* ``--author-enabled`` is anything but ``true``, ``false`` or empty → exit 2,
  red, earlier approvals withdrawn;
* the PR carries ``needs-human-review`` → no review event, ``capped``.

An untrusted round never approves (its findings are still on the PR as threads).
Since BE-19489 it does leave a standing REQUEST_CHANGES — the reasons, the
next step, and the usual markers — so a PR whose threads all get resolved still
does not look done when nothing approved it. A later no-decision round replaces
that block (posts its own, then dismisses this identity's older marked ones); a
later approving round — decide's APPROVE, its ``--defer-approval`` path, or
cursor-approve's ``approve-external`` — dismisses it. A ``capped`` round posts
none: the label already hands the PR to a human. A round is untrusted when:

* the judge did not adjudicate (degraded panel-union fallback);
* any panel cell is not ``ok`` (a short panel finding nothing proves nothing) —
  unless ``--max-failed-reviewers N`` (the workflow's
  `approve_max_failed_reviewers`, default 0) tolerates it. Only a cell that ran
  and reported ``status: "error"`` is tolerable, at most N of them, and only
  while every review type (``PANEL_REVIEW_TYPES``) still has an ``ok`` cell. A
  non-dict cell, a missing or unknown status, or an empty panel always
  withholds. Tolerated cells are named in the decision's reason;
* a counted cell's findings artifact may not be its own: a reviewer leg did
  not succeed although every panel cell reports ``ok``, or a record disagrees
  with its artifact name (``--panel-inconsistent``, aggregate-panel.py's step
  output, written before the judge ran; the consolidated file's
  ``panel_inconsistent`` is OR-ed in). A cell can upload a forged ``ok`` under
  another cell's artifact name, and the honest leg's own upload then fails.
  Not re-run automatically — a fresh round runs the same PR content, so a
  forger forges again; the card asks a human to read the red legs;
* the review did not land as resolvable threads (`delivered` is not ``true``,
  or any finding reached the review body only — ``ungated_findings`` > 0 — where
  the open-thread check below cannot see it);
* the PR state or its threads could not be read;
* the PR head moved, or its base branch was retargeted, while the panel ran.
  A push or retarget racing the POST itself is caught by re-reading both after
  the write and withdrawing the review;
* the reviewed diff has no content hunk — every changed path was stripped by
  ``diff_excludes`` or the generated-file classifier (or the change is a pure
  rename / mode / binary change). Zero findings over nothing is not a clean
  review, and those paths can still reach production.

On a trusted round:

* any finding above the threshold, or with a missing / unrecognised severity
  (post-review.py renders those as ``medium``), → REQUEST_CHANGES;
* else an earlier round's thread above the threshold (or unbadged) still open
  — not resolved, not outdated — → no decision (and the standing
  REQUEST_CHANGES above), so a High argued away in a reply cannot be approved
  over;
* else → APPROVE.

After an APPROVE that survived the post-write head/base re-check — and only
then — the poster's own threads (``--poster-login``) whose badge is at or below
the threshold, and in which no other account has commented, are resolved and
then get a reply (``AUTO_RESOLVE_MARKER``) — both as the `bot_app_id` App when
the step passes its token (``RESOLVER_TOKEN``), else as the approver — so a
ruleset that requires resolved conversations does not hold the approval hostage
to nits. If any live thread is above the threshold or unbadged, nothing is
resolved. Each thread is re-read just before it is resolved; at most
``MAX_AUTO_RESOLVE`` per round, stopping after ``MAX_CONSECUTIVE_FAILURES`` in a
row. A failure on one thread is logged and skipped; it never undoes the approval.

An untrusted round (or an open blocking thread) also WITHDRAWS this identity's
own earlier marked approvals, wherever they are pinned: GitHub counts a
reviewer's most recent review, so a round-1 APPROVED would otherwise keep
counting through a degraded re-run at the same head.

``--defer-approval true`` (the workflow's `defer_approval`, for a caller that
runs cursor-approve's axes after this round): an APPROVE outcome still reports
``pass``, but posts NO review and resolves NO thread — it withdraws this
identity's own earlier marked approvals instead, exactly as a no-decision round
does, so cursor-approve's ``approve-external`` is the only thing that ever
approves and no severity-only approval can satisfy branch protection while the
axes judge (or after a failed run that never reaches them). It also dismisses
this identity's own earlier REQUEST_CHANGES, which a posted APPROVE would have
superseded. A withdrawal that fails, or a head/base/label change since the read,
downgrades the gate as on the posting path. REQUEST_CHANGES is unaffected: it
approves nothing.

Trust model: every signal here — findings, panel status, judge status — is model
output over the PR's own content, so a diff that prompt-injects the panel and
judge can steer the round to an approval. The recorded SHA is mutable too — a
review body can be edited by anyone with repo WRITE access (and by the approver
token itself), and `commit_id` cannot cross-check it, since GitHub has already
moved that field to the same head — so an EDITED approval is always treated as
stale, whatever its markers say. Treat the approval as an automated review
signal, not as a substitute for a human reviewer, and read the caller guide's
trust-model section before letting it satisfy a ruleset.

Only reviews authored by the approver login, and carrying ``APPROVE_MARKER`` or
EDITED, are ever dismissed, so a human's review — or another bot's — is never
touched.
"""

import argparse
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.parse

SEVERITY_ORDER = ["critical", "high", "medium", "low", "nit"]
ALLOWED_THRESHOLDS = ("medium", "low", "nit")
APPROVE_MARKER = "<!-- cursor-review-auto-approve -->"
# The commit this decision reviewed, recorded IN the body. A review's API
# `commit_id` cannot be trusted for staleness: with `dismiss_stale_reviews_on_push`
# off, GitHub moves a still-valid approval's `commit_id` forward to each new head
# (seen live: an approval on b01cf98 read back as edaf99f after a push), so a
# commit_id comparison never finds the approval stale.
REVIEWED_SHA_RE = re.compile(r"<!-- cursor-review-auto-approve:sha=([0-9a-f]{40}) -->")
# The base branch a review was posted against, hex-encoded so no ref name can
# close the HTML comment early. dismiss-stale withdraws an approval whose
# recorded base is no longer the PR's base.
BASE_MARKER_RE = re.compile(r"<!-- cursor-review-auto-approve-base:([0-9a-f]*) -->")
# The merge base the approving round diffed against (BE-20585), written by the
# approver identity at approval time and only once GitHub's compare API and that
# round's own sentinel agree on it (approval_merge_base). With the carried
# record below, the only baseline carry-forward will compare against; read from
# the body's leading marker lines alone (leading_markers).
MERGE_BASE_MARKER_RE = re.compile(r"<!-- cursor-review-auto-approve-merge-base:([0-9a-f]{40}) -->")
# A carried-forward approval (BE-20585) copies the commit a round actually
# reviewed and that round's merge base from the approval it carries, so the next
# carry compares against what a reviewer read — never against the previous
# carry's head.
CARRIED_MARKER_RE = re.compile(r"<!-- cursor-review-auto-approve-carried:([0-9a-f]{40}):([0-9a-f]{40}) -->")
# post-review.py prefixes every inline comment with `<emoji> **<Label>** — `.
BADGE_RE = re.compile(r"^\S+\s+\*\*(Critical|High|Medium|Low|Nit)\*\*\s+—")

APPROVE = "APPROVE"
REQUEST_CHANGES = "REQUEST_CHANGES"
NONE = "NONE"

GATE_PASS = "pass"
GATE_FAIL = "fail"
GATE_UNTRUSTED = "untrusted"
GATE_CAPPED = "capped"
GATE_OFF = "off"

APPROVE_GATE_VALUES = (GATE_PASS, GATE_FAIL, GATE_UNTRUSTED, GATE_CAPPED, GATE_OFF)
# Never an `approve_gate` output: what cursor-review's `axes_alongside_panel`
# hands cursor-approve's start phase while its panel is still running.
GATE_PENDING = "pending"

# The panel matrix's review types (cursor-review.yml's `matrix.review_type`, pinned
# by test_auto_approve.py). With `--max-failed-reviewers` > 0, a round where one of
# these has no `ok` cell is still withheld: never approve with a whole review
# type missing.
PANEL_REVIEW_TYPES = ("adversarial", "edge-case")
# The one cell status meaning "ran but failed" (the workflow writes it for a cell
# that crashed, timed out, or never uploaded) — the only one that is tolerable.
TOLERABLE_CELL_STATUS = "error"

# The label the round cap applies and decide() refuses to approve over. Its
# removal (an `unlabeled` timeline event) is what resets the round count.
HUMAN_REVIEW_LABEL = "needs-human-review"
# The per-PR veto. cursor-review.yml's `gate` job and its `trigger` concurrency
# slot hard-code the same string, so a rename has to land in all three.
SKIP_REVIEW_LABEL = "skip-cursor-review"
# Labels under which `dismiss-stale` withdraws EVERY marked approval by the
# approver identity, whatever head it was pinned to: the gate runs no round on a
# vetoed PR, so nothing else would withdraw an approval already standing.
VETO_LABELS = (SKIP_REVIEW_LABEL,)
ROUND_CAP_MARKER = "<!-- cursor-review-round-cap -->"
# post-review.py opens two bodies with CONSOLIDATED_MARKER that report a round
# which reviewed NOTHING — the "Review failed" error review and the
# all-panel-cells-failed review (both `delivers=False`). Neither spent a panel's
# judgement on the PR, so neither counts toward `max_rounds`: five transient
# CLI failures must not cap a PR no panel ever looked at. Pinned against
# post-review.py's source by a test, so a reworded banner fails CI here.
NON_ROUND_BANNERS = ("\n⚠️ **Review failed**\n", "\n⚠️ **Panel did not produce any findings.**\n")


def _load_sibling(filename: str, module_name: str):
    """Import a sibling script by path (its name has a hyphen)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_gate_unresolved():
    """gate-unresolved.py, for its thread query."""
    return _load_sibling("gate-unresolved.py", "gate_unresolved")


def _load_post_review():
    """post-review.py, for the markdown sanitisers its own review body uses."""
    return _load_sibling("post-review.py", "post_review")


def _load_incremental_diff():
    """incremental-diff.py, for the same section parser its `check` uses."""
    return _load_sibling("incremental-diff.py", "incremental_diff")


_CELL_ERROR = []


def _cell_causes(panel) -> list:
    """cell-error.py's `actionable_causes(panel)`: [(cause, advice, count)].

    The classified usage-limit / billing / auth failures of the panel's cells,
    re-validated on read. [] when the module cannot load, so every reason and
    next step reads exactly as before the field existed. Loaded once.

    WORDING ONLY. The class is forgeable by a prompt-injected cell (see
    cell-error.py), so nothing here may read it to tolerate a cell, excuse a
    reason or choose a gate outcome.
    """
    if not _CELL_ERROR:
        try:
            _CELL_ERROR.append(_load_sibling("cell-error.py", "cell_error"))
        except Exception:  # noqa: BLE001 - a missing cause never changes the decision
            _CELL_ERROR.append(None)
    module = _CELL_ERROR[0]
    if module is None:
        return []
    try:
        return module.actionable_causes(panel)
    except Exception:  # noqa: BLE001 - see above
        return []


def _cells(n: int) -> str:
    return f"{n} panel {'reviewer' if n == 1 else 'reviewers'}"


def _load_card():
    """cursor-approve's card.py: decide writes the status card every round.

    Its API calls are routed through THIS module's `gh` (looked up at call
    time), so one bounded wrapper — and one test seam — covers every write.
    """
    module = _load_sibling(os.path.join("..", "cursor-approve", "card.py"), "cursor_approve_card")
    module.gh = lambda *a, **k: gh(*a, **k)
    return module


# --- approve_scope (rounds 2+ gate on the delta since the last reviewed commit) ---
#
# On a round after the first, a finding above the threshold counts toward the
# gate under `delta` only when it is IN the verified incremental block (its path
# and line fall inside one of that block's new-side hunks), a LIVE REPEAT (its
# `repeat_of` names an earlier thread the ledger reads as unresolved, OR its path
# and line sit on an earlier round's still-open thread — the judge only emits
# `repeat_of` for an ANSWERED entry, so the anchor match is what catches a re-raise
# of an unanswered one), or SEVERE (High/Critical, or a severity nobody
# recognises) anywhere in the reviewed diff.
# Everything else is still posted, as a thread carrying NON_GATING_MARKER, but
# does not block — and that thread is never auto-resolved, so it stays for a human.
#
# The scope is resolved FAIL-CLOSED: anything short of a verified block and a
# readable ledger runs the round as `full`, exactly as before the input existed.
ALLOWED_SCOPES = ("delta", "full")
SCOPE_DELTA = "delta"
SCOPE_FULL = "full"
# diff-size's `incremental_state`: `none` (no usable last-reviewed SHA — round 1,
# or a re-run on the same head), `built` (verified; may be EMPTY on a pure
# rebase), `unavailable` (a later round whose block could not be built), and
# `discarded` (built, then thrown away by the subset fail-safe).
INCREMENTAL_NONE = "none"
INCREMENTAL_BUILT = "built"
SEVERE = ("critical", "high")
# Hard-coded by post-review.py into a non-gating thread's body, AFTER the model's
# text, which is stripped of this marker first — so a finding cannot exempt
# itself by echoing it. Read back by the open-thread check and auto-resolve.
NON_GATING_MARKER = "<!-- cursor-review-non-gating -->"
NON_GATING_NOTE = "_Outside this round's changes: not blocking auto-approve._"
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def validate_scope(value: str) -> str:
    # Empty is `full`, not `delta`: an explicitly empty flag (a caller passing an
    # unset `${{ vars.X }}`) must not widen the gate. The workflow input's own
    # `default:` is the only place `delta` is chosen. Strip BEFORE defaulting, so
    # a whitespace-only value (a `${{ vars.X }}` holding a newline) is empty too.
    scope = (value or "").strip().lower() or SCOPE_FULL
    if scope not in ALLOWED_SCOPES:
        raise ValueError(f"approve_scope must be one of {', '.join(ALLOWED_SCOPES)}, got {value!r}")
    return scope


def hunk_ranges(patch_text: str):
    """{path: [(first, last), ...]} of every new-side hunk in a unified diff.

    None when ANY section's path cannot be read (git C-quotes a path carrying a
    quote, backslash, control or non-ASCII byte, and parse_paths rejects it):
    dropping that section would record no range for a path the round DID change,
    so every non-severe finding in it would fail open as non-gating. A rename's
    `rename from`/`rename to` lines are C-quoted the same way but returned
    verbatim by section_paths, so a path that still opens with `"` (which git
    never leaves unquoted) is unreadable too: keyed raw, it would match no
    finding's decoded path.
    """
    inc = _load_incremental_diff()
    ranges = {}
    for header, lines in inc.split_sections(patch_text or ""):
        paths = inc.section_paths(header, lines)
        if not paths or any(not p or p.startswith('"') for p in paths):
            return None
        for line in lines:
            m = HUNK_RE.match(line)
            if m:
                start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
                if count > 0:
                    ranges.setdefault(paths[1], []).append((start, start + count - 1))
    return ranges


def live_thread_urls(ledger) -> frozenset:
    """Thread URLs of every earlier finding the ledger reads as still unresolved."""
    out = set()
    for entry in (ledger or {}).get("entries") or []:
        if not isinstance(entry, dict) or not entry.get("anchored", True):
            continue
        thread = entry.get("thread") or {}
        url = entry.get("discussion_url")
        if isinstance(url, str) and url and not thread.get("resolved"):
            out.add(url.strip())
    return frozenset(out)


def resolve_scope(requested: str, incremental_state: str, incremental_text, ledger) -> dict:
    """The scope this round actually gates on. Pure; fails closed to `full`.

    Returns {"scope", "note", "ranges", "live"}: `note` says why a `delta`
    request ran as `full` (empty when it did not).
    """
    full = {"scope": SCOPE_FULL, "note": "", "ranges": {}, "live": frozenset()}
    if requested != SCOPE_DELTA:
        return full
    state = (incremental_state or "").strip().lower()
    if state == INCREMENTAL_NONE:
        return {**full, "note": "first round (no usable last-reviewed commit), so the whole diff counts"}
    if state != INCREMENTAL_BUILT:
        return {**full, "note": f"the incremental block is {state or 'unavailable'}, so the round fails closed to `full`"}
    if incremental_text is None:
        return {**full, "note": "the incremental block could not be read, so the round fails closed to `full`"}
    status = (ledger or {}).get("status") if isinstance(ledger, dict) else None
    if status not in ("ok", "empty"):
        return {**full, "note": f"the prior-review ledger is {status or 'unknown'}, so the round fails closed to `full`"}
    ranges = hunk_ranges(incremental_text)
    if ranges is None:
        return {**full, "note": "the incremental block names a path that could not be parsed, so the round fails closed to `full`"}
    if not ranges:
        # An empty delta (a pure rebase) would make every non-severe finding
        # non-gating at once, and the rebase that produced it is also what marks
        # the earlier threads outdated — so the open-thread backstop cannot see them.
        return {**full, "note": "the incremental block has no new-side hunk (e.g. a pure rebase), so the round fails closed to `full`"}
    return {"scope": SCOPE_DELTA, "note": "", "ranges": ranges, "live": live_thread_urls(ledger)}


# Wall-clock budget for the open-thread read post-review takes ahead of its one
# review POST: past it the read is abandoned (marking nothing non-gating, the
# fail-closed direction) rather than starving the post that delivers the review.
OPEN_ANCHORS_BUDGET_SEC = 90


def earlier_thread_anchors(threads) -> dict:
    """{path: [(first, last), ...]} of every open cursor-review thread in `threads`. Pure.

    Open means unresolved and not outdated, so `line` is on the current head.
    post-review reads `threads` BEFORE it posts this round's review, so every
    one belongs to an earlier round (or an earlier attempt of this one) — no
    commit filter is needed, so a head reset back to a commit an earlier round
    reviewed still sees that round's threads.
    """
    gate = _load_gate_unresolved()
    out = {}
    for thread in threads:
        if not isinstance(thread, dict) or not gate.is_cursor_thread(thread):
            continue
        if thread.get("isResolved") or thread.get("isOutdated"):
            continue
        path, last = thread.get("path"), thread.get("line")
        if not isinstance(path, str) or not path or not isinstance(last, int):
            continue
        start = thread.get("startLine")
        start = start if isinstance(start, int) and start <= last else last
        out.setdefault(path, []).append((start, last))
    return out


def with_open_anchors(scope: dict, repo: str, pr: int, budget: float = OPEN_ANCHORS_BUDGET_SEC) -> dict:
    """`scope` plus the earlier open-thread anchors gating_reason() matches. `delta` only.

    post-review's read, taken before its own threads exist. A failure (a query
    error, or the walk outrunning `budget` seconds) propagates, so post-review
    marks nothing non-gating and writes no snapshot — and decide, finding none,
    fails closed to `full` with it.
    """
    if (scope or {}).get("scope") != SCOPE_DELTA:
        return scope
    owner, _, name = repo.partition("/")
    deadline = time.monotonic() + budget

    def bounded():
        for thread in _load_gate_unresolved().iter_threads(owner, name, pr):
            if time.monotonic() > deadline:
                raise RuntimeError(f"reading the PR's review threads took over {budget:g}s")
            yield thread

    return {**scope, "open": earlier_thread_anchors(bounded())}


def write_open_anchors(path: str, scope: dict, head_sha: str) -> None:
    """Save post-review's anchor snapshot for decide (no-op without `path` or anchors)."""
    if not path or "open" not in (scope or {}):
        return
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"commit": head_sha, "open": scope["open"]}, f)


def read_open_anchors(path: str, head_sha: str):
    """post-review's anchor snapshot for `head_sha`, or None (missing, malformed, another commit).

    decide matches against the SAME snapshot post-review marked threads from, so
    the two can never disagree about which findings are non-gating — and decide
    takes no second, later read of its own.
    """
    data = _read_json_optional(path)
    if not data or data.get("commit") != head_sha or not isinstance(data.get("open"), dict):
        return None
    out = {}
    for file, spans in data["open"].items():
        if not isinstance(file, str) or not isinstance(spans, list):
            return None
        for span in spans:
            if (not isinstance(span, list) or len(span) != 2
                    or not all(isinstance(n, int) and not isinstance(n, bool) for n in span)):
                return None
            out.setdefault(file, []).append((span[0], span[1]))
    return out


def with_snapshot_anchors(scope: dict, path: str, head_sha: str) -> dict:
    """decide's half of with_open_anchors(): the snapshot's anchors, or `full`. `delta` only.

    No snapshot means post-review marked nothing non-gating, so decide gates on
    `full` too — every above-threshold finding counts, matching the unmarked
    threads on the PR.
    """
    if (scope or {}).get("scope") != SCOPE_DELTA:
        return scope
    anchors = read_open_anchors(path, head_sha)
    if anchors is None:
        return {"scope": SCOPE_FULL, "ranges": {}, "live": frozenset(),
                "note": "post-review's earlier open-thread snapshot is unavailable, so the round fails closed to `full`"}
    return {**scope, "open": anchors}


def gating_reason(finding, scope: dict):
    """Why `finding` counts toward the gate, or None when it does not. Pure."""
    if not isinstance(finding, dict):
        return "malformed finding"
    if (scope or {}).get("scope") != SCOPE_DELTA:
        return "full scope"
    sev = finding.get("severity")
    sev = sev.strip().lower() if isinstance(sev, str) else ""
    if sev not in SEVERITY_ORDER:
        return "unrecognised severity"
    if sev in SEVERE:
        return f"{sev} anywhere in the diff"
    repeat = finding.get("repeat_of")
    if isinstance(repeat, str) and repeat.strip() in scope.get("live", ()):
        return "re-raise of an unresolved earlier finding"
    line = finding.get("line")
    try:
        line = int(line)
    except (TypeError, ValueError):
        return "no usable line anchor"
    path = finding.get("file")
    if not isinstance(path, str) or not path:
        return "no usable file anchor"
    for first, last in scope.get("open", {}).get(path, ()):
        if first <= line <= last:
            return "on an unresolved earlier thread's line"
    for first, last in scope.get("ranges", {}).get(path, ()):
        if first <= line <= last:
            return "inside this round's changes"
    return None


def non_gating(finding, threshold: str, scope: dict) -> bool:
    """True for an above-threshold finding the delta scope does not count."""
    return (isinstance(finding, dict) and above_threshold(finding.get("severity"), threshold)
            and gating_reason(finding, scope) is None)


def is_non_gating_thread(body: str) -> bool:
    """A thread post-review.py marked non-gating (the marker on its own line)."""
    return NON_GATING_MARKER in (body or "").splitlines()


def validate_threshold(value: str) -> str:
    threshold = (value or "").strip().lower()
    if threshold not in ALLOWED_THRESHOLDS:
        raise ValueError(
            f"approve_max_severity must be one of {', '.join(ALLOWED_THRESHOLDS)} "
            f"(or empty to disable), got {value!r}"
        )
    return threshold


def parse_max_failed_reviewers(value) -> int:
    """`approve_max_failed_reviewers` as a non-negative int; '' → 0 (the strict rule).

    A `type: number` input can render as `1` or `1.0`, so digits with an
    all-zero fraction are accepted; anything else (`1e2`, `1_0`, `+3`, `1.5`) is
    a ValueError.
    """
    raw = str(value if value is not None else "").strip() or "0"
    match = re.fullmatch(r"([0-9]+)(?:\.0+)?", raw)
    if not match:
        raise ValueError(f"approve_max_failed_reviewers must be a non-negative whole number, got {value!r}")
    return int(match.group(1))


def _label_part(value) -> str:
    """A panel model / review type for a posted note. The workflow writes these,
    not a model, but the note posts under the approver identity: echo only a
    plain token."""
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", value) else "?"


def _cell_label(cell: dict) -> str:
    return f"{_label_part(cell.get('model'))}:{_label_part(cell.get('review_type'))}"


# The withhold reason a short panel produces is COMPUTED (it carries the
# counts, and may name the review type left with no completed cell), so
# `auto_retry_eligible` cannot match it against a fixed string the way it
# matches the head/base races. This suffix is the stable part, built into the
# reason by `panel_gate` and matched by `is_panel_incomplete_reason` — one
# constant, so the producer and the matcher cannot drift apart.
PANEL_INCOMPLETE_SUFFIX = "panel reviewers did not complete"


def is_panel_incomplete_reason(reason) -> bool:
    """True when this withhold reason is "reviewers did not complete"."""
    return isinstance(reason, str) and PANEL_INCOMPLETE_SUFFIX in reason


def all_panel_reviewers_failed(reason) -> bool:
    """True only for the produced ``N/N panel reviewers did not complete`` shape.

    One or a few failed cells are plausibly transient provider capacity. Every
    counted cell failing together is a systemic service, credential or account
    failure until proven otherwise. An automatic retry would spend the PR's
    retry budget and trigger label while the shared dependency is still down.
    """
    if not isinstance(reason, str):
        return False
    match = re.fullmatch(
        rf"([0-9]+)/([0-9]+) {re.escape(PANEL_INCOMPLETE_SUFFIX)}(?:,.*)?",
        reason,
    )
    if not match:
        return False
    failed, total = (int(value) for value in match.groups())
    return total > 0 and failed == total


def panel_gate(panel: list, max_failed: int = 0):
    """(withhold_reason or None, tolerated_cells). Pure.

    max_failed=0 is the original rule exactly: any cell not `ok` withholds.
    Above 0, every review type must also keep a completed cell — checked even
    when no cell errored, so an all-`ok` panel missing a whole pass is withheld.
    """
    if not panel:
        return "no panel metadata", []
    bad = [c for c in panel if not isinstance(c, dict) or c.get("status") != "ok"]
    if not bad and max_failed <= 0:
        return None, []
    incomplete = f"{len(bad)}/{len(panel)} {PANEL_INCOMPLETE_SUFFIX}"
    causes = _cell_causes(bad)
    if causes:
        # Names the cause only: the reason withholds exactly as it did unnamed.
        incomplete += f" ({'; '.join(f'{n}: {cause}' for cause, _, n in causes)})"
    tolerable = [c for c in bad if isinstance(c, dict) and c.get("status") == TOLERABLE_CELL_STATUS]
    if len(tolerable) != len(bad) or len(bad) > max_failed:
        return incomplete, []
    # Every review type the matrix runs — and any other the panel names — must
    # keep at least one completed cell.
    types = list(PANEL_REVIEW_TYPES) + sorted(
        {str(c.get("review_type")) for c in panel} - set(PANEL_REVIEW_TYPES)
    )
    ok_types = {str(c.get("review_type")) for c in panel if isinstance(c, dict) and c.get("status") == "ok"}
    missing = [_label_part(t) for t in types if t not in ok_types]
    if missing:
        return f"{incomplete}, leaving no completed {', '.join(f'`{t}`' for t in missing)} review", []
    return None, bad


def above_threshold(severity, threshold: str) -> bool:
    """True when `severity` is worse than `threshold`; unrecognised counts as worse."""
    sev = severity.strip().lower() if isinstance(severity, str) else ""
    if sev not in SEVERITY_ORDER:
        return True
    return SEVERITY_ORDER.index(sev) < SEVERITY_ORDER.index(threshold)


def thread_severity(body: str):
    """Severity of a cursor-review inline comment, or None when it has no badge."""
    match = BADGE_RE.match(body or "")
    return match.group(1).lower() if match else None


def decide(
    threshold: str,
    findings: list,
    panel: list,
    judge_status: str,
    delivered: bool,
    reviewed_sha: str,
    live_head_sha: str,
    open_thread_severities: list,
    ungated: int = 0,
    reviewed_diff_empty: bool = False,
    reviewed_base: str = "",
    live_base: str = "",
    human_review: bool = False,
    scope=None,
    max_failed_reviewers: int = 0,
    panel_inconsistent: bool = False,
):
    """Return (event, reasons, blocking_findings). Pure; no I/O.

    Trust checks come first and gate BOTH review events: a round that cannot be
    trusted neither approves nor requests changes ON ITS FINDINGS (NONE). Its
    findings are still on the PR as threads. cmd_decide then posts the
    standing no-decision REQUEST_CHANGES itself; this function stays pure.
    """
    event, _, reasons, blocking = decide_gate(
        threshold, findings, panel, judge_status, delivered, reviewed_sha,
        live_head_sha, open_thread_severities, ungated, human_review,
        reviewed_diff_empty, reviewed_base, live_base, scope, max_failed_reviewers,
        panel_inconsistent,
    )
    return event, reasons, blocking


# The untrusted reasons a re-run cannot fix: the same round would land the same
# way. The status card and the standing request for changes name the cause and
# ask for a human instead of a relabel (see no_decision_next).
REASON_NOT_DELIVERED = "the review did not land on the PR as resolvable threads"
REASON_UNGATED_TAIL = "finding(s) reached the review body only, not as resolvable threads"
REASON_EMPTY_DIFF = ("the reviewed diff is empty — every changed path was excluded from review, "
                     "so nothing a reviewer saw can earn an approval")
# Structural too, though not for the reason the others are: a fresh round
# CAN clear it when a leg merely flaked after its review, but it runs the same
# PR content, so a forger forges again — auto-retry cannot tell the two apart,
# and a human reading the red legs can. Hence its own card suffix below.
REASON_PANEL_INCONSISTENT = ("a counted panel cell's findings artifact may not be its own (a reviewer "
                             "leg did not succeed although every cell reports ok, or a record "
                             "disagrees with its artifact name)")
PANEL_INCONSISTENT_CAUSE = "a panel cell's findings artifact may not be its own (see the red leg checks)"
STRUCTURAL_CAUSES = (
    (REASON_NOT_DELIVERED, "the findings did not land as resolvable threads"),
    (REASON_UNGATED_TAIL, "some findings reached the review body only, not as resolvable threads"),
    (REASON_EMPTY_DIFF, "the reviewed diff is empty (every changed path was excluded from review)"),
    (REASON_PANEL_INCONSISTENT, PANEL_INCONSISTENT_CAUSE),
)

# The two causes a fresh round on the LIVE head actually fixes, and the only
# ones auto_retry_eligible() re-runs the round for (BE-19526). Both mean the
# panel judged a commit the PR has moved past, so the next round reads
# different content and the gate's same-SHA dedupe cannot no-op it. Every other
# transient cause (a panel cell or the judge errored, the PR could not be read)
# leaves the head where it was, so the re-run would be skipped as
# already-reviewed — see the gate's `dup` step. Those still ask for a human.
REASON_HEAD_MOVED = "the PR head moved while the review ran"
REASON_BASE_CHANGED = "the PR base branch changed while the review ran"
REASON_HEAD_UNREAD = "the PR head could not be read"
RETRYABLE_CAUSES = (REASON_HEAD_MOVED, REASON_BASE_CHANGED)


def decide_gate(
    threshold: str,
    findings: list,
    panel: list,
    judge_status: str,
    delivered: bool,
    reviewed_sha: str,
    live_head_sha: str,
    open_thread_severities: list,
    ungated: int = 0,
    human_review: bool = False,
    reviewed_diff_empty: bool = False,
    reviewed_base: str = "",
    live_base: str = "",
    scope=None,
    max_failed_reviewers: int = 0,
    panel_inconsistent: bool = False,
):
    """decide(), plus the approve_gate value: (event, gate, reasons, blocking).

    `scope` is resolve_scope()'s result; None (every existing caller) is `full`.
    Under `delta`, an above-threshold finding blocks only if gating_reason()
    gives one, and an open thread post-review.py marked non-gating does not
    block either. A `full` round counts both, exactly as before.
    """
    noted = scope is not None
    scope = scope or {"scope": SCOPE_FULL}
    if human_review:
        # Before the trust checks: a PR handed to a human is never approved,
        # whatever this round found. NONE also withdraws an earlier approval.
        return NONE, GATE_CAPPED, [f"the PR carries `{HUMAN_REVIEW_LABEL}`"], []
    reasons = []
    if judge_status != "ok":
        reasons.append(f"the judge did not adjudicate this round (status={judge_status or 'missing'})")
    panel_reason, tolerated = panel_gate(panel, max_failed_reviewers)
    if panel_reason:
        reasons.append(panel_reason)
    if panel_inconsistent:
        reasons.append(REASON_PANEL_INCONSISTENT)
    if not delivered:
        reasons.append(REASON_NOT_DELIVERED)
    elif ungated:
        reasons.append(f"{ungated} {REASON_UNGATED_TAIL}")
    if not live_head_sha:
        # A shapeless PR payload is not evidence of a push, and a head-moved
        # reason excuses the round from `max_rounds` (superseded_by_push).
        reasons.append(REASON_HEAD_UNREAD)
    elif not reviewed_sha or reviewed_sha.lower() != live_head_sha.lower():
        reasons.append(REASON_HEAD_MOVED)
    if reviewed_base != live_base:
        # A retarget never moves the head, so the head check cannot see it.
        reasons.append(REASON_BASE_CHANGED)
    if reviewed_diff_empty:
        reasons.append(REASON_EMPTY_DIFF)
    if reasons:
        return NONE, GATE_UNTRUSTED, reasons, []

    event, gate, reasons, blocking = _trusted_decision(threshold, findings, open_thread_severities, scope, noted)
    if tolerated:
        verb = "approved " if event == APPROVE else ""
        reasons[0] += (f" ({verb}with {len(tolerated)}/{len(panel)} reviewers errored: "
                       f"{', '.join(_cell_label(c) for c in tolerated)})")
    return event, gate, reasons, blocking


def _trusted_decision(threshold: str, findings: list, open_thread_severities: list, scope: dict, noted: bool):
    """decide_gate() past the trust checks: (event, gate, reasons, blocking)."""
    above = [
        f for f in findings if not isinstance(f, dict) or above_threshold(f.get("severity"), threshold)
    ]
    blocking = [f for f in above if gating_reason(f, scope) is not None]
    # The note rides as a second reason only for a caller that resolved a scope,
    # so reasons[0] — what every review body and log line leads with — is unchanged.
    note = [scope_note(scope, len(blocking), len(above) - len(blocking), blocking)] if noted else []
    if blocking:
        return REQUEST_CHANGES, GATE_FAIL, [f"{len(blocking)} finding(s) above `{threshold}`", *note], blocking

    # Same line as this round's findings, so a Medium thread from an earlier round
    # blocks a `low` threshold exactly as a Medium finding this round would.
    # Entries are a severity (legacy callers) or (severity, non_gating).
    delta = scope.get("scope") == SCOPE_DELTA
    open_blocking = []
    for entry in open_thread_severities:
        sev, marked = entry if isinstance(entry, tuple) else (entry, False)
        if (sev is None or above_threshold(sev, threshold)) and not (delta and marked):
            open_blocking.append(sev)
    if open_blocking:
        return NONE, GATE_FAIL, [f"{len(open_blocking)} open thread(s) above `{threshold}` (or unbadged) from an earlier round", *note], []
    if above:
        return APPROVE, GATE_PASS, [f"every finding inside this round's changes is at or below `{threshold}`", *note], []
    return APPROVE, GATE_PASS, [f"every finding is at or below `{threshold}`", *note], []


def blocking_without_trust(threshold: str, findings: list, open_thread_severities: list, scope) -> bool:
    """Would this round block even if it WERE trusted?

    For an untrusted round — decide_gate never got past its trust checks —
    so a retry is not spent on a PR whose completed cells already found
    something above the threshold, or that has such a thread open. Fails
    closed: anything unreadable answers True, which only withholds a retry.
    """
    try:
        _event, gate, _reasons, _blocking = _trusted_decision(
            threshold, findings or [], open_thread_severities or [], scope or {"scope": SCOPE_FULL}, True)
    except Exception:  # noqa: BLE001 — unknown is "do not retry", never a traceback
        return True
    return gate == GATE_FAIL


SCOPE_NOTE_PREFIX = "approve_scope `"


def scope_note_of(reasons: list) -> str:
    """The scope note decide_gate appended to `reasons`, or "" when it has none.

    Matched by its prefix, not inferred from len(reasons): the untrusted path
    returns several trust reasons and no note, and none of those is a scope line.
    """
    last = reasons[-1] if len(reasons) > 1 else ""
    return last if isinstance(last, str) and last.startswith(SCOPE_NOTE_PREFIX) else ""


def scope_note(scope: dict, gating: int, non_gating_count: int, blocking: list) -> str:
    """The decision note's scope line: which scope, how many gated, and why."""
    scope = scope or {}
    text = f"{SCOPE_NOTE_PREFIX}{scope.get('scope') or SCOPE_FULL}`: {gating} gating, {non_gating_count} non-gating finding(s) above the threshold"
    if scope.get("note"):
        text += f" ({scope['note']})"
    if scope.get("scope") == SCOPE_DELTA and blocking:
        why = {}
        for f in blocking:
            reason = gating_reason(f, scope)
            why[reason] = why.get(reason, 0) + 1
        text += "; gating because: " + ", ".join(f"{n}× {r}" for r, n in why.items())
    return text


def reviewed_diff_is_empty(path: str) -> bool:
    """True when the reviewed patch carries no content hunk (or cannot be read).

    A file section with no `@@` hunk — a pure rename, a mode change, a binary
    file — shows a reviewer no content either, so it does not count. An
    unreadable patch is no evidence that anything was reviewed: fail closed.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return not any(line.startswith("@@") for line in f)
    except OSError:
        return True


def recorded_base(body: str):
    """The base ref a marked review recorded, or None (pre-dates the record)."""
    match = BASE_MARKER_RE.search(body or "")
    if not match:
        return None
    try:
        return bytes.fromhex(match.group(1)).decode("utf-8")
    except ValueError:
        return ""  # garbled → matches no real base → stale


def _stale_approvals(reviews: list, head_sha, live_base):
    """(login, id, marked) of every live auto-approve APPROVAL that is stale.

    Stale = not on `head_sha` (`None` selects every one, wherever pinned), or
    recorded against a base other than `live_base` (`None` skips that check), or
    edited. An EDITED approval counts even with the marker gone (`marked` False):
    deleting the marker is the cheaper forgery of the two, and without this it
    would take the approval out of every filter here for good.
    """
    out = []
    for r in reviews:
        if r.get("state") != "APPROVED":
            continue
        body = r.get("body") or ""
        marked = APPROVE_MARKER in body
        if not marked and not r.get("edited"):
            continue
        # The SHA recorded in the body, NOT `commit_id` (see REVIEWED_SHA_RE). A
        # marked approval without a recorded SHA predates that record: treat it
        # as stale rather than trust a commit_id GitHub may have moved.
        match = REVIEWED_SHA_RE.search(body)
        # An EDITED body is not evidence either. The recorded SHA (and base) is
        # the only staleness anchor an approval has, and a user with write access
        # can edit this identity's review and rewrite those markers to the live
        # head and base — which would keep a stale approval standing through
        # every later push. Nothing in this workflow edits its own review (the
        # only write to one is the dismissal PUT), so an edit is always someone
        # else's and the markers it carries cannot be trusted to say what was
        # reviewed.
        off_head = (head_sha is None or not match or bool(r.get("edited"))
                    or match.group(1) != head_sha.lower())
        base = recorded_base(body)
        off_base = live_base is not None and base is not None and base != live_base
        if off_head or off_base:
            login = (r.get("user") or {}).get("login")
            out.append((login if isinstance(login, str) else "", r["id"], marked))
    return out


def stale_reviews_to_dismiss(reviews: list, approver_login: str, head_sha, live_base=None) -> list:
    """Ids of this identity's stale auto-approve APPROVALS (see _stale_approvals).

    That includes an edited approval by this identity whose marker was removed.
    It cannot be told apart from a manual approval the identity later edited, so
    an APPROVER_TOKEN that is a human account loses that one too; an unedited
    unmarked approval is still never touched.
    """
    return [rid for login, rid, _ in _stale_approvals(reviews, head_sha, live_base)
            if login.lower() == approver_login.lower()]


def unactionable_stale_approvals(reviews: list, approver_login: str, head_sha, live_base=None) -> list:
    """`login:id` of stale marked APPROVALS by any login OTHER than the approver.

    This run cannot dismiss them, so it must not report clean over them. An
    empty `approver_login` (the approver's secrets are not in this run) puts
    every stale marked approval here. An unmarked one is not: by another login
    it is a human's own approval that they edited, not an auto-approval.
    """
    return [f"{login or '?'}:{rid}" for login, rid, marked in _stale_approvals(reviews, head_sha, live_base)
            if marked and (not approver_login or login.lower() != approver_login.lower())]


def gh(args: list, payload=None) -> str:
    # Every failure mode is a RuntimeError, so one `except` covers a refused call,
    # a missing binary and a wedged one alike.
    try:
        result = subprocess.run(
            ["gh", *args],
            input=json.dumps(payload) if payload is not None else None,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"gh {' '.join(args[:2])} failed: {e}") from e
    if result.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:2])} failed: {result.stderr.strip()}")
    return result.stdout


def emit(text: str) -> None:
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")


def set_output(key: str, value) -> None:
    """Append one `key=value` to $GITHUB_OUTPUT (a no-op outside Actions)."""
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


def open_thread_severities(repo: str, pr: int, sink=None) -> list:
    """(severity, non_gating) of every open (unresolved, non-outdated) cursor-review thread.

    This round's own threads are included on purpose: decide() only reaches the
    thread check when every finding of this round is at or below the threshold
    (never critical/high, never unbadged), so they cannot block — and not having to
    tell this round's threads from earlier ones keeps the check identity-free.

    Given a list as `sink`, each open thread is also appended to it as a dict
    (severity, non_gating, path, line, start_line, url) from the SAME read, so
    the status card can link the gating threads without a second query.
    """
    gate = _load_gate_unresolved()
    owner, _, name = repo.partition("/")
    out = []
    for thread in gate.iter_threads(owner, name, pr):
        if not gate.is_cursor_thread(thread):
            continue
        if thread.get("isResolved") or thread.get("isOutdated"):
            continue
        first = ((thread.get("comments") or {}).get("nodes") or [{}])[0]
        body = first.get("body") or ""
        out.append((thread_severity(body), is_non_gating_thread(body)))
        if sink is not None:
            sink.append({
                "severity": out[-1][0],
                "non_gating": out[-1][1],
                "path": thread.get("path") if isinstance(thread.get("path"), str) else "",
                "line": thread.get("line") if isinstance(thread.get("line"), int) else None,
                "start_line": thread.get("startLine") if isinstance(thread.get("startLine"), int) else None,
                "url": thread_url(repo, pr, first),
            })
    return out


def thread_url(repo: str, pr, first_comment) -> str:
    """The `#discussion_r<id>` link of a thread's first comment, or ""."""
    if not isinstance(first_comment, dict):
        return ""
    cid = first_comment.get("fullDatabaseId") or first_comment.get("databaseId")
    if not re.fullmatch(r"[0-9]{1,20}", str(cid or "")) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo or ""):
        return ""
    server = os.environ.get("GITHUB_SERVER_URL") or "https://github.com"
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+", server):
        server = "https://github.com"
    return f"{server}/{repo}/pull/{int(pr)}#discussion_r{cid}"


def thread_for(finding, threads: list):
    """The open thread a finding landed as: same path and its line inside the
    thread's range, preferring one whose badge matches the finding's severity
    (an unrecognised severity is posted under another badge). None when there
    is no such thread."""
    if not isinstance(finding, dict):
        return None
    sev = finding.get("severity")
    sev = sev.strip().lower() if isinstance(sev, str) else ""
    line = finding.get("line")
    if not isinstance(line, int) or isinstance(line, bool):
        return None
    hits = [t for t in threads or []
            if t.get("path") == finding.get("file") and t.get("line") is not None
            and (t.get("start_line") or t["line"]) <= line <= t["line"]]
    return next((t for t in hits if t.get("severity") == sev), hits[0] if hits else None)


def gating_why(finding, scope: dict, threshold: str) -> str:
    """Why a blocking finding gated, for the card: gating_reason(), with the
    `full`-scope reason spelled out."""
    reason = gating_reason(finding, scope)
    if reason == "full scope":
        return f"above `{threshold}` (approve_scope `full`: every finding above the threshold gates)"
    return reason or ""


def card_gating_rows(blocking: list, threads: list, scope: dict, threshold: str) -> list:
    """The REQUEST_CHANGES card's rows: each blocking finding with its thread."""
    rows = []
    for f in blocking:
        if not isinstance(f, dict):
            continue
        t = thread_for(f, threads)
        rows.append({"severity": f.get("severity"), "file": f.get("file"), "line": f.get("line"),
                     "url": (t or {}).get("url") or "", "why": gating_why(f, scope, threshold)})
    return rows


def open_blocking_rows(threads: list, threshold: str, scope: dict) -> list:
    """The card's rows for a round held by earlier open threads — the same
    selection _trusted_decision makes from their severities."""
    delta = (scope or {}).get("scope") == SCOPE_DELTA
    rows = []
    for t in threads or []:
        sev = t.get("severity")
        if (sev is None or above_threshold(sev, threshold)) and not (delta and t.get("non_gating")):
            rows.append({"severity": sev or "unknown", "file": t.get("path") or "?", "line": t.get("line"),
                         "url": t.get("url") or "",
                         "why": "unbadged open thread" if sev is None else "open thread from an earlier round"})
    return rows


def no_decision_next(reasons: list, label: str = "", panel=None):
    """(next marker, next-step text) for a no-decision round.

    A structural cause — the findings did not land as threads, or the reviewed
    diff is empty — comes back the same on a re-run, so it names the cause and
    asks for a human.

    Except when `panel` cells failed on a Cursor usage limit, billing error or
    auth failure (cell-error.py's `error_class`): then a re-run does NOT land
    the same way once the limit resets or the key is fixed, so the text names
    that cause and says when to re-run — only when a panel-incomplete reason
    is among `reasons` (a tolerated cell is no blocker) and the panel is not
    suspected of a forged artifact. When EVERY cell failed and EVERY one is so
    classified, the review could not have landed as threads, so `the findings
    did not land` is that failure's consequence, not a cause of its own, and is
    not reported as one.
    Wording only: the marker stays a re-run one (never `none`), the round
    still withholds, and auto_retry_eligible() is not consulted.

    Of the transient ones, only a moved head can be cleared by a relabel alone:
    the gate's `dup` step skips any head that already carries a bot-posted
    consolidated review, and a degraded round posts one too, so re-applying the
    label on an UNCHANGED head starts a run that no-ops (BE-19527). Those get
    `push_then_relabel` and the remedy that works — move the head, an empty
    commit is enough — rather than advice that silently does nothing. NOT the
    dup step's `state != "DISMISSED"` clause: the consolidated review is posted
    as COMMENT, which GitHub will not dismiss, so that clause is unreachable.
    """
    card = _load_card()
    if any(all_panel_reviewers_failed(reason) for reason in reasons or []):
        return card.NEXT_HUMAN, (
            "A human is needed: zero reviewers completed, which indicates a systemic service, "
            "credential or account failure. Verify that the shared dependency recovered before "
            "spending another review round."
        )
    causes = [cause for needle, cause in STRUCTURAL_CAUSES
              if any(isinstance(r, str) and needle in r for r in reasons or [])]
    cells = [c for c in panel if isinstance(c, dict)] if isinstance(panel, list) else []
    # Only a round the short panel actually withheld names a cell cause: a cell
    # panel_gate tolerated is not the blocker, and a re-run-after-reset step
    # would send the reader after the wrong thing. Nor beside a possibly forged
    # artifact, whose cells wrote the very class that would be named.
    classified = []
    if (any(is_panel_incomplete_reason(r) for r in reasons or [])
            and PANEL_INCONSISTENT_CAUSE not in causes):
        classified = _cell_causes(cells)
    named = " ".join(f"{cause} ({_cells(n)}); {advice}." for cause, advice, n in classified)
    # The delivery failure is the cell failure's consequence only when EVERY
    # cell failed AND every one of them carries an actionable class; one
    # unexplained cell keeps it a cause of its own.
    if (classified and cells and all(c.get("status") != "ok" for c in cells)
            and sum(n for *_, n in classified) == len(cells)):
        causes = [c for c in causes if c != dict(STRUCTURAL_CAUSES)[REASON_NOT_DELIVERED]]
    if causes:
        if causes == [PANEL_INCONSISTENT_CAUSE]:
            text = (
                f"A human is needed: {PANEL_INCONSISTENT_CAUSE}. A re-run clears a leg that "
                "failed after its review, not a forged artifact: the same PR content runs again."
            )
        else:
            text = f"A human is needed: {'; '.join(causes)}. A re-run would land the same way."
        # A structural cause of its own still needs a human; the cell cause is
        # named beside it rather than hidden.
        return card.NEXT_HUMAN, f"{text} Also: {named}" if named else text
    if named:
        if any(isinstance(r, str) and r == REASON_HEAD_MOVED for r in reasons or []):
            return card.NEXT_RELABEL, f"{named} {card.next_relabel_text(label)}"
        how = card.next_push_text(label)
        return card.NEXT_PUSH, f"{named} To re-run: {how[:1].lower()}{how[1:]}"
    if any(isinstance(r, str) and r == REASON_HEAD_MOVED for r in reasons or []):
        # The head moved, so the next round reads a commit with no review on it
        # and a relabel alone starts it. Deliberately NOT auto_retry_eligible():
        # that is strictly narrower (every reason must also be retryable), so a
        # head-moved round with a flaky judge alongside would be sent down the
        # push path although the relabel would have worked.
        return card.NEXT_RELABEL, card.next_relabel_text(label)
    return card.NEXT_PUSH, card.next_push_text(label)


# BE-19526. A round the head outran is a full panel spent on a commit the PR has
# moved past, and the recovery was a human noticing the card and re-applying the
# label by hand — so the PR sat behind a standing block until someone looked.
# The run re-runs it itself instead, ONCE per PR (decide decides; the
# workflow's last job, `auto-retry`, relabels — see cmd_auto_retry).
#
# The budget is counted off the PR's own reviews, not a run-local counter: this
# job is stateless and a retry's round is a different run. Every retry marks its
# standing block with AUTO_RETRY_MARKER, and a marked block still counts after a
# later round dismisses it (a DISMISSED review is still listed), so the ceiling
# holds across rounds. Past it the card asks for a human, as before.
#
# One is deliberate. A second retry only helps when the head moved again during
# the retry — i.e. the author is still pushing — and then re-running on every
# settle is exactly the "every push becomes a panel" cost this avoids.
AUTO_RETRY_MARKER = "<!-- cursor-review-auto-retry -->"
MAX_AUTO_RETRIES = 1
# card.DEFAULT_REVIEW_LABEL, mirrored like the card contract constants below
# so the relabel never needs card.py loaded (a test pins the two equal).
DEFAULT_REVIEW_LABEL = "cursor-review"


def auto_retry_eligible(reasons: list, retry_errored: bool = False, blocked_anyway: bool = False) -> bool:
    """Would a fresh round decide what this one could not?

    TWO shapes, and the second one only exists because the wall moved.

    The head moved. That is what makes the next round read different content,
    so the gate's same-SHA dedupe cannot skip it. A base retarget alongside it
    rides along (the relabel fixes both); a retarget ALONE does not, because
    the head is unchanged and the re-run would be deduped away.

    Reviewers ERRORED, with `retry_errored` on. This is the case the docstring
    above used to rule out — "any other reason means a re-run would hit the
    same wall" — and the wall was the gate's same-SHA dedupe, which it now
    lifts for a marked retry (the bypass #407 built for the human command,
    keyed here on the marker this decision writes rather than on a comment).
    The content being identical is exactly the point: the round failed on
    infrastructure — a capacity error, a cell timeout — so running the SAME
    content again is what decides it. Opt-in because it spends a whole panel
    on the guess that the failure was transient.

    A reason this cannot fix anywhere in the list still rules out a retry: a
    structural cause, or findings above the threshold, means the next round
    hits the same wall whatever the panel does.

    `blocked_anyway` is that last case for a short panel. decide_gate stops at
    the trust checks, so an untrusted round's reasons never name its findings:
    the caller has to ask `blocking_without_trust` whether the cells that DID
    complete (or an open thread) already block. If they do, a full panel on the
    same head would only confirm a block, and spend the PR's one retry doing it.
    """
    reasons = [r for r in (reasons or []) if isinstance(r, str) and r.strip()]
    if not reasons:
        return False
    if any(all_panel_reviewers_failed(reason) for reason in reasons):
        # A partial panel can be a flaky cell. Zero completed cells across the
        # matrix is shared-dependency evidence, and immediately relabelling is
        # the one recovery that predictably burns another round during an
        # account-wide outage.
        return False
    if REASON_HEAD_MOVED in reasons and all(r in RETRYABLE_CAUSES for r in reasons):
        return True
    if not retry_errored:
        return False
    if blocked_anyway and REASON_HEAD_MOVED not in reasons:
        # Same content, same block. A moved head re-reviews different content,
        # so what the old head's cells found decides nothing about it.
        return False
    # At least one reason must BE the errored panel: without this, a lone base
    # retarget (unfixable by a same-SHA re-run) would pass the `all` below.
    if not any(is_panel_incomplete_reason(r) for r in reasons):
        return False
    return all(r in RETRYABLE_CAUSES or is_panel_incomplete_reason(r) for r in reasons)


def auto_retries_spent(reviews: list, approver_login: str) -> int:
    """How many auto-retries this PR has already had: this identity's own
    reviews carrying AUTO_RETRY_MARKER, dismissed ones included."""
    login = (approver_login or "").strip().lower()
    if not login:
        return 0
    spent = 0
    for r in reviews or []:
        if not isinstance(r, dict):
            continue
        if ((r.get("user") or {}).get("login") or "").lower() != login:
            continue
        if AUTO_RETRY_MARKER in (r.get("body") or ""):
            spent += 1
    return spent


def round_cap_leaves_room(args) -> bool:
    """Would the re-run's own round-cap let its panel run?

    round-cap runs the panel while the delivered rounds so far are under
    `max_rounds`, and this round (`--round`, its number) is one of them once it
    lands. So a retry from the last allowed round would cap out and skip its
    panel, spending the one retry on nothing. `max_rounds` 0 is the cap off; an
    empty or unparsable round (round-cap failed open) is unknown, so no retry.
    """
    try:
        max_rounds = int(str(getattr(args, "max_rounds", "") or "").strip())
        this_round = int(str(getattr(args, "round", "") or "").strip())
    except ValueError:
        return False
    return max_rounds <= 0 or this_round < max_rounds


def auto_retry_budget_left(args, reasons: list, blocked_anyway: bool = False) -> bool:
    """auto_retry_eligible() plus the per-PR ceiling, read from live reviews.

    An unreadable review list spends the budget rather than retrying blind: a
    wrong "no retries yet" is how one becomes a loop. So does an unknown
    approver login, which would otherwise match no marked block and read as
    "no retries yet" forever.

    Only an explicit `--can-relabel true` retries. cursor-review.yml passes
    `false` when neither APPROVER_TOKEN nor the bot App token is configured, so
    decide is running on GITHUB_TOKEN: a GITHUB_TOKEN-applied label fires no
    workflow run, so the relabel would succeed and start nothing, leaving the
    PR silently waiting on a round that is never coming. The card's
    hand-recovery is correct there.
    """
    if (getattr(args, "can_relabel", "") or "").strip().lower() != "true":
        return False
    retry_errored = (getattr(args, "retry_errored_rounds", "") or "").strip().lower() == "true"
    if not auto_retry_eligible(reasons, retry_errored=retry_errored, blocked_anyway=blocked_anyway):
        return False
    if not (getattr(args, "approver_login", "") or "").strip():
        return False
    if not round_cap_leaves_room(args):
        return False
    try:
        spent = auto_retries_spent(list_reviews(args.repo, args.pr_number), args.approver_login)
    except (RuntimeError, ValueError) as e:
        print(f"::warning::Could not count earlier auto-retries, so this round is not re-run: "
              f"{annotation_cause(e, 'unknown error')}")
        return False
    return spent < MAX_AUTO_RETRIES


def cmd_auto_retry(args) -> int:
    """Re-run the round: take the review label off the PR and put it back.

    NOT run by decide: decide only sets `auto_retry=true` once the marked block
    is on the PR, and cursor-review.yml's `auto-retry` job runs this LAST, after
    every job that reports on this round. The relabel fires `unlabeled` and
    `labeled` events that land in the caller's `cancel-in-progress` group, so
    whatever of this run is still going when they arrive is cancelled — the
    Blocking gate and panel-integrity checks included, had it run in decide.

    The label write must come from APPROVER_TOKEN (a PAT) or the bot App token,
    never GITHUB_TOKEN: a GITHUB_TOKEN-applied label fires no workflow run, so
    the retry would silently relabel and start nothing.

    The DELETE tolerates a 404 — the label is already off (a run_without_label
    caller, or a human removed it mid-panel) and the POST alone starts the round.
    The POST is tried twice, since a failed one after a successful DELETE leaves
    the trigger label stripped. Any failure exits 1, so the job goes red; the
    card's next step already says to re-run by hand if no round starts.

    The PR is read again first, because decide's view of it can be up to
    `auto_retry_delay_minutes` old by now: a PR closed or merged during the
    wait, or handed to a human (`needs-human-review`), gets no new round. A
    failed read does not cancel the retry the card already announced — the
    relabel is what was promised, and the round's own gate re-reads the PR.
    """
    label = (args.review_label or "").strip() or DEFAULT_REVIEW_LABEL
    try:
        pr = read_pr(args.repo, args.pr_number)
    except (RuntimeError, ValueError) as e:
        print(f"::warning::Could not re-read the PR before re-running the round; re-running anyway "
              f"({annotation_cause(e, 'unknown error')}).")
    else:
        if (pr.get("state") or "") != "open":
            emit("⏭️ **Auto-approve: not re-running the round** — the PR is no longer open.")
            return 0
        if has_label(pr, HUMAN_REVIEW_LABEL):
            emit(f"⏭️ **Auto-approve: not re-running the round** — the PR now carries `{HUMAN_REVIEW_LABEL}`.")
            return 0
    err = relabel_review_label(args.repo, args.pr_number, label)
    if err:
        print(f"::error::Could not re-run the round automatically: {err}")
        return 1
    emit(f"🔁 **Auto-approve: re-running the round** — `{label}` was removed and re-added.")
    return 0


# Mirrors gate-unresolved.AUTO_RESOLVE_MARKER, which build-ledger.py reads to keep
# this reply out of its answer count (a test pins the two equal).
AUTO_RESOLVE_MARKER = "<!-- cursor-review-auto-resolve -->"
RESOLVED = "resolved"
SKIP_HUMAN = "skipped-human"
SKIP_UNBADGED = "skipped-unbadged"
SKIP_ABOVE = "skipped-above-threshold"
SKIP_NON_GATING = "skipped-non-gating"  # a delta round marked it: left for a human
NOT_OURS = "not-ours"  # resolved already, or not a thread the poster started

REPLY_MUTATION = """
mutation($threadId: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $threadId, body: $body}) {
    comment { id }
  }
}
"""
RESOLVE_MUTATION = """
mutation($threadId: ID!) {
  resolveReviewThread(input: {threadId: $threadId}) { thread { isResolved } }
}
"""
# One thread's live state, re-read just before it is resolved: the plan was
# built from a snapshot taken a whole page-walk (and every earlier thread's
# mutations) ago, and a human reply in that window must still stop it.
THREAD_RECHECK_QUERY = """
query($threadId: ID!) {
  node(id: $threadId) {
    ... on PullRequestReviewThread {
      isResolved
      participants: comments(first: 100) {
        totalCount
        nodes { author { __typename login } body }
      }
    }
  }
}
"""
# A bound on one round's writes, like every other list here: resolveReviewThread
# and the reply are content-creating calls under GitHub's secondary rate limit,
# and the job's timeout-minutes covers the review post too. The rest wait for
# the next approving round.
MAX_AUTO_RESOLVE = 30
# Consecutive failures that end the loop: past this it is a missing permission
# or a rate limit, and every further call only extends the block.
MAX_CONSECUTIVE_FAILURES = 3


def author_login(node) -> str:
    """REST-shaped login of a GraphQL comment author: a Bot gets its `[bot]`
    suffix back (GraphQL drops it), so it compares equal to the login the
    workflow passes in and never to a user account of the same name."""
    author = (node or {}).get("author") or {}
    login = author.get("login") or ""
    if author.get("__typename") == "Bot" and login and not login.endswith("[bot]"):
        login += "[bot]"
    return login


def classify_thread(thread: dict, poster_login: str, threshold: str, gate=None):
    """(verdict, severity) for one review thread under the auto-resolve rule.

    RESOLVED only when ALL hold: unresolved; a cursor-review consolidated
    thread whose first comment `poster_login` wrote; that comment carries a
    badge at or below `threshold`; and no other account commented in it. The
    poster is passed in, never read from thread content.
    """
    gate = gate or _load_gate_unresolved()
    if thread.get("isResolved") or not gate.is_cursor_thread(thread):
        return NOT_OURS, None
    first = ((thread.get("comments") or {}).get("nodes") or [{}])[0]
    if not poster_login or author_login(first).lower() != poster_login.lower():
        return NOT_OURS, None
    body = first.get("body") or ""
    severity = thread_severity(body)
    if severity is None:
        return SKIP_UNBADGED, None
    if is_non_gating_thread(body):
        # Explicit, not via the threshold: a later, looser threshold must not
        # clear the thread the docs promise "stays open for a human".
        return SKIP_NON_GATING, severity
    if above_threshold(severity, threshold):
        return SKIP_ABOVE, severity
    if not only_poster_spoke(thread, poster_login):
        return SKIP_HUMAN, severity
    return RESOLVED, severity


def only_poster_spoke(thread: dict, poster_login: str) -> bool:
    """True when every comment in `thread` is visibly `poster_login`'s.

    Every comment must be visible to prove nobody else spoke: a missing page, a
    short page or a deleted (null) author all leave the thread for a person.
    """
    participants = (thread or {}).get("participants") or {}
    nodes = participants.get("nodes") or []
    return bool(poster_login) and bool(nodes) and participants.get("totalCount") == len(nodes) and all(
        author_login(n).lower() == poster_login.lower() for n in nodes
    )


def plan_thread_resolution(threads: list, poster_login: str, threshold: str, honour_non_gating: bool = False,
                           all_or_nothing: bool = True):
    """([(thread, severity)] to resolve, {verdict: count}). Pure.

    `all_or_nothing=False` is the `resolve-below` path
    (`resolve_below_threshold_on_post`): every eligible thread is planned
    whatever else is open, because a finding at or below the threshold never
    gates and so has nothing to wait for. Eligibility per thread
    (classify_thread) is unchanged.

    `honour_non_gating` is True only for a round that gated under `delta` — the
    same `delta and marked` condition decide_gate's open-thread check uses. Under
    `full`, or from a caller that resolved no scope at all, a marked thread above
    the threshold blocks like any other.

    All-or-nothing on the PR's state: if ANY live (unresolved, non-outdated)
    cursor-review thread is above the threshold or unbadged, the PR is not
    approvable and nothing is resolved — not even the eligible ones. decide()
    already refuses to APPROVE in that state; this re-checks it against the
    threads read after the approval, for any caller that reaches here.
    """
    gate = _load_gate_unresolved()
    counts = {RESOLVED: 0, SKIP_HUMAN: 0, SKIP_UNBADGED: 0, SKIP_ABOVE: 0, SKIP_NON_GATING: 0}
    blocked = False
    plan = []
    for thread in threads:
        if gate.is_cursor_thread(thread) and not thread.get("isResolved") and not thread.get("isOutdated"):
            first = ((thread.get("comments") or {}).get("nodes") or [{}])[0]
            body = first.get("body") or ""
            live = thread_severity(body)
            # Under `delta`, a thread a delta-scoped round marked non-gating did not
            # hold the approval back, so it does not hold the others' resolution
            # back either. It is never resolved itself (SKIP_NON_GATING below).
            exempt = honour_non_gating and is_non_gating_thread(body)
            if (live is None or above_threshold(live, threshold)) and not exempt:
                blocked = True
        verdict, severity = classify_thread(thread, poster_login, threshold, gate)
        if verdict == NOT_OURS:
            continue
        counts[verdict] += 1
        if verdict == RESOLVED:
            plan.append((thread, severity))
    if blocked and all_or_nothing:
        counts[SKIP_ABOVE] += len(plan)
        counts[RESOLVED] = 0
        return [], counts
    return plan, counts


def resolve_reply(severity: str, threshold: str, commit_sha: str) -> str:
    return (f"Resolved by auto-approve: {severity.capitalize()} finding, at or below the "
            f"`{threshold}` threshold, on commit {(commit_sha or '')[:7]}.\n\n{AUTO_RESOLVE_MARKER}")


def on_post_reply(severity: str, threshold: str, commit_sha: str) -> str:
    """The `resolve-below` reply: resolved when posted, whatever the round's
    outcome. Carries AUTO_RESOLVE_MARKER, so the ledger never counts it as an
    answer, exactly as for resolve_reply."""
    return (f"Not actioning: {severity.capitalize()} finding, at or below this repo's `{threshold}` "
            f"blocking threshold, so it does not gate this PR (commit {(commit_sha or '')[:7]}). "
            "Resolved automatically so nothing waits on it — unresolve or reply if it should be "
            f"addressed.\n\n{AUTO_RESOLVE_MARKER}")


def _graphql(query: str, **variables) -> dict:
    args = ["api", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        args += ["-f", f"{key}={value}"]
    data = json.loads(gh(args))
    if not isinstance(data, dict):
        raise RuntimeError(f"GraphQL returned a non-object body: {type(data).__name__}")
    if data.get("errors"):
        raise RuntimeError(f"GraphQL errors: {data['errors']}")
    return data


def still_eligible(thread_id: str, poster_login: str) -> bool:
    """Re-read one thread right before resolving it: still unresolved, and
    still nobody but the poster has spoken in it. Raises on a failed read."""
    node = (_graphql(THREAD_RECHECK_QUERY, threadId=thread_id).get("data") or {}).get("node")
    if not isinstance(node, dict):
        raise RuntimeError("thread re-read returned no node")
    return not node.get("isResolved") and only_poster_spoke(node, poster_login) and not already_auto_resolved(node)


def already_auto_resolved(node: dict) -> bool:
    """True when a comment in the thread carries AUTO_RESOLVE_MARKER: an earlier
    sweep resolved it, so an unresolved thread like this was reopened by a
    person and is theirs. Needed since the sweep can reply AS the poster (the
    App, via RESOLVER_TOKEN or resolve-below's precedence): that reply never
    trips only_poster_spoke the way an approver-authored reply did, and the
    thread would otherwise be re-resolved and re-replied every round."""
    nodes = ((node or {}).get("participants") or {}).get("nodes") or []
    return any(AUTO_RESOLVE_MARKER in ((n or {}).get("body") or "") for n in nodes)


def resolve_eligible_threads(repo: str, pr, poster_login: str, threshold: str, commit_sha: str,
                             honour_non_gating: bool = False, all_or_nothing: bool = True,
                             reply=None) -> dict:
    """Reply to and resolve the poster's own at-or-below-threshold threads.

    Call ONLY after an APPROVE has been posted and the head re-checked — or,
    with `all_or_nothing=False` and `reply=on_post_reply`, from `resolve-below`
    after any posted round (see cmd_resolve_below). Every
    failure is logged and skipped: nothing here is fatal, and nothing here undoes
    the approval. Returns the counts it logged (plus ``failed``).

    Every call here runs as ``RESOLVER_TOKEN`` when the step provides one (the
    `bot_app_id` App's token: the identity that posted these threads), else
    the ambient ``GH_TOKEN``. `decide` acts as the approver, and an approver
    PAT can approve yet be refused ``resolveReviewThread`` ("Resource not
    accessible by personal access token"), which failed every resolve.
    """
    token = os.environ.get("RESOLVER_TOKEN", "")
    if not token:
        return _resolve_eligible_threads(repo, pr, poster_login, threshold, commit_sha,
                                         honour_non_gating, all_or_nothing, reply)
    saved = os.environ.get("GH_TOKEN")
    os.environ["GH_TOKEN"] = token
    try:
        return _resolve_eligible_threads(repo, pr, poster_login, threshold, commit_sha,
                                         honour_non_gating, all_or_nothing, reply)
    finally:
        if saved is None:
            os.environ.pop("GH_TOKEN", None)
        else:
            os.environ["GH_TOKEN"] = saved


def _resolve_eligible_threads(repo: str, pr, poster_login: str, threshold: str, commit_sha: str,
                              honour_non_gating: bool, all_or_nothing: bool, reply) -> dict:
    counts = {RESOLVED: 0, SKIP_HUMAN: 0, SKIP_UNBADGED: 0, SKIP_ABOVE: 0, SKIP_NON_GATING: 0,
              "failed": 0, "deferred": 0}
    if not poster_login:
        emit("Auto-resolve: skipped — no cursor-review poster login was passed.")
        return counts
    owner, _, name = repo.partition("/")
    try:
        gate = _load_gate_unresolved()
        threads = list(gate.iter_threads(owner, name, int(pr)))
        plan, planned = plan_thread_resolution(threads, poster_login, threshold, honour_non_gating,
                                               all_or_nothing)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - never fatal: the APPROVE has landed
        print(f"::warning::Auto-resolve: could not read this PR's review threads, so none were resolved: {e or 'thread query failed'}")
        return counts
    counts.update(planned)
    counts[RESOLVED] = 0
    if len(plan) > MAX_AUTO_RESOLVE:
        counts["deferred"] = len(plan) - MAX_AUTO_RESOLVE
        plan = plan[:MAX_AUTO_RESOLVE]
    streak = 0
    for index, (thread, severity) in enumerate(plan):
        if streak >= MAX_CONSECUTIVE_FAILURES:
            counts["deferred"] += len(plan) - index
            print(f"::warning::Auto-resolve: stopped after {streak} consecutive failures; "
                  f"{len(plan) - index} eligible thread(s) left for a later round.")
            break
        thread_id = thread.get("id") or ""
        try:
            if not thread_id:
                raise RuntimeError("thread has no node id")
            if not still_eligible(thread_id, poster_login):
                counts[SKIP_HUMAN] += 1
                streak = 0
                continue
            # Resolve FIRST, reply second. The reply is from the resolving
            # identity (RESOLVER_TOKEN's, else the approver's), so a reply left on a thread whose resolve then failed
            # would make it SKIP_HUMAN forever (or, approver == poster, be
            # duplicated every round). A resolved thread is never re-planned,
            # so a failed reply costs only the explanation.
            _graphql(RESOLVE_MUTATION, threadId=thread_id)
        except Exception as e:  # noqa: BLE001 - never fatal: the APPROVE has landed
            counts["failed"] += 1
            streak += 1
            print(f"::warning::Auto-resolve: could not resolve thread {thread_id or '?'}: {e}")
            continue
        streak = 0
        counts[RESOLVED] += 1
        try:
            _graphql(REPLY_MUTATION, threadId=thread_id, body=(reply or resolve_reply)(severity, threshold, commit_sha))
        except Exception as e:  # noqa: BLE001 - the thread is already resolved
            print(f"::warning::Auto-resolve: resolved thread {thread_id} but could not reply on it: {e}")
    emit(f"Auto-resolve: resolved {counts[RESOLVED]}, skipped-human {counts[SKIP_HUMAN]}, "
         f"skipped-unbadged {counts[SKIP_UNBADGED]}, skipped-above-threshold {counts[SKIP_ABOVE]}, "
         f"skipped-non-gating {counts[SKIP_NON_GATING]}, failed {counts['failed']}, deferred {counts['deferred']}.")
    return counts


# What a review body may link as the status card: an https URL with nothing in
# it that could close the markdown link or start another one.
CARD_URL_RE = re.compile(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9_./#-]+")


def safe_card_url(url) -> str:
    """`url` when it is safe to put in a review body's markdown link, else ""."""
    return url if isinstance(url, str) and CARD_URL_RE.fullmatch(url) else ""


def card_link_line(url) -> str:
    """The line every auto-approve review carries to the status card (BE-20246),
    or "" when there is no card URL safe to link."""
    url = safe_card_url(url)
    return f"Live status: the [cursor-approve card]({url}), updated in place every round." if url else ""


def review_card_url(args) -> str:
    """The status card's URL for the review about to be posted, or "".

    approve-external is handed it (``--card-url``, from cursor-approve.yml's
    ``ensure`` step). decide looks it up the first time it needs it and keeps it
    for the rest of the run. On a PR's first round there is no card yet, so it
    creates one from ``card.render_pending`` first: the link cannot be added
    after the review is posted, because an edited approval reads as stale and
    an edited request for changes is never withdrawn (see ``_review_node``).
    The round's card replaces the pending one in the same step, after the
    review, as before.

    Never fatal: a card that cannot be found or created costs the review its
    link, nothing else.
    """
    url = getattr(args, "card_url", None)
    if url is None:
        url = args.card_url = _ensure_card_url(args)
    return safe_card_url(url)


def _ensure_card_url(args) -> str:
    login = (getattr(args, "approver_login", "") or "").strip()
    # The same switch write_round_card obeys: without it decide writes no card,
    # so there is nothing to link.
    if not login or (getattr(args, "card", "") or "").strip().lower() != "true":
        return ""
    # GitHub refuses the approver a review of its own PR, so there is nothing
    # to link. cmd_decide deletes a pending card on that refusal (an empty or
    # stale --pr-author gets past this check); this check saves the write.
    if (getattr(args, "pr_author", "") or "").strip().lower() == login.lower():
        return ""
    try:
        card = _load_card()
        found, created = card.ensure(args.repo, args.pr_number, login,
                                     card.render_pending(getattr(args, "round", ""), getattr(args, "max_rounds", ""),
                                                         args.commit_sha, getattr(args, "run_url", "") or ""))
        if created:
            # write_round_card edits this comment by id: a listing taken
            # seconds after it was created could miss it and post a second card.
            args.created_card = found
        return found.get("html_url") or ""
    except Exception as e:  # noqa: BLE001 — a link is a convenience; it must never cost the review
        print(f"::warning::Could not find or create the cursor-approve status card, so this review does not "
              f"link it: {annotation_cause(e, 'unknown error')}")
        return ""


def discard_pending_card(args) -> None:
    """Delete the pending card ``review_card_url`` created this run, when
    GitHub then refused the review outright (the approver's own PR, which a
    stale or missing ``--pr-author`` lets through to the POST). No card of this
    round replaces it on that path, so it would say "Deciding this round" for
    good. Never fatal."""
    created = getattr(args, "created_card", None)
    if not created:
        return
    try:
        gh(["api", "-X", "DELETE", f"repos/{args.repo}/issues/comments/{created['id']}"])
        args.created_card = None
    except RuntimeError as e:
        print(f"::warning::Could not delete the pending cursor-approve status card: "
              f"{annotation_cause(e, 'unknown error')}")


def render_body(event: str, reasons: list, threshold: str, blocking: list, reviewed_sha: str = "",
                base_ref: str = "", card_url: str = "", merge_base: str = "") -> str:
    lines = [APPROVE_MARKER]
    if re.fullmatch(r"[0-9a-f]{40}", (reviewed_sha or "").lower()):
        lines.append(f"<!-- cursor-review-auto-approve:sha={reviewed_sha.lower()} -->")
    if base_ref:
        lines.append(f"<!-- cursor-review-auto-approve-base:{base_ref.encode('utf-8').hex()} -->")
    if event == APPROVE and SHA_HEX_RE.fullmatch(merge_base or ""):
        lines.append(f"<!-- cursor-review-auto-approve-merge-base:{merge_base} -->")
    lines.append("### 🤖 Cursor Review — auto-approve")
    if event == APPROVE:
        lines.append(f"✅ Approved: {reasons[0]}. A new push or a base retarget dismisses this approval.")
    else:
        lines.append(f"❌ Changes requested: {reasons[0]}. Fix them, push, and re-run the review.")
        # severity/file/line are model output over PR content, posted under the
        # approver identity: only a known severity word is echoed, and the
        # path goes through post-review.py's own code-span renderer (backticks,
        # newlines, @mentions).
        render_code_ref = _load_post_review().render_code_ref
        for f in blocking[:20]:
            if isinstance(f, dict):
                sev = f.get("severity")
                sev = sev.strip().lower() if isinstance(sev, str) else ""
                sev = sev if sev in SEVERITY_ORDER else "unknown"
                line = f.get("line")
                line = str(line) if isinstance(line, int) and not isinstance(line, bool) else "?"
                path = f.get("file") if isinstance(f.get("file"), str) else "?"
                lines.append(f"- **{sev}** — {render_code_ref(path[:300], line)}")
    link = card_link_line(card_url)
    if link:
        lines.append(f"\n{link}")
    # The scope note is scope_note()'s own sentence, so it is not routed
    # through card.reason_text: an unloadable card.py must not cost the APPROVE.
    if scope_note_of(reasons):
        lines.append(f"\n_Scope: {scope_note_of(reasons)}._")
    # Guarded as in render_standing_body: this body is parsed back for its markers.
    if threshold in ALLOWED_THRESHOLDS:
        lines.append(f"\n_Threshold: `{threshold}` (set by this repo's `approve_max_severity`)._")
    return "\n".join(lines)


def render_standing_body(headline: str, reasons: list, next_text: str, threshold: str,
                         reviewed_sha: str = "", base_ref: str = "", prerendered: bool = False,
                         retry: bool = False, card_url: str = "") -> str:
    """The standing REQUEST_CHANGES a no-decision round leaves (BE-19489).

    Same markers as every other auto-approve review, so dismiss_own_change_requests
    (a later approving round) withdraws it and the next no-decision round
    replaces it. Reasons are decide_gate's, verbatim (card.reason_text).
    """
    reason_text = _load_card().reason_text
    lines = [APPROVE_MARKER]
    if re.fullmatch(r"[0-9a-f]{40}", (reviewed_sha or "").lower()):
        lines.append(f"<!-- cursor-review-auto-approve:sha={reviewed_sha.lower()} -->")
    if base_ref:
        lines.append(f"<!-- cursor-review-auto-approve-base:{base_ref.encode('utf-8').hex()} -->")
    if retry:
        # The auto-retry budget's ledger: counted off this PR's reviews by
        # auto_retries_spent, and still countable once a later round dismisses
        # this block. See AUTO_RETRY_MARKER.
        lines.append(AUTO_RETRY_MARKER)
    lines.append("### 🤖 Cursor Review — auto-approve")
    lines.append(f"⏸️ {headline}")
    # `prerendered`: approve-external passes card.decide_reasons' output, which
    # is already markdown-safe (axis reasons sanitized as on the card).
    lines += [f"- {r if prerendered else reason_text(r)}" for r in reasons if isinstance(r, str) and r.strip()]
    lines.append(f"\n**Next step:** {next_text}")
    link = card_link_line(card_url)
    if link:
        lines.append(f"\n{link}")
    if threshold in ALLOWED_THRESHOLDS:
        lines.append(f"\n_Threshold: `{threshold}` (set by this repo's `approve_max_severity`)._")
    return "\n".join(lines)


NO_DECISION_HEADLINE = "No decision this round, so this PR is not approved."
CAPPED_HEADLINE = "Needs a human, so this PR is not approved."

# The card contract's values (card.STATES / card.NEXTS; a test pins them
# equal). Mirrored here so cmd_decide's decision path never needs card.py
# loaded: a card.py that fails to import must cost only the card.
CARD_PASS, CARD_CHANGES, CARD_NO_DECISION, CARD_CAPPED = "pass", "changes_requested", "no_decision", "capped"
CARD_NEXT_NONE, CARD_NEXT_RESOLVE, CARD_NEXT_RELABEL, CARD_NEXT_HUMAN = "none", "resolve_then_relabel", "relabel", "human"
CARD_NEXT_PUSH = "push_then_relabel"


def _card_text(name: str, args=None, **extra) -> str:
    """A card.py next-step text — a function of the review label, or a constant
    — or "" when card.py cannot be loaded (the card is then skipped anyway).

    ``extra`` reaches a text that takes more than the label (the retry's delay).
    A card.py without that keyword raises, which is the same "" as an unloadable
    one: the call site keeps its own fallback text.
    """
    try:
        value = getattr(_load_card(), name)
        return value(_review_label(args), **extra) if callable(value) else value
    except Exception:  # noqa: BLE001 — reporting only, see write_round_card
        return ""
STANDING_REPLACED_MESSAGE = "Superseded by the latest cursor-review round's request for changes."
NEWER_APPROVAL_MESSAGE = "A newer run already approved the live head — this request for changes is withdrawn."
APPROVED_LATER_MESSAGE = "A later cursor-review round approved this PR — request for changes withdrawn."


def post_standing_change_request(args, headline: str, reasons: list, next_text: str, threshold: str,
                                 prerendered: bool = False, result=None, retry: bool = False) -> int:
    """A no-decision round's standing block: one REQUEST_CHANGES as the approver.

    Without it a NONE round leaves nothing on the PR, and once the author
    resolves the threads the PR looks done though nothing approved it. Posted
    first, THEN this identity's older marked requests for changes are
    dismissed, so a repeated NONE replaces the block rather than stacking one
    — and a dismissal that fails leaves two blocks, never none. Only blocks
    OLDER than this one (lower review id) are dismissed, so a run still
    unwinding after a newer one started cannot sweep the newer block away.

    Pinned to the reviewed commit; when GitHub refuses that pin — the commit
    left the PR in a force-push, the very case behind "the PR head moved" and
    `superseded` — it is posted once more unpinned (GitHub then uses the head),
    the body's reviewed-SHA marker still naming what was reviewed. `result`,
    when given, receives the posted review's `id`.
    """
    card_url = review_card_url(args)
    try:
        body = render_standing_body(headline, reasons, next_text, threshold, args.commit_sha, args.base_ref,
                                    prerendered, retry, card_url)
    except Exception as e:  # noqa: BLE001 — card.py failing to load must not traceback here
        print(f"::error::Could not render the standing request for changes: {annotation_cause(e, 'unknown error')}")
        return 1
    url = f"repos/{args.repo}/pulls/{args.pr_number}/reviews"
    posted = None
    for payload in ({"commit_id": args.commit_sha, "event": REQUEST_CHANGES, "body": body},
                    {"event": REQUEST_CHANGES, "body": body}):
        try:
            posted = json.loads(gh(["api", "-X", "POST", url, "--input", "-"], payload))
            if not isinstance(posted, dict) or posted.get("id") is None:
                raise ValueError(f"the review POST returned no review id ({type(posted).__name__})")
            break
        except (RuntimeError, ValueError) as e:
            posted = None
            if "own pull request" in str(e).lower():
                emit(f"ℹ️ **Auto-approve: no standing request for changes** — the approver authored this PR ({e}).")
                return 0
            # Only GitHub REFUSING the pin (a 422) is retried unpinned. Anything
            # else — a 5xx, a timeout, a reply without an id — may have landed,
            # and a second POST would only add a duplicate block.
            if "commit_id" not in payload or not (isinstance(e, RuntimeError) and "422" in str(e)):
                print(f"::error::Could not post the standing request for changes: {annotation_cause(e, 'unknown error')}")
                return 1
            print(f"::warning::The standing request for changes could not be pinned to {args.commit_sha[:7]} "
                  f"({annotation_cause(e, 'unknown error')}); posting it unpinned.")
    if result is not None:
        result["id"] = posted["id"]
    emit("❌ **Auto-approve: REQUEST_CHANGES (no decision)** — a standing block until a round approves.")
    return dismiss_own_change_requests(args, STANDING_REPLACED_MESSAGE, older_than=posted["id"])


def write_round_card(args, state: str, next_step: str, headline: str, reasons: list, next_text: str,
                     threshold: str, gating=None) -> None:
    """Write (or edit in place) the cursor-approve status card for this round.

    Never fatal and never changes the decision: the card is a report. It is
    keyed on --approver-login, the identity GH_TOKEN carries here, which is the
    APPROVER_TOKEN identity cursor-approve's own phases write it under.
    """
    login = (getattr(args, "approver_login", "") or "").strip()
    if not login or (getattr(args, "card", "") or "").strip().lower() != "true":
        return
    try:
        card = _load_card()
        body = card.render_round(getattr(args, "round", ""), getattr(args, "max_rounds", ""), args.commit_sha,
                                 state, next_step, headline, reasons, next_text,
                                 getattr(args, "run_url", "") or "", gating, threshold)
        # The pending card review_card_url created for this round's review, if it did.
        card.upsert(args.repo, args.pr_number, login, body, card=getattr(args, "created_card", None))
    except Exception as e:  # noqa: BLE001 — a report: it runs after the decision landed, never undoes it
        print(f"::warning::Could not write the cursor-approve status card: {annotation_cause(e, 'unknown error')}")


def next_for_unchanged_head(args, head_moved: bool = False):
    """(next marker, next-step text) for a no-decision path that runs AFTER
    post-review.py posted the consolidated review at this exact SHA (BE-19527).

    Unless the head has since moved, a relabel there is a no-op: the gate's
    `dup` step skips any head already carrying that review, and it cannot be
    dismissed (see card.NEXT_PUSH). Moving the head is the remedy that works.
    """
    if head_moved:
        return CARD_NEXT_RELABEL, _card_text("next_relabel_text", args) or "Re-run the round."
    return CARD_NEXT_PUSH, (_card_text("next_push_text", args)
                            or "Push a commit so the head moves, then re-run the round.")


def _review_label(args) -> str:
    """cursor-review's `review_label` (--review-label), for the next-step text."""
    return getattr(args, "review_label", "") or ""


def card_for_none(args, gate: str, reasons: list, threshold: str, threads: list, scope: dict,
                  blocked_anyway: bool = False, panel=None) -> int:
    """A NONE decision: the card, plus the standing request for changes.

    `capped` posts none: the label hands the PR to a human, and no round will
    approve it, so an earlier one is withdrawn instead (BE-19492) — else it
    would block the merge until dismissed by hand. The card says so.
    """
    if gate == GATE_CAPPED:
        rc = withdraw_handed_off_change_requests(args, HUMAN_REVIEW_MESSAGE, HUMAN_REVIEW_LABEL)
        write_round_card(args, CARD_CAPPED, CARD_NEXT_HUMAN, CAPPED_HEADLINE,
                         reasons, _card_text("NEXT_HUMAN_CAPPED_TEXT"), threshold)
        return rc
    retry = False
    if gate == GATE_FAIL:
        # Trusted round, but an earlier round's thread above the threshold is
        # still open. Never auto-retried: the round decided, and a re-run on the
        # same head would be deduped away anyway.
        state, nxt, next_text = CARD_CHANGES, CARD_NEXT_RESOLVE, _card_text("next_resolve_text", args)
        headline = f"Not approved: {reasons[0]}."
        gating = open_blocking_rows(threads, threshold, scope)
    else:
        state, headline, gating = CARD_NO_DECISION, NO_DECISION_HEADLINE, None
        try:
            nxt, next_text = no_decision_next(reasons, _review_label(args), panel)
        except Exception:  # noqa: BLE001 — card.py unloadable: still post the block
            nxt, next_text = CARD_NEXT_PUSH, "Push a commit so the head moves, then re-run the round."
        # BE-19526: the head outran the round, and this PR has a retry left —
        # say so on the block and the card, then fire it below. Decided BEFORE
        # the block is posted so the marker it is counted by is on it.
        retry = auto_retry_budget_left(args, reasons, blocked_anyway=blocked_anyway)
    hand_nxt, hand_text = nxt, next_text
    if retry:
        # The marker as well as the prose: on an unchanged head (the errored
        # cause) no_decision_next said `push_then_relabel`, and an agent that
        # obeyed it would push — cancelling the retry this card announces.
        nxt = CARD_NEXT_RELABEL
        next_text = _card_text("next_auto_retry_text", args,
                               delay_minutes=getattr(args, "retry_delay_minutes", 0)) or next_text
    posted = {}
    rc = post_standing_change_request(args, headline, reasons, next_text, threshold, retry=retry, result=posted)
    if retry and posted.get("id") is None:
        # No block landed (the approver authored the PR, the POST failed, the
        # body would not render), so no marker counts this retry: firing it
        # anyway would re-fire on every later moved head, unbounded. The card
        # goes back to the hand-recovery too, since nothing is re-running.
        retry, nxt, next_text = False, hand_nxt, hand_text
    write_round_card(args, state, nxt, headline, reasons, next_text, threshold, gating)
    if retry:
        # cursor-review.yml's `auto-retry` job relabels; see cmd_auto_retry.
        set_output("auto_retry", "true")
    return rc


def cmd_decide(args) -> int:
    # Written before anything can fail, so every exit path below leaves a value;
    # each decision overwrites it (GITHUB_OUTPUT keeps the last write of a key).
    set_output("approve_gate", GATE_UNTRUSTED)
    # The scope this round gated under, for cursor-approve's approve-external
    # (`approve_scope_effective`). `full` until a decision stands on a `delta`
    # scope, so no exit without one tells cursor-approve to honour non-gating marks.
    set_output("approve_scope_effective", SCOPE_FULL)
    try:
        threshold = validate_threshold(args.threshold)
    except ValueError as e:
        print(f"::error::{e}")
        return 2
    try:
        max_failed = parse_max_failed_reviewers(getattr(args, "max_failed_reviewers", ""))
    except ValueError as e:
        print(f"::error::{e}")
        # The caller most likely edited this input mid-PR: fail closed, so an
        # earlier round's approval does not keep satisfying branch protection.
        withdraw_own_approvals(args)
        return 2
    try:
        requested_scope = validate_scope(getattr(args, "approve_scope", "") or "")
    except ValueError as e:
        print(f"::error::{e}")
        # Same as max_failed_reviewers above: a mid-PR edit must not leave an
        # earlier round's approval satisfying branch protection.
        withdraw_own_approvals(args)
        return 2
    # Every decision input is validated above, so a caller misconfiguration
    # fails red the same way whoever opened the PR.
    author_enabled = (getattr(args, "author_enabled", "") or "").strip().lower()
    if author_enabled not in ("", "true", "false"):
        # Only the gate job's `true`/`false` (or nothing, for no restriction) is
        # meaningful: anything else is a wiring fault, never a silent opt-in.
        print(f"::error::--author-enabled must be 'true', 'false' or empty, got {args.author_enabled!r}")
        withdraw_own_approvals(args)
        return 2
    if author_enabled == "false":
        # approve_authors (resolved in the workflow's `gate` job) does not list
        # this PR's author: auto-approve is off for the PR, exactly as if
        # approve_max_severity were empty. No review event is posted, and this
        # identity's own earlier verdicts are withdrawn: narrowing the list
        # (e.g. via a repo variable) moves no head SHA, so dismiss-stale would
        # leave an approval — or a REQUEST_CHANGES veto — at the current head.
        set_output("approve_gate", GATE_OFF)
        login = re.sub(r"[^A-Za-z0-9_\-\[\]]", "", getattr(args, "pr_author", "") or "") or "?"
        emit(f"ℹ️ **Auto-approve: off** — auto-approve not enabled for author {login} (not in `approve_authors`).")
        rc = withdraw_own_approvals(args, AUTHOR_OFF_MESSAGE)
        if rc:
            # An approval that could not be withdrawn still satisfies branch
            # protection: the gate must not read `off` over it.
            set_output("approve_gate", GATE_UNTRUSTED)
        if dismiss_own_change_requests(args, AUTHOR_OFF_MESSAGE):
            rc = 1
        return rc
    with open(args.findings, encoding="utf-8") as f:
        data = json.load(f)
    findings = data.get("findings") or []
    panel = data.get("panel") or []
    # The flag is the authority (a job output written before the judge ran);
    # the file's copy is only OR-ed in, so neither can clear the other.
    flag = (getattr(args, "panel_inconsistent", "") or "").strip().lower()
    if flag not in ("", "true", "false"):
        print(f"::error::--panel-inconsistent must be 'true', 'false' or empty, got {args.panel_inconsistent!r}")
        withdraw_own_approvals(args)
        return 2
    panel_inconsistent = flag == "true" or data.get("panel_inconsistent") is True
    try:
        ungated = int(args.ungated or 0)
    except ValueError:
        ungated = 1  # unparseable → assume something missed a thread
    scope = resolve_scope(requested_scope, getattr(args, "incremental_state", "") or "",
                          _read_optional(getattr(args, "incremental", "") or ""),
                          _read_json_optional(getattr(args, "ledger", "") or ""))
    scope = with_snapshot_anchors(scope, getattr(args, "open_anchors", "") or "", args.commit_sha)

    # The open threads behind `prior`, from the same read: the card links them.
    threads, prior = [], []
    try:
        pr = read_pr(args.repo, args.pr_number)
        live_head, live_base = pr_head_base(pr)
        human_review = has_label(pr, HUMAN_REVIEW_LABEL)
        prior = open_thread_severities(args.repo, int(args.pr_number), threads)
    except (RuntimeError, SystemExit, ValueError) as e:
        # run_graphql exits 2 on a query failure; neither read may go unseen.
        event, gate, reasons, blocking = NONE, GATE_UNTRUSTED, [f"could not read the PR state ({e or 'thread query failed'})"], []
    else:
        event, gate, reasons, blocking = decide_gate(
            threshold,
            findings,
            panel,
            args.judge_status,
            args.delivered == "true",
            args.commit_sha,
            live_head,
            prior,
            ungated,
            human_review,
            reviewed_diff_is_empty(args.reviewed_diff),
            args.base_ref,
            live_base,
            scope,
            max_failed,
            panel_inconsistent,
        )
    set_output("approve_gate", gate)
    if event != NONE:
        # Only a decision that ran reports its scope; withdraw_decision() puts
        # `full` back on every later path that stops standing behind it.
        set_output("approve_scope_effective", scope.get("scope") or SCOPE_FULL)
    if scope_note_of(reasons):
        emit(f"ℹ️ **Auto-approve scope** — {scope_note_of(reasons)}.")
    if event == NONE:
        emit(f"ℹ️ **Auto-approve: no decision** — {'; '.join(reasons)}.")
        rc = withdraw_own_approvals(args)
        # The standing request for changes and the card (BE-19489): a NONE
        # round used to leave nothing on the PR at all.
        try:
            blocked = gate == GATE_UNTRUSTED and blocking_without_trust(threshold, findings, prior, scope)
            if card_for_none(args, gate, reasons, threshold, threads, scope, blocked_anyway=blocked, panel=panel):
                rc = 1
        except Exception as e:  # noqa: BLE001 — the withdrawal above already ran; report, don't traceback
            print(f"::error::Could not leave the no-decision block or card: {annotation_cause(e, 'unknown error')}")
            rc = 1
        return rc
    if event == APPROVE and (getattr(args, "defer_approval", "") or "").strip().lower() == "true":
        result = {}
        rc = defer_to_cursor_approve(args, reasons[0], result)
        final = result.get("gate", GATE_PASS)
        if final == GATE_PASS:
            write_round_card(args, CARD_PASS, CARD_NEXT_NONE,
                             "Passed the severity gate; approval is left to cursor-approve's axes.",
                             reasons, "", threshold)
        elif final == GATE_CAPPED:
            write_round_card(args, CARD_CAPPED, CARD_NEXT_HUMAN, CAPPED_HEADLINE,
                             [f"the PR was labelled `{HUMAN_REVIEW_LABEL}`"], _card_text("NEXT_HUMAN_CAPPED_TEXT"),
                             threshold)
        else:
            # defer_to_cursor_approve has already dismissed every earlier block
            # and cursor-approve will not run on a non-`pass` gate, so without a
            # block here the PR would carry neither approval nor veto.
            why = [result.get("why") or "the deferred approval could not be stood behind"]
            nxt, next_text = next_for_unchanged_head(args, head_moved=bool(result.get("head_moved")))
            if post_standing_change_request(args, NO_DECISION_HEADLINE, why, next_text, threshold):
                rc = 1
            write_round_card(args, CARD_NO_DECISION, nxt, NO_DECISION_HEADLINE,
                             why, next_text, threshold)
        return rc

    # BE-20585: an APPROVE records the merge base its round diffed against —
    # once GitHub and the round's sentinel agree on it — as the only baseline a
    # later carry-forward compares against. Never fatal: without it, the
    # approval simply never carries.
    merge_base = approval_merge_base(args, pr) if event == APPROVE else ""
    # Rendered once before the card is looked up: a body that cannot be
    # rendered posts no review, and a first round's pending card created for
    # it would never be replaced by this round's.
    body = render_body(event, reasons, threshold, blocking, args.commit_sha, args.base_ref, merge_base=merge_base)
    card_url = review_card_url(args)
    if card_url:
        body = render_body(event, reasons, threshold, blocking, args.commit_sha, args.base_ref, card_url,
                           merge_base=merge_base)
    if event == APPROVE and not REVIEWED_SHA_RE.search(body):
        # The recorded SHA is the only staleness anchor an approval has (see
        # REVIEWED_SHA_RE), and render_body drops the marker for anything that is
        # not a full 40-hex SHA. decide() cannot reach APPROVE unless commit_sha
        # equals the head read back from the API, so this is unreachable today —
        # but a future caller that loosened that would otherwise post an approval
        # dismiss-stale reads as legacy/stale forever, with no diagnostic anywhere.
        print(
            f"::warning::Approving without a reviewed-SHA marker: --commit-sha {args.commit_sha!r} "
            "is not a full 40-hex SHA, so dismiss-stale will treat this approval as stale."
        )
    try:
        posted = json.loads(
            gh(
                ["api", "-X", "POST", f"repos/{args.repo}/pulls/{args.pr_number}/reviews", "--input", "-"],
                {"commit_id": args.commit_sha, "event": event, "body": body},
            )
        )
        # The id is what the race check below dismisses by. A `gh` that exits 0
        # with an unparseable body, `null`, or an object without an id would
        # otherwise raise past this `except` AFTER the review may have landed —
        # the job green on a `continue-on-error` step, nothing withdrawn. Treat
        # it as the ambiguous POST it is (JSONDecodeError is a ValueError).
        if not isinstance(posted, dict) or posted.get("id") is None:
            raise ValueError(f"the review POST returned no review id ({type(posted).__name__})")
    except (RuntimeError, ValueError) as e:
        # GitHub refuses an approval of your own PR (422). That is a property of
        # who authored the PR, not a broken review — report it, don't go red.
        if "own pull request" in str(e).lower():
            emit(f"ℹ️ **Auto-approve: skipped** — the approver authored this PR ({e}).")
            discard_pending_card(args)
            return 0
        # No review landed, so this round's verdict stands behind nothing: the
        # gate must not read pass/fail, and an earlier approval must not keep
        # satisfying branch protection — dismiss-stale leaves one alone while its
        # recorded head and base still match. A POST that failed ambiguously (a
        # timeout) may have written an APPROVE anyway; the withdrawal lists live
        # reviews, so it catches that one too.
        withdraw_decision(GATE_UNTRUSTED)
        print(f"::error::Could not submit the {event} review: {annotation_cause(e, 'unknown error')}")
        withdraw_own_approvals(args)
        # A no-decision outcome like any other: leave the standing block (the
        # same POST may fail again; then it is red twice, and says so).
        why = [f"the {event} review could not be posted"]
        nxt, next_text = next_for_unchanged_head(args)
        post_standing_change_request(args, NO_DECISION_HEADLINE, why, next_text, threshold)
        write_round_card(args, CARD_NO_DECISION, nxt, NO_DECISION_HEADLINE, why, next_text, threshold)
        return 1

    # Close the read → POST race. A push or retarget landing in that window fires
    # an event whose dismissal scan can finish before this review exists, so
    # nothing else would ever withdraw it. Re-read the head and base now that the
    # review is written; if either moved, withdraw our own review here.
    #
    # The same window can label the PR `needs-human-review` — a human, or a
    # concurrent run hitting the round cap — and an APPROVE must not outlive
    # that hand-off either. A REQUEST_CHANGES withholds nothing, so it is not
    # undone as a decision; it goes with the hand-off's other blocks below.
    try:
        pr_now = read_pr(args.repo, args.pr_number)
        head_now, base_now = pr_head_base(pr_now)
        labelled_now = has_label(pr_now, HUMAN_REVIEW_LABEL)
    except (RuntimeError, ValueError):
        head_now = base_now = None  # unknown → treat as moved: withdraw rather than leave it
        labelled_now = False
    moved = head_now != args.commit_sha or base_now != args.base_ref
    if moved or labelled_now:
        withdraw_decision(GATE_UNTRUSTED if moved else GATE_CAPPED)
        why = "the PR head or base moved" if moved else f"the PR was labelled `{HUMAN_REVIEW_LABEL}`"
        # By the id just posted, not a re-list: the reviews listing can lag the
        # POST, and would then withdraw nothing while claiming otherwise.
        try:
            dismiss(args.repo, args.pr_number, posted["id"], HUMAN_REVIEW_MESSAGE if labelled_now else STALE_MESSAGE)
        except RuntimeError as e:
            print(f"::error::{why[0].upper()}{why[1:]} while the {event} review was posted, and withdrawing it failed: {annotation_cause(e, 'unknown error')}. {DISMISS_PERMISSION_HINT}")
            # Not the pending card's "the latest review is the decision": that
            # review is the one this run could not withdraw.
            write_round_card(args, CARD_NO_DECISION, CARD_NEXT_HUMAN, NO_DECISION_HEADLINE,
                             [f"{why} while the {event} review was being posted, and withdrawing it failed"],
                             f"A human is needed: dismiss this round's {event} review. {DISMISS_PERMISSION_HINT}",
                             threshold)
            return 1
        emit(f"ℹ️ **Auto-approve: withdrawn** — {why} while the {event} review was being posted.")
        if not labelled_now:
            # The review just dismissed was this round's only verdict: without a
            # standing block the PR would carry neither approval nor veto.
            reasons_moved = [f"{why} while the {event} review was being posted"]
            # Only a HEAD move frees the relabel; a retarget alone leaves this
            # SHA carrying the consolidated review. An unreadable PR (head_now
            # None) counts as unmoved: advise the remedy that works either way.
            nxt, next_text = next_for_unchanged_head(args, head_moved=bool(head_now) and head_now != args.commit_sha)
            rc = post_standing_change_request(args, NO_DECISION_HEADLINE, reasons_moved, next_text, threshold)
            write_round_card(args, CARD_NO_DECISION, nxt, NO_DECISION_HEADLINE,
                             reasons_moved, next_text, threshold)
            return rc
        # Handed to a human (checked ahead of a move, which would re-post the
        # block): the withdrawn review may have been the only thing superseding
        # an earlier block, and a PR handed to a human keeps none (card_for_none).
        rc = withdraw_handed_off_change_requests(args, HUMAN_REVIEW_MESSAGE, HUMAN_REVIEW_LABEL,
                                                 older_than=posted["id"])
        write_round_card(args, CARD_CAPPED, CARD_NEXT_HUMAN, CAPPED_HEADLINE,
                         [f"the PR was labelled `{HUMAN_REVIEW_LABEL}`"], _card_text("NEXT_HUMAN_CAPPED_TEXT"), threshold)
        return rc
    emit(f"{'✅' if event == APPROVE else '❌'} **Auto-approve: {event}** — {reasons[0]}.")
    if event == APPROVE:
        # Only here: the APPROVE is posted AND the head/base re-check passed.
        # Never fatal, never undoes the approval (see resolve_eligible_threads).
        resolve_eligible_threads(args.repo, args.pr_number, getattr(args, "poster_login", "") or "",
                                 threshold, args.commit_sha, scope.get("scope") == SCOPE_DELTA)
        # The APPROVE already supersedes an earlier request for changes (GitHub
        # counts a reviewer's latest review); dismissing it too withdraws a
        # no-decision round's standing block visibly. Not fatal: it vetoes
        # nothing once the approval stands.
        dismiss_own_change_requests(args, APPROVED_LATER_MESSAGE, older_than=posted["id"])
        write_round_card(args, CARD_PASS, CARD_NEXT_NONE, f"Approved: {reasons[0]}.", reasons, "", threshold)
    else:
        write_round_card(args, CARD_CHANGES, CARD_NEXT_RESOLVE,
                         f"Not approved: {len(blocking)} finding(s) above `{threshold}` gate this round.",
                         reasons, _card_text("next_resolve_text", args), threshold,
                         card_gating_rows(blocking, threads, scope, threshold))
    return 0


def _read_optional(path: str):
    """A text file's contents, or None when no path was given or it cannot be read."""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
            return f.read()
    except OSError:
        return None


def _read_json_optional(path: str):
    """A JSON object from `path`, or None (missing, unreadable, or not an object)."""
    text = _read_optional(path)
    try:
        data = json.loads(text) if text is not None else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def withdraw_decision(gate: str) -> None:
    """The round no longer stands behind its decision: downgrade the gate, and
    report `full` so cursor-approve never honours this round's non-gating marks."""
    set_output("approve_gate", gate)
    set_output("approve_scope_effective", SCOPE_FULL)


def defer_to_cursor_approve(args, reason: str, result=None) -> int:
    """`--defer-approval true` on an APPROVE outcome: post nothing, keep the gate.

    The gate stays `pass` for cursor-approve, whose decide approves (and resolves
    threads) only once its axes agree — unless one of the steps below says this
    round can no longer stand behind it, exactly as the posting path would.
    """
    emit(f"ℹ️ **Auto-approve: deferred** — {reason}; approval is left to cursor-approve.")
    # Also clears an approval this identity posted before defer was switched on.
    # One that cannot be withdrawn keeps satisfying branch protection while the
    # axes judge, so the gate must not read `pass` over it (same as a failed POST).
    rc = withdraw_own_approvals(args, DEFERRED_MESSAGE)
    withdrew_failed = bool(rc)
    if rc:
        withdraw_decision(GATE_UNTRUSTED)
    # Posting path: the APPROVE event supersedes this identity's earlier
    # REQUEST_CHANGES. Nothing is posted here, so dismiss those instead — else a
    # fixed High keeps vetoing the merge until cursor-approve approves, which it
    # never does on a red axis. Failing to is red but withholds nothing.
    if dismiss_own_change_requests(args):
        rc = 1
    # `result` (optional) receives the gate this ends on, and why, for the card.
    result = result if result is not None else {}
    result["gate"] = GATE_UNTRUSTED if withdrew_failed else GATE_PASS
    if result["gate"] != GATE_PASS:
        result["why"] = "an earlier approval by the approver could not be withdrawn"
    # Same post-decision re-check the posting path runs: a push, retarget or
    # `needs-human-review` label landing since the read must not leave `pass`.
    try:
        pr_now = read_pr(args.repo, args.pr_number)
        head_now, base_now = pr_head_base(pr_now)
        labelled_now = has_label(pr_now, HUMAN_REVIEW_LABEL)
    except (RuntimeError, ValueError):
        head_now = base_now = None  # unknown → treat as moved
        labelled_now = False
    moved = head_now != args.commit_sha or base_now != args.base_ref
    # Hand-off ranked ahead of a move, as on the posting path: an untrusted
    # result makes cmd_decide post a block, and a PR handed to a human keeps none.
    if labelled_now:
        withdraw_decision(GATE_UNTRUSTED if moved else GATE_CAPPED)
        result["gate"] = GATE_CAPPED
        emit(f"ℹ️ **Auto-approve: deferred round superseded** — the PR was labelled `{HUMAN_REVIEW_LABEL}`.")
    elif moved:
        withdraw_decision(GATE_UNTRUSTED)
        result["gate"], result["why"] = GATE_UNTRUSTED, "the PR head or base moved after the round was decided"
        # Only a HEAD move frees the relabel (see next_for_unchanged_head); an
        # unreadable PR counts as unmoved, so the card advises what works either way.
        result["head_moved"] = bool(head_now) and head_now != args.commit_sha
        emit("ℹ️ **Auto-approve: deferred round superseded** — the PR head or base moved.")
    return rc


def dismiss_own_change_requests(args, message: str = "", older_than=None) -> int:
    """Dismiss this identity's own unedited, marked REQUEST_CHANGES reviews —
    given `older_than` (the id of a review just posted), only those with a
    lower id, i.e. posted before it: review ids grow monotonically, and a run
    that finishes late must not dismiss a block a NEWER run posted. An edited
    one is someone else's words (see _stale_approvals) and stays."""
    if not (args.approver_login or "").strip():
        return 0
    try:
        ids = own_change_requests(list_reviews(args.repo, args.pr_number), args.approver_login, older_than)
    except (RuntimeError, ValueError) as e:
        print(f"::warning::Could not list reviews to withdraw an earlier request for changes: {annotation_cause(e, 'unknown error')}")
        return 1
    return _dismiss_change_requests(args, ids, message)


def withdraw_handed_off_change_requests(args, message: str, label: str = "", reviews=None, older_than=None) -> int:
    """A hand-off's withdrawal (BE-19492): this identity's own marked
    REQUEST_CHANGES, once no round is coming to supersede them.

    List FIRST, then confirm `label` is still on the live PR: every listed
    block was posted before that confirmation, so a run that read the label
    and finishes late cannot sweep a block a newer round posted after the
    label came off (a re-added label is a hand-off again). An unconfirmable
    label withdraws nothing and is red, since the block may wrongly stand."""
    if not (args.approver_login or "").strip():
        return 0
    try:
        if reviews is None:
            reviews = list_reviews(args.repo, args.pr_number)
        ids = own_change_requests(reviews, args.approver_login, older_than)
    except (RuntimeError, ValueError) as e:
        print(f"::warning::Could not list reviews to withdraw an earlier request for changes: {annotation_cause(e, 'unknown error')}")
        return 1
    if not ids:
        return 0
    if label:
        try:
            pr = read_pr(args.repo, args.pr_number)
            readable = live_labels_readable(pr)
        except (RuntimeError, ValueError) as e:
            pr, readable = None, False
            cause = annotation_cause(e, "unknown error")
        else:
            cause = "the PR payload carries no label list"
        if not readable:
            print(f"::warning::Could not confirm `{label}` is still on the PR ({cause}) — leaving this identity's "
                  "request for changes standing; the next event redoes the check.")
            return 1
        if not has_label(pr, label):
            emit(f"Auto-approve: `{label}` is no longer on the PR — leaving the request for changes to the next round.")
            return 0
    return _dismiss_change_requests(args, ids, message)


def own_change_requests(reviews: list, approver_login: str, older_than=None) -> list:
    """Ids of `approver_login`'s own unedited, marked REQUEST_CHANGES reviews
    (older than review id `older_than`, when given). Empty login → none."""
    login = (approver_login or "").strip().lower()
    if not login:
        return []
    return [r["id"] for r in reviews
            if r.get("state") == "CHANGES_REQUESTED" and not r.get("edited")
            and APPROVE_MARKER in (r.get("body") or "")
            and (r.get("user") or {}).get("login", "").lower() == login
            and (older_than is None or int(r["id"]) < int(older_than))]


def _dismiss_change_requests(args, ids: list, message: str = "") -> int:
    failed = []
    for rid in ids:
        try:
            dismiss(args.repo, args.pr_number, rid, message or PASSED_MESSAGE)
        except RuntimeError as e:
            failed.append(f"{rid}: {annotation_cause(e, 'unknown error')}")
    if ids:
        emit(f"Auto-approve: withdrew {len(ids) - len(failed)}/{len(ids)} earlier request(s) for changes by {args.approver_login}.")
    if failed:
        print(f"::warning::Could not withdraw {len(failed)} earlier request(s) for changes ({'; '.join(failed)}). {DISMISS_PERMISSION_HINT}")
        return 1
    return 0


DISMISS_PERMISSION_HINT = (
    "Dismissing a review needs an identity allowed to dismiss reviews on this branch: "
    "pull-requests: write is not enough when branch protection restricts dismissals "
    "(add the approver to the allowed dismissers, or lift the restriction)."
)


def _str_field(pr: dict, section: str, key: str) -> str:
    """``pr[section][key]`` when it is a string, else "".

    The top level is an object by the time this is called, but the NESTED shapes
    are still whatever the payload said. A truthy non-mapping `head`/`base` (a
    string, a number, a list) makes `.get` raise AttributeError, and a non-string
    `sha` survives an emptiness check only to reach `.lower()` in
    `_stale_approvals` later. Both are outside every caller's
    `except (RuntimeError, ValueError)`, so both escape as a traceback and bypass
    the announced degradation this read exists to feed. Coerce instead: "" is the
    shapeless value those fallbacks already handle and announce.
    """
    section_value = pr.get(section)
    if not isinstance(section_value, dict):
        return ""
    value = section_value.get(key)
    return value if isinstance(value, str) else ""


def read_pr(repo: str, pr_number) -> dict:
    """The PR as it is now. One read serves head, base AND labels."""
    pr = json.loads(gh(["api", f"repos/{repo}/pulls/{pr_number}"]))
    if not isinstance(pr, dict):
        # Valid JSON that is not an object: `null`, or the ARRAY the collection
        # endpoint returns when the number is empty (argparse's `required=True`
        # accepts `--pr-number ""`). Every consumer below calls `.get` on this,
        # which raises AttributeError — outside every caller's
        # `except (RuntimeError, ValueError)`, so it escapes as a traceback and
        # bypasses the announced degradation that exists for exactly this.
        raise ValueError(f"expected a PR object, got {type(pr).__name__}")
    return pr


def pr_head_base(pr: dict) -> tuple:
    """(head sha, base ref) of a PR payload — "" for either when it is shapeless."""
    return _str_field(pr, "head", "sha"), _str_field(pr, "base", "ref")


def live_labels_readable(pr: dict) -> bool:
    """Whether the PR payload carries a label list `has_label` can fully read.
    `has_label` reads a missing or shapeless `labels` — or skips an entry that is
    not a dict with a string `name` — as "no such label", which fails OPEN for a
    veto label; a caller that must fail closed checks this first."""
    labels = pr.get("labels")
    return isinstance(labels, list) and all(
        isinstance(label, dict) and isinstance(label.get("name"), str) for label in labels
    )


def has_label(pr: dict, name: str) -> bool:
    # A truthy non-list `labels` (a number, `true`) is not iterable, and the
    # TypeError would escape every caller's `except (RuntimeError, ValueError)`.
    labels = pr.get("labels")
    return any(
        isinstance(label, dict) and isinstance(label.get("name"), str)
        and label["name"].lower() == name.lower()
        for label in (labels if isinstance(labels, list) else [])
    )


# The reviews list, read through GraphQL because REST has no field for the one
# thing the staleness decision now turns on: whether a review's body was EDITED
# after it was posted.
REVIEWS_QUERY = """
query($owner: String!, $name: String!, $pr: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $pr) {
      reviews(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          # Dismissal is a REST call, so this list carries the REST id.
          # `fullDatabaseId` first for the same reason gate-unresolved.py reads
          # it: live review ids are already past 2^31-1, which `databaseId` is
          # typed for (`Int`). `databaseId` stays as the fallback.
          fullDatabaseId
          databaseId
          state
          body
          # The whole reason this is not REST: null until someone edits the
          # review.
          lastEditedAt
          # The round cap reads these two: `round_reviews` orders and windows
          # the count on `submittedAt`, and the cap comment links the latest
          # round by `url`. REST names them `submitted_at` and `html_url`.
          submittedAt
          url
          # The commit the review was posted on, which the gate's `dup` step
          # reads as REST `commit_id` (`head_already_reviewed`).
          commit { oid }
          # GraphQL reports a Bot's login WITHOUT the `[bot]` suffix that REST
          # reports and that the workflow passes as --approver-login. The suffix
          # is restored in `_review_node`; without it the identity comparison in
          # `stale_reviews_to_dismiss` matches nothing, no stale approval is
          # ever dismissed, and the job still exits green.
          author { __typename login }
        }
      }
    }
  }
}
"""


def _review_node(node: dict) -> dict:
    """One GraphQL review in the REST shape this module's readers expect.

    Every field is coerced to the type its readers assume, or raises ValueError:
    `_stale_approvals` runs outside its callers' `try`, so a wrong-shaped field
    there would escape as a traceback instead of reaching the error path.
    """
    if not isinstance(node, dict):
        # Not dropped: both callers read a missing review as "nothing to dismiss"
        # and exit green, and the dropped one may be the newest approval.
        raise ValueError(f"a review in the GraphQL response is not an object ({type(node).__name__})")
    author = node.get("author")
    author = author if isinstance(author, dict) else {}
    login = author.get("login")
    login = login if isinstance(login, str) else ""
    if login and author.get("__typename") == "Bot":
        login = f"{login}[bot]"
    rid = node.get("fullDatabaseId")
    if rid is None:
        rid = node.get("databaseId")
    if rid is None:
        # Raise here rather than carry None into a dismissal URL, where it would
        # surface as a misleading 404 "could not dismiss".
        raise ValueError("a review in the GraphQL response has no database id")
    if isinstance(rid, bool) or not isinstance(rid, (int, str)):
        raise ValueError(f"a review in the GraphQL response has a non-numeric id ({type(rid).__name__})")
    state, body = node.get("state"), node.get("body")
    commit = node.get("commit")
    oid = commit.get("oid") if isinstance(commit, dict) else None
    return {
        "id": int(rid),
        "user": {"login": login},
        "state": state if isinstance(state, str) else "",
        "body": body if isinstance(body, str) else "",
        "edited": node.get("lastEditedAt") is not None,
        "submitted_at": node.get("submittedAt"),
        "html_url": node.get("url") or "",
        "commit_id": oid if isinstance(oid, str) else "",
    }


def list_reviews(repo: str, pr_number) -> list:
    """Every review on the PR, REST-shaped, plus `edited`.

    A missing `pullRequest` or `reviews` connection, a page claiming more with
    no new cursor to follow, and a review with no id all raise rather than return
    a short list: both callers treat a missing review as "nothing to dismiss" and
    exit green, and reviews come back oldest-first, so a truncated read drops
    exactly the newest approval.
    """
    owner, _, name = repo.partition("/")
    out = []
    cursor = None
    while True:
        args = [
            "api", "graphql",
            "-f", f"query={REVIEWS_QUERY}",
            "-f", f"owner={owner}",
            "-f", f"name={name}",
            "-F", f"pr={int(pr_number)}",
        ]
        # Same -F/-f split as gate-unresolved.py: the first page needs a JSON
        # null, later pages an opaque string cursor.
        args += ["-F", "cursor=null"] if cursor is None else ["-f", f"cursor={cursor}"]
        body = json.loads(gh(args))
        # Valid JSON that is not an object (`null`, an array, a string) cannot
        # answer `.get`, and the AttributeError would escape every caller's
        # `except (RuntimeError, ValueError)` as a traceback — same contract as
        # read_pr's top-level guard. Each nested level is checked for the same
        # reason before it is indexed.
        data = body.get("data") if isinstance(body, dict) else None
        repository = data.get("repository") if isinstance(data, dict) else None
        pr = repository.get("pullRequest") if isinstance(repository, dict) else None
        if not isinstance(pr, dict):
            raise ValueError(f"no pullRequest in the GraphQL reviews response for {repo}#{pr_number}")
        reviews = pr.get("reviews")
        page = reviews.get("pageInfo") if isinstance(reviews, dict) else None
        if not isinstance(page, dict):
            raise ValueError(f"no reviews connection in the GraphQL response for {repo}#{pr_number}")
        nodes = reviews.get("nodes") or []
        if not isinstance(nodes, list):
            raise ValueError(f"the GraphQL reviews of {repo}#{pr_number} are not a list ({type(nodes).__name__})")
        out += [_review_node(n) for n in nodes]
        if not page.get("hasNextPage"):
            return out
        nxt = page.get("endCursor")
        # No cursor, or the same one again: following it would loop on one page
        # until the job times out; stopping would return a truncated list.
        if not nxt or nxt == cursor:
            raise ValueError(f"the GraphQL reviews of {repo}#{pr_number} report another page with no new cursor")
        cursor = nxt


def withdraw_own_approvals(args, message: str = "", head_sha=None, live_base=None) -> int:
    """Dismiss every marked (or edited) approval by this identity — or, given
    `head_sha`, only those stale against it and `live_base` (see
    _stale_approvals). Red if any could not be."""
    try:
        ids = stale_reviews_to_dismiss(list_reviews(args.repo, args.pr_number), args.approver_login, head_sha, live_base)
    except (RuntimeError, ValueError) as e:
        print(f"::error::Could not list reviews to withdraw an earlier auto-approval: {annotation_cause(e, 'unknown error')}")
        return 1
    failed = []
    for rid in ids:
        try:
            dismiss(args.repo, args.pr_number, rid, message or UNTRUSTED_MESSAGE)
        except RuntimeError as e:
            # Collapsed per id: these are joined into an ::error:: annotation, and
            # each carries `gh`'s multi-line stderr.
            failed.append(f"{rid}: {annotation_cause(e, 'unknown error')}")
    if ids:
        emit(f"Auto-approve: withdrew {len(ids) - len(failed)}/{len(ids)} earlier approval(s) by {args.approver_login}.")
    if failed:
        print(f"::error::Could not withdraw {len(failed)} earlier auto-approval(s) ({'; '.join(failed)}). {DISMISS_PERMISSION_HINT}")
        return 1
    return 0


STALE_MESSAGE = "New commits pushed — cursor-review auto-approve withdrawn until the next review round."
BASE_CHANGED_MESSAGE = "The base branch changed — cursor-review auto-approve withdrawn until the next review round."
UNTRUSTED_MESSAGE = "The latest cursor-review round could not be trusted to approve — auto-approve withdrawn until a round that can."
DEFERRED_MESSAGE = "cursor-review defers approval to cursor-approve — auto-approve withdrawn until its axes agree."
PASSED_MESSAGE = "The latest cursor-review round passed its severity threshold — request for changes withdrawn; approval is left to cursor-approve."
AUTHOR_OFF_MESSAGE = "cursor-review auto-approve is not enabled for this PR's author (`approve_authors`) — earlier auto-approve verdict withdrawn."
HUMAN_REVIEW_MESSAGE = f"The PR was labelled `{HUMAN_REVIEW_LABEL}` — cursor-review auto-approve withdrawn."
SKIP_REVIEW_WITHDRAWN_MESSAGE = f"The PR was labelled `{SKIP_REVIEW_LABEL}` — cursor-review auto-approve withdrawn."


def dismiss(repo: str, pr_number, review_id, message: str = STALE_MESSAGE) -> None:
    gh(
        ["api", "-X", "PUT", f"repos/{repo}/pulls/{pr_number}/reviews/{review_id}/dismissals", "--input", "-"],
        {"message": message, "event": "DISMISS"},
    )


ANNOTATION_CAUSE_MAX = 500


def annotation_cause(error, fallback: str) -> str:
    """One single-line cause for a ``::warning::``/``::error::`` annotation.

    Workflow commands are line-oriented, and a `gh` failure carries its captured
    stderr — usually several lines (an HTTP status plus a docs URL). Interpolated
    raw, everything after the first newline falls out of the annotation into plain
    log output, and a continuation line beginning with ``::`` is re-parsed as a
    new workflow command — truncating the very diagnostic this emits. Collapse
    the whitespace. The type is named because ``str(RuntimeError())`` is empty.
    """
    if not error:
        return fallback
    # Escape `%` FIRST — the standard `escapeData` ordering. The runner
    # percent-decodes `%0A`/`%0D` when it RENDERS an annotation, so an encoded
    # sequence in captured stderr (common in URLs echoed by API errors) would
    # reintroduce the very line break collapsing just removed. Display-only:
    # command parsing is per-line and happens before decoding.
    text = f"{type(error).__name__}: {error}".replace("%", "%25")
    text = " ".join(text.split()).rstrip(":")
    # Bounded: `gh` captures stderr uncapped (a proxy's HTML error page is
    # kilobytes), and the failure lists join one cause per review id before
    # DISMISS_PERMISSION_HINT — which an over-long annotation would push out of
    # what the renderer shows.
    return text if len(text) <= ANNOTATION_CAUSE_MAX else text[:ANNOTATION_CAUSE_MAX - 1] + "…"


# --- carry-forward (BE-20585): an approval outlives a push that left the PR's
# own changes alone --------------------------------------------------------------
#
# On a stack, a change to a lower PR reaches the PRs above it as a re-merge or
# a rebase, and a partial stack merge retargets and rebases the rest. Each one
# moves the head or the base, so the approval above goes stale although the
# changes it approved are the same, and a full round re-reads them. With
# `--carry-forward true`, dismiss-stale compares what a round reviewed with
# what the PR changes now and, when they are identical, re-posts the approval
# on the live head before dismissing the stale one.
#
# What it trusts, and nothing else — no record the bot identity posted:
# * the approval: this identity's, marked, unedited, recording the commit it
#   approved — the same reading `_stale_approvals` takes — and this identity's
#   LATEST verdict on the PR. GitHub counts a reviewer's newest review, so an
#   approval carried past a newer request for changes (a later round's, or a
#   standing block) would overrule it;
# * the baseline, i.e. what a round actually diffed, from records this identity
#   signed and nobody else can write: the merge base the approval recorded
#   (MERGE_BASE_MARKER_RE), or — for an approval that was itself carried — the
#   commit and merge base it copied forward (CARRIED_MARKER_RE). Read from the
#   body's leading marker lines only. An approval that records neither (every
#   one posted before this, and any whose merge base could not be confirmed)
#   never carries. The merge base is recorded at approval time
#   (approval_merge_base) only when GitHub's compare API computes it and the
#   round's own sentinel names the same commit: the bot-posted sentinel can
#   veto a record, never supply one;
# * the compare API, read with the job's own token, which must also show that
#   baseline is an ancestor of the reviewed commit (`status` "ahead",
#   `behind_by` 0), file by file: name, previous name, status, and the patch
#   with each hunk header's line numbers dropped — but the heading after them
#   kept, and each later hunk's distance from the one before it — context
#   lines kept. Anything it cannot vouch for fails closed: 300+ files (the
#   API's cap), a file with no or an empty patch (binary, or too large) other
#   than a pure rename, an empty diff, a read error. The compare API reports
#   no file modes, so a mode flip riding on an otherwise identical file is not
#   seen;
# * the threshold the approval was granted under (`_Threshold:`, copied into
#   every carry): a caller that tightened `approve_max_severity` since gets a
#   round, not a carry, and an approval that records none is never carried.
# It compares the PR's own changes, not what they sit on: a base that lost
# code the PR relied on (a lower PR closed unmerged, the PR rebased onto the
# trunk) still carries.
# It posts only under `pull_request_target`, only for an author the approval
# lane admits and with a threshold set, only on an open, non-draft PR whose
# labels it read and found neither a veto nor the hand-off on, never as
# `github-actions[bot]` (any workflow's GITHUB_TOKEN posts as that login), and
# only while no approval by this identity already stands on the live head.
# After the POST it re-reads the PR and its reviews, and withdraws the new
# approval if the head, base, labels or state moved, the approval it carries
# was dismissed or edited, or a newer request for changes by this identity
# landed. A POST that failed ambiguously (a timeout, no review id) re-lists the
# reviews and withdraws any carried approval of the live head it may have
# landed anyway. A withdrawal that fails turns the job red.
#
# `--carry-forward-regenerated-globs` admits one difference: a checked-in
# generated file the PR rewrites shifts whenever the base regenerates it, so
# its patch differs though nothing hand-written did. That carries only when, on
# top of everything above, the set of (name, previous name, status) is the same,
# every file whose patch differs matches a glob, and everything the PR gained
# since the reviewed commit is a merge from the base (only_merges_from_base).
# Those files' content is not re-reviewed, so a glob may only name files a
# required CI check regenerates and verifies from code; this module cannot see
# whether one does.

COMPARE_FILE_CAP = 300
COMPARE_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@(.*)$")
# Identities whose reviews prove nothing: any workflow's GITHUB_TOKEN posts as it.
UNTRUSTED_POSTERS = ("github-actions[bot]",)
# The `approve_max_severity` an approval was granted under, as render_body (and
# render_carried_body, which copies it forward) writes it.
APPROVED_THRESHOLD_RE = re.compile(r"^_Threshold: `(" + "|".join(ALLOWED_THRESHOLDS) + r")` ", re.M)
CARRIED_MESSAGE = ("Carried forward to `{head}`: this PR's own changes are identical to the ones reviewed, so the "
                   "approval moved to the live head.")
CARRIED_REGENERATED_MESSAGE = ("Carried forward to `{head}`: this PR's own changes are identical to the ones reviewed "
                               "apart from regenerated artifacts, so the approval moved to the live head.")
# A path a regenerated glob may match. Its name lands in a signed review body,
# parsed back for its records, and in the log, so a name that could break a line
# or a code span (git allows both) is simply never a regenerated artifact.
REGENERATED_PATH_RE = re.compile(r"[A-Za-z0-9._/@+-]+")


def carried_message(head: str, regenerated=()) -> str:
    return (CARRIED_REGENERATED_MESSAGE if regenerated else CARRIED_MESSAGE).format(head=(head or "?")[:7])


def leading_markers(body) -> str:
    """The HTML-comment lines a review body opens with, where every marker this
    module writes sits. Read from here alone, a record cannot be supplied by text
    further down the body — a reason, a quoted path."""
    lines = []
    for line in _lf(body).split("\n"):
        if not (line.startswith("<!-- ") and line.endswith(" -->")):
            break
        lines.append(line)
    return "\n".join(lines)


def gh_read(args: list) -> str:
    """`gh` as the job's own token (``FALLBACK_TOKEN``) when the step provides one.

    The compare API needs `contents: read`, which the job token has and an
    approver token scoped to reviews may not. Without one, the ambient token."""
    token = os.environ.get("FALLBACK_TOKEN", "")
    if not token:
        return gh(args)
    saved = os.environ.get("GH_TOKEN")
    os.environ["GH_TOKEN"] = token
    try:
        return gh(args)
    finally:
        if saved is None:
            os.environ.pop("GH_TOKEN", None)
        else:
            os.environ["GH_TOKEN"] = saved


def compare(repo: str, base: str, head: str):
    """GitHub's three-dot compare of `head` against `base` (gh_read), or None."""
    try:
        data = json.loads(gh_read(["api", f"repos/{repo}/compare/{base}...{head}"]))
    except (RuntimeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def is_ancestor_compare(data) -> bool:
    """Whether a compare shows its base as an ancestor of its head: `status`
    "ahead" with `behind_by` 0 (an equal pair has nothing to compare)."""
    behind = data.get("behind_by") if isinstance(data, dict) else None
    return (isinstance(data, dict) and data.get("status") == "ahead"
            and isinstance(behind, int) and not isinstance(behind, bool) and behind == 0)


def own_changes(data):
    """The changes a compare lists (`head` over its merge base with `base`),
    normalized for comparison — or None when it cannot vouch for every file."""
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list) or not files or len(files) >= COMPARE_FILE_CAP:
        return None
    out = []
    for f in files:
        if not isinstance(f, dict) or not isinstance(f.get("filename"), str):
            return None
        status = f.get("status") if isinstance(f.get("status"), str) else ""
        previous = f.get("previous_filename") if isinstance(f.get("previous_filename"), str) else ""
        patch = f.get("patch")
        if not isinstance(patch, str) or not patch:
            # Binary, or a patch too large to return: nothing to compare. A pure
            # rename has no patch and nothing in it to differ.
            if status == "renamed" and f.get("changes") == 0:
                patch = ""
            else:
                return None
        out.append((f["filename"], previous, status, normalize_patch(patch)))
    return sorted(out)


def normalize_patch(patch: str) -> str:
    """`patch` with each hunk header's line numbers dropped — a moved base shifts
    them — but its heading (the enclosing function) kept, and each later hunk's
    distance from the one before it: the same lines changed at another spot
    with the same context are a different change."""
    lines, prev_end = [], None
    for line in patch.split("\n"):
        hunk = COMPARE_HUNK_RE.match(line)
        if not hunk:
            lines.append(line)
            continue
        start = int(hunk.group(1))
        length = 1 if hunk.group(2) is None else int(hunk.group(2))
        gap = "" if prev_end is None else str(start - prev_end)
        lines.append(f"@@ {gap} @@{hunk.group(3)}")
        prev_end = start + length
    return "\n".join(lines)


def glob_matches(glob: str, path: str) -> bool:
    """Whether `glob` matches a whole repo-relative path: `*` and `?` stop at a
    `/`, `**/` spans directories, `**` spans anything, the rest is literal.

    Not a regex: the PR author picks the path, and backtracking through a few
    `**` on a long one would outlast the job, leaving the stale approval standing.
    This walks the offsets the glob so far can reach, once per glob character."""
    at, i, end = {0}, 0, len(path)
    while i < len(glob) and at:
        if glob.startswith("**/", i):
            at |= {j + 1 for j in range(min(at), end) if path[j] == "/"}
            i += 3
        elif glob.startswith("**", i):
            at = set(range(min(at), end + 1))
            i += 2
        elif glob[i] == "*":
            for j in range(min(at), end):
                if j in at and path[j] != "/":
                    at.add(j + 1)
            i += 1
        else:
            at = {j + 1 for j in at if j < end and (path[j] != "/" if glob[i] == "?" else path[j] == glob[i])}
            i += 1
    return end in at


def matches_regenerated_glob(path: str, globs: list) -> bool:
    return bool(REGENERATED_PATH_RE.fullmatch(path)) and any(glob_matches(g, path) for g in globs)


def only_merges_from_base(live_read, reviewed: str) -> bool:
    """Whether everything the PR gained since `reviewed` is a merge from its base.

    `live_read` is the compare of the live base with the live head, whose commits
    are what the head has and the base does not: the merges, but not the commits
    they brought in. So a parent missing from that list is on the base, and what
    `reviewed` already held is what its parents reach inside the list. The rest
    must each be a merge with a parent on the base, and there must be some: a
    retarget added nothing, and `reviewed` missing from the list means the head
    no longer contains it. A list the API cut short proves none of this."""
    commits = live_read.get("commits") if isinstance(live_read, dict) else None
    if not isinstance(commits, list) or live_read.get("total_commits") != len(commits):
        return False
    parents = {}
    for c in commits:
        listed = c.get("parents") if isinstance(c, dict) else None
        if not isinstance(listed, list) or not all(isinstance(p, dict) for p in listed):
            return False
        parents[c.get("sha")] = [p.get("sha") for p in listed]
    if reviewed not in parents:
        return False
    held, walk = set(), [reviewed]
    while walk:
        sha = walk.pop()
        if sha in parents and sha not in held:
            held.add(sha)
            walk.extend(parents[sha])
    added = [sha for sha in parents if sha not in held]
    return bool(added) and all(len(parents[sha]) >= 2 and any(p not in parents for p in parents[sha])
                               for sha in added)


def regenerated_only(before: list, after: list, globs: list, live_read, reviewed: str):
    """(the files that differ, "") when `before` and `after` differ only in files
    `globs` name, on a push of nothing but merges from the base; else ([], why)."""
    if not globs:
        return [], ""
    if [change[:3] for change in before] != [change[:3] for change in after]:
        return [], "the set of changed files is different"
    differ = [a[0] for a, b in zip(before, after) if a != b]
    others = [name for name in differ if not matches_regenerated_glob(name, globs)]
    if others:
        return [], f"{len(others)} changed file(s) match no `carry_forward_regenerated_globs` entry"
    if not only_merges_from_base(live_read, reviewed):
        return [], f"the commits since `{reviewed[:7]}` are not provably all merges from the base"
    return differ, ""


def round_merge_base(reviews: list, poster_login: str, head: str) -> str:
    """The merge base the latest round on `head` says it diffed against, or "".

    The sentinel of the latest consolidated review `poster_login` left whose
    sentinel names `head` — never `github-actions[bot]`'s, never a body that
    reviewed nothing (NON_ROUND_BANNERS: the error review fences imported
    CLI/judge text at column 0, where a line can pass for a sentinel, and
    build-ledger.py refuses that shape for the same reason), and none at all
    when an edited review by `poster_login` is newer. Bot-posted, so only ever
    a cross-check on GitHub's own answer (approval_merge_base)."""
    poster = (poster_login or "").strip().lower()
    if not poster or poster in UNTRUSTED_POSTERS or not SHA_HEX_RE.fullmatch(head or ""):
        return ""
    marker = _load_post_review().CONSOLIDATED_MARKER
    latest, edited = None, []
    for r in reviews:
        if not isinstance(r, dict):
            continue
        if ((r.get("user") or {}).get("login") or "").lower() != poster:
            continue
        rid, body = _review_id(r), _lf(r.get("body"))
        if rid is None:
            continue
        # An edited body's sentinel says nothing, not even which commit it
        # reviewed — perhaps this one: it rules out every older round.
        if r.get("edited"):
            edited.append(rid)
            continue
        if not body.startswith(marker) or any(b in body for b in NON_ROUND_BANNERS):
            continue
        match = ROUND_SENTINEL_RE.search(body)
        try:
            payload = json.loads(match.group(1)) if match else None
        except (ValueError, RecursionError):
            payload = None
        if isinstance(payload, dict) and payload.get("head") == head and (latest is None or rid > latest[0]):
            latest = (rid, payload.get("merge_base"))
    # The LATEST round's record or none: an older round's says nothing about
    # what the newest one diffed.
    if latest is None or any(rid > latest[0] for rid in edited):
        return ""
    merge_base = latest[1]
    return merge_base if isinstance(merge_base, str) and SHA_HEX_RE.fullmatch(merge_base) else ""


def approval_merge_base(args, pr) -> str:
    """The merge base an approval of `args.commit_sha` records (BE-20585), or "".

    GitHub computes it — `compare/{live base sha}...{commit}`, its
    `merge_base_commit` — and the round's own sentinel must name the same
    commit (round_merge_base). Only then does this identity record it in the
    approval it signs, as the one baseline a later carry-forward compares
    against. Anything missing, unreadable or in disagreement records nothing:
    the approval is posted all the same, and simply never carries."""
    poster = (getattr(args, "poster_login", "") or "").strip()
    if not poster or poster.lower() in UNTRUSTED_POSTERS:
        return ""  # no round review can confirm one: not even worth a read
    try:
        merge_base, why = _approval_merge_base(args, pr, poster)
    except Exception as e:  # noqa: BLE001 — the record is optional; it must never cost the approval
        merge_base, why = "", f"it could not be read ({annotation_cause(e, 'unknown error')})"
    if merge_base:
        print(f"Auto-approve: this approval records merge base {merge_base[:7]}, which GitHub's compare API and "
              "the round's sentinel agree on.")
    else:
        print(f"Auto-approve: this approval records no merge base, so it will not carry forward: {why}.")
    return merge_base


def _approval_merge_base(args, pr, poster: str):
    head = (getattr(args, "commit_sha", "") or "").lower()
    base_sha = _str_field(pr, "base", "sha") if isinstance(pr, dict) else ""
    if not SHA_HEX_RE.fullmatch(head) or not SHA_HEX_RE.fullmatch(base_sha):
        return "", "the live base or head could not be read"
    recorded = round_merge_base(list_reviews(args.repo, args.pr_number), poster, head)
    if not recorded:
        return "", f"the latest round review by {poster} on {head[:7]} names none, or a newer one was edited"
    data = compare(args.repo, base_sha, head)
    commit = data.get("merge_base_commit") if isinstance(data, dict) else None
    computed = commit.get("sha") if isinstance(commit, dict) else None
    if not isinstance(computed, str) or not SHA_HEX_RE.fullmatch(computed):
        return "", "GitHub's compare API did not answer with one"
    if computed != recorded:
        return "", f"GitHub computes {computed[:7]} but the round's sentinel names {recorded[:7]}"
    return computed, ""


def carry_baseline(approval: dict):
    """(reviewed commit, merge base) for `approval`, read only from what this
    identity signed in its leading marker lines: the record of an approval that
    was itself carried, else the merge base the approval recorded with the
    commit it approved. None when it records neither, so it never carries."""
    markers = leading_markers(approval.get("body"))
    carried = CARRIED_MARKER_RE.search(markers)
    if carried:
        return carried.group(1), carried.group(2)
    approved, recorded = REVIEWED_SHA_RE.search(markers), MERGE_BASE_MARKER_RE.search(markers)
    if approved and recorded:
        return approved.group(1), recorded.group(1)
    return None


def latest_verdict(reviews: list, login: str):
    """`login`'s newest APPROVED or CHANGES_REQUESTED review — the one GitHub
    counts for that reviewer — or None."""
    login = (login or "").strip().lower()
    found = None
    for r in reviews:
        if not isinstance(r, dict) or r.get("state") not in ("APPROVED", "CHANGES_REQUESTED"):
            continue
        if not login or ((r.get("user") or {}).get("login") or "").lower() != login:
            continue
        rid = _review_id(r)
        if rid is not None and (found is None or rid > found[0]):
            found = (rid, r)
    return None if found is None else found[1]


def carry_forward_context(args, pr, handed_off):
    """(what a carry needs from the live PR, None) — or (None, why not) when this
    run must not carry; (None, "") when the switch is off. Head and base come
    from the live read itself: the event's head never stands in for it here."""
    if not _true(getattr(args, "carry_forward", "")):
        return None, ""
    login = (getattr(args, "approver_login", "") or "").strip()
    threshold = (getattr(args, "threshold", "") or "").strip()
    event = getattr(args, "event_name", "") or ""
    if event != "pull_request_target":
        return None, f"it approves only under `pull_request_target`, and this run is `{event or '?'}`"
    if not isinstance(pr, dict) or not live_labels_readable(pr):
        return None, "the live PR, or its labels, could not be read"
    if handed_off:
        return None, f"the PR carries `{handed_off}`"
    if pr.get("state") != "open" or pr.get("draft"):
        return None, "the PR is not open and ready for review"
    # Any workflow's GITHUB_TOKEN posts as `github-actions[bot]`, so an approval
    # under it — and what it records — could be anyone's.
    if not login or login.lower() in UNTRUSTED_POSTERS:
        return None, f"approvals by `{login or '?'}` cannot vouch for what a round approved"
    try:
        threshold = validate_threshold(threshold)
    except ValueError:
        return None, "auto-approve is off or misconfigured (`approve_max_severity`)"
    user = pr.get("user")
    author = (user.get("login") or "") if isinstance(user, dict) else ""
    if not author_opted_in(getattr(args, "approve_authors", ""), author):
        return None, "`approve_authors` does not list this PR's author"
    head, base = pr_head_base(pr)
    base_sha = _str_field(pr, "base", "sha")
    if not SHA_HEX_RE.fullmatch(head) or not base or not SHA_HEX_RE.fullmatch(base_sha):
        return None, "the live head or base could not be read"
    return {"head": head, "base": base, "base_sha": base_sha, "threshold": threshold}, ""


def carry_card_url(args) -> str:
    """The status card's URL for the carried approval's link, or "" (never fatal)."""
    try:
        card = _load_card()
        found = card.find_card(card.list_comments(args.repo, args.pr_number), args.approver_login)
        return safe_card_url((found or {}).get("html_url") or "")
    except Exception:  # noqa: BLE001 — a link is a convenience; it must never cost the approval
        return ""


def render_carried_body(card_url: str, head: str, base_ref: str, reviewed: str, merge_base: str, from_sha: str,
                        threshold: str, regenerated=()) -> str:
    """A marked approval of `head` carried forward from `from_sha`, whose own
    changes a round reviewed at `reviewed` (diffed from `merge_base`) and
    approved under `threshold` — the original's, never loosened by a chain.
    `regenerated` names the files allowed to differ, which no round re-read."""
    url = safe_card_url(card_url)
    lines = [
        APPROVE_MARKER,
        f"<!-- cursor-review-auto-approve:sha={head} -->",
        f"<!-- cursor-review-auto-approve-base:{base_ref.encode('utf-8').hex()} -->",
        f"<!-- cursor-review-auto-approve-carried:{reviewed}:{merge_base} -->",
        f"Approved, see the [cursor-approve card]({url})." if url else "Approved, see the cursor-approve card.",
        f"Carried forward from `{from_sha[:7]}`: only what this PR is based on changed; its own changes are "
        f"identical to the ones reviewed at `{reviewed[:7]}`.",
    ]
    if regenerated:
        lines[-1] = (f"Carried forward from `{from_sha[:7]}`: only merges from the base landed; this PR's own changes "
                     f"are identical to the ones reviewed at `{reviewed[:7]}`, apart from the artifacts below.")
        lines.append(f"Only regenerated artifacts differ: {regenerated_names(regenerated)}.")
    # Guarded as in render_body: this body is parsed back for its markers.
    if threshold in ALLOWED_THRESHOLDS:
        lines.append(f"\n_Threshold: `{threshold}` (set by this repo's `approve_max_severity`)._")
    return "\n".join(lines)


def regenerated_names(regenerated) -> str:
    return ", ".join(f"`{name}`" for name in regenerated)


def try_carry_forward(args, ctx: dict, approval):
    """Re-post `approval` on the live head when the PR's own changes are still the
    ones a round reviewed. (the new review, None) on success; (None, None) when
    nothing was carried; (None, failure) when an approval posted here moved, or
    an ambiguous POST may have landed one, and it could not be withdrawn again."""
    if not isinstance(approval, dict) or approval.get("state") != "APPROVED" or approval.get("edited"):
        return None, None
    body = _lf(approval.get("body"))
    approved = REVIEWED_SHA_RE.search(body)
    if APPROVE_MARKER not in body or not approved:
        return None, None
    from_sha = approved.group(1)
    # A round approves under the threshold of its day: once the caller tightens
    # it, an approval granted under the looser one must face a round again.
    granted = APPROVED_THRESHOLD_RE.search(body)
    current = ctx.get("threshold")
    if (not granted or current not in ALLOWED_THRESHOLDS
            or SEVERITY_ORDER.index(current) > SEVERITY_ORDER.index(granted.group(1))):
        emit(f"Auto-approve: not carrying the approval of `{from_sha[:7]}` forward — it was granted under "
             f"`approve_max_severity: {granted.group(1) if granted else '?'}`, looser than (or not provably as "
             f"strict as) the current `{current}`.")
        return None, None
    baseline = carry_baseline(approval)
    if baseline is None:
        emit(f"Auto-approve: not carrying the approval of `{from_sha[:7]}` forward — it records no merge base "
             "its round was confirmed to have diffed against.")
        return None, None
    reviewed, merge_base = baseline
    reviewed_read = compare(args.repo, merge_base, reviewed)
    if reviewed_read is not None and not is_ancestor_compare(reviewed_read):
        emit(f"Auto-approve: not carrying the approval of `{from_sha[:7]}` forward — the merge base it records, "
             f"`{merge_base[:7]}`, is not an ancestor of the reviewed commit `{reviewed[:7]}`.")
        return None, None
    before = own_changes(reviewed_read)
    live_read = compare(args.repo, ctx["base_sha"], ctx["head"])
    after = own_changes(live_read)
    if before is None or after is None:
        emit(f"Auto-approve: not carrying the approval of `{from_sha[:7]}` forward — the compare API could not "
             "vouch for every changed file (300+ files, a binary or oversized patch, or a read error).")
        return None, None
    regenerated = []
    if before != after:
        globs = (getattr(args, "carry_forward_regenerated_globs", "") or "").split()
        regenerated, why = regenerated_only(before, after, globs, live_read, reviewed)
        if not regenerated:
            emit(f"Auto-approve: not carrying the approval of `{from_sha[:7]}` forward — the PR's own changes differ "
                 f"from the ones reviewed at `{reviewed[:7]}`{f': {why}' if why else ''}.")
            return None, None
    new_body = render_carried_body(carry_card_url(args), ctx["head"], ctx["base"], reviewed, merge_base, from_sha,
                                   granted.group(1), regenerated)
    try:
        posted = json.loads(gh(
            ["api", "-X", "POST", f"repos/{args.repo}/pulls/{args.pr_number}/reviews", "--input", "-"],
            {"commit_id": ctx["head"], "event": APPROVE, "body": new_body},
        ))
        # As approve-external: the id is what a late move dismisses by, so a
        # `gh` that exits 0 without one is an ambiguous POST, not a success.
        if not isinstance(posted, dict) or posted.get("id") is None:
            raise ValueError(f"the review POST returned no review id ({type(posted).__name__})")
    except (RuntimeError, ValueError) as e:
        print(f"::warning::Could not carry the approval of `{from_sha[:7]}` forward, so it is dismissed instead: "
              f"{annotation_cause(e, 'unknown error')}")
        # Ambiguous, as decide's failed POST: a timeout, or a reply with no id,
        # may still have landed an approval that skipped the re-check below.
        return None, withdraw_unconfirmed_carries(args, ctx["head"], _review_id(approval))
    # The read → POST race approve-external closes: re-read after the write.
    # The reviews too: a round deciding in that window may have requested
    # changes, which this approval, being newer, would overrule.
    login = (args.approver_login or "").strip()
    try:
        pr_now = read_pr(args.repo, args.pr_number)
        head_now, base_now = pr_head_base(pr_now)
        still = (head_now == ctx["head"] and base_now == ctx["base"] and live_labels_readable(pr_now)
                 and not any(has_label(pr_now, label) for label in (*VETO_LABELS, HUMAN_REVIEW_LABEL))
                 and pr_now.get("state") == "open" and not pr_now.get("draft"))
        if still:
            stale_id = _review_id(approval)
            listed = list_reviews(args.repo, args.pr_number)
            # The approval it carries must still stand: one dismissed (by a
            # human, or a round withdrawing it without a block) in the read →
            # POST window is not to be resurrected on the live head.
            still = stale_id is not None and any(
                _review_id(r) == stale_id and r.get("state") == "APPROVED" and not r.get("edited")
                for r in listed) and not any(
                r.get("state") == "CHANGES_REQUESTED" and _review_id(r) is not None and _review_id(r) > stale_id
                and ((r.get("user") or {}).get("login") or "").lower() == login.lower()
                for r in listed)
    except (RuntimeError, ValueError):
        still = False
    if not still:
        try:
            dismiss(args.repo, args.pr_number, posted["id"], STALE_MESSAGE)
        except RuntimeError as e:
            cause = annotation_cause(e, "unknown error")
            print(f"::error::The PR changed while the carried-forward approval was being posted, and withdrawing "
                  f"it failed: {cause}. {DISMISS_PERMISSION_HINT}")
            return None, f"{posted['id']}: {cause}"
        emit("Auto-approve: the PR changed while the carried-forward approval was being posted — withdrawn again.")
        return None, None
    emit(f"Auto-approve: carried the approval of `{from_sha[:7]}` forward to `{ctx['head'][:7]}` — the PR's own "
         f"changes are identical to the ones reviewed at `{reviewed[:7]}`"
         + (f"; only regenerated artifacts differ: {regenerated_names(regenerated)}." if regenerated else "."))
    return {"id": posted["id"], "user": {"login": login}, "state": "APPROVED", "body": new_body, "edited": False,
            "commit_id": ctx["head"], "regenerated": regenerated}, None


def withdraw_unconfirmed_carries(args, head: str, stale_id):
    """After an ambiguous carry POST: dismiss this identity's carried approvals
    of `head` newer than the stale approval `stale_id`. None when none is left
    standing, else the failure (the job goes red)."""
    login = (args.approver_login or "").strip().lower()
    try:
        stray = []
        for r in list_reviews(args.repo, args.pr_number):
            rid, body = _review_id(r), _lf(r.get("body"))
            sha = REVIEWED_SHA_RE.search(body)
            if (r.get("state") == "APPROVED" and rid is not None and stale_id is not None and rid > stale_id
                    and ((r.get("user") or {}).get("login") or "").lower() == login
                    and CARRIED_MARKER_RE.search(body) and sha and sha.group(1) == head):
                stray.append(rid)
    except (RuntimeError, ValueError) as e:
        cause = annotation_cause(e, "unknown error")
        print(f"::error::Could not re-list reviews after an ambiguous carried-forward approval POST: {cause}.")
        return f"re-list after an ambiguous carry POST: {cause}"
    for rid in stray:
        try:
            dismiss(args.repo, args.pr_number, rid, STALE_MESSAGE)
        except RuntimeError as e:
            cause = annotation_cause(e, "unknown error")
            print(f"::error::A carried-forward approval landed despite a failed POST, and withdrawing it failed: "
                  f"{cause}. {DISMISS_PERMISSION_HINT}")
            return f"{rid}: {cause}"
    if stray:
        emit(f"Auto-approve: withdrew {len(stray)} carried-forward approval(s) an ambiguous POST had landed.")
    return None


def carry_stale_approval(args, pr, reviews: list, ids: list, handed_off):
    """({stale id: carried review}, [failure]) for this dismiss-stale run.

    Only this identity's latest verdict is carried, and only when it is one of
    the stale approvals: a newer request for changes (a later round's, or a
    standing block) must not be overruled by an older approval, and one
    approval on the live head is enough — every stale one is dismissed by the
    caller either way. Nothing is tried while an approval by this identity
    already stands on the head and base."""
    if not ids:
        return {}, []
    ctx, why_not = carry_forward_context(args, pr, handed_off)
    if ctx is None:
        if why_not:
            emit(f"Auto-approve: not carrying a stale approval forward — {why_not}.")
        return {}, []
    if any(rid not in ids for rid in own_approvals(reviews, args.approver_login)):
        return {}, []
    latest = latest_verdict(reviews, args.approver_login)
    if latest is None or latest.get("id") not in ids:
        newer = "a request for changes" if (latest or {}).get("state") == "CHANGES_REQUESTED" else "a review"
        emit(f"Auto-approve: not carrying a stale approval forward — {newer} by {args.approver_login} is newer "
             "than it.")
        return {}, []
    new, failure = try_carry_forward(args, ctx, latest)
    if failure:
        return {}, [failure]
    return ({latest["id"]: new} if new is not None else {}), []


def carried_approval_stands(reviews: list, login: str, head: str, base, reviewed: str) -> bool:
    """Whether `login` has a standing, unedited approval of `head` (recorded
    against `base`, when known) carried forward from the round that reviewed
    `reviewed`."""
    for r in reviews:
        if not isinstance(r, dict) or r.get("state") != "APPROVED" or r.get("edited"):
            continue
        if ((r.get("user") or {}).get("login") or "").lower() != (login or "").lower():
            continue
        body = _lf(r.get("body"))
        sha, carried = REVIEWED_SHA_RE.search(body), CARRIED_MARKER_RE.search(body)
        if APPROVE_MARKER not in body or not sha or not carried:
            continue
        recorded = recorded_base(body)
        if sha.group(1) == head and carried.group(1) == reviewed and (base is None or recorded == base):
            return True
    return False


def cmd_dismiss_stale(args) -> int:
    # On a retarget the head is unchanged, so an approval pinned to it is
    # exactly as stale as an off-head one: select every marked approval. That
    # covers approvals posted before the base was recorded; recorded ones are
    # caught by the live-base comparison on ANY event, retarget or not.
    message = BASE_CHANGED_MESSAGE if args.all_approvals else STALE_MESSAGE
    # The LIVE head and base, not the event's. The caller's
    # `github.event.pull_request.head.sha` is the head at event-delivery time, so
    # a queued or REDELIVERED `synchronize` for an older push would otherwise
    # dismiss an approval that is valid for the head as it stands now, and do it
    # silently: a wrong-but-successful dismissal exits green, so nothing reports
    # the loss. `cmd_decide` reads the PR for this same reason.
    #
    # A failed or shapeless read falls back to the event's head (`--head-sha`),
    # the older comparison, rather than skip the scan this job exists to perform;
    # the base check is skipped for that run (no live base to compare), and the
    # next event redoes it from live state. The `or` matters as much as the
    # `except`: an empty string is not None, so it would match no recorded SHA
    # and dismiss every marked approval on the PR.
    #
    # Both degradations below are ANNOUNCED. They are the paths on which this job
    # can still withdraw an approval that is valid for the PR's live state, and it
    # exits green when it does, so a reader of a green run has no other way to
    # learn that the comparison was not against the real head and base.
    try:
        pr = read_pr(args.repo, args.pr_number)
        live_head, live_base = pr_head_base(pr)
    except (RuntimeError, ValueError) as e:
        live_head, live_base, read_error = "", None, e
    else:
        read_error = None
    # A veto label withdraws EVERY marked approval, wherever pinned (the
    # `--all-approvals` selection): the gate runs no round on a vetoed PR, so an
    # approval standing when the label lands would otherwise keep satisfying
    # branch protection until the next push. A failed read checks nothing — the
    # head/base pass below still runs and the next event redoes this. So does a
    # malformed `labels`: this job runs on every event, so neither goes red, and
    # neither mass-withdraws on a payload it cannot read.
    vetoed = None
    human_review = False
    if read_error is None:
        if live_labels_readable(pr):
            vetoed = next((label for label in VETO_LABELS if has_label(pr, label)), None)
            human_review = has_label(pr, HUMAN_REVIEW_LABEL)
        else:
            print(f"::warning::The live labels of {args.repo}#{args.pr_number} are not a list of named labels — "
                  f"could not check for {', '.join(f'`{label}`' for label in VETO_LABELS)} this run; judging "
                  "staleness by head and base only. The next event redoes the check.")
    # So does `needs-human-review`: an approval must not outlive the hand-off
    # (cmd_decide), and withdrawing the block below would otherwise let an
    # older on-head approval count again.
    handed_off = vetoed or (HUMAN_REVIEW_LABEL if human_review else None)
    withdraw_all = args.all_approvals or handed_off is not None
    why_all = f"the PR carries `{handed_off}`" if handed_off else "--all-approvals is set"
    # An empty base is not None either: it would match no recorded base and
    # dismiss every marked approval. No base → skip the base check, as below,
    # where the skip is also ANNOUNCED.
    live_base = live_base or None
    # Every branch below states the consequence for the mode it is actually in:
    # `--all-approvals` ignores the head and withdraws everything (see `head`
    # below), so the non-retarget wording — a named SHA, a skipped base check, a
    # wrongly withdrawn head-valid approval — is false on exactly that path, and
    # a reader investigating a mass withdrawal is the one it would misdirect.
    if not live_head:
        cause = annotation_cause(read_error, "no head in the response")
        # A read that SUCCEEDED but carried no head may still carry a usable base;
        # keep it, so an off-base approval is still withdrawn. Only a failed read
        # leaves nothing to compare the base against.
        # Only a full SHA can stand in: the recorded marker is always lowercase
        # 40-hex, so an abbreviated SHA or a ref name would match none of them
        # and withdraw every marked approval — the same reason "" is refused.
        live_head = args.head_sha.lower() if re.fullmatch(r"[0-9a-fA-F]{40}", args.head_sha or "") else ""
        if read_error is not None:
            live_base = None
        if not live_head and not withdraw_all:
            # A retarget or a veto needs no head to do its job, so neither is blocked
            # by the absence of one; every other mode compares against it and cannot run.
            fallback = (f"the event's head {args.head_sha!r} is not a full commit SHA to fall back to"
                        if args.head_sha else "there is no event head to fall back to")
            print(f"::error::Could not read the PR head to dismiss stale auto-approvals ({cause}), and {fallback}.")
            return 1
        print(f"::warning::Could not read the live PR head of {args.repo}#{args.pr_number} ({cause}) — "
              + (f"withdrawing every marked approval regardless of head, because {why_all}. The "
                 "base check is moot when they are all withdrawn anyway."
                 if withdraw_all else
                 f"judging staleness against the event's head {live_head!r}, "
                 + ("with the base check against the live base" if live_base else "without the base check")
                 + ", for this run. A queued or redelivered event can therefore withdraw an approval that is "
                 "valid for the head as it stands now."))
    elif not live_base:
        # The same guard as the head, on the other axis. An empty live base is NOT
        # None, and `_stale_approvals` treats "" as a real base that no recorded
        # base equals — so letting it through withdraws every approval that
        # recorded one, green and unannounced. Skip the base check instead, and say
        # what skipping it costs rather than implying the run was complete.
        live_base = None
        print(f"::warning::Read the live head of {args.repo}#{args.pr_number} but no base ref — "
              + (f"withdrawing every marked approval, because {why_all}; the base check is moot when they are "
                 "all withdrawn anyway."
                 if withdraw_all else
                 "comparing on head alone for this run. An approval recorded against a DIFFERENT base "
                 "therefore SURVIVES this run and keeps counting; the next event redoes the base check from "
                 "live state."))
    try:
        reviews = list_reviews(args.repo, args.pr_number)
    except (RuntimeError, ValueError) as e:
        print(f"::error::Could not list reviews to dismiss stale auto-approvals: {annotation_cause(e, 'unknown error')}")
        return 1
    head = None if withdraw_all else live_head
    if handed_off:
        # Takes precedence over the retarget wording: the label is why every
        # approval goes, whether or not the base also moved.
        message = SKIP_REVIEW_WITHDRAWN_MESSAGE if vetoed else HUMAN_REVIEW_MESSAGE
        emit(f"Auto-approve: the PR carries `{handed_off}` — withdrawing every marked approval by "
             f"{args.approver_login or '(approver unavailable)'}.")
    ids = stale_reviews_to_dismiss(reviews, args.approver_login, head, live_base)
    others = unactionable_stale_approvals(reviews, args.approver_login, head, live_base)
    failed = []
    withdrawn = set()
    # BE-20585: offer carry-forward the stale approvals before any is
    # dismissed. At most one is re-posted on the live head (this identity's
    # latest verdict, when it is one of them); every stale one is still
    # dismissed below, as before.
    carried, carry_failed = carry_stale_approval(args, pr if read_error is None else None, reviews, ids,
                                                 handed_off)
    for rid in ids:
        try:
            dismiss(args.repo, args.pr_number, rid, (carried_message(live_head, carried[rid].get("regenerated"))
                                                if rid in carried else message))
        except RuntimeError as e:
            # Collapsed per id: these are joined into an ::error:: annotation, and
            # each carries `gh`'s multi-line stderr.
            failed.append(f"{rid}: {annotation_cause(e, 'unknown error')}")
        else:
            withdrawn.add(rid)
    emit(f"Auto-approve: dismissed {len(ids) - len(failed)}/{len(ids)} stale review(s) by {args.approver_login or '(approver unavailable)'}.")
    if others:
        # Red, not clean: a stale approval this identity cannot touch still counts.
        print(f"::error::{len(others)} stale auto-approval(s) by another identity ({', '.join(others)}) — this run "
              f"cannot dismiss them (the approver changed, or its secrets are not available to this run, e.g. a "
              f"Dependabot PR). Dismiss them by hand, or re-run with the approver's secrets.")
    if failed:
        # Red, not a warning: a stale approval that stays valid is the exact
        # failure this job exists to prevent.
        print(f"::error::Could not dismiss {len(failed)} stale auto-approve review(s) ({'; '.join(failed)}). {DISMISS_PERMISSION_HINT}")
    approval_stands = (any(rid not in withdrawn for rid in own_approvals(reviews, args.approver_login))
                       or bool(carried))
    blocks_failed = withdraw_handed_off_blocks(args, reviews, vetoed, human_review, approval_stands)
    # Only once every stale approval is actually withdrawn: a card that says
    # "withdrawn" over an approval still counting (and a round scheduled on
    # top of it) is worse than the old "Approved" card the red run reports.
    # A carried approval joins the reviews it reads, so the card keeps its
    # approval (and schedules no round) when one stands on the live head.
    if read_error is None and SHA_HEX_RE.fullmatch(live_head or "") and not failed and not others \
            and not carry_failed:
        try:
            mark_card_stale(args, pr, reviews + list(carried.values()), live_head, live_base, vetoed, human_review,
                            withdrawn)
        except Exception as e:  # noqa: BLE001 — the card is a report; never fail the dismissal for it
            print(f"::warning::Could not mark the cursor-approve card stale: {annotation_cause(e, 'unknown error')}")
    return 1 if failed or others or blocks_failed or carry_failed else 0


# --- the card after a dismissal, and the round it can start (BE-20262) -------
#
# A push that dismisses the approver's approval leaves the card saying
# "Approved" for a commit GitHub no longer counts, and on a label-only caller
# nothing starts the next round. `mark_card_stale` (end of dismiss-stale)
# rewrites the card; with `auto_rereview_after_dismissal` it also asks the
# workflow's `auto-rereview` job to relabel, after a debounce, via
# `cmd_auto_rereview`.

SHA_HEX_RE = re.compile(r"[0-9a-f]{40}")
# The approval lines render_body and render_external_body write. A DISMISSED
# review has lost its APPROVED state, and a dismissed standing REQUEST_CHANGES
# carries the same markers, so this is how the two are told apart (a test pins
# both renderers to it).
APPROVAL_BODY_LINES = ("\n✅ Approved: ", "\nApproved, see the ")


def author_opted_in(approve_authors, author) -> bool:
    """The gate's `approve_authors` rule (its `author` step), for the dismiss job,
    which does not wait on `gate`: empty is everyone, `@` and case ignored, and
    a list naming nobody (or no author to check) admits no one."""
    words = [w.lstrip("@").lower() for w in str(approve_authors or "").replace(",", " ").split()]
    if not str(approve_authors or "").strip():
        return True
    return bool(author) and str(author).lower() in [w for w in words if w]


def approval_of(reviews: list, login: str, sha: str):
    """This identity's latest marked approval of `sha`, dismissed or not, or None."""
    found = None
    for r in reviews:
        if ((r.get("user") or {}).get("login") or "").lower() != (login or "").lower():
            continue
        body = _lf(r.get("body"))
        match = REVIEWED_SHA_RE.search(body)
        if APPROVE_MARKER not in body or not match or match.group(1) != sha:
            continue
        if r.get("state") == "APPROVED" or (r.get("state") == "DISMISSED"
                                            and any(line in body for line in APPROVAL_BODY_LINES)):
            found = r
    return found


def rounds_so_far(args, reviews: list, timeline=None):
    """The delivered rounds round-cap counts (since `needs-human-review` last
    came off), or None when they cannot be read."""
    try:
        if timeline is None:
            timeline = _paginate(f"repos/{args.repo}/issues/{args.pr_number}/timeline?per_page=100")
        since = last_unlabeled_at(timeline, HUMAN_REVIEW_LABEL)
        return len(round_reviews(reviews, args.poster_login, since, _load_post_review().CONSOLIDATED_MARKER,
                                 _max_rounds(args)))
    except (RuntimeError, ValueError) as e:
        print(f"::warning::Could not count this PR's review rounds: {annotation_cause(e, 'unknown error')}")
        return None


def head_already_reviewed(reviews: list, sha: str) -> bool:
    """Whether `sha` carries a consolidated review the gate's `dup` step would
    skip a relabel for (Bot-posted, not dismissed, on that commit) — a head
    that moved back to an earlier reviewed commit. A relabel there starts a
    run that no-ops, so no round is promised or started for it."""
    marker = _load_post_review().CONSOLIDATED_MARKER
    return any(isinstance(r, dict) and r.get("commit_id") == sha and r.get("state") != "DISMISSED"
               and ((r.get("user") or {}).get("login") or "").endswith("[bot]")
               and (r.get("body") or "").startswith(marker)
               for r in reviews)


def _max_rounds(args) -> int:
    try:
        return max(parse_max_rounds(getattr(args, "max_rounds", "") or "0"), 0)
    except ValueError:
        return 0


def _true(value) -> bool:
    return str(value or "").strip().lower() == "true"


def mark_card_stale(args, pr: dict, reviews: list, live_head: str, live_base, vetoed, human_review: bool,
                    withdrawn=()) -> None:
    """Rewrite a card whose approved commit stopped counting, and decide
    whether the workflow re-runs the round itself (`auto_rereview` output).

    Only for a PR in the approval lane — `approve_max_severity` set and the
    author passes `approve_authors` — and only for the card the approver
    wrote. The card qualifies when it says `pass` for a commit this identity
    actually approved (dismissed or not: the ruleset may have withdrawn it
    first) and that commit is no longer the head, or the base moved under it,
    or that approval no longer counts on the head it names (this run withdrew
    it — a veto, `needs-human-review`, `--all-approvals` — or it was already
    dismissed); or when it is already the stale card for an older head. A `pass` card
    without such an approval is a round in progress (the pending and start
    cards), which is left alone.

    Written only when it changes, since this job runs on every PR event.
    """
    set_output("auto_rereview", "false")
    why = None
    login = (args.approver_login or "").strip()
    if not login or not (getattr(args, "threshold", None) or "").strip():
        return
    author = ((pr.get("user") or {}).get("login") or "") if isinstance(pr.get("user"), dict) else ""
    if not author_opted_in(getattr(args, "approve_authors", ""), author):
        return
    card = _load_card()
    found = card.find_card(card.list_comments(args.repo, args.pr_number), login)
    if found is None:
        return
    body = _lf(found.get("body"))
    approved, stale_for = card.reviewed_sha(body), card.stale_head(body)
    if not approved:
        return
    if card.panel_blocked(body):
        schedule_panel_rereview(args, pr, reviews, live_head, vetoed, human_review, found, body, approved)
        return
    standing = [r for r in reviews if isinstance(r, dict) and r.get("id") not in withdrawn]
    if not stale_for and carried_approval_stands(standing, login, live_head, live_base, approved):
        # BE-20585: the approval moved to the live head with the PR's own
        # changes unchanged, so the card's approval of the commit the round
        # reviewed still counts, and no round is wanted. (Not when this run
        # withdrew that carried approval too — a veto, the hand-off.)
        return
    if not stale_for:
        approval = approval_of(reviews, login, approved) if card.card_state(body) == CARD_PASS else None
        if approval is None:
            return
        base = recorded_base(approval.get("body") or "")
        base_moved = live_base is not None and base is not None and base != live_base
        counts = approval.get("state") == "APPROVED" and approval.get("id") not in withdrawn
        if approved == live_head and not base_moved:
            if counts:
                return
            # Same head, same base: say why it went, not "the base changed".
            why = ("" if vetoed else f"the PR carries `{HUMAN_REVIEW_LABEL}`" if human_review
                   else "it was dismissed")
    elif stale_for == live_head and live_head in card.rereview_heads(body) and not (vetoed or human_review):
        # The round started for this head owns the card now; a rewrite here
        # would replace "started automatically" with a by-hand relabel. A veto
        # or the hand-off still rewrites it: no round is coming after either.
        return
    # A stale card already written for the live head keeps its reason: one
    # written when the base moved names the approved commit as its head.
    head_moved = (stale_for if stale_for == live_head else live_head) != approved
    if head_moved and head_already_reviewed(reviews, live_head):
        # Back on a commit that already had its round: a relabel is deduped
        # away, so this is the same-head card (push, then relabel).
        head_moved = False
        why = f"the head moved to `{live_head[:7]}`, which already had a review round"
    max_rounds = _max_rounds(args)
    rounds = rounds_so_far(args, reviews) if max_rounds else 0
    capped = human_review or (rounds is not None and max_rounds > 0 and rounds >= max_rounds)
    label = getattr(args, "review_label", "") or ""
    auto = (head_moved and not capped and not vetoed and rounds is not None
            and _true(getattr(args, "auto_rereview", "")) and _true(getattr(args, "can_relabel", ""))
            and not _true(getattr(args, "run_without_label", "")) and not pr.get("draft")
            and live_head not in card.rereview_heads(body))
    # `approve_only_on_push`: a card past a passing panel is re-checked by the
    # axes alone, which the `approve-only` job decides for itself after this.
    # Only the sentence differs: `auto` still asks for the round, and the
    # workflow skips that relabel when `approve-only` takes the push.
    recheck = (head_moved and not capped and not vetoed and _true(getattr(args, "approve_only", ""))
               and card.in_axes_lane(body) and card.card_round(body).isdigit()
               and not _true(getattr(args, "run_without_label", "")) and not pr.get("draft"))
    if recheck:
        next_text = card.next_recheck_text(label, getattr(args, "approve_only_delay_minutes", 0))
    elif auto:
        next_text = card.next_auto_rereview_text(label, getattr(args, "auto_rereview_delay_minutes", 0))
    elif head_moved and _true(getattr(args, "run_without_label", "")):
        next_text = f"This push starts a new round by itself; if none starts, {card.relabel(label)}."
    elif head_moved:
        next_text = card.next_relabel_text(label)
    else:
        next_text = card.next_push_text(label)
    # At the cap without the label, nothing has handed the PR off (round-cap
    # does not run on a label-gated push), so the card cannot say it did.
    capped_text = None if human_review else card.next_capped_unlabelled_text()
    new = card.render_dismissed(body, approved, live_head, getattr(args, "max_rounds", ""), capped, next_text,
                                "", same_head=not head_moved, vetoed=bool(vetoed), why=why, capped_text=capped_text)
    new = card.with_rereview_history(card.with_axes_history(new, body), body)
    if new.strip() != body.strip():
        try:
            card.upsert(args.repo, args.pr_number, login, new, card=found)
        except (RuntimeError, ValueError) as e:
            # Nothing announced the round, so nothing starts one either.
            print(f"::warning::Could not mark the cursor-approve card stale: {annotation_cause(e, 'unknown error')}")
            return
        emit(f"Auto-approve: the card's approval of `{approved[:7]}` no longer counts (head `{live_head[:7]}`) — "
             "card marked stale.")
    if auto:
        set_output("auto_rereview", "true")
        set_output("rereview_head", live_head)


def schedule_panel_rereview(args, pr: dict, reviews: list, live_head: str, vetoed, human_review: bool,
                            found: dict, body: str, reviewed: str) -> None:
    """A push on a round whose PANEL blocked: schedule the full round itself.

    Only with `approve_only_on_push` AND `auto_rereview_after_dismissal` on,
    and only for the card cursor-review's own decide wrote for a round it
    requested changes on (card.PANEL_BLOCKED_MARKER — never an untrusted or
    capped round, never a card the axes wrote, which `approve-only` handles).
    Everything `mark_card_stale`'s own scheduling requires holds here too: the
    head moved off the reviewed commit and has no round of its own yet, no
    automatic round ran for it, the PR is not a draft and carries neither veto
    nor hand-off, the caller is label-gated and can relabel, and the round
    count is readable and under `max_rounds`. Anything else leaves the card's
    "fix, resolve, relabel" as it is — today's behaviour. Then the same
    `auto-rereview` job relabels after the debounce, re-reading it all.
    """
    card = _load_card()
    login = (args.approver_login or "").strip()
    if not (_true(getattr(args, "approve_only", "")) and _true(getattr(args, "auto_rereview", ""))):
        return
    if (not SHA_HEX_RE.fullmatch(live_head or "") or live_head == reviewed or vetoed or human_review
            or pr.get("draft") or not _true(getattr(args, "can_relabel", ""))
            or _true(getattr(args, "run_without_label", ""))):
        return
    if live_head in card.rereview_heads(body) or head_already_reviewed(reviews, live_head):
        return
    max_rounds = _max_rounds(args)
    rounds = rounds_so_far(args, reviews) if max_rounds else 0
    if rounds is None or (max_rounds and rounds >= max_rounds):
        return
    label = getattr(args, "review_label", "") or ""
    new = card.render_panel_blocked_stale(
        body, live_head, card.next_panel_rereview_text(label, getattr(args, "auto_rereview_delay_minutes", 0)))
    if card.stale_head(body) != live_head and new.strip() != body.strip():
        try:
            card.upsert(args.repo, args.pr_number, login, new, card=found)
        except (RuntimeError, ValueError) as e:
            # Nothing announced the round, so nothing starts one either.
            print(f"::warning::Could not mark the cursor-approve card for a new round: "
                  f"{annotation_cause(e, 'unknown error')}")
            return
        emit(f"Auto-approve: the panel blocked `{reviewed[:7]}` and the head moved to `{live_head[:7]}` — "
             "a full round is scheduled.")
    set_output("auto_rereview", "true")
    set_output("rereview_head", live_head)


def relabel_review_label(repo: str, pr_number, label: str):
    """Remove and re-add `label`, which starts a round. None, or the error text.

    The DELETE tolerates a 404 — the label is already off (a run_without_label
    caller, or a human removed it) and the POST alone starts the round. The
    POST is tried twice, since a failed one after a successful DELETE leaves
    the trigger label stripped.
    """
    url = f"repos/{repo}/issues/{pr_number}/labels"
    try:
        gh(["api", "-X", "DELETE", f"{url}/{urllib.parse.quote(label, safe='')}"])
    except (RuntimeError, ValueError) as e:
        if "404" not in str(e):
            return (f"removing `{label}` failed ({annotation_cause(e, 'unknown error')}). "
                    f"Re-run it by hand: remove and re-add `{label}`.")
    err = None
    for _ in range(2):
        try:
            gh(["api", "-X", "POST", url, "--input", "-"], {"labels": [label]})
            return None
        except (RuntimeError, ValueError) as e:
            err = e
    return (f"re-adding `{label}` failed ({annotation_cause(err, 'unknown error')}), so the PR may now be "
            f"WITHOUT the label. Add `{label}` back by hand to start the round.")


def labeled_after(timeline: list, label: str, since) -> bool:
    """Whether `label` was applied at or after `since` — a round someone (a
    human, the fleet, auto-retry) already started. Timestamps are whole
    seconds, hence `>=`; an event with no readable time counts."""
    return any(isinstance(e, dict) and e.get("event") == "labeled"
               and ((e.get("label") or {}).get("name") or "").lower() == label.lower()
               and (not isinstance(e.get("created_at"), str) or e["created_at"] >= since)
               for e in timeline)


def cmd_auto_rereview(args) -> int:
    """The `auto-rereview` job: start the round a dismissal scheduled, if it is
    still wanted after the wait.

    Everything is re-read live, and anything unreadable skips (the card already
    says to re-run by hand if no round starts): the head must still be the one
    the dismissal saw — a newer push owns its own debounce — the PR open, not a
    draft, carrying neither veto label, and under `max_rounds`. The card must
    still be the stale card for that head (a round that decided since rewrote
    it), must not record an automatic round for it already, the head must not
    already carry a round (the `dup` step would no-op it), and the review label
    must not have been applied since the approval the card reports (a round in
    flight). That cutoff is the approval, not the card's write: the card lands
    a dismiss job after the push, so a relabel right after the push would
    predate it. A label applied for an intermediate head also counts, which
    skips rather than risk cancelling a round for this one. The record goes on
    the card BEFORE the relabel; the job's concurrency group (PR + head)
    serialises waiters, so a second one reads that record and never starts a
    second round for this head.
    """
    head = (args.head_sha or "").strip().lower()
    label = (args.review_label or "").strip() or DEFAULT_REVIEW_LABEL

    def skip(why: str) -> int:
        emit(f"⏭️ **Auto-approve: not starting a round after the dismissal** — {why}.")
        return 0

    if not SHA_HEX_RE.fullmatch(head):
        return skip("no head to re-review")
    try:
        pr = read_pr(args.repo, args.pr_number)
        timeline = _paginate(f"repos/{args.repo}/issues/{args.pr_number}/timeline?per_page=100")
        reviews = list_reviews(args.repo, args.pr_number)
    except (RuntimeError, ValueError) as e:
        return skip(f"the PR could not be read ({annotation_cause(e, 'unknown error')})")
    live_head, _ = pr_head_base(pr)
    if (pr.get("state") or "") != "open":
        return skip("the PR is no longer open")
    if pr.get("draft"):
        return skip("the PR is a draft")
    if live_head.lower() != head:
        return skip(f"the head moved on to `{live_head[:7]}`; that push schedules its own round")
    if not live_labels_readable(pr):
        return skip("its labels could not be read")
    for name in (*VETO_LABELS, HUMAN_REVIEW_LABEL):
        if has_label(pr, name):
            return skip(f"the PR carries `{name}`")
    max_rounds = _max_rounds(args)
    if max_rounds:
        rounds = rounds_so_far(args, reviews, timeline)
        if rounds is None or rounds >= max_rounds:
            return skip("the round count is unreadable" if rounds is None else f"it is at the round cap ({rounds}/{max_rounds})")
    card = _load_card()
    try:
        found = card.find_card(card.list_comments(args.repo, args.pr_number), args.approver_login)
    except (RuntimeError, ValueError) as e:
        return skip(f"the card could not be read ({annotation_cause(e, 'unknown error')})")
    body = _lf((found or {}).get("body"))
    if found is None or card.stale_head(body) != head:
        return skip("the card is no longer the stale card for this head (a round has run since)")
    if head in card.rereview_heads(body):
        return skip("a round was already started automatically for this head")
    if head_already_reviewed(reviews, head):
        return skip("this head already had a review round, so a relabel would be skipped as a duplicate")
    approval = approval_of(reviews, args.approver_login, card.reviewed_sha(body) or "")
    since = (approval or {}).get("submitted_at")
    if approval is None and card.panel_blocked(body):
        # A panel-blocked round approved nothing: its decision is the
        # approver's request for changes (`schedule_panel_rereview`).
        since = _last_decision_at(reviews, args.approver_login)
    if not isinstance(since, str) or not since:
        return skip("the approval the card reports could not be read, so a round in flight cannot be ruled out")
    if labeled_after(timeline, label, since):
        return skip(f"`{label}` was applied since the approval, so a round is already under way")
    try:
        recorded = card.mark_auto_rereview(body, head)
        written = card.upsert(args.repo, args.pr_number, args.approver_login, recorded, card=found)
    except (RuntimeError, ValueError) as e:
        return skip(f"the card could not record it ({annotation_cause(e, 'unknown error')}), and without that "
                    "record nothing stops a second automatic round for this head")
    err = relabel_review_label(args.repo, args.pr_number, label)
    if err:
        print(f"::error::Could not start the round automatically: {err}")
        # The card said the round started; say it did not. The record stays,
        # so this head is still never relabelled twice automatically.
        try:
            card.upsert(args.repo, args.pr_number, args.approver_login,
                        card.mark_auto_rereview_failed(recorded, head, label), card=written)
        except (RuntimeError, ValueError) as e:
            print(f"::warning::Could not correct the card after the failed relabel: "
                  f"{annotation_cause(e, 'unknown error')}")
        return 1
    emit(f"🔁 **Auto-approve: started a round for `{head[:7]}`** — `{label}` was removed and re-added.")
    return 0


# --- approve-only: the axes alone on a push past a passing panel -------------
#
# `approve_only_on_push`. After a round whose panel passed, the panel's job is
# done: what is left to decide on a later push is what the axes decide. So a
# push re-runs only the axes, on the new head — by setting cursor-review's
# `approve_gate` output to `pass` without a panel, so the caller's EXISTING
# approve-start → axis-* → decide jobs run against the pushed commit — and
# never consumes `max_rounds` (no consolidated review is posted). Relabelling
# still runs a full round. Two stages, either side of the debounce:
#
#   check  — before the wait. Is this push eligible at all? Writes the
#            `eligible` output (which also stands down `auto-rereview`'s full
#            round) and, when it is, announces the re-check on the card.
#   start  — after the wait. Everything re-read live; records the head on the
#            card's re-check sentinel (the record that stops a second re-check
#            of the same head) and writes `go` and `round`.
#
# Eligibility is read only from the approver identity's own card (LANE_MARKER:
# the last panel round passed and its axes ran) — trusted only while its edit
# history names no other editor (card_foreign_editors) — and the live PR,
# never from PR content. Anything unreadable is "not eligible", which leaves today's
# behaviour: the card asks for a relabel, or `auto-rereview` starts a round.

APPROVE_ONLY_STAGES = ("check", "start")

CARD_EDITS_QUERY = """
query($id: ID!, $cursor: String) {
  node(id: $id) {
    ... on IssueComment {
      userContentEdits(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes { editor { __typename login } }
      }
    }
  }
}
"""


def card_foreign_editors(comment: dict, login: str) -> list:
    """Every login other than `login` that ever edited the card comment.

    LANE_MARKER and the re-check record are read from the card, and
    `find_card` proves only who CREATED it: anyone with write access — any
    same-repo PR author — can edit it, and a later rewrite by `login` carries
    a planted marker through (`render_dismissed`). The edit history is the one
    record of the card those authors cannot write, so a card anyone else ever
    touched is out of the lane for good. Raises on an unreadable history.
    """
    node_id = (comment or {}).get("node_id")
    if not isinstance(node_id, str) or not node_id:
        raise ValueError("the card has no node id, so its edit history cannot be read")
    own = (login or "").strip().lower().removesuffix("[bot]")
    others, cursor = set(), ""
    for _page in range(50):
        variables = {"id": node_id}
        if cursor:
            variables["cursor"] = cursor
        node = (_graphql(CARD_EDITS_QUERY, **variables).get("data") or {}).get("node")
        edits = node.get("userContentEdits") if isinstance(node, dict) else None
        if not isinstance(edits, dict) or not isinstance(edits.get("nodes"), list):
            raise ValueError("the card's edit history came back in an unexpected shape")
        for edit in edits["nodes"]:
            editor = (edit or {}).get("editor") if isinstance(edit, dict) else None
            # A deleted account reads as no editor: not provably the approver.
            name = editor.get("login") if isinstance(editor, dict) else None
            name = name.lower() if isinstance(name, str) and name else "(unknown)"
            if name.removesuffix("[bot]") != own:
                others.add(name)
        info = edits.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return sorted(others)
        cursor = info.get("endCursor") or ""
        if not cursor:
            break
    raise ValueError("the card's edit history could not be read to the end")


def _last_decision_at(reviews: list, login: str):
    """When the approver identity last decided (approved, requested changes,
    or had either dismissed), or None. Every decide posts one of those, so a
    review label applied after it is a round still in flight."""
    login = (login or "").strip().lower()
    stamps = [r.get("submitted_at") for r in reviews
              if isinstance(r, dict) and ((r.get("user") or {}).get("login") or "").lower() == login
              and r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
              and isinstance(r.get("submitted_at"), str) and r.get("submitted_at")]
    return max(stamps) if stamps else None


def approve_only_blocker(args, pr: dict, reviews: list, timeline: list, body: str, head: str, threads=None,
                         foreign_editors=None):
    """Why this push may NOT be re-checked by the axes alone, or None.

    `threads` is open_thread_severities' list, or None when it could not be
    read; `foreign_editors` is card_foreign_editors' list, or None likewise.
    Order matters only for the reason reported.
    """
    card = _load_card()
    label = (getattr(args, "review_label", "") or "").strip() or DEFAULT_REVIEW_LABEL
    live_head, _ = pr_head_base(pr)
    if (pr.get("state") or "") != "open":
        return "the PR is not open"
    if pr.get("draft"):
        return "the PR is a draft"
    if live_head.lower() != head:
        return f"the head moved on to `{live_head[:7]}`; that push is judged on its own"
    if not (getattr(args, "threshold", "") or "").strip():
        return "auto-approve is off (`approve_max_severity` is empty)"
    author = ((pr.get("user") or {}).get("login") or "") if isinstance(pr.get("user"), dict) else ""
    if not author_opted_in(getattr(args, "approve_authors", ""), author):
        return "`approve_authors` does not list the PR author"
    if not live_labels_readable(pr):
        return "its labels could not be read"
    if not has_label(pr, label):
        return f"the PR does not carry `{label}`"
    for name in (*VETO_LABELS, HUMAN_REVIEW_LABEL):
        if has_label(pr, name):
            return f"the PR carries `{name}`"
    if not body:
        return "there is no cursor-approve card, so no round has run its axes"
    if not card.in_axes_lane(body):
        return "the last round's panel did not pass (or its axes never ran), so the push needs a full round"
    if foreign_editors is None:
        return "the card's edit history could not be read, so its lane marker cannot be trusted"
    if foreign_editors:
        return (f"the card was edited by someone other than the approver identity "
                f"({', '.join(f'`{n}`' for n in foreign_editors[:3])}), so its lane marker cannot be trusted")
    if card.card_state(body) == CARD_CAPPED:
        return "the card hands the PR to a human"
    round_no = card.card_round(body)
    if not round_no.isdigit():
        return "the card names no round (`max_rounds` is 0)"
    max_rounds = _max_rounds(args)
    if max_rounds and int(round_no) >= max_rounds:
        # As an approved round at the cap, whose stale card leaves the lane:
        # the last round is the human's, whatever its axes said.
        return f"round {round_no} was the last of `max_rounds: {max_rounds}`, so a human decides this PR"
    heads = card.rechecks_this_round(body)
    if head in heads:
        return "this head was already re-checked"
    cap = _approve_only_cap(args)
    if len(heads) >= cap:
        return (f"round {round_no} already had {len(heads)} approver-only re-check(s), the cap "
                f"(`approve_only_max_runs`); relabel `{label}` for a full round")
    if head_already_reviewed(reviews, head):
        return "a panel round already reviewed this head"
    if approval_of([r for r in reviews if r.get("state") == "APPROVED"], args.approver_login, head):
        return "the approver's approval already stands on this head (carried forward)"
    since = _last_decision_at(reviews, args.approver_login)
    if since is None:
        return "the approver's last decision could not be read, so a round in flight cannot be ruled out"
    if labeled_after(timeline, label, since):
        return f"`{label}` was applied since the last decision, so a full round is under way"
    if threads is None:
        return "the open review threads could not be read"
    threshold = (getattr(args, "threshold", "") or "").strip().lower()
    # As a full-scope round's own decide: an open thread above the threshold,
    # or unbadged, blocks. The panel does not run here, so nothing would ever
    # re-judge it; it is the author's to resolve, then this re-check runs on
    # the next push (or a relabel runs the panel).
    if any(sev is None or above_threshold(sev, threshold) for sev, _marked in threads):
        return f"an open review thread above `{threshold}` (or unbadged) is unresolved"
    return None


def _approve_only_cap(args) -> int:
    """`approve_only_max_runs`, clamped to the heads the card's record keeps:
    a cap above that could never be reached (the count stops growing)."""
    raw = str(getattr(args, "max_runs", "") or "").strip()
    match = re.fullmatch(r"([0-9]+)(?:\.0+)?", raw)
    return min(int(match.group(1)), _load_card().RECHECK_HEADS_KEPT) if match else 0


def _latest_panel_round(reviews: list, poster_login: str):
    """The latest panel round `poster_login` posted, as its review dict, or None.

    The newest consolidated review `poster_login` — the identity the panel
    posts as, round-cap's — left that reviewed something (no NON_ROUND_BANNERS).
    Any other bot is ignored, since the marker is a public constant: its review
    must not move the anchor past changes the panel never saw. An axes-only
    re-check posts no consolidated review, so this stays on the panel's round
    across re-checks — unlike the card's "Reviewed commit". No poster, an
    edited review newer than it, or none at all, reads as None (fail closed).
    `github-actions[bot]` is accepted when it IS the poster: with no bot App the
    panel posts as it.

    `panel_round_head` and `panel_round_base_ref` both read from this ONE
    review, so the commit a push is scoped against and the base that commit was
    reviewed against can never come from two different rounds."""
    poster = (poster_login or "").strip().lower()
    if not poster:
        return None
    marker = _load_post_review().CONSOLIDATED_MARKER
    latest, edited = None, []
    for r in reviews:
        if not isinstance(r, dict) or _review_id(r) is None:
            continue
        if ((r.get("user") or {}).get("login") or "").lower() != poster:
            continue
        # As round_merge_base: an edited body may have lost its marker, so it
        # counts before the body filter — it rules out every older round.
        if r.get("edited"):
            edited.append(_review_id(r))
            continue
        body = _lf(r.get("body"))
        if not body.startswith(marker) or any(b in body for b in NON_ROUND_BANNERS):
            continue
        if latest is None or _review_id(r) > _review_id(latest):
            latest = r
    if latest is None or any(rid > _review_id(latest) for rid in edited):
        return None
    return latest


def panel_round_hidden_by_edit(reviews: list, poster_login: str) -> bool:
    """True when an edited review by `poster_login` is what makes
    `_latest_panel_round` read None: it is newer than the latest readable round,
    or there is no readable round at all. Then a round existed that can no
    longer be read — unlike a PR the panel never posted a round on."""
    poster = (poster_login or "").strip().lower()
    if not poster or _latest_panel_round(reviews, poster) is not None:
        return False
    return any(isinstance(r, dict) and _review_id(r) is not None and r.get("edited")
               and ((r.get("user") or {}).get("login") or "").lower() == poster
               for r in reviews)


def panel_round_head(reviews: list, poster_login: str) -> str:
    """The commit the latest panel round reviewed, from its round sentinel; ""
    when none can be read (see `_latest_panel_round`)."""
    return round_head(_latest_panel_round(reviews, poster_login) or {})


def panel_round_base_ref(reviews: list, poster_login: str) -> str:
    """The base branch the latest panel round reviewed against, from its round
    sentinel; "" when no round, no sentinel, or no recorded base ref can be read
    (see `_latest_panel_round` and `round_base_ref`). "" fails closed: the
    approve-only base check refuses the axes-only lane on an unreadable base."""
    return round_base_ref(_latest_panel_round(reviews, poster_login) or {})


def panel_round_merge_base(reviews: list, poster_login: str) -> str:
    """The merge base the latest panel round diffed against, from its round
    sentinel; "" when none can be read (see `_latest_panel_round`). The base
    check's second half: a base branch rewritten under the same name moves the
    PR's merge base off it, which the name alone cannot see."""
    return round_merge_base_sha(_latest_panel_round(reviews, poster_login) or {})


def _printable_base(ref: str) -> str:
    """A base ref safe to echo into the log and job summary, backticked, or a
    placeholder when it is not. A ref is the PR author's text; echoing it raw
    would let one carrying a newline or `::` smuggle a workflow command, the same
    reason `approve_only_paths_scope` screens an out-of-scope path name."""
    return f"`{ref}`" if REGENERATED_PATH_RE.fullmatch(ref or "") else "a base with an unprintable name"


def approve_only_paths_scope(repo: str, reviewed: str, head: str, globs: list):
    """`approve_only_paths`: whether the axes alone may re-check this push.

    Returns ``(reason, summary)``. ``reason`` is None when every file changed
    between `reviewed` — the last panel round's commit (panel_round_head), not
    the card's "Reviewed commit", which each axes-only re-check moves forward —
    and `head` matches a glob AND `head` is
    strictly ahead of `reviewed` (so the panel has seen the base of the delta);
    otherwise it is a fragment for `skip()` naming the first file outside the
    globs, a divergence, or a read failure. ``summary`` is a one-line record for
    the job summary either way — the changed-file count on a pass.

    Fails CLOSED: no readable panel-round commit, a compare the API could not
    return (or would not vouch for every file: a missing or non-list `files`),
    a force-pushed or diverged head, a rename without its old path, or any file
    outside the globs all keep `reason` set, so the caller falls through to a
    full round. The glob syntax is `glob_matches`', as for
    `carry_forward_regenerated_globs`. A path outside the globs is named only
    when REGENERATED_PATH_RE passes it: the name is the PR author's, and it
    lands in the log and the job summary.
    """
    short = (reviewed or "?")[:7]
    changed_label = "`approve_only_paths`"
    if not SHA_HEX_RE.fullmatch((reviewed or "").lower()):
        return ("no panel round records the commit it reviewed, so there is nothing to scope the push against",
                "")
    data = compare(repo, reviewed, head)
    if data is None:
        return (f"the compare of `{short}` to `{head[:7]}` could not be read, so the push needs a full round", "")
    if not is_ancestor_compare(data):
        return (f"the head is not a clean descendant of the reviewed commit `{short}` "
                "(a force-push or divergence), so the push needs a full round", "")
    files = data.get("files")
    if not isinstance(files, list):
        return (f"the compare of `{short}` to `{head[:7]}` listed no changed files, so the push needs a "
                "full round", "")
    if len(files) >= COMPARE_FILE_CAP:
        return (f"the push changed too many files to scope against {changed_label} "
                f"(>= {COMPARE_FILE_CAP}), so the push needs a full round", "")
    changed = len(files)
    for f in files:
        name = f.get("filename") if isinstance(f, dict) else None
        if not isinstance(name, str) or not name:
            return (f"a changed file could not be read from the compare of `{short}`, so the push "
                    "needs a full round", "")
        # A rename moves two paths; both must be in scope or it is a code move.
        previous = f.get("previous_filename")
        if f.get("status") == "renamed" and (not isinstance(previous, str) or not previous):
            return (f"a renamed file's old path could not be read from the compare of `{short}`, so the "
                    "push needs a full round", "")
        previous = previous if isinstance(previous, str) else ""
        for path in (name, previous) if previous else (name,):
            if not any(glob_matches(g, path) for g in globs):
                shown = f"`{path}`" if REGENERATED_PATH_RE.fullmatch(path) else "a file with an unprintable name"
                return (f"{shown} is outside {changed_label} ({changed} changed file(s) since "
                        f"`{short}`), so the push needs a full round",
                        f"{changed} changed file(s) since `{short}`; {shown} is outside {changed_label}")
    return (None, f"{changed} changed file(s) since `{short}`, all within {changed_label}")


def cmd_approve_only(args) -> int:
    """cursor-review's `approve-only` job, stage `check` or `start` (above)."""
    set_output("eligible" if args.stage == "check" else "go", "false")
    head = (args.head_sha or "").strip().lower()
    label = (args.review_label or "").strip() or DEFAULT_REVIEW_LABEL

    def skip(why: str) -> int:
        emit(f"⏭️ **Approver-only re-check: not running** — {why}.")
        return 0

    if args.stage not in APPROVE_ONLY_STAGES:
        print(f"::error::--stage must be one of {', '.join(APPROVE_ONLY_STAGES)}, got {args.stage!r}")
        return 2
    if not SHA_HEX_RE.fullmatch(head):
        return skip("no head to re-check")
    if not (args.approver_login or "").strip():
        return skip("no approver identity, whose card the re-check is read from")
    card = _load_card()
    try:
        pr = read_pr(args.repo, args.pr_number)
        timeline = _paginate(f"repos/{args.repo}/issues/{args.pr_number}/timeline?per_page=100")
        reviews = list_reviews(args.repo, args.pr_number)
        found = card.find_card(card.list_comments(args.repo, args.pr_number), args.approver_login)
    except (RuntimeError, ValueError) as e:
        return skip(f"the PR could not be read ({annotation_cause(e, 'unknown error')})")
    body = _lf((found or {}).get("body"))
    try:
        threads = open_thread_severities(args.repo, int(args.pr_number))
    except Exception as e:  # noqa: BLE001 — unreadable threads are "not eligible", never a traceback
        print(f"::warning::Could not read the open review threads: {annotation_cause(e, 'unknown error')}")
        threads = None
    try:
        editors = card_foreign_editors(found, args.approver_login) if body else []
    except Exception as e:  # noqa: BLE001 — an unreadable history is "not eligible", never a traceback
        print(f"::warning::Could not read the card's edit history: {annotation_cause(e, 'unknown error')}")
        editors = None
    why = approve_only_blocker(args, pr, reviews, timeline, body, head, threads, editors)
    if why:
        return skip(why)
    # `approve_only_paths`: with a non-empty scope, re-check a push only when
    # every file it changed since the last panel round's commit is in scope. A
    # mismatch, a diverged head, or an unreadable compare is a blocker like any
    # other — never fail open.
    globs = (getattr(args, "approve_only_paths", "") or "").split()
    if globs:
        poster = getattr(args, "poster_login", "") or ""
        reviewed = panel_round_head(reviews, poster)
        if not reviewed:
            return skip("no panel round records the commit it reviewed, so there is nothing to scope the push "
                        "against")
        # The scope compares the push head-to-head against the panel's commit and
        # never looks at the PR's base. Two base moves change the PR's own diff
        # under a compare that still reads docs-only, so the axes alone would
        # approve a diff no panel round read: a retarget (base A → base B), and
        # the SAME base branch rewritten under its name (a stacked PR's lower
        # branch rebased or force-pushed, a base reset or recreated), which moves
        # the merge base off the one the round diffed against. Require both the
        # live base ref to be the one the panel reviewed AND the round's merge base
        # to still be an ancestor of (or equal to) the live base tip; a missing or
        # unreadable record refuses too (a round from before the base was recorded
        # cannot prove the base did not move since). A same-ref fast-forward (main
        # moving on) keeps both and is deliberately NOT a mismatch.
        _, live_base = pr_head_base(pr)
        live_base_sha = _str_field(pr, "base", "sha").lower()
        if not live_base or not SHA_HEX_RE.fullmatch(live_base_sha):
            return skip("the PR's live base could not be read, so a base move since the panel round cannot be "
                        "ruled out; the push needs a full round")
        reviewed_base = panel_round_base_ref(reviews, poster)
        if not reviewed_base:
            return skip("the panel round recorded no base branch, so a retarget since it reviewed cannot be "
                        "ruled out; the push needs a full round")
        if reviewed_base != live_base:
            return skip(f"the PR's base is now {_printable_base(live_base)} but the panel reviewed against "
                        f"{_printable_base(reviewed_base)} (a retarget), so the push needs a full round")
        merge_base = panel_round_merge_base(reviews, poster)
        if not merge_base:
            return skip("the panel round recorded no merge base, so a rewrite of the base branch since it "
                        "reviewed cannot be ruled out; the push needs a full round")
        if merge_base != live_base_sha:
            data = compare(args.repo, merge_base, live_base_sha)
            if data is None:
                return skip(f"the compare of the panel round's merge base `{merge_base[:7]}` to the live base "
                            f"`{live_base_sha[:7]}` could not be read, so the push needs a full round")
            if not is_ancestor_compare(data):
                return skip(f"the panel round's merge base `{merge_base[:7]}` is no longer an ancestor of the "
                            f"live base `{live_base_sha[:7]}` (the base branch was rewritten), so the push "
                            "needs a full round")
        reason, summary = approve_only_paths_scope(args.repo, reviewed, head, globs)
        if reason:
            return skip(reason)
        emit(f"📁 **Approver-only path scope** — {summary}.")
    if args.stage == "check":
        set_output("eligible", "true")
        try:
            card.upsert(args.repo, args.pr_number, args.approver_login,
                        card.mark_recheck_scheduled(body, head, args.delay_minutes, label), card=found)
        except (RuntimeError, ValueError) as e:
            # The card is what the author reads; the re-check still runs.
            print(f"::warning::Could not announce the re-check on the card: {annotation_cause(e, 'unknown error')}")
        emit(f"⏳ **Approver-only re-check of `{head[:7]}` scheduled** — after the debounce, if no further "
             "commit lands.")
        return 0
    round_no = card.card_round(body)
    try:
        card.upsert(args.repo, args.pr_number, args.approver_login,
                    card.mark_recheck_started(body, round_no, _approve_only_cap(args), head, label), card=found)
    except (RuntimeError, ValueError) as e:
        return skip(f"the card could not record it ({annotation_cause(e, 'unknown error')}), and without that "
                    "record nothing stops a second re-check of this head")
    set_output("go", "true")
    set_output("round", round_no)
    emit(f"🔍 **Approver-only re-check of `{head[:7]}`** — the axes judge it under round {round_no}; "
         "the panel does not re-run.")
    return 0


THRESHOLD_OFF_MESSAGE = ("cursor-review auto-approve is off for this repo (`approve_max_severity` is empty) — "
                         "earlier request for changes withdrawn.")


def own_approvals(reviews: list, approver_login: str) -> list:
    """Ids of `approver_login`'s own marked APPROVALS (stale or not)."""
    login = (approver_login or "").strip().lower()
    return [r["id"] for r in reviews
            if login and r.get("state") == "APPROVED" and APPROVE_MARKER in (r.get("body") or "")
            and (r.get("user") or {}).get("login", "").lower() == login]


def withdraw_handed_off_blocks(args, reviews: list, vetoed, human_review: bool, approval_stands: bool = False) -> int:
    """dismiss-stale's other half (BE-19492): withdraw this identity's own
    marked REQUEST_CHANGES once auto-approve has stopped deciding the PR.

    A push alone never clears one — a label-triggered caller starts no round
    on a push, so only a later round may supersede it. But on a vetoed PR
    (`skip-cursor-review`), one handed to a human (`needs-human-review`), or
    a caller whose threshold is empty (`--threshold ''`, the kill switch), no
    approving round is coming to withdraw it, and it would block the merge
    until someone dismissed it by hand. `--threshold` absent (None) checks
    the labels only. Red when a dismissal fails, like a stale approval.

    A label is re-confirmed after `reviews` was listed (see
    withdraw_handed_off_change_requests). Both labels withdrew every approval
    above; the kill switch does not, so while one of this identity's
    approvals still stands the block stays: dismissing the newer review would
    let that older approval count again.
    """
    if vetoed:
        return withdraw_handed_off_change_requests(args, SKIP_REVIEW_WITHDRAWN_MESSAGE, vetoed, reviews)
    if human_review:
        return withdraw_handed_off_change_requests(args, HUMAN_REVIEW_MESSAGE, HUMAN_REVIEW_LABEL, reviews)
    if getattr(args, "threshold", None) is None or args.threshold.strip():
        return 0
    if approval_stands:
        if own_change_requests(reviews, args.approver_login):
            emit("Auto-approve: `approve_max_severity` is empty, but an approval by this identity still stands — "
                 "leaving its newer request for changes, which a dismissal would let that approval outrank.")
        return 0
    return _dismiss_change_requests(args, own_change_requests(reviews, args.approver_login), THRESHOLD_OFF_MESSAGE)


def last_unlabeled_at(timeline: list, label: str):
    """created_at of the most recent `unlabeled` event for `label`, or None."""
    stamps = [
        e.get("created_at") or ""
        for e in timeline
        if isinstance(e, dict)
        and e.get("event") == "unlabeled"
        and ((e.get("label") or {}).get("name") or "").lower() == label.lower()
    ]
    return max(stamps) if any(stamps) else None


def _after(stamp, since) -> bool:
    # GitHub renders every timestamp as `YYYY-MM-DDTHH:MM:SSZ`, so string order
    # is time order. No reset yet → everything counts.
    return since is None or (isinstance(stamp, str) and stamp > since)


def _lf(body) -> str:
    """`body` with GitHub's stored CRLF line endings turned back into LF.

    NON_ROUND_BANNERS carry `\n` anchors, and GitHub rewrites a stored body to
    CRLF (post-review.py's `_normalize_review_body` exists for the same reason),
    so an unnormalised body would match neither banner and count a round that
    reviewed nothing.
    """
    return body.replace("\r\n", "\n") if isinstance(body, str) else ""


def round_reviews(reviews: list, poster_login: str, since, marker: str, max_excused: int = 0) -> list:
    """The consolidated reviews `poster_login` posted after `since`, oldest first.

    Body AND author: the marker is public text anyone can put in a review, so a
    body match alone would let any user burn a PR's rounds. Dismissed reviews
    still count — a round was spent either way. A body reporting that the round
    reviewed nothing (NON_ROUND_BANNERS) does not, and neither does a round a
    push superseded (`superseded_by_push`) — but at most `max_excused` of those
    (the callers pass `max_rounds`, so a PR runs at most twice the cap's panels),
    and at most one per reviewed commit, so a head flipping between two commits
    excuses each once. Past either bound a superseded round counts.
    """
    out = sorted((
        r for r in reviews
        if isinstance(r, dict)
        and ((r.get("user") or {}).get("login") or "").lower() == (poster_login or "").lower()
        and (r.get("body") or "").startswith(marker)
        and not any(b in _lf(r.get("body")) for b in NON_ROUND_BANNERS)
        and _after(r.get("submitted_at"), since)
    ), key=lambda r: r.get("submitted_at") or "")
    counted, excused = [], set()
    for r in out:
        sha = superseded_by_push(r, reviews, poster_login, marker)
        if sha and sha not in excused and len(excused) < max_excused:
            excused.add(sha)
        else:
            counted.append(r)
    return counted


# The line render_standing_body writes for decide_gate's head-moved reason.
HEAD_MOVED_LINE = f"\n- {REASON_HEAD_MOVED}"
# post-review.py's round sentinel (render_round_sentinel), at the start of a
# line. Forged copies inside quoted text are defanged by post-review.py.
ROUND_SENTINEL_RE = re.compile(r"^<!-- cursor-review:round v1 (\{[^\n]*?\}) -->$", re.MULTILINE)


def round_head(panel: dict) -> str:
    """The commit a consolidated review reviewed, from its round sentinel; ""
    when the body carries none. Not `commit_id`: GitHub can move that forward
    to a newer head (see REVIEWED_SHA_RE)."""
    match = ROUND_SENTINEL_RE.search(_lf(panel.get("body")))
    try:
        head = json.loads(match.group(1)).get("head") if match else ""
    except (ValueError, AttributeError, RecursionError):
        return ""
    return head if isinstance(head, str) and SHA_HEX_RE.fullmatch(head) else ""


def round_merge_base_sha(panel: dict) -> str:
    """The merge base a consolidated review's round sentinel recorded; "" when
    the body carries none, or it is not a full lowercase hex SHA."""
    match = ROUND_SENTINEL_RE.search(_lf(panel.get("body")))
    try:
        merge_base = json.loads(match.group(1)).get("merge_base") if match else ""
    except (ValueError, AttributeError, RecursionError):
        return ""
    return merge_base if isinstance(merge_base, str) and SHA_HEX_RE.fullmatch(merge_base) else ""


def round_base_ref(panel: dict) -> str:
    """The base branch a consolidated review's round sentinel recorded, decoded
    from the hex post-review.py wrote; "" when the body carries no sentinel, the
    sentinel records no `base_ref` (a round from before this field existed), or
    the record is garbled. Fails closed: a reader treats "" as "base unknown"
    and refuses the axes-only lane on it."""
    match = ROUND_SENTINEL_RE.search(_lf(panel.get("body")))
    try:
        encoded = json.loads(match.group(1)).get("base_ref") if match else ""
    except (ValueError, AttributeError, RecursionError):
        return ""
    if not isinstance(encoded, str) or not encoded:
        return ""
    try:
        return bytes.fromhex(encoded).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return ""


def _review_id(r: dict):
    rid = r.get("id")
    return rid if isinstance(rid, int) and not isinstance(rid, bool) else None


def superseded_by_push(panel: dict, reviews: list, login: str, marker: str) -> str:
    """The reviewed commit when a push made this consolidated review's round
    moot (BE-20267), else "".

    The evidence is the round's own decision: the first unedited auto-approve
    review `login` left for the panel's commit (its round sentinel's `head`,
    the SHA in the decision's body) after the panel and before the next
    consolidated review `login` posted on that commit, carrying decide_gate's
    head-moved reason. Order is by review id, which GitHub assigns in sequence
    (`submitted_at` has one-second ties). `login` is the POSTING identity — the
    decision is matched on author as well as body, so a forged marker cannot
    excuse a round. A decision posted by a separate APPROVER_TOKEN identity is
    not read, and its round still counts: the conservative side. A round that
    decided on its own head (approve, request changes, or no decision for any
    other reason) counts, as does one with no decision — including a decision
    the head moved under DURING its post, whose follow-up uses other wording —
    and one whose body carries no round sentinel.
    """
    sha, pid = round_head(panel), _review_id(panel)
    if not sha or pid is None:
        return ""
    mine = sorted(
        (r for r in reviews
         if isinstance(r, dict) and _review_id(r) is not None and _review_id(r) > pid
         and ((r.get("user") or {}).get("login") or "").lower() == (login or "").lower()),
        key=_review_id,
    )
    for r in mine:
        body = _lf(r.get("body"))
        if body.startswith(marker) and round_head(r) == sha:
            return ""  # the next round on this commit: this one never decided
        if r.get("edited") or not body.startswith(APPROVE_MARKER):
            continue
        match = REVIEWED_SHA_RE.search(body)
        if match and match.group(1) == sha:
            return sha if HEAD_MOVED_LINE in body else ""
    return ""


def cap_comment_posted(comments: list, poster_login: str, since) -> bool:
    """True when this cap's comment is already on the PR (posted after `since`)."""
    return any(
        isinstance(c, dict)
        and ((c.get("user") or {}).get("login") or "").lower() == poster_login.lower()
        and ROUND_CAP_MARKER in (c.get("body") or "")
        and _after(c.get("created_at"), since)
        for c in comments
    )


def cap_findings(review_comments: list, open_ids, threshold: str) -> list:
    """(severity, path, line) of the latest round's findings still above `threshold`.

    `open_ids` is the set of first-comment ids of unresolved, non-outdated
    threads, or None when that could not be read (then nothing is filtered:
    over-listing beats hiding a finding). An empty threshold lists every finding.
    """
    out = []
    for c in review_comments:
        if not isinstance(c, dict) or c.get("in_reply_to_id"):
            continue
        if open_ids is not None and str(c.get("id")) not in open_ids:
            continue
        sev = thread_severity(c.get("body") or "")
        if threshold and sev is not None and not above_threshold(sev, threshold):
            continue
        line = c.get("line") or c.get("original_line")
        out.append((sev or "unknown", c.get("path") if isinstance(c.get("path"), str) else "?", line))
    return out


def render_cap_comment(rounds: int, max_rounds: int, findings: list, threshold: str, review_url: str) -> str:
    render_code_ref = _load_post_review().render_code_ref
    scope = f"above `{threshold}`" if threshold else "still open"
    lines = [
        ROUND_CAP_MARKER,
        "### 🛑 Cursor Review — round cap reached",
        f"This PR has had {rounds} review round(s) (`max_rounds: {max_rounds}`), so no new "
        f"panel ran and it is labelled `{HUMAN_REVIEW_LABEL}`. Auto-approve will not "
        "approve it while the label is on; removing the label resets the round count.",
    ]
    if findings:
        lines.append(f"\nFindings from the latest round {scope}:")
        for sev, path, line in findings[:30]:
            line = str(line) if isinstance(line, int) and not isinstance(line, bool) else "?"
            lines.append(f"- **{sev}** — {render_code_ref(path[:300], line)}")
        if len(findings) > 30:
            lines.append(f"- …and {len(findings) - 30} more.")
    else:
        lines.append(f"\nThe latest round left no open finding {scope}.")
    if review_url.startswith("https://"):
        lines.append(f"\nLatest round: {review_url}")
    return "\n".join(lines)


def _paginate(path: str) -> list:
    """Every item of a paginated list endpoint; ValueError on any other shape.

    `--slurp` wraps each page in an outer array. A body that is not a list of
    lists (`null`, an API error object, a page that is not an array) would
    otherwise raise KeyError/TypeError past `cmd_round_cap`'s fail-open
    `except (RuntimeError, ValueError)`, turning `round-cap` red and skipping
    the panel that hangs off it.
    """
    pages = json.loads(gh(["api", "--paginate", "--slurp", path]))
    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        raise ValueError(f"expected a list of pages from {path.split('?')[0]}, got {type(pages).__name__}")
    return [x for page in pages for x in page]


def open_thread_ids(repo: str, pr: int):
    """First-comment ids of every open cursor-review thread, or None if unreadable."""
    gate = _load_gate_unresolved()
    owner, _, name = repo.partition("/")
    ids = set()
    try:
        for thread in gate.iter_threads(owner, name, pr):
            if not gate.is_cursor_thread(thread) or thread.get("isResolved") or thread.get("isOutdated"):
                continue
            first = ((thread.get("comments") or {}).get("nodes") or [{}])[0]
            ident = first.get("fullDatabaseId") or first.get("databaseId")
            if ident is not None:
                ids.add(str(ident))
    except (RuntimeError, SystemExit, ValueError, KeyError, TypeError):
        return None
    return ids


def ensure_label(repo: str, pr_number) -> None:
    """Apply HUMAN_REVIEW_LABEL to the PR, creating it repo-side first if missing.

    The probe and the create are advisory, not a gate — the same posture as
    scripts/pr-risk/apply-risk-label.sh. Only a 404 means "missing"; a 403 or a
    5xx on the probe says nothing about the label. Creating a repo label needs
    `issues: write`, which a `pull-requests: write`-only token lacks, and a
    concurrent run can create it first (422 already_exists); either way the add
    below is still attempted, and it is the add's result that decides.
    """
    try:
        gh(["api", f"repos/{repo}/labels/{HUMAN_REVIEW_LABEL}"])
    except RuntimeError as e:
        if "HTTP 404" in str(e) or "Not Found" in str(e):
            try:
                gh(
                    ["api", "-X", "POST", f"repos/{repo}/labels", "--input", "-"],
                    {
                        "name": HUMAN_REVIEW_LABEL,
                        "color": "d93f0b",
                        "description": "cursor-review hit its round cap; a human has to review this PR",
                    },
                )
            except RuntimeError as create_err:
                print(f"::warning::Could not create the `{HUMAN_REVIEW_LABEL}` label ({create_err}); "
                      "trying to apply it anyway.")
        else:
            print(f"::warning::The `{HUMAN_REVIEW_LABEL}` label probe failed with a non-404 ({e}); "
                  "trying to apply it anyway.")
    gh(
        ["api", "-X", "POST", f"repos/{repo}/issues/{pr_number}/labels", "--input", "-"],
        {"labels": [HUMAN_REVIEW_LABEL]},
    )


def parse_max_rounds(value) -> int:
    """`max_rounds` as an int; ValueError unless it is a finite whole number.

    A `type: number` input can render as `5` or `5.0`, so a float that is
    integral is accepted — `2.9`, `inf` and `nan` are not silently truncated.
    """
    raw = str(value).strip() or "0"
    try:
        number = float(raw)
    except ValueError:
        raise ValueError(f"max_rounds must be a whole number, got {value!r}") from None
    if not math.isfinite(number) or not number.is_integer():
        raise ValueError(f"max_rounds must be a whole number, got {value!r}")
    return int(number)


def cmd_round_cap(args) -> int:
    set_output("capped", "false")
    set_output("labelled", "false")
    # The EFFECTIVE cap, for the workflow's `max_rounds` output: an invalid value
    # is not applied, so it reports 0 (no cap), not what the caller typed.
    set_output("max_rounds", 0)
    try:
        max_rounds = parse_max_rounds(args.max_rounds)
    except ValueError as e:
        # Fail OPEN like every other way this step can go wrong: a caller typo
        # must not take the whole panel down (diff-size hangs off this job).
        print(f"::error::{e} — the round cap is not applied this run.")
        return 0
    if max_rounds <= 0:
        emit("Round cap: off (`max_rounds: 0`).")
        return 0
    set_output("max_rounds", max_rounds)
    # The threshold only shapes the comment here; an invalid one is decide()'s
    # to fail on, so it must not stop the cap.
    try:
        threshold = validate_threshold(args.threshold) if (args.threshold or "").strip() else ""
    except ValueError:
        threshold = ""
    marker = _load_post_review().CONSOLIDATED_MARKER
    try:
        # For the `approve_gate` output only: a PR a human already handed to a
        # human reports `capped` even when auto-approve (and so decide) is off.
        if has_label(read_pr(args.repo, args.pr_number), HUMAN_REVIEW_LABEL):
            set_output("labelled", "true")
    except (RuntimeError, ValueError) as e:
        print(f"::warning::Could not read this PR's labels: {e}")
    try:
        since = last_unlabeled_at(
            _paginate(f"repos/{args.repo}/issues/{args.pr_number}/timeline?per_page=100"), HUMAN_REVIEW_LABEL
        )
        rounds = round_reviews(list_reviews(args.repo, args.pr_number), args.poster_login, since, marker,
                               max_rounds)
    except (RuntimeError, ValueError) as e:
        # Fail OPEN: the panel runs exactly as it did before the cap existed.
        print(f"::warning::Could not count this PR's review rounds, so the round cap is not applied this run: {e}")
        return 0
    set_output("rounds", len(rounds))
    # For the workflow's `round` output: the number THIS run's round takes if it
    # delivers one. Unset on a fail-open read error, so `round` is empty rather
    # than a guess.
    set_output("next_round", len(rounds) + 1)
    if len(rounds) < max_rounds:
        emit(f"Round cap: {len(rounds)}/{max_rounds} round(s) so far — running the panel.")
        return 0

    # The label is the hand-off AND the only reset, so it goes on BEFORE the PR
    # is committed to `capped`. Capped-but-unlabelled would be permanent: every
    # later trigger recounts, retries the same failing write and skips the panel,
    # with no label for a human to remove. So a label that cannot be applied
    # fails OPEN, like an unreadable count.
    try:
        ensure_label(args.repo, args.pr_number)
    except RuntimeError as e:
        print(f"::warning::Round cap reached ({len(rounds)}/{max_rounds}) but the `{HUMAN_REVIEW_LABEL}` label "
              f"could not be applied ({e}), so the cap is not applied this run and the panel runs. Create the "
              f"label in this repo (creating one needs `issues: write`), or check the posting token's "
              f"`pull-requests: write`.")
        return 0
    set_output("capped", "true")
    set_output("labelled", "true")
    emit(f"🛑 **Round cap reached** — {len(rounds)}/{max_rounds} round(s); skipped the panel and labelled `{HUMAN_REVIEW_LABEL}`.")
    failed = []
    try:
        comments = _paginate(f"repos/{args.repo}/issues/{args.pr_number}/comments?per_page=100")
        if cap_comment_posted(comments, args.poster_login, since):
            emit("Round cap: the cap comment is already on this PR — not posting it again.")
        else:
            latest = rounds[-1]
            review_comments = _paginate(
                f"repos/{args.repo}/pulls/{args.pr_number}/reviews/{latest['id']}/comments?per_page=100"
            )
            findings = cap_findings(review_comments, open_thread_ids(args.repo, int(args.pr_number)), threshold)
            body = render_cap_comment(len(rounds), max_rounds, findings, threshold, latest.get("html_url") or "")
            gh(["api", "-X", "POST", f"repos/{args.repo}/issues/{args.pr_number}/comments", "--input", "-"], {"body": body})
    except (RuntimeError, ValueError, KeyError) as e:
        failed.append(f"comment: {e}")
    if failed:
        # Still capped (the panel stays skipped, and the label is on, so a human
        # can reset it); red so the missing comment is seen.
        print(f"::error::Round cap reached but could not finish handing the PR to a human ({'; '.join(failed)}).")
        return 1
    return 0


# --- approve-external: an approval decided OUTSIDE cursor-review ------------
#
# cursor-approve.yml decides with .github/cursor-approve/aggregate.py and posts
# here, so the protections above apply unchanged: the head and base are re-read
# and the review withheld when either moved from what the axes judged, the reviewed SHA and
# base ride in the body's markers (so `dismiss-stale` withdraws it on a push or
# retarget like any other auto-approval), this identity's own earlier approvals
# are withdrawn on every non-approval, and a `needs-human-review` PR is never
# approved. Nor is a PR labelled `skip-cursor-review`: a caller's label-keyed
# concurrency group cannot cancel an in-flight decide when that veto lands
# mid-axes, so decide re-reads it live. The outcome is written as the step
# output `outcome` for the card.

# `retargeted` is `superseded` by a base change alone (BE-19527): handled the
# same here, but the head never moved, so the card advises the push remedy.
EXTERNAL_OUTCOMES = ("approved", "not_approved", "superseded", "retargeted", "needs_human", "vetoed", "own_pr",
                     "error")
SUPERSEDED_OUTCOMES = ("superseded", "retargeted")
SKIP_REVIEW_MESSAGE = f"The PR was labelled `{SKIP_REVIEW_LABEL}` — cursor-approve approval withdrawn."
LABELS_UNREADABLE_MESSAGE = (
    f"The PR's labels could not be read to rule out `{SKIP_REVIEW_LABEL}` — cursor-approve approval withdrawn."
)
EXTERNAL_AXES = ("business", "design", "correctness", "completeness", "conformance")


def external_decision_approves(decision, axes: list) -> bool:
    """True only for an APPROVE decision whose every expected axis reported a
    non-red verdict, at least one of them other than `n/a`. aggregate.py already
    guarantees that; re-checking it here keeps a hand-edited or truncated
    decision file from reaching an approval. The per-axis rule must stay
    aggregate.py's: `n/a` reports and does not block, but all-`n/a` withholds.
    Accepting only green/yellow here once withheld every comment-only PR that
    aggregate.py had approved. aggregate.py's `max_yellow_axes` cap is
    deliberately NOT re-checked: it is caller policy this command is never
    passed, so a hand-edited APPROVE over the cap still clears this check."""
    if not isinstance(decision, dict) or decision.get("event") != APPROVE or not axes:
        return False
    verdicts = decision.get("verdicts")
    if not isinstance(verdicts, dict):
        return False
    reported = [verdicts.get(axis) for axis in axes]
    return all(v in ("green", "yellow", "n/a") for v in reported) and any(v != "n/a" for v in reported)


def render_external_body(card_url: str, reviewed_sha: str, base_ref: str, threshold: str = "",
                         merge_base: str = "") -> str:
    lines = [APPROVE_MARKER]
    if re.fullmatch(r"[0-9a-f]{40}", (reviewed_sha or "").lower()):
        lines.append(f"<!-- cursor-review-auto-approve:sha={reviewed_sha.lower()} -->")
    if base_ref:
        lines.append(f"<!-- cursor-review-auto-approve-base:{base_ref.encode('utf-8').hex()} -->")
    if SHA_HEX_RE.fullmatch(merge_base or ""):
        lines.append(f"<!-- cursor-review-auto-approve-merge-base:{merge_base} -->")
    if safe_card_url(card_url):
        lines.append(f"Approved, see the [cursor-approve card]({card_url}).")
    else:
        lines.append("Approved, see the cursor-approve card.")
    # What carry-forward reads back (APPROVED_THRESHOLD_RE): an approval that
    # records none is never carried.
    if threshold in ALLOWED_THRESHOLDS:
        lines.append(f"\n_Threshold: `{threshold}` (set by this repo's `approve_max_severity`)._")
    return "\n".join(lines)


# approve-external outcomes that WITHHOLD (BE-19489): each leaves the same
# standing REQUEST_CHANGES a no-decision cursor-review round does, so under
# `defer_approval` — where the passing cursor-review round already dismissed
# every earlier block — a red axis still leaves the PR visibly blocked until
# something approves. `own_pr` (nothing can approve) does not; neither does an
# approval.
EXTERNAL_BLOCK_OUTCOMES = ("not_approved", "error", "superseded", "retargeted")
# Outcomes that hand the PR to a human (BE-19492): no round will approve it,
# so no approving round would ever withdraw a block either. These post none
# and withdraw this identity's earlier ones, as cursor-review's capped round
# and dismiss-stale's veto do.
EXTERNAL_HANDOFF_MESSAGES = {
    "needs_human": (f"The PR was labelled `{HUMAN_REVIEW_LABEL}` — cursor-approve's request for changes withdrawn.",
                    HUMAN_REVIEW_LABEL),
    "vetoed": (f"The PR was labelled `{SKIP_REVIEW_LABEL}` — cursor-approve's request for changes withdrawn.",
               SKIP_REVIEW_LABEL),
}
EXTERNAL_BLOCK_HEADLINE = "cursor-approve did not approve this round, so this PR is not approved."


def own_approval_on(args, head: str) -> bool:
    """Whether this identity has an unedited marked approval recorded for
    `head` — a newer run's, when this one is superseded. Unreadable → False."""
    login = (args.approver_login or "").strip().lower()
    try:
        reviews = list_reviews(args.repo, args.pr_number)
    except (RuntimeError, ValueError):
        return False
    for r in reviews:
        match = REVIEWED_SHA_RE.search(r.get("body") or "")
        if (r.get("state") == "APPROVED" and not r.get("edited") and match
                and APPROVE_MARKER in (r.get("body") or "") and match.group(1) == (head or "").lower()
                and (r.get("user") or {}).get("login", "").lower() == login):
            return True
    return False


def external_block(args, outcome: str, decision, why: str, live_head: str = "") -> int:
    """Post the standing REQUEST_CHANGES for a withholding outcome; 0 when none is due.

    The body is the decide card's own reasons (card.decide_reasons) and next
    step. A `superseded` decide that finishes late must not veto a newer run's
    approval of the live head (GitHub counts a reviewer's LATEST review), so
    it posts nothing when one stands. A hand-off outcome
    (EXTERNAL_HANDOFF_MESSAGES) withdraws the earlier blocks instead.
    """
    if outcome in EXTERNAL_HANDOFF_MESSAGES:
        message, label = EXTERNAL_HANDOFF_MESSAGES[outcome]
        return withdraw_handed_off_change_requests(args, message, label)
    if outcome not in EXTERNAL_BLOCK_OUTCOMES:
        return 0
    card = _load_card()
    if outcome in SUPERSEDED_OUTCOMES:
        if live_head and own_approval_on(args, live_head):
            emit("ℹ️ **cursor-approve: no standing request for changes** — a newer run already approved the live head.")
            return 0
        reasons = [card.reason_text(why)]
    else:
        reasons = card.decide_reasons(outcome, decision)
    posted = {}
    rc = post_standing_change_request(args, EXTERNAL_BLOCK_HEADLINE, reasons, card.DECIDE_NEXT_TEXT[outcome],
                                      getattr(args, "threshold", "") or "", prerendered=True, result=posted)
    # The check above is a read; a newer run's approval can land between it
    # and the POST, and the block — now the latest review — would override
    # it. Re-read after the write and take the block back if so.
    if (outcome in SUPERSEDED_OUTCOMES and live_head and posted.get("id") is not None
            and own_approval_on(args, live_head)):
        try:
            dismiss(args.repo, args.pr_number, posted["id"], NEWER_APPROVAL_MESSAGE)
            emit("ℹ️ **cursor-approve: standing request for changes withdrawn** — a newer run approved the live head meanwhile.")
        except RuntimeError as e:
            print(f"::error::A newer run approved the live head while this block was posted, and withdrawing it "
                  f"failed: {annotation_cause(e, 'unknown error')}. {DISMISS_PERMISSION_HINT}")
            return 1
    return rc


def external_base_rewrite(args, pr, merge_base: str) -> str:
    """Why the live base no longer holds the panel round's merge base, or "".

    cmd_approve_only's start gate checks the round's merge base against the
    live base tip, but the axes then run for minutes, and a base branch
    rewritten under the SAME name in that window (a stacked PR's lower branch
    force-pushed) passes the ref-name checks around the POST. So the approval
    repeats the ancestry half right before it posts, and again after it when
    the base tip moved meanwhile. No recorded merge base ("") checks nothing,
    as before: a round from before the sentinel recorded one is the start
    gate's to refuse. An unreadable live base or compare refuses (never fail
    open); a fast-forward of the same base keeps the merge base an ancestor."""
    if not merge_base:
        return ""
    live_base_sha = _str_field(pr, "base", "sha").lower() if isinstance(pr, dict) else ""
    if not SHA_HEX_RE.fullmatch(live_base_sha):
        return "the PR's live base commit could not be read to rule out a rewrite of the base branch"
    if live_base_sha == merge_base:
        return ""
    data = compare(args.repo, merge_base, live_base_sha)
    if data is None:
        return (f"the compare of the panel round's merge base {merge_base[:7]} to the live base "
                f"{live_base_sha[:7]} could not be read")
    if not is_ancestor_compare(data):
        return (f"the panel round's merge base {merge_base[:7]} is no longer an ancestor of the live base "
                f"{live_base_sha[:7]} (the base branch was rewritten)")
    return ""


def external_panel_merge_base(args) -> tuple:
    """(the latest panel round's recorded merge base or "", why it is unknown or "").

    The round is `_latest_panel_round`'s — the same one the approve-only start
    gate read — so `github-actions[bot]` counts when it IS the poster (no bot
    App). Unlike approval_merge_base, which RECORDS what it reads, this record
    can only refuse an approval, never grant one, so an identity any workflow
    can post as is still worth reading here. No poster means no round to read;
    an unreadable review list is a reason to refuse, not an absent record. So
    is a round an EDIT hid (panel_round_hidden_by_edit): the approve-only start
    gate may have validated that very round's merge base, and a body edited
    during the axes (repo write access suffices) must not turn the check off."""
    poster = (getattr(args, "poster_login", "") or "").strip()
    if not poster:
        return "", ""
    try:
        reviews = list_reviews(args.repo, args.pr_number)
    except (RuntimeError, ValueError) as e:
        return "", (f"the panel round's merge base could not be read to rule out a rewrite of the base branch "
                    f"({annotation_cause(e, 'unknown error')})")
    if panel_round_hidden_by_edit(reviews, poster):
        return "", ("the latest panel round was edited, so its merge base can no longer be read to rule out a "
                    "rewrite of the base branch")
    return panel_round_merge_base(reviews, poster), ""


def cmd_approve_external(args) -> int:
    set_output("outcome", "error")
    axes = [a.strip().lower() for a in (args.axes or "").split(",") if a.strip()]
    if not axes or any(a not in EXTERNAL_AXES for a in axes):
        print(f"::error::--axes must name some of {', '.join(EXTERNAL_AXES)}, got {args.axes!r}")
        return 2
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit_sha or ""):
        print(f"::error::--commit-sha must be a full 40-hex SHA, got {args.commit_sha!r}")
        return 2
    # An empty login matches no review, so every withdrawal below would silently
    # be a no-op and leave an earlier approval standing.
    if not (args.approver_login or "").strip():
        print("::error::--approver-login is empty; refusing to run without an identity to withdraw approvals for")
        return 2
    try:
        with open(args.decision, encoding="utf-8") as f:
            decision = json.load(f)
    except (OSError, ValueError):
        decision = None
    try:
        pr = read_pr(args.repo, args.pr_number)
        live_head, live_base = pr_head_base(pr)
        if not live_labels_readable(pr):
            # The veto below must be read, not assumed absent.
            raise ValueError("the PR payload carries no label list")
        human_review = has_label(pr, HUMAN_REVIEW_LABEL)
        vetoed = has_label(pr, SKIP_REVIEW_LABEL)
    except (RuntimeError, ValueError) as e:
        print(f"::error::Could not read the PR state: {e}")
        withdraw_own_approvals(args)
        external_block(args, "error", decision, "")
        return 1
    # The veto is PR-wide, so it outranks `superseded`: that path withdraws only
    # what is stale against the live head, and would leave an approval already
    # standing on the live head in place on a vetoed PR.
    # The hand-off outranks it too: a superseded outcome posts a block, which
    # a PR handed to a human must not keep (BE-19492).
    if vetoed:
        outcome, why = "vetoed", f"the PR is labelled `{SKIP_REVIEW_LABEL}`"
    elif human_review:
        outcome, why = "needs_human", f"the PR is labelled `{HUMAN_REVIEW_LABEL}`"
    elif live_head != args.commit_sha:
        outcome, why = "superseded", f"the PR head moved from {args.commit_sha[:7]} to {live_head[:7] or '?'}"
    elif live_base != args.base_ref:
        # Same head, different base: the axes diffed against a base the PR no
        # longer targets, so their verdicts are about a diff nobody reviewed.
        outcome, why = "retargeted", "the PR base changed since the axes ran"
    elif not external_decision_approves(decision, axes):
        outcome, why = "not_approved", "the axes did not approve"
    else:
        outcome, why = "approved", ""
    panel_merge_base, rewritten = "", False
    if outcome == "approved":
        # Same ref name, rewritten branch: the axes' verdicts hold for a diff
        # the panel never read (external_base_rewrite), so it is a retarget too.
        panel_merge_base, why = external_panel_merge_base(args)
        why = why or external_base_rewrite(args, pr, panel_merge_base)
        if why:
            outcome, rewritten = "retargeted", True
    if outcome != "approved":
        set_output("outcome", outcome)
        emit(f"ℹ️ **cursor-approve: no approval** — {why}.")
        if rewritten:
            # Every approval of this head was signed against the old base
            # branch, and no run reading this panel round can pass this check
            # now, so none of them is current.
            rc = withdraw_own_approvals(args, STALE_MESSAGE)
        elif outcome in SUPERSEDED_OUTCOMES and live_head:
            # A newer head or base is a newer run's to judge: withdraw only what
            # is stale against the LIVE head and base, so a decide that finishes
            # late cannot dismiss an approval that run already posted.
            rc = withdraw_own_approvals(args, STALE_MESSAGE, live_head, live_base)
        elif outcome == "vetoed":
            rc = withdraw_own_approvals(args, SKIP_REVIEW_MESSAGE)
        else:
            rc = withdraw_own_approvals(args)
        if external_block(args, outcome, decision, why, live_head):
            rc = 1
        return rc

    # BE-20585: as cmd_decide, the merge base this approval's round diffed against.
    body = render_external_body(args.card_url, args.commit_sha, args.base_ref,
                                (getattr(args, "threshold", "") or "").strip().lower(),
                                merge_base=approval_merge_base(args, pr))
    try:
        posted = json.loads(
            gh(
                ["api", "-X", "POST", f"repos/{args.repo}/pulls/{args.pr_number}/reviews", "--input", "-"],
                {"commit_id": args.commit_sha, "event": APPROVE, "body": body},
            )
        )
        # As cmd_decide: the id is what a late veto or move dismisses by, so a
        # `gh` that exits 0 without one is an ambiguous POST, not a success.
        if not isinstance(posted, dict) or posted.get("id") is None:
            raise ValueError(f"the review POST returned no review id ({type(posted).__name__})")
    except (RuntimeError, ValueError) as e:
        if "own pull request" in str(e).lower():
            set_output("outcome", "own_pr")
            emit(f"ℹ️ **cursor-approve: skipped** — the approver authored this PR ({e}).")
            return 0
        print(f"::error::Could not submit the APPROVE review: {e}")
        withdraw_own_approvals(args)
        external_block(args, "error", decision, "")
        return 1

    # Same read → POST race cmd_decide closes: re-read after the write.
    try:
        pr_now = read_pr(args.repo, args.pr_number)
        head_now, base_now = pr_head_base(pr_now)
        labelled_now = has_label(pr_now, HUMAN_REVIEW_LABEL)
        # An unreadable label list cannot clear the veto: withdraw, but under
        # its own cause rather than claiming a label nobody applied.
        labels_unreadable = not live_labels_readable(pr_now)
        vetoed_now = has_label(pr_now, SKIP_REVIEW_LABEL)
    except (RuntimeError, ValueError):
        head_now = base_now = pr_now = None
        labelled_now = vetoed_now = labels_unreadable = False
    moved = head_now != args.commit_sha or base_now != args.base_ref
    if not moved and panel_merge_base and (_str_field(pr_now, "base", "sha").lower()
                                           != _str_field(pr, "base", "sha").lower()):
        # The base tip moved during the POST: re-check it still holds the panel
        # round's merge base, so a same-name rewrite withdraws the approval.
        moved = rewritten = bool(external_base_rewrite(args, pr_now, panel_merge_base))
    if moved or labelled_now or vetoed_now or labels_unreadable:
        # Veto, then hand-off, first, as before the POST.
        if vetoed_now:
            outcome, message = "vetoed", SKIP_REVIEW_MESSAGE
        elif labelled_now:
            outcome, message = "needs_human", HUMAN_REVIEW_MESSAGE
        elif moved:
            # `retargeted` only when the re-read SHOWS the head unchanged: an
            # unreadable PR (head_now None) stays `superseded`, as before the
            # split, rather than reporting a retarget nobody observed.
            retargeted = head_now == args.commit_sha
            outcome, message = ("retargeted" if retargeted else "superseded"), STALE_MESSAGE
        else:
            outcome, message = "error", LABELS_UNREADABLE_MESSAGE
        set_output("outcome", outcome)
        try:
            dismiss(args.repo, args.pr_number, posted["id"], message)
        except RuntimeError as e:
            print(f"::error::The PR changed while the approval was posted, and withdrawing it failed: {e}. {DISMISS_PERMISSION_HINT}")
            return 1
        if outcome in ("vetoed", "error") or rewritten:
            # Not only the review just posted: any other standing approval by
            # this identity (an earlier run's, or one posted concurrently) would
            # still count toward branch protection on a PR that cannot be cleared.
            # A rewritten base likewise voids every approval of this head, as
            # before the POST — and one left standing would also let
            # external_block's own_approval_on skip the block below.
            if withdraw_own_approvals(args, message):
                return 1
        # The withdrawn approval leaves the PR unblocked unless this does.
        blocked = external_block(args, outcome, decision, "the PR head or base moved while the approval was being posted",
                                 head_now or "")
        if outcome == "error":
            print(f"::error::{LABELS_UNREADABLE_MESSAGE}")
            return 1
        emit("ℹ️ **cursor-approve: withdrawn** — the PR changed while the approval was being posted.")
        return 1 if blocked else 0
    set_output("outcome", "approved")
    emit("✅ **cursor-approve: APPROVE**")
    # Withdraw a standing request for changes an earlier no-decision round left
    # (BE-19489) — the same path cursor-review's own approving decide takes.
    # Not fatal: the APPROVE, as this identity's latest review, already
    # supersedes it.
    dismiss_own_change_requests(args, APPROVED_LATER_MESSAGE, older_than=posted["id"])
    # Only here, exactly as cmd_decide: the APPROVE is posted AND the head/base
    # re-check passed. Never fatal, never undoes the approval (see
    # resolve_eligible_threads). Without a threshold there is no "at or below"
    # to resolve against, so nothing is resolved.
    threshold = (getattr(args, "threshold", "") or "").strip()
    if threshold:
        try:
            threshold = validate_threshold(threshold)
        except ValueError as e:
            print(f"::warning::Auto-resolve: skipped — {e}")
            return 0
        # The scope the cursor-review round actually gated under (its
        # `approve_scope_effective` output), so a marked non-gating thread is
        # exempt here exactly when it was exempt in that round's decide. Empty or
        # absent is `full`; an unknown value is `full` too, never `delta`.
        try:
            scope = validate_scope(getattr(args, "approve_scope", "") or "")
        except ValueError as e:
            print(f"::warning::Auto-resolve: {e}; resolving as `{SCOPE_FULL}`")
            scope = SCOPE_FULL
        resolve_eligible_threads(args.repo, args.pr_number, getattr(args, "poster_login", "") or "",
                                 threshold, args.commit_sha, scope == SCOPE_DELTA)
    return 0


AXES_PENDING_MESSAGE = "cursor-approve's axes are judging this PR — auto-approve withdrawn until they agree."


def cmd_withdraw(args) -> int:
    """cursor-approve.yml's start phase: withdraw this identity's own marked
    approvals before the axes run. Unless the caller passes cursor-review
    `defer_approval: true` (``--defer-approval``), its `decide` has ALREADY
    approved when it reports `approve_gate == 'pass'`, so without this the axes
    would judge a PR that is approved for their whole run, and branch protection
    or auto-merge could land it before a red axis withdrew the approval. With
    defer on it is a backstop.

    With ``--approve-gate capped`` it also withdraws this identity's standing
    REQUEST_CHANGES (BE-19492): when the round cap is what labelled the PR, no
    `decide` ran to do it, and no round will approve a PR handed to a human.
    The gate is the caller's word, so the label is re-read off the live PR
    first. A failure is red, but the start card still runs (its `if:`).

    ``--approve-gate pending`` is cursor-review's `axes_alongside_panel` start,
    run while its panel still is: treated as ``pass``. Only this identity's own
    approvals are withdrawn; a standing REQUEST_CHANGES stays, for the panel's
    decide to dismiss when the round passes."""
    if not (args.approver_login or "").strip():
        print("::error::--approver-login is empty; refusing to run without an identity to withdraw approvals for")
        return 2
    gate = (getattr(args, "approve_gate", "") or "").strip()
    if gate == GATE_PENDING:
        gate = GATE_PASS
    rc = withdraw_own_approvals(args, AXES_PENDING_MESSAGE)
    if gate == GATE_CAPPED:
        if withdraw_handed_off_change_requests(args, HUMAN_REVIEW_MESSAGE, HUMAN_REVIEW_LABEL):
            rc = 1
    return rc


def cmd_resolve_below(args) -> int:
    """`resolve_below_threshold_on_post`: right after a round's review is
    posted, resolve the poster's own at-or-below-threshold threads and reply that
    they will not be actioned — whatever the round decided (approve, request
    changes, no decision, deferred to cursor-approve's axes), and whatever else
    is open. Such a finding never gates, so leaving it open only makes the
    author (or an agent) spend a pass on it, and a reply in it then stops the
    approve-time sweep from ever resolving it.

    Per-thread eligibility is classify_thread's, unchanged: the poster's own
    thread, badged at or below the threshold, unresolved, nobody else spoke,
    not marked non-gating. Nothing is resolved while the PR carries
    `needs-human-review` or `skip-cursor-review`, or when its labels cannot be
    read. Never fatal: always returns 0.
    """
    try:
        threshold = validate_threshold((args.threshold or "").strip())
    except ValueError as e:
        print(f"::warning::Resolve-below: skipped — {e}")
        return 0
    try:
        pr_now = read_pr(args.repo, args.pr_number)
    except (RuntimeError, ValueError) as e:
        print(f"::warning::Resolve-below: skipped — could not read the PR: {e}")
        return 0
    if not live_labels_readable(pr_now):
        print("::warning::Resolve-below: skipped — the PR's labels could not be read.")
        return 0
    for label in (HUMAN_REVIEW_LABEL, SKIP_REVIEW_LABEL):
        if has_label(pr_now, label):
            emit(f"Resolve-below: skipped — the PR carries `{label}`, so its threads are left for a person.")
            return 0
    try:
        scope = validate_scope(getattr(args, "approve_scope", "") or "")
    except ValueError as e:
        print(f"::warning::Resolve-below: {e}; resolving as `{SCOPE_FULL}`")
        scope = SCOPE_FULL
    resolve_eligible_threads(args.repo, args.pr_number, args.poster_login or "", threshold, args.commit_sha,
                             scope == SCOPE_DELTA, all_or_nothing=False, reply=on_post_reply)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("decide")
    d.add_argument("--threshold", required=True)
    d.add_argument("--findings", required=True)
    d.add_argument("--repo", required=True)
    d.add_argument("--pr-number", required=True)
    d.add_argument("--commit-sha", required=True)
    d.add_argument("--judge-status", default="")
    d.add_argument("--delivered", default="")
    d.add_argument("--ungated", default="0")
    d.add_argument("--approver-login", required=True)
    d.add_argument("--reviewed-diff", required=True)
    # The base the panel diffed against (the triggering event's base.ref).
    d.add_argument("--base-ref", required=True)
    # The login that posts cursor-review findings (the bot_app_id App's
    # `<slug>[bot]`, else github-actions[bot]). On APPROVE, only threads it
    # started are auto-resolved; empty = resolve nothing.
    d.add_argument("--poster-login", default="")
    # `true` = report the gate but never post an APPROVE (see the docstring).
    d.add_argument("--defer-approval", default="")
    d.add_argument("--approve-scope", default=SCOPE_FULL)
    d.add_argument("--incremental", default="")
    d.add_argument("--incremental-state", default="")
    d.add_argument("--ledger", default="")
    d.add_argument("--open-anchors", default="", help="post-review's --open-anchors-out snapshot")
    # approve_max_failed_reviewers: errored panel cells to tolerate (see panel_gate).
    d.add_argument("--max-failed-reviewers", default="0")
    # consolidate's panel_inconsistent output (aggregate-panel.py): `true` withholds.
    d.add_argument("--panel-inconsistent", default="")
    # approve_authors, as resolved by the workflow's `gate` job: `false` = the PR
    # author is not listed, so auto-approve is off for this PR. Anything else
    # (including the default empty) = decide as usual.
    d.add_argument("--author-enabled", default="")
    d.add_argument("--pr-author", default="")
    # For the status card decide writes every round (round-cap's next_round /
    # max_rounds, and this run's URL). All optional: they only label the card.
    # `true` = write the card (the workflow always passes it); anything else
    # leaves the PR's comments alone, e.g. a local run.
    d.add_argument("--card", default="")
    d.add_argument("--round", default="")
    d.add_argument("--max-rounds", default="")
    d.add_argument("--run-url", default="")
    # cursor-review's `review_label`, named in the next-step line; '' = the default.
    d.add_argument("--review-label", default="")
    # Whether the token decide holds can start a run by relabelling (BE-19526):
    # `false` on the GITHUB_TOKEN fallback, which applies labels that fire
    # nothing. Fails closed: only an explicit `true` retries.
    d.add_argument("--can-relabel", default="false")
    # Whether a round that could not decide because reviewers ERRORED may be
    # re-run on the same commit (the caller's `auto_retry_errored_rounds`).
    # Fails closed, like --can-relabel: only an explicit `true`.
    d.add_argument("--retry-errored-rounds", default="false")
    # Announced on the card, not waited for here — the `auto-retry` job waits.
    d.add_argument("--retry-delay-minutes", default="0")
    s = sub.add_parser("dismiss-stale")
    s.add_argument("--repo", required=True)
    s.add_argument("--pr-number", required=True)
    # Empty = the approver identity is not available to this run: dismiss
    # nothing, and go red over any stale marked approval.
    s.add_argument("--approver-login", required=True)
    s.add_argument("--all-approvals", action="store_true")
    # The event's head: used ONLY when the live PR head cannot be read.
    s.add_argument("--head-sha", default="")
    # The caller's approve_max_severity. Passed but empty = auto-approve is
    # off, so its standing requests for changes are withdrawn; absent = unknown.
    s.add_argument("--threshold", default=None)
    c = sub.add_parser("round-cap")
    c.add_argument("--repo", required=True)
    c.add_argument("--pr-number", required=True)
    c.add_argument("--max-rounds", required=True)
    c.add_argument("--threshold", default="")
    c.add_argument("--poster-login", required=True)
    e = sub.add_parser("approve-external")
    e.add_argument("--repo", required=True)
    e.add_argument("--pr-number", required=True)
    e.add_argument("--commit-sha", required=True)
    e.add_argument("--axes", required=True)
    e.add_argument("--decision", required=True)
    e.add_argument("--approver-login", required=True)
    e.add_argument("--base-ref", required=True)
    e.add_argument("--card-url", default="")
    # cursor-review's `approve_max_severity` and poster login (as for decide):
    # on an APPROVE that stands, the poster's own at-or-below-threshold threads
    # are auto-resolved. Either empty = resolve nothing.
    e.add_argument("--threshold", default="")
    e.add_argument("--poster-login", default="")
    # cursor-review's `approve_scope_effective`: `delta` exempts marked
    # non-gating threads from blocking resolution, as decide did. Default `full`.
    e.add_argument("--approve-scope", default=SCOPE_FULL)
    # BE-20262: the card after a dismissal, and whether to start the next round.
    s.add_argument("--approve-authors", default="")
    s.add_argument("--max-rounds", default="0")
    s.add_argument("--poster-login", default="github-actions[bot]")
    s.add_argument("--review-label", default="")
    s.add_argument("--auto-rereview", default="false")
    s.add_argument("--auto-rereview-delay-minutes", default="0")
    s.add_argument("--can-relabel", default="false")
    s.add_argument("--run-without-label", default="false")
    # BE-20585: re-approve instead of dismissing when the push left the PR's
    # own changes identical; posts only when --event-name is pull_request_target.
    s.add_argument("--carry-forward", default="false")
    s.add_argument("--carry-forward-regenerated-globs", default="")
    s.add_argument("--event-name", default="")
    # `approve_only_on_push`: only the stale card's next-step sentence.
    s.add_argument("--approve-only", default="false")
    s.add_argument("--approve-only-delay-minutes", default="0")
    q = sub.add_parser("auto-rereview")
    q.add_argument("--repo", required=True)
    q.add_argument("--pr-number", required=True)
    q.add_argument("--head-sha", required=True)
    q.add_argument("--approver-login", required=True)
    q.add_argument("--poster-login", required=True)
    q.add_argument("--review-label", default="")
    q.add_argument("--max-rounds", default="0")
    o = sub.add_parser("approve-only")
    o.add_argument("--stage", required=True)
    o.add_argument("--repo", required=True)
    o.add_argument("--pr-number", required=True)
    o.add_argument("--head-sha", required=True)
    o.add_argument("--approver-login", required=True)
    o.add_argument("--review-label", default="")
    o.add_argument("--threshold", default="")
    o.add_argument("--approve-authors", default="")
    # `approve_only_max_runs`: re-checks per panel round.
    o.add_argument("--max-runs", default="0")
    # The last round of `max_rounds` is the human's: no re-check after it.
    o.add_argument("--max-rounds", default="0")
    # Announced on the card at `check`, not waited for here — the job waits.
    o.add_argument("--delay-minutes", default="0")
    # `approve_only_paths`: when non-empty, the axes re-check a push only when
    # every file it changed since the reviewed commit matches a glob.
    o.add_argument("--approve-only-paths", default="")
    # The panel's posting identity: only its rounds anchor that scope.
    o.add_argument("--poster-login", default="")
    r = sub.add_parser("auto-retry")
    r.add_argument("--repo", required=True)
    r.add_argument("--pr-number", required=True)
    r.add_argument("--review-label", default="")
    w = sub.add_parser("withdraw")
    w.add_argument("--repo", required=True)
    w.add_argument("--pr-number", required=True)
    w.add_argument("--approver-login", required=True)
    # cursor-review's approve_gate: `capped` also withdraws the standing block.
    w.add_argument("--approve-gate", default="")
    b = sub.add_parser("resolve-below")
    b.add_argument("--threshold", required=True)
    b.add_argument("--repo", required=True)
    b.add_argument("--pr-number", required=True)
    b.add_argument("--commit-sha", required=True)
    b.add_argument("--poster-login", required=True)
    b.add_argument("--approve-scope", default=SCOPE_FULL)
    args = parser.parse_args()
    if args.cmd == "resolve-below":
        return cmd_resolve_below(args)
    if args.cmd == "approve-external":
        return cmd_approve_external(args)
    if args.cmd == "withdraw":
        return cmd_withdraw(args)
    if args.cmd == "round-cap":
        return cmd_round_cap(args)
    if args.cmd == "auto-retry":
        return cmd_auto_retry(args)
    if args.cmd == "auto-rereview":
        return cmd_auto_rereview(args)
    if args.cmd == "approve-only":
        return cmd_approve_only(args)
    return cmd_decide(args) if args.cmd == "decide" else cmd_dismiss_stale(args)


if __name__ == "__main__":
    sys.exit(main())
