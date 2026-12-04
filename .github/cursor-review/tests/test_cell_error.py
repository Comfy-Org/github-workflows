#!/usr/bin/env python3
"""Tests for cell-error.py, which writes a Cursor cell's failure cause into its artifact.

The motivating case is pinned from a real cell: `cursor-agent` hit a monthly
usage limit, the cause sat only in the job log's stderr dump, and the uploaded
artifact read the generic "Cursor agent did not submit structured review
output." `UsageLimitTest` runs the script end to end over that stderr.

The rest protects three properties: an `ok` record is never touched; a log
with nothing recognisable keeps the generic message rather than a guess; and
nothing agent- or provider-written reaches the artifact or a log line
verbatim — no workflow command, no token, no newline, no key slice.

Run: python3 -m unittest discover -s .github/cursor-review/tests -p 'test_*.py' -v
"""

import contextlib
import datetime
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(__file__)
SCRIPT = os.path.normpath(os.path.join(HERE, "..", "cell-error.py"))
SPEC = importlib.util.spec_from_file_location("cell_error", SCRIPT)
cell_error = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cell_error)

AGENT_ERROR = os.path.normpath(os.path.join(HERE, "..", "agent-error.py"))
_AE_SPEC = importlib.util.spec_from_file_location("agent_error_for_cell_test", AGENT_ERROR)
agent_error = importlib.util.module_from_spec(_AE_SPEC)
_AE_SPEC.loader.exec_module(agent_error)

FIXTURES = os.path.join(HERE, "fixtures")
GENERIC = "Cursor agent did not submit structured review output."
SEED = {
    "model": "claude-opus-5-5",
    "review_type": "adversarial",
    "status": "error",
    "error": GENERIC,
    "findings": [],
}
NOW = "2026-11-30T06:00:00"


def fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


class Cell:
    """A temp dir holding the three files the workflow step points at."""

    def __init__(self, stderr="", raw="", record=SEED):
        self.dir = tempfile.TemporaryDirectory()
        self.stderr = os.path.join(self.dir.name, "review-stderr.txt")
        self.raw = os.path.join(self.dir.name, "review-raw.txt")
        self.findings = os.path.join(self.dir.name, "findings.json")
        for path, body in ((self.stderr, stderr), (self.raw, raw)):
            with open(path, "wb") as f:
                f.write(body if isinstance(body, bytes) else body.encode("utf-8"))
        if record is not None:
            with open(self.findings, "w", encoding="utf-8") as f:
                f.write(record if isinstance(record, str) else json.dumps(record))

    def run(self, env=None):
        out = io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=False), \
                contextlib.redirect_stdout(out):
            code = cell_error.main([
                "--cell", "adversarial/claude-opus-5-5",
                "--stderr", self.stderr, "--raw", self.raw,
                "--findings", self.findings, "--now", NOW,
            ])
        self.code = code
        return out.getvalue()

    def record(self):
        with open(self.findings, encoding="utf-8") as f:
            return json.load(f)

    def text(self):
        with open(self.findings, encoding="utf-8") as f:
            return f.read()

    def close(self):
        self.dir.cleanup()


class CellCase(unittest.TestCase):
    def cell(self, **kwargs):
        cell = Cell(**kwargs)
        self.addCleanup(cell.close)
        return cell


