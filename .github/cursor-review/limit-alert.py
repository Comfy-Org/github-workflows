#!/usr/bin/env python3
"""One operator alert per Cursor usage-limit / billing event.

A shared Cursor team-account cap fails EVERY panel cell on EVERY PR until it
resets, and the only people told were the PR authors, one DM each, who cannot
lift it. cell-error.py now writes `error_class` / `error_reset` into a Cursor
cell's findings artifact; this reads those artifacts in the `limit-alert` job
and tells an operator ONCE per event. The alertable classes and their wording
are cell-error.py's own, loaded by path as the other readers load it, so the
alert and the artifact cannot drift apart.

TWO MODES.

``plan`` scans the downloaded `findings-*/findings.json` artifacts. When any
cell carries `error_class` `usage_limit` or `billing`, it picks ONE event
(`usage_limit` wins over `billing`; within a class the earliest window), writes
`alert=true`, `class`, `window`, `cells` and `key` to $GITHUB_OUTPUT. The key is
`cursor-review-limit-alert-<class>-<window>` — see ``dedup_key``.

``send`` always writes the classified cause to $GITHUB_STEP_SUMMARY. With
``--already-sent true`` (the job's cache hit) it stops there. Otherwise it
posts the event to the Slack channel in ``SLACK_ALERT_CHANNEL`` via
chat.postMessage with ``SLACK_BOT_TOKEN`` — once conversations.info has
confirmed it is a channel, not a DM or multi-person DM — and writes `sent=true` only when
Slack answered ok, so the job saves the dedup key only for an alert that landed.
With either unset it skips the notice and exits 0. It never DMs anyone.

DEDUP is the job's: `actions/cache/restore` with `lookup-only` on ``key``; a hit
passes ``--already-sent true``, and a miss whose alert landed runs
`actions/cache/save`. GitHub scopes a cache to the
caller REPO and the run's ref, so this is one alert per repo per event for a
`pull_request_target` caller (the base branch's scope, which every PR's run
reads), but one per PR per event for a `pull_request` caller (each PR's merge
ref is its own scope). Never fleet-wide. Two concurrent first runs can both
miss and both send.

THE WINDOW. The `error_reset` date when it parses as one — the ISO date
cell-error.py quoted, or its `Dec 1 UTC` first-of-month form resolved to the
next such date — otherwise the current UTC month. A date more than
``MAX_AHEAD_DAYS`` out or more than a day past is not believed either, and
falls back to the month.

TRUST. The fields are FORGEABLE: the cell's agent runs `--trust` with shell
access and can write its own findings.json, so a prompt-injected cell can claim
a limit that never happened. So nothing free-form reaches the alert, the
summary or the log: the class must be one of ``ALERT_CLASSES``, the window is
re-rendered from parsed integers, and the only other text (the repo name, a
Slack error code) is reduced to a bounded `[A-Za-z0-9._/-]` set. The `error`
excerpt is never read. What a forged record CAN do, per cache scope: send a
misleading alert for every window it can name — each class times about 64
believable dates plus the month fallback, so on the order of 130 — and, worse,
cache the very key a genuine event in that window will build, so the real cap
then hits the cache and is not re-sent. A cache hit therefore prints a
``::warning::`` (an annotation on the run, not just a summary line) naming the
key, so a suppressed event is still visible to whoever opens a failed run.

DIAGNOSTIC ONLY: both modes exit 0 on anything — a missing, oversized,
non-JSON or symlinked artifact, a Slack outage. The panel's pass/fail stays
with the panel.

Usage:
    limit-alert.py plan --panel-dir /tmp/panel
    limit-alert.py send --class usage_limit --window 2026-12-01 --cells 6
"""

import argparse
import datetime
import importlib.util
import json
import os
import re
import stat
import sys
import urllib.request

# What the vocabulary was before cell-error.py owned it here; used ONLY when
# that module will not load. A diagnostic job never dies on an import.
_FALLBACK_CLASSES = ("usage_limit", "billing")
_FALLBACK_CAUSE = {
    "usage_limit": "Cursor usage limit reached",
    "billing": "Cursor billing error",
}
_CLASS_NAME = re.compile(r"[a-z_]{1,32}")


