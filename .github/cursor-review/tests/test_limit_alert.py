#!/usr/bin/env python3
"""Tests for limit-alert.py, the one-per-event Cursor usage-limit / billing alert.

Pins five properties: the alertable classes and their wording are
cell-error.py's own, so the alert and the artifact cannot drift apart; the
dedup key is a pure function of class + reset window;
the job's restore → send → save sequence sends once per window (simulated here
with an in-memory cache, since `actions/cache` only exists on a runner); an
unconfigured target exits 0 with the cause in the job summary; and nothing a
forged findings record carries — workflow commands, newlines, tokens — reaches
the alert, the summary or the log verbatim. The last block pins the job's shape
in cursor-review.yml.

Run: python3 -m unittest discover -s .github/cursor-review/tests -p 'test_*.py' -v
"""

import contextlib
import datetime
import importlib.util
import io
import json
import os
import re
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(__file__)
SCRIPT = os.path.normpath(os.path.join(HERE, "..", "limit-alert.py"))
SPEC = importlib.util.spec_from_file_location("limit_alert", SCRIPT)
limit_alert = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(limit_alert)

# cell-error.py, the writer of the fields read here, for pinning the shared
# vocabulary against its source.
_CE_SPEC = importlib.util.spec_from_file_location(
    "cell_error_limit_test", os.path.normpath(os.path.join(HERE, "..", "cell-error.py")))
CE = importlib.util.module_from_spec(_CE_SPEC)
_CE_SPEC.loader.exec_module(CE)

WORKFLOW = os.path.normpath(os.path.join(HERE, "..", "..", "workflows", "cursor-review.yml"))

NOW = datetime.datetime(2026, 11, 30, 6, 0, tzinfo=datetime.timezone.utc)
TOKEN = "fake-slack-token-" + "0123456789abcdef"


def write_cell(root, name, record):
    os.makedirs(os.path.join(root, f"findings-{name}"), exist_ok=True)
    with open(os.path.join(root, f"findings-{name}", "findings.json"), "w", encoding="utf-8") as f:
        f.write(record if isinstance(record, str) else json.dumps(record))


def limit(kind="usage_limit", reset=None, error="Cursor usage limit reached: x"):
    record = {"status": "error", "error": error, "error_class": kind}
    if reset is not None:
        record["error_reset"] = reset
    return record