class UsageLimitTest(CellCase):
    """The real failure, end to end."""

    def test_usage_limit_lands_in_the_artifact(self):
        cell = self.cell(stderr=fixture("cursor-agent-usage-limit-stderr.txt"))
        out = cell.run()
        self.assertEqual(cell.code, 0)
        record = cell.record()
        self.assertEqual(record["error_class"], "usage_limit")
        self.assertEqual(record["error_reset"], "Dec 1 UTC")
        self.assertTrue(
            record["error"].startswith("Cursor usage limit reached (resets Dec 1 UTC): "),
            record["error"],
        )
        self.assertIn("Monthly additional usage limit reached", record["error"])
        self.assertNotEqual(record["error"], GENERIC)
        self.assertLessEqual(len(record["error"]), cell_error.MAX_ERROR)
        # Everything else in the record survives as written.
        for key in ("model", "review_type", "status", "findings"):
            self.assertEqual(record[key], SEED[key])
        warnings = [l for l in out.splitlines() if l.startswith("::warning::")]
        self.assertEqual(len(warnings), 1, out)
        self.assertIn("usage_limit", warnings[0])
        self.assertIn("adversarial/claude-opus-5-5", warnings[0])
        # The warning never carries the excerpt.
        self.assertNotIn("17,500", warnings[0])

    def test_the_transient_retriable_error_is_not_what_gets_classified(self):
        cell = self.cell(stderr=fixture("cursor-agent-usage-limit-stderr.txt"))
        cell.run()
        self.assertNotIn("resource_exhausted", cell.record()["error"])

    def test_a_retriable_error_alone_keeps_the_generic_message(self):
        # stop-on-submit.py owns that class; a cell that exhausted its retries
        # is not relabelled here.
        cell = self.cell(stderr="RetriableError: [resource_exhausted] Error\n")
        cell.run()
        self.assertEqual(cell.record(), SEED)

    def test_reset_rolls_over_the_year(self):
        now = datetime.datetime(2026, 12, 14, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            cell_error.reset_hint("it resets on the 1st of the month (UTC).", now),
            "Jan 1 UTC",
        )

    def test_reset_on_the_first_is_next_month(self):
        now = datetime.datetime(2026, 11, 1, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            cell_error.reset_hint("resets on the 1st of the month", now), "Dec 1 UTC"
        )

    def test_iso_reset_is_kept(self):
        now = datetime.datetime(2026, 11, 30, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            cell_error.reset_hint("limit reached; access returns 2026-12-01T00:00:00Z", now),
            "2026-12-01T00:00:00Z",
        )

    def test_iso_reset_keeps_a_numeric_offset(self):
        now = datetime.datetime(2026, 11, 30, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            cell_error.reset_hint("limit reached; resets at 2026-12-01T00:00:00+05:30", now),
            "2026-12-01T00:00:00+05:30",
        )


class ClassTest(CellCase):
    def test_billing(self):
        cell = self.cell(stderr=fixture("cursor-agent-billing-stderr.txt"))
        cell.run()
        record = cell.record()
        self.assertEqual(record["error_class"], "billing")
        self.assertTrue(record["error"].startswith("Cursor billing error: "), record["error"])
        self.assertNotIn("error_reset", record)

    def test_auth(self):
        cell = self.cell(stderr=fixture("cursor-agent-auth-stderr.txt"))
        cell.run()
        record = cell.record()
        self.assertEqual(record["error_class"], "auth")
        self.assertTrue(record["error"].startswith("Cursor authentication failed: "))

    def test_forbidden_is_auth(self):
        self.assertEqual(cell_error.classify("HttpError: 403 Forbidden"), "auth")

    def test_other_error_is_cli_error(self):
        cell = self.cell(stderr="ConnectError: socket hang up\n")
        cell.run()
        self.assertEqual(cell.record()["error_class"], "cli_error")
        self.assertTrue(cell.record()["error"].startswith("Cursor agent CLI error: "))

    def test_bare_error_line_on_stderr(self):
        cell = self.cell(stderr="Error: Unauthorized\n")
        cell.run()
        self.assertEqual(cell.record()["error_class"], "auth")

    def test_specific_class_beats_a_later_generic_one(self):
        stderr = ("ActionRequiredError: usage limit reached\n"
                  "ConnectError: socket closed\n")
        cell = self.cell(stderr=stderr)
        cell.run()
        self.assertEqual(cell.record()["error_class"], "usage_limit")

    def test_wrapped_stderr_message_is_joined(self):
        stderr = ("ActionRequiredError: Monthly additional usage limit reached\n"
                  "You've reached your limit. It resets on the 1st of the month (UTC).\n")
        cell = self.cell(stderr=stderr)
        cell.run()
        record = cell.record()
        self.assertEqual(record["error_class"], "usage_limit")
        self.assertEqual(record["error_reset"], "Dec 1 UTC")


class StdoutTest(CellCase):
    """stdout is the model's text: anchored lines only, never continuation."""

    def test_anchored_stdout_line_is_used_when_stderr_has_none(self):
        cell = self.cell(raw="thinking...\nAuthenticationError: invalid API key\n")
        cell.run()
        self.assertEqual(cell.record()["error_class"], "auth")

    def test_unanchored_stdout_text_is_ignored(self):
        cell = self.cell(raw="The diff mentions a usage limit and Error: billing here.\n"
                             "  ActionRequiredError: usage limit reached\n"
                             "Error: unauthorized\n")
        cell.run()
        self.assertEqual(cell.record(), SEED)

    def test_anchored_stderr_line_may_be_indented(self):
        cell = self.cell(stderr="  ActionRequiredError: usage limit reached\n")
        cell.run()
        self.assertEqual(cell.record()["error_class"], "usage_limit")

    def test_stdout_does_not_pull_in_continuation_lines(self):
        raw = "ConnectError: closed\nresets on the 1st of the month\n"
        cell = self.cell(raw=raw)
        cell.run()
        record = cell.record()
        self.assertEqual(record["error_class"], "cli_error")
        self.assertNotIn("error_reset", record)

    def test_stderr_wins_over_stdout(self):
        cell = self.cell(stderr=fixture("cursor-agent-auth-stderr.txt"),
                         raw="ActionRequiredError: usage limit reached\n")
        cell.run()
        self.assertEqual(cell.record()["error_class"], "auth")


