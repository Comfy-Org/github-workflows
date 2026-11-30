#!/usr/bin/env python3
"""Why a Cursor-hosted panel cell failed, written into its findings artifact.

A `review` cell whose `cursor-agent` hits a usage limit, a billing problem or
an auth failure exits early, and its uploaded artifact kept only the generic
pre-seeded `error` ("Cell did not complete structured output submission." /
"Cursor agent did not submit structured review output."). The real cause —
e.g. `ActionRequiredError: Monthly additional usage limit reached ...` — sat
only in the job log's `=== Stderr ===` dump, so nothing downstream of the
artifact could tell a spent budget from a stalled agent. This classifies it.

WHAT IT READS. The tail of the cell's stderr capture first, then the tail of
its stdout capture. stderr is where the CLI reports its own failures (and
where stop-on-submit.py writes its `stop-on-submit:` status lines, which are
skipped). stdout is the MODEL's text, which the PR under review can steer, so
from stdout only a line-anchored `<Name>Error: ` line outside a ``` / `~~~`
fence is accepted, alone, with no continuation lines — and only when the
stdout tail is the whole capture, since a cut-off head may have held the
opening fence. Every capture is opened O_NOFOLLOW | O_NONBLOCK and read only
when it is a regular file.

WHAT IT WRITES. Only when findings.json is a regular file holding a JSON object
whose `status` is not exactly `"ok"`: `error` becomes a stable, prefixed,
sanitized message, `error_class` one of ``CLASSES``, and `error_reset` the
reset hint when a usage_limit / billing message carried one. An `ok` record is
never touched, and a log with no recognised error leaves the generic message in
place. After the rewrite lands it prints one `::warning::` naming the class — built from the cell label, the
class and the reset hint only, never from the excerpt.

`RetriableError: [resource_exhausted]` is NOT classified here: that is Cursor's
transient capacity error, which stop-on-submit.py retries and warns about on
its own. A cell that exhausts those retries keeps the generic message.

SANITIZING. The excerpt goes into an artifact the judge reads and a log line,
so it is sanitized with agent-error.py's ``sanitize`` — imported, not copied —
which REPLACES disallowed characters, breaks `::` and `##[`, folds newlines and
bounds the length. Before that, tokens are redacted (`Bearer ...`, `sk-` /
`key_` / `crsr_`-style keys, auth headers), an organization / team / workspace
name and any email address are replaced, and an excerpt holding the step's own
``CURSOR_API_KEY`` — or any ``KEY_WINDOW``-char slice of it, mirroring
agent-error.py's ``_holds_key`` — is withheld entirely.

TRUST. The cell's agent runs `--trust` with shell access in this job, so it can
write both captures and findings.json itself: `error_class` is FORGEABLE by a
prompt-injected cell. It is an availability signal, never an input that may
widen an approval.

DIAGNOSTIC ONLY: it exits 0 on anything — a missing, truncated, invalid-UTF-8
or non-JSON file included. It runs in an `always()` step after the cell already
failed; the leg's pass/fail stays with `Fail the leg when the cell did not
submit`.

Usage:
    cell-error.py --cell adversarial/gpt-5.6 --stderr /tmp/review-stderr.txt \\
        --raw /tmp/review-raw.txt --findings /tmp/findings-out/findings.json
"""

import argparse
import contextlib
import datetime
import importlib.util
import json
import os
import re
import stat
import sys
import tempfile

# agent-error.py's `sanitize`, loaded by path (the file name has a hyphen). A
# failed load leaves it None, and `main` then rewrites nothing: an excerpt that
# cannot be sanitized by the shared rules does not get written at all.
try:
    _SPEC = importlib.util.spec_from_file_location(
        "agent_error",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent-error.py"),
    )
    _AGENT_ERROR = importlib.util.module_from_spec(_SPEC)
    _SPEC.loader.exec_module(_AGENT_ERROR)
    sanitize = _AGENT_ERROR.sanitize
except Exception:  # noqa: BLE001 — never a traceback, see the docstring
    sanitize = None