class Run:
    """One script invocation with GITHUB_OUTPUT / GITHUB_STEP_SUMMARY captured."""

    CHANNEL = {"is_im": False, "is_mpim": False}

    def __init__(self, argv, env=None, posted=None, conversation=CHANNEL):
        self.argv, self.env, self.posted, self.conversation = argv, env or {}, posted, conversation

    def __enter__(self):
        self.dir = tempfile.TemporaryDirectory()
        self.output = os.path.join(self.dir.name, "output")
        self.summary = os.path.join(self.dir.name, "summary")
        env = {
            "GITHUB_OUTPUT": self.output,
            "GITHUB_STEP_SUMMARY": self.summary,
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "octo/widget",
            "GITHUB_RUN_ID": "42",
            **self.env,
        }
        self.calls = []

        def fake_post(token, channel, text):
            self.calls.append((token, channel, text))
            return True if self.posted is None else self.posted

        def fake_urlopen(request, timeout=None):
            # Only conversations.info reaches here: `post` is faked above.
            self.lookups.append(request.full_url)
            if isinstance(self.conversation, Exception):
                raise self.conversation
            body = self.conversation if "ok" in self.conversation else {"ok": True, "channel": self.conversation}
            return contextlib.nullcontext(io.BytesIO(json.dumps(body).encode("utf-8")))

        self.lookups = []
        stdout = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(limit_alert, "post", fake_post), \
                mock.patch.object(limit_alert.urllib.request, "urlopen", fake_urlopen), \
                contextlib.redirect_stdout(stdout):
            self.code = limit_alert.main(self.argv, now=NOW)
        self.log = stdout.getvalue()
        return self

    def __exit__(self, *exc):
        self.dir.cleanup()

    def read(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return ""

    @property
    def outputs(self):
        return dict(line.split("=", 1) for line in self.read(self.output).splitlines() if "=" in line)

    @property
    def summary_text(self):
        return self.read(self.summary)


def run_job(panel_dir, cache, env):
    """The `limit-alert` job's step sequence, with ``cache`` standing in for actions/cache."""
    with Run(["plan", "--panel-dir", panel_dir]) as plan:
        out = plan.outputs
    if out.get("alert") != "true":
        return 0
    hit = out["key"] in cache
    with Run(
        ["send", "--class", out["class"], "--window", out["window"], "--cells", out["cells"],
         "--already-sent", "true" if hit else "false"],
        env=env,
    ) as send:
        sends = len(send.calls)
        if send.outputs.get("sent") == "true":
            cache.add(out["key"])
    return sends


class DedupKeyTest(unittest.TestCase):
    def test_key_is_class_plus_window(self):
        self.assertEqual(limit_alert.dedup_key("usage_limit", "2026-12-01"),
                         "cursor-review-limit-alert-usage_limit-2026-12-01")
        self.assertEqual(limit_alert.dedup_key("billing", "2026-11"),
                         "cursor-review-limit-alert-billing-2026-11")

    def test_key_is_pure(self):
        self.assertEqual(limit_alert.dedup_key("billing", "2026-11"), limit_alert.dedup_key("billing", "2026-11"))

    def test_non_alert_classes_and_bad_windows_have_no_key(self):
        for kind, window in (("auth", "2026-11"), ("cli_error", "2026-11"), ("usage_limit", "2026-11\n::x"),
                             ("usage_limit", ""), ("usage_limit", "x")):
            with self.assertRaises(ValueError):
                limit_alert.dedup_key(kind, window)

    def test_window_from_first_of_month_hint(self):
        self.assertEqual(limit_alert.reset_window("Dec 1 UTC", NOW), "2026-12-01")

    def test_first_of_month_hint_keeps_a_one_day_grace(self):
        # A retry the day after the reset keeps the dated window, as the ISO form does.
        dec2 = datetime.datetime(2026, 12, 2, 6, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(limit_alert.reset_window("Dec 1 UTC", dec2), "2026-12-01")
        self.assertEqual(limit_alert.reset_window("2026-12-01T00:00Z", dec2), "2026-12-01")
        jan1 = datetime.datetime(2027, 1, 1, 6, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(limit_alert.reset_window("Dec 31 UTC", jan1), "2026-12-31")
        dec3 = datetime.datetime(2026, 12, 3, tzinfo=datetime.timezone.utc)
        self.assertEqual(limit_alert.reset_window("Dec 1 UTC", dec3), "2026-12")

    def test_first_of_month_hint_rolls_into_next_year(self):
        dec = datetime.datetime(2026, 12, 15, tzinfo=datetime.timezone.utc)
        self.assertEqual(limit_alert.reset_window("Jan 1 UTC", dec), "2027-01-01")

    def test_window_from_iso_reset(self):
        self.assertEqual(limit_alert.reset_window("2026-12-03T10:00:00Z", NOW), "2026-12-03")
        self.assertEqual(limit_alert.reset_window("2026-12-03 at 10:00 UTC", NOW), "2026-12-03")

    def test_no_or_unparsable_reset_is_the_current_month(self):
        for reset in (None, "", "soon", 17, "2026-13-40T00:00Z", "Foo 1 UTC", "Feb 30 UTC"):
            self.assertEqual(limit_alert.reset_window(reset, NOW), "2026-11", reset)

    def test_implausible_dates_fall_back_to_the_month(self):
        # Far dates are not believed; this bounds, not removes, forged windows
        # (about 64 dates + the month per class, see the TRUST docstring).
        self.assertEqual(limit_alert.reset_window("2031-01-01T00:00Z", NOW), "2026-11")
        self.assertEqual(limit_alert.reset_window("2020-01-01T00:00Z", NOW), "2026-11")


class VocabularyTest(unittest.TestCase):
    """The alert speaks cell-error.py's vocabulary, not a copy of it."""

    def test_the_writer_actually_loads(self):
        # Without this the next test passes off the fallback too, and a broken
        # loader would leave the suite green while the anti-drift link is cut.
        self.assertIsNotNone(limit_alert._load_cell_error())

    def test_classes_and_wording_come_from_the_writer(self):
        self.assertEqual(limit_alert.ALERT_CLASSES, tuple(CE.ALERT_CLASSES))
        self.assertEqual(limit_alert.CAUSE, {kind: CE.PREFIX[kind] for kind in CE.ALERT_CLASSES})

    def test_the_vocabulary_is_read_from_the_module_not_the_fallback(self):
        stub = types.SimpleNamespace(ALERT_CLASSES=("billing", "usage_limit"),
                                     PREFIX={"billing": "B", "usage_limit": "U"})
        self.assertEqual(limit_alert._vocabulary(stub),
                         (("billing", "usage_limit"), {"billing": "B", "usage_limit": "U"}))

    def test_the_fallback_literals_say_the_same_thing(self):
        # The degrade path (cell-error.py will not load) must not drift either.
        self.assertEqual(limit_alert._FALLBACK_CLASSES, tuple(CE.ALERT_CLASSES))
        self.assertEqual(limit_alert._FALLBACK_CAUSE, {kind: CE.PREFIX[kind] for kind in CE.ALERT_CLASSES})

    def test_an_unloadable_writer_degrades_to_the_literals(self):
        self.assertEqual(limit_alert._vocabulary(None),
                         (limit_alert._FALLBACK_CLASSES, limit_alert._FALLBACK_CAUSE))

    def test_a_malformed_vocabulary_degrades_loudly(self):
        fallback = (limit_alert._FALLBACK_CLASSES, limit_alert._FALLBACK_CAUSE)
        for stub in (
            types.SimpleNamespace(PREFIX={}),                                   # no ALERT_CLASSES
            types.SimpleNamespace(ALERT_CLASSES=("usage_limit",), PREFIX={}),   # PREFIX missing a class
            types.SimpleNamespace(ALERT_CLASSES=(), PREFIX={}),                 # empty
            types.SimpleNamespace(ALERT_CLASSES=("x\nkey=evil",), PREFIX={"x\nkey=evil": "X"}),
            types.SimpleNamespace(ALERT_CLASSES=("Usage",), PREFIX={"Usage": "U"}),
        ):
            with self.subTest(stub=stub):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(limit_alert._vocabulary(stub), fallback)
                self.assertIn("built-in classes", err.getvalue())

    def test_every_reset_the_writer_emits_still_parses_here(self):
        first_of_month = CE.reset_hint("Your limit resets on the 1st of the month", NOW)
        iso = CE.reset_hint("Rate limit; resets at 2026-12-03T10:00:00Z", NOW)
        self.assertEqual(limit_alert.reset_window(first_of_month, NOW), "2026-12-01")
        self.assertEqual(limit_alert.reset_window(iso, NOW), "2026-12-03")


class DedupSequenceTest(unittest.TestCase):
    ENV = {"SLACK_BOT_TOKEN": TOKEN, "SLACK_ALERT_CHANNEL": "C0123456789"}

    def test_two_runs_in_one_window_send_once(self):
        cache = set()
        with tempfile.TemporaryDirectory() as panel:
            write_cell(panel, "adversarial-a", limit(reset="Dec 1 UTC"))
            write_cell(panel, "edge-case-b", limit(reset="Dec 1 UTC"))
            self.assertEqual(run_job(panel, cache, self.ENV), 1)
            self.assertEqual(run_job(panel, cache, self.ENV), 0)
        self.assertEqual(cache, {"cursor-review-limit-alert-usage_limit-2026-12-01"})

    def test_two_windows_send_twice(self):
        cache = set()
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            write_cell(first, "a", limit(reset="Dec 1 UTC"))
            write_cell(second, "a", limit(reset="2026-12-15T00:00Z"))
            self.assertEqual(run_job(first, cache, self.ENV), 1)
            self.assertEqual(run_job(second, cache, self.ENV), 1)
        self.assertEqual(len(cache), 2)

    def test_a_failed_delivery_saves_no_key(self):
        with tempfile.TemporaryDirectory() as panel:
            write_cell(panel, "a", limit(kind="billing"))
            with Run(["send", "--class", "billing", "--window", "2026-11", "--cells", "1"],
                     env=self.ENV, posted=False) as send:
                self.assertEqual(send.code, 0)
                self.assertNotIn("sent", send.outputs)

    def test_usage_limit_wins_and_one_event_per_run(self):
        with tempfile.TemporaryDirectory() as panel:
            write_cell(panel, "a", limit(kind="billing"))
            write_cell(panel, "b", limit(reset="Dec 1 UTC"))
            write_cell(panel, "c", limit(reset="Dec 1 UTC"))
            write_cell(panel, "d", {"status": "error", "error_class": "auth"})
            write_cell(panel, "e", {"status": "ok", "error_class": "usage_limit"})
            with Run(["plan", "--panel-dir", panel]) as plan:
                self.assertEqual(plan.outputs["class"], "usage_limit")
                self.assertEqual(plan.outputs["window"], "2026-12-01")
                self.assertEqual(plan.outputs["cells"], "2")

    def test_a_dated_window_beats_the_month_fallback(self):
        # An undated cell must not hide a reported reset: the key stays the
        # dated one whether or not the undated cell is in this run's panel.
        with tempfile.TemporaryDirectory() as panel:
            write_cell(panel, "a", limit(reset="2026-12-03T00:00Z"))
            write_cell(panel, "b", limit())
            with Run(["plan", "--panel-dir", panel]) as plan:
                self.assertEqual(plan.outputs["window"], "2026-12-03")
                self.assertEqual(plan.outputs["cells"], "1")
        self.assertNotIn("no reset date", limit_alert.describe("usage_limit", "2026-12-03", 1))

    def test_earliest_date_breaks_ties(self):
        with tempfile.TemporaryDirectory() as panel:
            write_cell(panel, "a", limit(reset="2026-12-15T00:00Z"))
            write_cell(panel, "b", limit(reset="Dec 1 UTC"))
            with Run(["plan", "--panel-dir", panel]) as plan:
                self.assertEqual(plan.outputs["window"], "2026-12-01")

    def test_no_limit_cell_means_no_alert(self):
        with tempfile.TemporaryDirectory() as panel:
            write_cell(panel, "a", {"status": "error", "error_class": "auth"})
            write_cell(panel, "b", "not json {")
            with Run(["plan", "--panel-dir", panel]) as plan:
                self.assertEqual(plan.outputs, {"alert": "false"})

    def test_symlinked_findings_is_not_read(self):
        with tempfile.TemporaryDirectory() as panel, tempfile.TemporaryDirectory() as elsewhere:
            target = os.path.join(elsewhere, "findings.json")
            with open(target, "w", encoding="utf-8") as f:
                json.dump(limit(), f)
            os.makedirs(os.path.join(panel, "findings-a"))
            os.symlink(target, os.path.join(panel, "findings-a", "findings.json"))
            with Run(["plan", "--panel-dir", panel]) as plan:
                self.assertEqual(plan.outputs, {"alert": "false"})

    def test_unrelated_entries_do_not_push_real_cells_past_the_cap(self):
        with tempfile.TemporaryDirectory() as panel:
            for i in range(limit_alert.MAX_CELLS + 5):
                os.makedirs(os.path.join(panel, f"a-noise-{i:03d}"))
            write_cell(panel, "z", limit())
            with Run(["plan", "--panel-dir", panel]) as plan:
                self.assertEqual(plan.outputs.get("alert"), "true")

    def test_missing_panel_dir_exits_zero(self):
        with Run(["plan", "--panel-dir", "/nonexistent/panel"]) as plan:
            self.assertEqual(plan.code, 0)
            self.assertEqual(plan.outputs, {"alert": "false"})


class UnconfiguredTest(unittest.TestCase):
    ARGV = ["send", "--class", "usage_limit", "--window", "2026-12-01", "--cells", "6"]

    def test_unset_target_exits_zero_and_writes_the_summary(self):
        for env in ({}, {"SLACK_BOT_TOKEN": TOKEN}, {"SLACK_ALERT_CHANNEL": "C0123456789"}):
            with Run(self.ARGV, env=env) as send:
                self.assertEqual(send.code, 0)
                self.assertEqual(send.calls, [])
                self.assertIn("Cursor usage limit reached", send.summary_text)
                self.assertIn("until 2026-12-01", send.summary_text)
                self.assertIn("not set", send.summary_text)
                self.assertNotIn("sent", send.outputs)

    def test_cache_hit_writes_the_summary_and_does_not_send(self):
        env = {"SLACK_BOT_TOKEN": TOKEN, "SLACK_ALERT_CHANNEL": "C0123456789"}
        with Run(self.ARGV + ["--already-sent", "true"], env=env) as send:
            self.assertEqual(send.calls, [])
            self.assertIn("already sent", send.summary_text)

    def test_bad_channel_is_not_sent_to(self):
        env = {"SLACK_BOT_TOKEN": TOKEN, "SLACK_ALERT_CHANNEL": "#general\n::error::x"}
        with Run(self.ARGV, env=env) as send:
            self.assertEqual(send.code, 0)
            self.assertEqual(send.calls, [])

    def test_dm_and_user_ids_are_refused(self):
        for channel in ("D0123456789", "U0123456789", "W0123456789"):
            env = {"SLACK_BOT_TOKEN": TOKEN, "SLACK_ALERT_CHANNEL": channel}
            with Run(self.ARGV, env=env) as send:
                self.assertEqual(send.calls, [], channel)
        with Run(self.ARGV, env={"SLACK_BOT_TOKEN": TOKEN, "SLACK_ALERT_CHANNEL": "G0123456789"}) as send:
            self.assertEqual(len(send.calls), 1)
            self.assertEqual(send.lookups, ["https://slack.com/api/conversations.info?channel=G0123456789"])

    def test_a_multi_person_dm_is_refused(self):
        # A G id can be an MPIM or a private channel; only Slack can say which.
        env = {"SLACK_BOT_TOKEN": TOKEN, "SLACK_ALERT_CHANNEL": "G0123456789"}
        for conversation in ({"is_im": False, "is_mpim": True}, {"is_im": True, "is_mpim": False}):
            with Run(self.ARGV, env=env, conversation=conversation) as send:
                self.assertEqual(send.calls, [], conversation)
                self.assertNotIn("sent", send.outputs)
                self.assertIn("could not be confirmed as a channel", send.summary_text)
        with Run(self.ARGV, env=env, conversation={"is_im": False, "is_mpim": False, "is_private": True}) as send:
            self.assertEqual(len(send.calls), 1)

    def test_an_unconfirmed_channel_is_not_sent_to(self):
        # Fails closed: a missing scope, a transport error or a reply missing the flags.
        env = {"SLACK_BOT_TOKEN": TOKEN, "SLACK_ALERT_CHANNEL": "C0123456789"}
        for conversation in ({"ok": False, "error": "missing_scope"}, OSError("down"), {"is_im": False},
                             {"ok": True, "channel": "x"}):
            with Run(self.ARGV, env=env, conversation=conversation) as send:
                self.assertEqual(send.code, 0)
                self.assertEqual(send.calls, [], conversation)

    def test_a_cache_hit_is_an_annotation_not_only_a_summary(self):
        env = {"SLACK_BOT_TOKEN": TOKEN, "SLACK_ALERT_CHANNEL": "C0123456789"}
        with Run(self.ARGV + ["--already-sent", "true"], env=env) as send:
            self.assertRegex(send.log, r"(?m)^::warning::.*NOT re-sent")

    def test_post_targets_the_channel_never_a_dm(self):
        env = {"SLACK_BOT_TOKEN": TOKEN, "SLACK_ALERT_CHANNEL": "C0123456789"}
        with Run(self.ARGV, env=env) as send:
            self.assertEqual(len(send.calls), 1)
            token, channel, text = send.calls[0]
            self.assertEqual((token, channel), (TOKEN, "C0123456789"))
            self.assertIn("https://github.com/octo/widget/actions/runs/42", text)
            self.assertEqual(send.outputs.get("sent"), "true")

    def test_garbage_arguments_exit_zero(self):
        for argv in (["send", "--class", "auth", "--window", "2026-11"],
                     ["send", "--class", "usage_limit", "--window", "2026-11", "--cells", "lots"],
                     ["bogus"], []):
            with Run(argv) as send:
                self.assertEqual(send.code, 0)
                self.assertEqual(send.calls, [])


class InjectionTest(unittest.TestCase):
    """A forged findings record reaches nothing verbatim."""

    CRAFTED = f"::error::pwned\n##[group]x\r\n<!channel> Bearer {TOKEN} ::add-mask::"

    def assert_clean(self, *texts):
        for text in texts:
            self.assertNotIn(TOKEN, text)
            self.assertNotIn("pwned", text)
            self.assertNotIn("##[", text)
            self.assertNotIn("<!channel>", text)
            self.assertIsNone(re.search(r"(^|\n)\s*::", text), text)

    def test_crafted_fields_never_reach_alert_summary_or_log(self):
        env = {"SLACK_BOT_TOKEN": TOKEN, "SLACK_ALERT_CHANNEL": "C0123456789"}
        with tempfile.TemporaryDirectory() as panel:
            record = limit(reset=self.CRAFTED, error=self.CRAFTED)
            record["error_class"] = "usage_limit"
            write_cell(panel, "adversarial-x", record)
            with Run(["plan", "--panel-dir", panel]) as plan:
                out = plan.outputs
                self.assertEqual(out["window"], "2026-11")
                self.assert_clean(plan.log, plan.read(plan.output))
            for env_case in (env, {}):
                with Run(["send", "--class", out["class"], "--window", out["window"], "--cells", out["cells"]],
                         env=env_case) as send:
                    texts = [send.log, send.summary_text] + [call[2] for call in send.calls]
                    self.assert_clean(*texts)

    def test_crafted_class_is_not_alerted(self):
        with tempfile.TemporaryDirectory() as panel:
            write_cell(panel, "a", limit(kind=self.CRAFTED))
            with Run(["plan", "--panel-dir", panel]) as plan:
                self.assertEqual(plan.outputs, {"alert": "false"})

    def test_crafted_window_argument_is_refused(self):
        with Run(["send", "--class", "usage_limit", "--window", self.CRAFTED, "--cells", "1"],
                 env={"SLACK_BOT_TOKEN": TOKEN, "SLACK_ALERT_CHANNEL": "C0123456789"}) as send:
            self.assertEqual(send.calls, [])
            self.assert_clean(send.log, send.summary_text)

    def test_cell_label_is_reduced(self):
        self.assertEqual(limit_alert.safe_label("a::b\n##[c"), "a??b????c")


def read_workflow():
    with open(WORKFLOW, encoding="utf-8") as f:
        return f.read()


def job_block(name):
    lines = read_workflow().split("\n")
    start = lines.index(f"  {name}:")
    end = next(i for i in range(start + 1, len(lines)) if re.match(r"^  [A-Za-z0-9_-]+:\s*$", lines[i]))
    return "\n".join(lines[start:end])


class WorkflowShapeTest(unittest.TestCase):
    def test_the_secret_is_declared_optional(self):
        text = read_workflow()
        self.assertRegex(text, r"\n      SLACK_ALERT_CHANNEL:\n        description: >-\n(?:          .*\n)+        required: false\n")

    def test_the_alert_job_checks_out_only_the_assets(self):
        job = job_block("limit-alert")
        self.assertEqual(job.count("uses: actions/checkout@"), 1)
        self.assertIn("repository: Comfy-Org/github-workflows", job)
        self.assertIn("runs-on: ubuntu-latest", job)
        self.assertIn("contents: read", job)
        self.assertNotIn("write", re.search(r"permissions:\n((?:      .*\n)+)", job + "\n").group(1))

    def test_dedup_uses_pinned_lookup_only_restore_then_save(self):
        job = job_block("limit-alert")
        self.assertRegex(job, r"uses: actions/cache/restore@[0-9a-f]{40} # v\d")
        self.assertRegex(job, r"uses: actions/cache/save@[0-9a-f]{40} # v\d")
        self.assertIn("lookup-only: true", job)
        self.assertLess(job.index("actions/cache/restore@"), job.index("limit-alert.py\" send"))
        self.assertLess(job.index("limit-alert.py\" send"), job.index("actions/cache/save@"))
        save = job[job.index("- name: Save the dedup key"):]
        self.assertIn("if: steps.send.outputs.sent == 'true'", save)

    def test_every_delivery_step_is_continue_on_error(self):
        steps = {chunk.split("\n", 1)[0]: chunk for chunk in job_block("limit-alert").split("\n      - name: ")[1:]}
        for step in ("Download panel findings", "Classify limit event", "Look up the dedup key",
                     "Alert an operator", "Write the dedup marker", "Save the dedup key"):
            self.assertIn("continue-on-error: true", steps[step], step)

    def test_the_alert_job_skips_byok(self):
        self.assertRegex(job_block("limit-alert"), r"\n    if: \$\{\{ !cancelled\(\) && !inputs\.byok && ")

    def test_the_alert_channel_reaches_only_the_alert_job(self):
        text = read_workflow()
        self.assertEqual(len(re.findall(r"secrets\.SLACK_ALERT_CHANNEL", text)), 1)
        self.assertEqual(len(re.findall(r"secrets\.SLACK_ALERT_CHANNEL", job_block("limit-alert"))), 1)

    def test_the_judge_job_holds_no_slack_token(self):
        self.assertNotIn("SLACK_BOT_TOKEN", job_block("consolidate"))
        self.assertNotIn("SLACK_ALERT_CHANNEL", job_block("consolidate"))


if __name__ == "__main__":
    unittest.main()