class UntouchedTest(CellCase):
    def test_ok_record_is_left_byte_for_byte(self):
        ok = json.dumps({"status": "ok", "model": "m", "review_type": "adversarial",
                         "findings": [{"title": "x"}]})
        cell = self.cell(stderr=fixture("cursor-agent-usage-limit-stderr.txt"), record=ok)
        out = cell.run()
        self.assertEqual(cell.text(), ok)
        self.assertNotIn("::warning::", out)

    def test_unparseable_log_keeps_the_generic_message(self):
        cell = self.cell(stderr="segfault\n\x00\x01 garbage\nstop-on-submit: agent exited 1\n",
                         raw="here is my review, no errors\n")
        out = cell.run()
        self.assertEqual(cell.record(), SEED)
        self.assertNotIn("::warning::", out)

    def test_missing_files_exit_zero(self):
        cell = self.cell(record=None)
        os.remove(cell.stderr)
        os.remove(cell.raw)
        cell.run()
        self.assertEqual(cell.code, 0)
        self.assertFalse(os.path.exists(cell.findings))

    def test_non_object_findings_is_not_rewritten(self):
        cell = self.cell(stderr=fixture("cursor-agent-auth-stderr.txt"), record="[1, 2]")
        cell.run()
        self.assertEqual(cell.text(), "[1, 2]")

    def test_invalid_utf8_is_tolerated(self):
        cell = self.cell(stderr=b"\xff\xfeAuthenticationError: 401 \xc3\x28 bad\n")
        cell.run()
        self.assertEqual(cell.code, 0)

    def test_invalid_utf8_findings_exit_zero(self):
        cell = self.cell(stderr=fixture("cursor-agent-auth-stderr.txt"))
        with open(cell.findings, "wb") as f:
            f.write(b'{"status": "\xff"}')
        cell.run()
        self.assertEqual(cell.code, 0)

    def test_symlinked_findings_is_not_followed(self):
        cell = self.cell(stderr=fixture("cursor-agent-auth-stderr.txt"))
        target = os.path.join(cell.dir.name, "elsewhere.json")
        os.replace(cell.findings, target)
        os.symlink(target, cell.findings)
        cell.run()
        with open(target, encoding="utf-8") as f:
            self.assertEqual(json.load(f), SEED)

    def test_long_head_is_read_from_the_tail(self):
        stderr = ("noise line\n" * 60000) + "AuthenticationError: 401\n"
        cell = self.cell(stderr=stderr)
        cell.run()
        self.assertEqual(cell.record()["error_class"], "auth")

    def test_cli_entrypoint_exits_zero_on_bad_args(self):
        proc = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)