CLASSES = ("usage_limit", "billing", "auth", "cli_error")
# When several lines classify, the most specific wins; ties go to the LAST
# line, the one nearest the failure.
PRIORITY = {name: rank for rank, name in enumerate(reversed(CLASSES))}

PREFIX = {
    "usage_limit": "Cursor usage limit reached",
    "billing": "Cursor billing error",
    "auth": "Cursor authentication failed",
    "cli_error": "Cursor agent CLI error",
}

# Only these carry a reset time worth reporting.
RESET_CLASSES = ("usage_limit", "billing")

# The classes limit-alert.py pages an operator for, in its precedence order
# (first wins). Its own constant, not RESET_CLASSES: what carries a reset and
# who gets paged are separate decisions, and this order means something.
ALERT_CLASSES = ("usage_limit", "billing")

MAX_ERROR = 300
MAX_READ = 256 * 1024
MAX_REDACT = 4096
MAX_FINDINGS = 8 * 1024 * 1024
# stderr only: lines after an error line that still belong to its message (the
# CLI can wrap one), bounded so a long trace cannot pad the excerpt.
MAX_CONTINUATION = 2
KEY_WINDOW = 16

# `[0-9]`, not `\d`, and `[A-Za-z]`, not `\w`: in a str pattern those match any
# Unicode digit / letter.
ANCHORED = re.compile(r"^([A-Z][A-Za-z0-9]*Error): \S")
# stderr also carries a bare `Error: ...` / `error: ...` from the CLI itself.
BARE = re.compile(r"^(?:[Ee]rror|ERROR): \S")
TRANSIENT = re.compile(r"\bRetriableError\b|\[resource_exhausted\]")
WRAPPER = "stop-on-submit:"
# As in CommonMark, a fence may be indented by up to three spaces; group 1 is
# the marker run itself.
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")

_USAGE = re.compile(r"usage[ _-]limit|spend(?:ing)?[ _-]limit|usage cap", re.I)
_BILLING = re.compile(
    # Not a path segment: `.../billing/x.py` is no billing error.
    r"(?<![/\\])(?:billing|payment)(?![A-Za-z]*[/\\])|credit balance"
    r"|insufficient[ _](?:quota|credits?|funds)"
    r"|(?:status|http|code|error)[ :=]*402\b|subscription (?:has )?(?:expired|lapsed|inactive)",
    re.I,
)
_AUTH = re.compile(
    # A bare 401/403 counts only in an HTTP context: a port (`:403`) or an
    # amount (`$2,401`) is none.
    r"(?:status|http|code|error)[ :=]*40[13]\b|unauthori[sz]ed|unauthenticated|forbidden"
    r"|authentication|invalid[ _-]api[ _-]key|api[ _-]key (?:is )?(?:invalid|missing|revoked)",
    re.I,
)

_FIRST_OF_MONTH = re.compile(r"resets? on the 1st of (?:the|each|every) month", re.I)
# The gate's direct-Anthropic probe keeps the same shape of reset time. Read
# only for a usage_limit / billing message: an auth error's timestamp (`token
# expired at ...`) is no reset.
_ISO_RESET = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T| at )[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,9})?)?"
    r"(?: ?UTC|Z|[+-][0-9]{2}:?[0-9]{2})?"
)