def _load_cell_error():
    """cell-error.py, the WRITER of `error_class` / `error_reset`, loaded by
    path (the file name has a hyphen) — or None, and the literals above stand
    in."""
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cell-error.py")
        spec = importlib.util.spec_from_file_location("cell_error", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception as e:  # noqa: BLE001 — never a traceback, see the docstring
        print(f"Could not load cell-error.py; alerting on the built-in classes: {e}", file=sys.stderr)
        return None


def _vocabulary(module):
    """(ALERT_CLASSES, cause) as cell-error.py spells them, else the fallback pair.

    Both halves come from the same place or neither does, so the alert can
    never name a class the artifact does not write. Order is the writer's —
    ``pick`` reads it as the precedence, usage_limit before billing.
    """
    if module is None:
        return _FALLBACK_CLASSES, dict(_FALLBACK_CAUSE)
    try:
        classes = tuple(module.ALERT_CLASSES)
        cause = {kind: module.PREFIX[kind] for kind in classes}
    except Exception as e:  # noqa: BLE001 — see `_load_cell_error`
        print(f"cell-error.py has no usable alert vocabulary; alerting on the built-in classes: {e}",
              file=sys.stderr)
        return _FALLBACK_CLASSES, dict(_FALLBACK_CAUSE)
    # A class name reaches `$GITHUB_OUTPUT`, the cache key and `::warning::`
    # lines, so it must stay as inert as the literals it replaced.
    if not classes or not all(
        isinstance(kind, str) and _CLASS_NAME.fullmatch(kind) and isinstance(cause[kind], str)
        for kind in classes
    ):
        print("cell-error.py's alert vocabulary is malformed; alerting on the built-in classes",
              file=sys.stderr)
        return _FALLBACK_CLASSES, dict(_FALLBACK_CAUSE)
    return classes, cause


ALERT_CLASSES, CAUSE = _vocabulary(_load_cell_error())
KEY_PREFIX = "cursor-review-limit-alert"
MAX_FINDINGS = 8 * 1024 * 1024
MAX_CELLS = 64
MAX_LABEL = 80
MAX_AHEAD_DAYS = 62
SLACK_URL = "https://slack.com/api/chat.postMessage"
SLACK_INFO_URL = "https://slack.com/api/conversations.info"
SLACK_TIMEOUT = 15

_MONTHS = {
    name: index
    for index, name in enumerate(
        ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
        start=1,
    )
}
# cell-error.py's two reset shapes, anchored, and deliberately more tolerant
# than the writer (any day of the month, not just the 1st); the tests pin that
# every shape `reset_hint` writes still parses here. `[0-9]`, not `\d`: `\d`
# matches any Unicode digit.
_ISO_DATE = re.compile(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})(?:[T ]|$)")
_MONTH_DAY = re.compile(r"^([A-Z][a-z]{2}) ([0-9]{1,2}) UTC$")
# What a window may look like once rendered: `YYYY-MM` or `YYYY-MM-DD`.
_WINDOW = re.compile(r"^[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?$")
_LABEL_UNSAFE = re.compile(r"[^A-Za-z0-9._/-]")


def month_window(now: datetime.datetime) -> str:
    return f"{now.year:04d}-{now.month:02d}"


def reset_window(reset, now: datetime.datetime) -> str:
    """The dedup window for one `error_reset` value: a date, or the month."""
    fallback = month_window(now)
    if not isinstance(reset, str):
        return fallback
    reset = reset.strip()
    day = None
    match = _ISO_DATE.match(reset)
    if match:
        try:
            day = datetime.date(*(int(part) for part in match.groups()))
        except ValueError:
            return fallback
    else:
        match = _MONTH_DAY.match(reset)
        if not match or match.group(1) not in _MONTHS:
            return fallback
        month, dom = _MONTHS[match.group(1)], int(match.group(2))
        # No year in this form: the next such date on or after yesterday, the
        # same one-day grace the ISO form gets below, so a retry the day after
        # a `Dec 1 UTC` reset keeps `2026-12-01` rather than the month.
        floor = now.date() - datetime.timedelta(days=1)
        for year in (floor.year, floor.year + 1):
            try:
                candidate = datetime.date(year, month, dom)
            except ValueError:
                return fallback
            if candidate >= floor:
                day = candidate
                break
    if day is None:
        return fallback
    delta = (day - now.date()).days
    if delta < -1 or delta > MAX_AHEAD_DAYS:
        return fallback
    return day.isoformat()


def dedup_key(kind: str, window: str) -> str:
    """`cursor-review-limit-alert-<class>-<window>`; ValueError on anything else."""
    if kind not in ALERT_CLASSES or not _WINDOW.match(window or ""):
        raise ValueError("not an alertable event")
    return f"{KEY_PREFIX}-{kind}-{window}"