class SanitizeTest(CellCase):
    CRAFTED = (
        "ActionRequiredError: usage limit reached ::set-output name=x::1\n"
        "##[command]curl evil Authorization: Bearer abc.def-ghi_SECRET123\n"
        "\r::error::forged\n"
    )

    def test_crafted_log_cannot_land_verbatim(self):
        cell = self.cell(stderr=self.CRAFTED)
        out = cell.run()
        error = cell.record()["error"]
        for bad in ("::", "##[", "\n", "\r", "abc.def-ghi_SECRET123", "Bearer abc"):
            self.assertNotIn(bad, error, error)
            for line in out.splitlines():
                if line.startswith("::warning::"):
                    self.assertNotIn(bad, line[len("::warning::"):])
        self.assertIn("<redacted>", error)
        # Nothing printed can open a workflow command except our one warning.
        commands = [l for l in out.splitlines() if l.lstrip().startswith(("::", "##["))]
        self.assertEqual(len(commands), 1, out)

    def test_same_rules_as_agent_error(self):
        # Imported, not copied: the function object is agent-error's.
        self.assertEqual(cell_error.sanitize.__module__, "agent_error")
        sample = "a:::b ###[x] \x07 é"
        self.assertEqual(cell_error.sanitize(sample), agent_error.sanitize(sample))

    def test_disallowed_characters_are_replaced_not_deleted(self):
        cell = self.cell(stderr="ConnectError: o\x07k\n")
        cell.run()
        self.assertIn("o?k", cell.record()["error"])

    def test_length_is_bounded(self):
        cell = self.cell(stderr="ConnectError: " + "x" * 5000 + "\n")
        cell.run()
        self.assertLessEqual(len(cell.record()["error"]), cell_error.MAX_ERROR)

    def test_tokens_are_redacted(self):
        line = ("AuthenticationError: 401 key sk-abcdef1234567890 key_ZZZZZZZZZZZZ "
                "x-api-key: hunter2hunter2 owner@example.com\n")
        cell = self.cell(stderr=line)
        cell.run()
        error = cell.record()["error"]
        for bad in ("sk-abcdef1234567890", "key_ZZZZZZZZZZZZ", "hunter2hunter2",
                    "owner@example.com"):
            self.assertNotIn(bad, error)

    def test_organization_name_is_redacted(self):
        line = 'ActionRequiredError: usage limit reached for organization "Acme Corp" (org_id=abc123)\n'
        cell = self.cell(stderr=line)
        cell.run()
        error = cell.record()["error"]
        self.assertNotIn("Acme", error)
        self.assertNotIn("abc123", error)
        self.assertEqual(cell.record()["error_class"], "usage_limit")

    def test_quoted_organization_name_after_a_separator_is_redacted(self):
        line = 'ActionRequiredError: usage limit reached; organization: "Acme StealthProject"\n'
        cell = self.cell(stderr=line)
        cell.run()
        error = cell.record()["error"]
        self.assertNotIn("Acme", error)
        self.assertNotIn("StealthProject", error)

    def test_a_quoted_organization_name_holding_the_other_quote_is_redacted_whole(self):
        for line in (
            "ActionRequiredError: usage limit reached; organization: \"Acme's StealthProject\"\n",
            "ActionRequiredError: usage limit reached; org_name='Acme \"Stealth\" Project'\n",
            "ActionRequiredError: usage limit reached for organization \"Acme's StealthProject\"\n",
        ):
            with self.subTest(line=line):
                cell = self.cell(stderr=line)
                cell.run()
                error = cell.record()["error"]
                self.assertNotIn("Acme", error)
                self.assertNotIn("Stealth", error)
                self.assertNotIn("Project", error)

    def test_a_window_of_the_cursor_key_withholds_the_excerpt(self):
        key = "crsrABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        line = f"AuthenticationError: 401 rejected {key[5:25]}\n"
        cell = self.cell(stderr=line)
        cell.run(env={"CURSOR_API_KEY": key})
        record = cell.record()
        self.assertEqual(record["error_class"], "auth")
        self.assertNotIn(key[5:25], record["error"])
        self.assertIn("withheld", record["error"])