_REDACTIONS = (
    (re.compile(r"\bBearer\s+\S+", re.I), "Bearer <redacted>"),
    (
        re.compile(
            # An auth scheme (`Basic`, `Digest`, ...) is redacted WITH its
            # credential, not left in front of it.
            r"\b(authorization|x-api-key|api[_-]?key|token)(\s*[:=]\s*)"
            r"(?:(?:basic|digest|token|bearer|negotiate|ntlm|apikey)\s+)?\S+",
            re.I,
        ),
        r"\1\2<redacted>",
    ),
    (re.compile(r"\b(?:sk|key|crsr)[-_][A-Za-z0-9_-]{8,}"), "<redacted>"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<email>"),
    # A provider message can name the organization it is billing; the gate's
    # probe withholds that, and so does this — best effort, over the shapes a
    # name arrives in: `organization: X` / `org_id=X` (a quoted X redacted
    # whole), a quoted name after the word, and an `org-...` id. A bare word
    # after "organization" is left alone: "This organization has been disabled" names nobody.
    (
        re.compile(
            r"\b(organi[sz]ation|org|team|workspace)((?:[ _-]?(?:id|name))?\s*[:=]\s*)"
            # Each quote kind may hold the OTHER: `"Acme's Project"` is one value.
            r"(?:\"[^\"]{1,80}\"|'[^']{1,80}'|\S+)",
            re.I,
        ),
        r"\1\2<redacted>",
    ),
    (
        re.compile(
            r"\b(organi[sz]ation|org|team|workspace)\s+(?:\"[^\"]{1,80}\"|'[^']{1,80}')",
            re.I,
        ),
        r"\1 <redacted>",
    ),
    (re.compile(r"\borg-[A-Za-z0-9]{6,}"), "<redacted>"),
)


# --- Reading the fields back (post-review.py's panel summary, auto-approve.py's
# card and standing review) ---
#
# A reader renders ONLY what is ours or regex-shaped: the class picks one of the
# fixed sentences below, and a reset is shown only when it fullmatches a shape
# `reset_hint` produces. The `error` excerpt is never rendered by a reader: it is
# cell-written text, and these sentences post under the bot and approver
# identities.

# What to do about each class a human can act on. `cli_error` is absent on
# purpose: "the CLI failed" carries no remedy beyond the run logs.
ADVICE = {
    "usage_limit": "re-run after reset or once the limit is raised",
    "billing": "re-run once billing is fixed",
    "auth": "re-run once the Cursor API key is fixed",
}
# How a failed cell is labelled in the panel summary, in place of `(error)`.
CLASS_LABEL = {
    "usage_limit": "usage limit",
    "billing": "billing error",
    "auth": "auth error",
    "cli_error": "CLI error",
}
_RESET_SHAPE = re.compile(r"[A-Z][a-z]{2} 1 UTC|" + _ISO_RESET.pattern)


def cell_class(cell) -> str:
    """The cell's `error_class` when a reader may show it, else "".

    Only an errored (`status: "error"`) Cursor-hosted cell's: a `mismatch`
    record is not its own cell's, and a direct-API cell's failure is no Cursor
    one.
    """
    if not isinstance(cell, dict) or cell.get("status") != "error":
        return ""
    if cell.get("direct") is True or cell.get("direct_api") is True:
        return ""
    kind = cell.get("error_class")
    return kind if isinstance(kind, str) and kind in CLASSES else ""


def cell_reset(cell) -> str:
    """The cell's `error_reset` when it has the shape `reset_hint` writes, else ""."""
    if cell_class(cell) not in RESET_CLASSES:
        return ""
    reset = cell.get("error_reset")
    if not isinstance(reset, str) or len(reset) > 40:
        return ""
    reset = reset.strip()
    return reset if _RESET_SHAPE.fullmatch(reset) else ""


def actionable_causes(panel) -> list:
    """[(cause, advice, cell count)] for the failed cells a human can act on.

    One entry per distinct (class, reset), so six cells on one usage limit give
    one entry; `cause` is `<prefix>[, resets <reset>]`. Ordered usage_limit,
    billing, auth, then by reset.
    """
    counts = {}
    for cell in panel if isinstance(panel, list) else []:
        kind = cell_class(cell)
        if kind in ADVICE:
            key = (kind, cell_reset(cell))
            counts[key] = counts.get(key, 0) + 1
    order = {kind: i for i, kind in enumerate(CLASSES)}
    out = []
    for (kind, reset), n in sorted(counts.items(), key=lambda kv: (order[kv[0][0]], kv[0][1])):
        cause = PREFIX[kind] + (f", resets {reset}" if reset else "")
        out.append((cause, ADVICE[kind], n))
    return out


def classify(text: str) -> str:
    if _USAGE.search(text):
        return "usage_limit"
    if _BILLING.search(text):
        return "billing"
    if _AUTH.search(text):
        return "auth"
    return "cli_error"


def reset_hint(text: str, now: datetime.datetime) -> str:
    """`Dec 1 UTC` for a first-of-month reset, an ISO time if one is given."""
    if _FIRST_OF_MONTH.search(text):
        year, month = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
        return datetime.date(year, month, 1).strftime("%b 1 UTC")
    match = _ISO_RESET.search(text)
    return match.group(0) if match else ""


def candidates(text: str, trusted: bool) -> list:
    """Error messages found in one capture, oldest first.

    ``trusted`` is False for stdout: only an anchored `<Name>Error: ` line, on
    its own. stderr also accepts a bare `Error: ` line and folds in up to
    ``MAX_CONTINUATION`` following lines that are not themselves a new error,
    a wrapper status line or a stack frame.
    """
    lines = text.splitlines()
    found = []
    # The open fence's run (e.g. "````"), or "" outside one.
    fence = ""
    for i, line in enumerate(lines):
        # stdout is anchored at column 0 exactly; stderr tolerates indentation.
        line = line.strip() if trusted else line.rstrip()
        if not trusted:
            # A model's prose review quotes code from the diff in fences; an
            # `Error: ` line in there is the diff's, not the CLI's. As in
            # CommonMark, only a run of the opening character at least as long,
            # with nothing after it, closes the fence.
            run = FENCE.match(line)
            if fence:
                if run and run.group(1)[0] == fence[0] and len(run.group(1)) >= len(fence) \
                        and run.end() == len(line):
                    fence = ""
                continue
            if run:
                fence = run.group(1)
                continue
        if not line or line.startswith(WRAPPER) or TRANSIENT.search(line):
            continue
        if not (ANCHORED.match(line) or (trusted and BARE.match(line))):
            continue
        message = line
        if trusted:
            for extra in lines[i + 1 : i + 1 + MAX_CONTINUATION]:
                extra = extra.strip()
                if (
                    not extra
                    # `::` is stop-on-submit.py's own retry warning.
                    or extra.startswith((WRAPPER, "at ", "::"))
                    or TRANSIENT.search(extra)
                    or ANCHORED.match(extra)
                    or BARE.match(extra)
                ):
                    break
                message += " " + extra
        found.append(message)
    return found


def pick(stderr_text: str, raw_text: str):
    """(class, message) for the best error line, or None. stderr first."""
    for text, trusted in ((stderr_text, True), (raw_text, False)):
        best = None
        for message in candidates(text, trusted):
            kind = classify(message)
            if best is None or PRIORITY[kind] >= PRIORITY[best[0]]:
                best = (kind, message)
        if best:
            return best
    return None


def holds_key(value: str, key: str) -> bool:
    """agent-error.py's `_holds_key`, for the step's CURSOR_API_KEY."""
    if not key:
        return False
    if len(key) <= KEY_WINDOW:
        return key in value
    return any(
        key[i : i + KEY_WINDOW] in value for i in range(len(key) - KEY_WINDOW + 1)
    )


def redact(text: str) -> str:
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text


def render(kind: str, message: str, reset: str, key: str) -> str:
    """The stable `error` value: our prefix, then the sanitized excerpt."""
    head = PREFIX[kind] + (f" (resets {reset})" if reset else "")
    if holds_key(message, key):
        return f"{head}: (excerpt withheld: it contains the Cursor API key or part of one)"
    if len(message) > MAX_REDACT:
        # Bound the regex work on a 256 KiB line; the output is capped at
        # MAX_ERROR anyway. Cut at a space so no token is left half-redactable.
        message = message[:MAX_REDACT].rsplit(" ", 1)[0]
    full = sanitize(f"{head}: {redact(message)}", MAX_ERROR)
    if holds_key(full, key):
        return f"{head}: (excerpt withheld: it contains the Cursor API key or part of one)"
    return full


def open_regular(path: str, limit: int):
    """A binary file object for a regular file at most ``limit`` bytes, or None.

    One `open` with O_NOFOLLOW | O_NONBLOCK, then `fstat` on that descriptor:
    the agent can still write here, and a symlink swapped in after a check or a
    FIFO that would hang the step is refused instead of followed or waited on.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
        os.close(fd)
        return None
    return os.fdopen(fd, "rb")


def read_tail(path: str):
    """(the last ``MAX_READ`` bytes as text, whether the head was cut off).

    ('', False) when unreadable.
    """
    try:
        f = open_regular(path, float("inf"))
        if f is None:
            return "", False
        with f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - MAX_READ)
            f.seek(start)
            raw = f.read(MAX_READ)
    except OSError:
        return "", False
    text = raw.decode("utf-8", "replace")
    if start > 0:
        # The first line was cut in half; it cannot be line-anchored any more.
        text = text.split("\n", 1)[1] if "\n" in text else ""
    return text, start > 0


def load_record(path: str):
    """The findings object, or None: only a regular file, bounded, a JSON dict."""
    try:
        f = open_regular(path, MAX_FINDINGS)
        if f is None:
            return None
        with f:
            record = json.loads(f.read(MAX_FINDINGS + 1).decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return record if isinstance(record, dict) else None


def write_record(path: str, record: dict) -> None:
    # A fresh, exclusively created temp file: a fixed name is one the agent
    # could pre-plant as a symlink, and writing would follow it.
    fd, tmp = tempfile.mkstemp(prefix=".findings-", dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f)
        # Replaces a symlink at `path` rather than writing through it.
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def run(args, now: datetime.datetime) -> None:
    label = sanitize(args.cell, 80) if args.cell else "cell"
    record = load_record(args.findings)
    if record is not None and record.get("status") == "ok":
        print(f"cell-error: {label} submitted (status=ok); artifact left as written")
        return
    stderr_text, _ = read_tail(args.stderr)
    raw_text, raw_cut = read_tail(args.raw)
    # A cut-off stdout may have lost the opening fence of the block its tail
    # sits in, so no line of it is known to be unfenced: stderr only, then.
    found = pick(stderr_text, "" if raw_cut else raw_text)
    if not found:
        print(f"cell-error: no recognised CLI error for {label}; generic error kept")
        return
    kind, message = found
    reset = reset_hint(message, now) if kind in RESET_CLASSES else ""
    if record is None:
        print(f"cell-error: {label}: findings.json is missing or not a JSON object; not rewritten")
        return
    record["error"] = render(kind, message, reset, os.environ.get("CURSOR_API_KEY", ""))
    record["error_class"] = kind
    if reset:
        record["error_reset"] = sanitize(reset, 40)
    else:
        record.pop("error_reset", None)
    write_record(args.findings, record)
    # Only now is "the artifact carries the cause" true. The warning is built
    # from the label, the class and the reset only: all three are ours or
    # regex-shaped, so no excerpt text reaches a command.
    note = f" (resets {record['error_reset']})" if reset else ""
    print(f"::warning::Reviewer cell {label} failed with a Cursor {kind} error{note}; "
          "its findings artifact carries the sanitized cause.")
    print(f"cell-error: {label}: {record['error']}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cell", default="")
    parser.add_argument("--stderr", required=True)
    parser.add_argument("--raw", required=True)
    parser.add_argument("--findings", required=True)
    # Tests pin the clock so a first-of-month reset is deterministic.
    parser.add_argument("--now", default="", help=argparse.SUPPRESS)
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 0
    if sanitize is None:
        print("cell-error: could not load agent-error.py's sanitize; nothing rewritten")
        return 0
    try:
        now = (
            datetime.datetime.fromisoformat(args.now).replace(tzinfo=datetime.timezone.utc)
            if args.now
            else datetime.datetime.now(datetime.timezone.utc)
        )
        run(args, now)
    except Exception as e:  # noqa: BLE001 — diagnostic only, see the docstring
        print(f"cell-error: could not classify the cell's failure: {sanitize(type(e).__name__, 40)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