def safe_label(value) -> str:
    text = _LABEL_UNSAFE.sub("?", str(value))
    return text[:MAX_LABEL] or "?"


def _read_record(path: str):
    """findings.json as a dict, or None. Regular files only, never a symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FINDINGS:
            return None
        with os.fdopen(fd, "rb") as handle:
            fd = None
            data = handle.read(MAX_FINDINGS + 1)
    except OSError:
        return None
    finally:
        if fd is not None:
            os.close(fd)
    try:
        record = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return record if isinstance(record, dict) else None


def collect(panel_dir: str, now: datetime.datetime) -> list:
    """[(class, window)] for every alertable cell under ``panel_dir``."""
    try:
        names = sorted(os.listdir(panel_dir))
    except OSError:
        return []
    events = []
    # Filter BEFORE capping, so unrelated entries cannot push real cells out.
    for name in [n for n in names if n.startswith("findings-")][:MAX_CELLS]:
        record = _read_record(os.path.join(panel_dir, name, "findings.json"))
        if record is None or record.get("status") == "ok":
            continue
        kind = record.get("error_class")
        if kind not in ALERT_CLASSES:
            continue
        events.append((kind, reset_window(record.get("error_reset"), now)))
    return events


def pick(events: list):
    """The ONE event this run alerts on, and how many cells reported it.

    Within the winning class a dated window beats the month fallback (`2026-11`
    would otherwise sort before `2026-11-20`), so one undated cell cannot hide a
    reported reset or mint a second key for the same event; the earliest date
    breaks ties.
    """
    if not events:
        return None
    kind, window = min(events, key=lambda e: (ALERT_CLASSES.index(e[0]), len(e[1]) != 10, e[1]))
    cells = sum(1 for e in events if e[0] == kind and e[1] == window)
    return kind, window, cells


def describe(kind: str, window: str, cells: int) -> str:
    """The classified cause, built only from validated parts."""
    dedup_key(kind, window)  # validates both
    until = f"until {window}" if len(window) == 10 else f"for {window} (no reset date reported)"
    plural = "cell" if cells == 1 else "cells"
    return (
        f"{CAUSE[kind]}: {int(cells)} panel {plural} failed with `{kind}`, {until}. "
        "Every Cursor-hosted review in this repo fails until the cap resets or the "
        "account is topped up. The class is read from model-writable artifacts, so "
        "confirm it in the run log's `Classify cell error` step."
    )


def _append(path, text: str) -> None:
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)
    except OSError:
        pass


def _summary(kind: str, window: str, cells: int, note: str) -> None:
    _append(
        os.environ.get("GITHUB_STEP_SUMMARY"),
        f"### Cursor review: operator alert\n\n{describe(kind, window, cells)}\n\n{note}\n",
    )


def run_url() -> str:
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if not re.match(r"^https://[A-Za-z0-9.-]+$", server) or not re.match(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$", repo) \
            or not run_id.isdigit():
        return ""
    return f"{server}/{repo}/actions/runs/{run_id}"


def is_channel(token: str, channel: str) -> bool:
    """True only when conversations.info names ``channel`` a channel, not a DM.

    An id's prefix cannot tell a multi-person DM from a private channel (both
    can be `G…`), so ask Slack. Fails closed: a lookup error, a missing scope
    or a reply without both flags explicitly false is not a channel.
    """
    request = urllib.request.Request(
        f"{SLACK_INFO_URL}?channel={channel}",
        headers={"Authorization": f"Bearer {token}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=SLACK_TIMEOUT) as response:
            body = json.loads(response.read(64 * 1024).decode("utf-8"))
    except Exception:  # noqa: BLE001 — delivery is best-effort, see the docstring
        print("Slack channel lookup failed (transport); not sending")
        return False
    if not isinstance(body, dict) or body.get("ok") is not True:
        error = body.get("error") if isinstance(body, dict) else None
        print(f"Slack channel lookup rejected ({safe_label(error or 'unknown')}); not sending")
        return False
    info = body.get("channel")
    if not isinstance(info, dict) or info.get("is_im") is not False or info.get("is_mpim") is not False:
        print("SLACK_ALERT_CHANNEL is a direct message, not a channel; not sending")
        return False
    return True


def post(token: str, channel: str, text: str) -> bool:
    payload = json.dumps({"channel": channel, "text": text, "unfurl_links": False}).encode("utf-8")
    request = urllib.request.Request(
        SLACK_URL,
        data=payload,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=SLACK_TIMEOUT) as response:
            body = json.loads(response.read(64 * 1024).decode("utf-8"))
    except Exception:  # noqa: BLE001 — delivery is best-effort, see the docstring
        print("Slack alert delivery failed (transport); not saving the dedup key")
        return False
    if isinstance(body, dict) and body.get("ok") is True:
        return True
    error = body.get("error") if isinstance(body, dict) else None
    print(f"Slack alert rejected ({safe_label(error or 'unknown')}); not saving the dedup key")
    return False


def cmd_plan(args, now: datetime.datetime) -> int:
    chosen = pick(collect(args.panel_dir, now))
    out = os.environ.get("GITHUB_OUTPUT")
    if chosen is None:
        _append(out, "alert=false\n")
        print("No usage_limit / billing cell in this panel")
        return 0
    kind, window, cells = chosen
    key = dedup_key(kind, window)
    _append(out, f"alert=true\nclass={kind}\nwindow={window}\ncells={cells}\nkey={key}\n")
    print(f"Limit event: class={kind} window={window} cells={cells} key={key}")
    return 0


def cmd_send(args, now: datetime.datetime) -> int:
    kind, window = args.kind, args.window
    try:
        dedup_key(kind, window)
        cells = max(0, min(int(args.cells), MAX_CELLS))
    except (ValueError, TypeError):
        print("Not an alertable event; nothing sent")
        return 0
    if args.already_sent == "true":
        _summary(kind, window, cells, f"Operator alert already sent for this window (dedup key `{dedup_key(kind, window)}` is cached); not re-sent.")
        print(f"::warning::Cursor {kind} reported for window {window}, but its operator alert was NOT re-sent: "
              f"dedup key {dedup_key(kind, window)} is already cached. The class is model-writable, so an earlier "
              "alert for this key may have been forged; confirm in the Classify cell error step.")
        return 0
    token = os.environ.get("SLACK_BOT_TOKEN", "").strip()
    channel = os.environ.get("SLACK_ALERT_CHANNEL", "").strip()
    if not token or not channel:
        _summary(kind, window, cells, "No operator alert sent: `SLACK_ALERT_CHANNEL` or `SLACK_BOT_TOKEN` is not set.")
        print("Operator alert not configured (needs SLACK_BOT_TOKEN + SLACK_ALERT_CHANNEL); cause written to the job summary")
        return 0
    # C / G conversation ids only: chat.postMessage to a D (DM), U or W (user)
    # id delivers a DM, and this never DMs anyone. A G id can also be a
    # multi-person DM, so `is_channel` then asks Slack which it is.
    if not re.match(r"^[CG][A-Z0-9]{7,19}$", channel):
        _summary(kind, window, cells, "No operator alert sent: `SLACK_ALERT_CHANNEL` is not a Slack channel id.")
        print("SLACK_ALERT_CHANNEL is not a Slack channel id (e.g. C0123456789); not sending")
        return 0
    if not is_channel(token, channel):
        _summary(kind, window, cells, "No operator alert sent: `SLACK_ALERT_CHANNEL` could not be confirmed as a "
                 "channel (not a DM); see the step log.")
        return 0
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    url = run_url()
    text = f":rotating_light: *cursor-review* in `{safe_label(repo)}`: {describe(kind, window, cells)}"
    if url:
        text += f"\n<{url}|View the run>"
    if post(token, channel, text):
        _append(os.environ.get("GITHUB_OUTPUT"), "sent=true\n")
        _summary(kind, window, cells, "Operator alert sent to Slack.")
        print("Operator alert sent")
    else:
        _summary(kind, window, cells, "Operator alert could not be delivered to Slack; see the step log.")
    return 0


def main(argv=None, now=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--panel-dir", required=True)
    send = sub.add_parser("send")
    send.add_argument("--class", dest="kind", default="")
    send.add_argument("--window", default="")
    send.add_argument("--cells", default="0")
    send.add_argument("--already-sent", default="false")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 0
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        return cmd_plan(args, now) if args.mode == "plan" else cmd_send(args, now)
    except Exception as exc:  # noqa: BLE001 — never fail the panel
        print(f"limit-alert: unexpected {type(exc).__name__}; skipped")
        return 0


if __name__ == "__main__":
    sys.exit(main())