class ReviewRoundTest(CellCase):
    """The review panel's round on the first cut of this script."""

    def test_auth_scheme_is_redacted_with_its_credential(self):
        cell = self.cell(stderr="AuthenticationError: 401 Authorization: Basic Zm9vOmJhcg==\n")
        cell.run()
        error = cell.record()["error"]
        self.assertNotIn("Zm9vOmJhcg", error)
        self.assertNotIn("Basic", error)

    def test_status_codes_need_an_http_context(self):
        self.assertEqual(cell_error.classify("ConnectError: ECONNREFUSED 10.0.0.1:403"), "cli_error")
        self.assertEqual(cell_error.classify("ValueError: amount $2,401 out of range"), "cli_error")
        self.assertEqual(
            cell_error.classify("FileNotFoundError: /src/billing/x.py"), "cli_error"
        )
        self.assertEqual(cell_error.classify("HttpError: status 401"), "auth")
        self.assertEqual(cell_error.classify("AuthError: 403"), "auth")
        self.assertEqual(
            cell_error.classify("PaymentRequiredError: renew to continue"), "billing"
        )

    def test_fenced_stdout_is_ignored(self):
        cell = self.cell(raw="My review:\n```\nActionRequiredError: usage limit reached\n"
                             "TypeError: Cannot read properties of undefined\n```\n")
        out = cell.run()
        self.assertEqual(cell.record(), SEED)
        self.assertNotIn("::warning::", out)

    def test_shorter_run_does_not_close_a_longer_fence(self):
        cell = self.cell(raw="````md\n```\nActionRequiredError: usage limit reached\n````\n")
        out = cell.run()
        self.assertEqual(cell.record(), SEED)
        self.assertNotIn("::warning::", out)

    def test_other_fence_char_or_trailing_text_does_not_close(self):
        cell = self.cell(raw="```\n~~~\n``` not a close\n"
                             "ActionRequiredError: usage limit reached\n```\n")
        out = cell.run()
        self.assertEqual(cell.record(), SEED)
        self.assertNotIn("::warning::", out)

    def test_indented_fence_is_recognised(self):
        # CommonMark allows up to three spaces before an opening fence.
        cell = self.cell(raw="Review:\n  ```\nActionRequiredError: usage limit reached\n  ```\n")
        out = cell.run()
        self.assertEqual(cell.record(), SEED)
        self.assertNotIn("::warning::", out)

    def test_indented_close_ends_the_fence(self):
        cell = self.cell(raw="```\nx\n   ```\nActionRequiredError: usage limit reached\n")
        cell.run()
        self.assertEqual(cell.record()["error_class"], "usage_limit")

    def test_four_space_indent_is_not_a_fence(self):
        # Four spaces make an indented code line, not a fence: it neither opens
        # nor closes one.
        cell = self.cell(raw="```\n    ```\nActionRequiredError: usage limit reached\n```\n")
        out = cell.run()
        self.assertEqual(cell.record(), SEED)
        self.assertNotIn("::warning::", out)

    def test_error_after_a_matched_close_is_classified(self):
        cell = self.cell(raw="````\n```\n````  \nActionRequiredError: usage limit reached\n")
        cell.run()
        self.assertEqual(cell.record()["error_class"], "usage_limit")

    def test_truncated_stdout_is_not_classified(self):
        # The opening fence falls outside the tail that is read.
        raw = "```\n" + ("x" * 80 + "\n") * (cell_error.MAX_READ // 80) \
            + "ActionRequiredError: usage limit reached\n```\n"
        cell = self.cell(raw=raw)
        out = cell.run()
        self.assertEqual(cell.record(), SEED)
        self.assertNotIn("::warning::", out)

    def test_untruncated_unfenced_stdout_is_classified(self):
        cell = self.cell(raw="ActionRequiredError: usage limit reached\n")
        cell.run()
        self.assertEqual(cell.record()["error_class"], "usage_limit")

    def test_truncated_stdout_still_reads_stderr(self):
        raw = ("x" * 80 + "\n") * (cell_error.MAX_READ // 40)
        cell = self.cell(stderr="AuthenticationError: 401\n", raw=raw)
        cell.run()
        self.assertEqual(cell.record()["error_class"], "auth")

    def test_auth_timestamp_is_no_reset(self):
        cell = self.cell(stderr="AuthenticationError: token expired at 2026-11-29T00:00:00Z\n")
        out = cell.run()
        self.assertNotIn("error_reset", cell.record())
        self.assertNotIn("resets", out)

    def test_iso_reset_keeps_fractional_seconds(self):
        now = datetime.datetime(2026, 11, 30, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            cell_error.reset_hint("resets at 2026-12-01T00:00:00.123Z", now),
            "2026-12-01T00:00:00.123Z",
        )

    def test_no_warning_when_findings_is_not_rewritten(self):
        cell = self.cell(stderr=fixture("cursor-agent-auth-stderr.txt"), record="[1, 2]")
        out = cell.run()
        self.assertNotIn("::warning::", out)
        self.assertIn("not rewritten", out)

    def test_continuation_stops_at_the_retry_warning(self):
        stderr = ("ActionRequiredError: usage limit reached\n"
                  "::warning::Reviewer cell x: attempt 1/3 failed with Cursor's "
                  "retriable error [resource_exhausted] (exit 1); retrying in 30s\n")
        cell = self.cell(stderr=stderr)
        cell.run()
        error = cell.record()["error"]
        self.assertNotIn("resource_exhausted", error)
        self.assertNotIn("attempt 1/3", error)

    def test_a_long_line_is_bounded_before_redaction(self):
        line = "ConnectError: " + ("a" * cell_error.MAX_READ) + "\n"
        cell = self.cell(stderr=line)
        cell.run()
        self.assertLessEqual(len(cell.record()["error"]), cell_error.MAX_ERROR)

    def test_fifo_capture_does_not_hang(self):
        cell = self.cell()
        os.remove(cell.stderr)
        os.mkfifo(cell.stderr)
        cell.run()
        self.assertEqual(cell.code, 0)
        self.assertEqual(cell.record(), SEED)

    def test_symlinked_capture_is_not_followed(self):
        cell = self.cell()
        target = os.path.join(cell.dir.name, "elsewhere.txt")
        with open(target, "w", encoding="utf-8") as f:
            f.write("AuthenticationError: 401\n")
        os.remove(cell.stderr)
        os.symlink(target, cell.stderr)
        cell.run()
        self.assertEqual(cell.record(), SEED)


if __name__ == "__main__":
    unittest.main()
