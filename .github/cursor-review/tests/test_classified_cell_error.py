#!/usr/bin/env python3
"""A Cursor cell's classified failure (cell-error.py's `error_class`), read back.

The motivating round: all six panel cells died on a Cursor usage limit. The
consolidated review said only "Panel did not produce any findings ... see the
run logs" and listed every cell as `model:type (error)`, and the approver's
card and standing review said "A human is needed: the findings did not land as
resolvable threads. A re-run would land the same way." — wrong advice for a
cap that resets on a date.

These cases pin, end to end through the real code: the consolidate step keeps
the fields; the panel summary groups one cause per line and labels cells by
class; the card and the standing review name the cause and when to re-run,
without the "human" wording; billing and auth get their own advice; a crafted
`error` / `error_reset` never reaches a comment verbatim; and none of it moves
a gate outcome or auto-retry.

Run: python3 -m unittest discover -s .github/cursor-review/tests -p 'test_*.py' -v
"""

import importlib.util
import json
import os
import tempfile
import unittest

# Modules, not names: a TestCase class imported by name would be collected
# (and run) a second time under this module.
import test_auto_approve as TAA
import test_post_review as TPR
from test_workflow_panel_integrity import read_workflow, run_step, split_jobs, step_named

HERE = os.path.dirname(__file__)
_SPEC = importlib.util.spec_from_file_location("cell_error_read_test", os.path.join(HERE, "..", "cell-error.py"))
CE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(CE)
AA, PR, CARD = TAA.AA, TPR.PR, TAA.CARD

HUMAN = "A human is needed"
SAME_WAY = "A re-run would land the same way."
USAGE_LINE = ("Cursor usage limit reached, resets Dec 1 UTC; "
              "re-run after reset or once the limit is raised")
CRAFTED = ("::error::forged\n##[group]x\nAuthorization: Bearer sk-abcdefghijklmnop0123 "
           "visit https://evil.example")


def classified(kind, reset="", error=None, **extra):
    """PANEL_FULL with every cell errored on `kind`."""
    cells = []
    for c in TAA.PANEL_FULL:
        cell = dict(c, status="error", error_class=kind, **extra)
        cell["error"] = error if error is not None else f"{CE.PREFIX[kind]}: whatever the CLI said"
        if reset:
            cell["error_reset"] = reset
        cells.append(cell)
    return cells


USAGE_PANEL = classified("usage_limit", "Dec 1 UTC")


class ConsolidatePassThroughTest(unittest.TestCase):
    """aggregate-panel.py keeps the whole record; `Build consolidated findings
    file` used to rebuild each cell as model/review_type/status only."""

    def test_the_fields_reach_consolidated_json_bounded(self):
        step = step_named(split_jobs(read_workflow())["consolidate"], "Build consolidated findings file")
        with tempfile.TemporaryDirectory() as d:
            panel = [
                {"model": "m1", "review_type": "adversarial", "status": "error", "findings": [],
                 "error": "x" * 5000, "error_class": "usage_limit", "error_reset": "Dec 1 UTC"},
                {"model": "m1", "review_type": "edge-case", "status": "error", "findings": [],
                 "error_class": ["not", "a", "string"]},
                # An ok cell's leftovers are not a failure cause.
                {"model": "m2", "review_type": "adversarial", "status": "ok", "findings": [],
                 "error_class": "auth"},
            ]
            with open(os.path.join(d, "panel.json"), "w", encoding="utf-8") as f:
                json.dump(panel, f)
            with open(os.path.join(d, "judge-findings.json"), "w", encoding="utf-8") as f:
                json.dump({"status": "ok", "findings": []}, f)
            done, _ = run_step(step, {"steps.aggregate.outputs.ok_count": "1",
                                      "steps.aggregate.outputs.panel_inconsistent": "false"}, d)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            with open(os.path.join(d, "consolidated.json"), encoding="utf-8") as f:
                meta = json.load(f)["panel"]
        self.assertEqual(meta[0]["error_class"], "usage_limit")
        self.assertEqual(meta[0]["error_reset"], "Dec 1 UTC")
        self.assertEqual(len(meta[0]["error"]), 300)
        self.assertNotIn("error_class", meta[1])
        self.assertEqual(meta[2], {"model": "m2", "review_type": "adversarial", "status": "ok"})


class ReadBackTest(unittest.TestCase):
    def test_causes_group_by_class_and_reset(self):
        panel = classified("usage_limit", "Dec 1 UTC")[:4] + classified("auth")[:2]
        self.assertEqual(CE.actionable_causes(panel), [
            ("Cursor usage limit reached, resets Dec 1 UTC",
             "re-run after reset or once the limit is raised", 4),
            ("Cursor authentication failed", "re-run once the Cursor API key is fixed", 2),
        ])

    def test_only_an_errored_cursor_cell_with_a_known_class_counts(self):
        for cell in ({"status": "ok", "error_class": "usage_limit"},
                     {"status": "mismatch", "error_class": "usage_limit"},
                     {"status": "error", "error_class": "usage_limit", "direct": True},
                     {"status": "error", "error_class": "usage_limit", "direct_api": True},
                     {"status": "error", "error_class": "quota"},
                     {"status": "error", "error_class": "cli_error"},
                     {"status": "error"},
                     "not a dict"):
            self.assertEqual(CE.actionable_causes([cell]), [], cell)

    def test_a_reset_is_shown_only_in_a_shape_cell_error_writes(self):
        for reset in ("Dec 1 UTC", "2026-12-01T00:00:00Z", "2026-12-01 at 00:00 UTC", "2026-12-01T00:00+05:30"):
            self.assertEqual(CE.cell_reset({"status": "error", "error_class": "billing", "error_reset": reset}),
                             reset)
        for reset in ("Dec 1 UTC [click](https://evil.example)", "::error::x", "soon", "x" * 50, 7):
            self.assertEqual(CE.cell_reset({"status": "error", "error_class": "usage_limit", "error_reset": reset}),
                             "", reset)
        # An auth error's timestamp is no reset.
        self.assertEqual(CE.cell_reset({"status": "error", "error_class": "auth", "error_reset": "Dec 1 UTC"}), "")


class PanelSummaryTest(unittest.TestCase):
    def test_six_usage_limited_cells_print_one_classified_line(self):
        summary = PR.build_panel_summary(USAGE_PANEL)
        self.assertIn("_Panel: 0/6 reviewers contributed findings._", summary)
        self.assertEqual(summary.count("Cursor usage limit reached"), 1, summary)
        self.assertIn(f"_⚠️ 6 reviewers: {USAGE_LINE}._", summary)
        self.assertIn("m1:adversarial (usage limit)", summary)
        self.assertNotIn("(error)", summary)

    def test_billing_and_auth_get_their_own_advice(self):
        self.assertIn("6 reviewers: Cursor billing error; re-run once billing is fixed.",
                      PR.build_panel_summary(classified("billing")))
        summary = PR.build_panel_summary(classified("auth"))
        self.assertIn("6 reviewers: Cursor authentication failed; re-run once the Cursor API key is fixed.", summary)
        self.assertIn("m3:edge-case (auth error)", summary)

    def test_a_cli_error_is_labelled_but_given_no_advice(self):
        summary = PR.build_panel_summary(classified("cli_error"))
        self.assertIn("m1:adversarial (CLI error)", summary)
        self.assertNotIn("re-run", summary)

    def test_an_unclassified_panel_reads_as_before(self):
        panel = TAA.panel_with(("m1", "adversarial"))
        self.assertEqual(PR.build_panel_summary(panel),
                         "_Panel: 5/6 reviewers contributed findings._\n\n"
                         "_Reviewers that did not contribute: m1:adversarial (error)_")

    def test_the_no_findings_review_names_the_cause_not_the_run_logs(self):
        posted = TPR.EndToEndPostTest().run_main([], panel=USAGE_PANEL)
        body = posted[0]["body"]
        self.assertIn("\n⚠️ **Panel did not produce any findings.**\n", body)
        self.assertIn(USAGE_LINE, body)
        self.assertNotIn("the run logs", body)

    def test_an_unclassified_all_failed_review_still_points_at_the_run_logs(self):
        posted = TPR.EndToEndPostTest().run_main([], panel=TAA.panel_with(*[(c["model"], c["review_type"])
                                                                            for c in TAA.PANEL_FULL]))
        self.assertIn("the run logs for the underlying cause", posted[0]["body"])

    def test_one_unexplained_cell_keeps_the_run_logs_pointer(self):
        panel = classified("usage_limit")[:5] + classified("cli_error")[5:]
        self.assertFalse(PR.panel_cause_known(panel))
        self.assertTrue(PR.panel_cause_known(classified("usage_limit")))
        posted = TPR.EndToEndPostTest().run_main([], panel=panel)
        self.assertIn("the run logs for the underlying cause", posted[0]["body"])

    def test_a_crafted_error_and_reset_cannot_reach_the_review(self):
        panel = classified("usage_limit", reset=CRAFTED, error=CRAFTED)
        body = TPR.EndToEndPostTest().run_main([], panel=panel)[0]["body"]
        for fragment in ("::error::", "##[group]", "sk-abcdefghijklmnop0123", "evil.example", "forged"):
            self.assertNotIn(fragment, body)
        self.assertIn("6 reviewers: Cursor usage limit reached; re-run after reset", body)


class ApproverWordingTest(unittest.TestCase):
    """The card and the standing review, through cmd_decide."""

    def decide(self, panel):
        case = TAA.StatusCardAndStandingBlockTest()
        rc, gate = case.run_decide(panel=panel, delivered="false")
        return case, rc, gate

    def test_a_usage_limited_panel_names_the_cause_and_when_to_re_run(self):
        case, rc, gate = self.decide(USAGE_PANEL)
        self.assertEqual((rc, gate), (0, AA.GATE_UNTRUSTED))
        card = case.card_body()
        standing = case.reviews_posted[0]["body"]
        self.assertEqual(case.reviews_posted[0]["event"], AA.REQUEST_CHANGES)
        case.assert_markers(card, "no_decision", "push_then_relabel")
        for body in (card, standing):
            self.assertNotIn(HUMAN, body)
            self.assertNotIn(SAME_WAY, body)
            self.assertIn("Cursor usage limit reached, resets Dec 1 UTC (6 panel reviewers); "
                          "re-run after reset or once the limit is raised.", body)
            self.assertIn("6/6 panel reviewers did not complete (6: Cursor usage limit reached, "
                          "resets Dec 1 UTC)", body)
            self.assertIn("push a commit so the head moves", body)

    def test_billing_and_auth_each_get_their_own_wording(self):
        for kind, advice in (("billing", "Cursor billing error (6 panel reviewers); re-run once billing is fixed."),
                             ("auth", "Cursor authentication failed (6 panel reviewers); "
                                      "re-run once the Cursor API key is fixed.")):
            with self.subTest(kind=kind):
                nxt, text = AA.no_decision_next(["6/6 panel reviewers did not complete", AA.REASON_NOT_DELIVERED],
                                                panel=classified(kind))
                self.assertEqual(nxt, CARD.NEXT_PUSH)
                self.assertTrue(text.startswith(advice), text)
                self.assertNotIn(HUMAN, text)
                self.assertNotIn(SAME_WAY, text)

    def test_a_crafted_error_and_reset_cannot_reach_the_card(self):
        case, _, _ = self.decide(classified("usage_limit", reset=CRAFTED, error=CRAFTED))
        for body in (case.card_body(), case.reviews_posted[0]["body"]):
            for fragment in ("::error::", "##[group]", "sk-abcdefghijklmnop0123", "evil.example", "forged"):
                self.assertNotIn(fragment, body)

    def test_a_partial_panel_names_the_cause_on_the_re_run_step(self):
        panel = TAA.PANEL_FULL[:4] + classified("usage_limit", "Dec 1 UTC")[4:]
        nxt, text = AA.no_decision_next(["2/6 panel reviewers did not complete"], panel=panel)
        self.assertEqual(nxt, CARD.NEXT_PUSH)
        self.assertTrue(text.startswith("Cursor usage limit reached, resets Dec 1 UTC (2 panel reviewers)"), text)
        nxt, text = AA.no_decision_next(["2/6 panel reviewers did not complete", AA.REASON_HEAD_MOVED], panel=panel)
        self.assertEqual(nxt, CARD.NEXT_RELABEL)
        self.assertTrue(text.endswith(" " + CARD.next_relabel_text()), text)
        self.assertNotIn("To re-run", text)

    def test_a_delivery_failure_beside_a_partial_panel_still_needs_a_human(self):
        # Some cells completed, so the review COULD have landed as threads: the
        # failed delivery is a cause of its own, and the cell cause rides along.
        panel = TAA.PANEL_FULL[:4] + classified("usage_limit")[4:]
        nxt, text = AA.no_decision_next(["2/6 panel reviewers did not complete", AA.REASON_NOT_DELIVERED],
                                        panel=panel)
        self.assertEqual(nxt, CARD.NEXT_HUMAN)
        self.assertIn(SAME_WAY, text)
        self.assertIn("Also: Cursor usage limit reached (2 panel reviewers)", text)

    def test_one_unexplained_failed_cell_keeps_the_delivery_cause(self):
        # Every cell failed, but one on no actionable class: its failure is
        # not explained, so the delivery failure still needs a human.
        panel = classified("usage_limit")[:1] + classified("cli_error")[1:]
        nxt, text = AA.no_decision_next(["6/6 panel reviewers did not complete", AA.REASON_NOT_DELIVERED],
                                        panel=panel)
        self.assertEqual(nxt, CARD.NEXT_HUMAN)
        self.assertIn("the findings did not land as resolvable threads", text)
        self.assertIn("Also: Cursor usage limit reached (1 panel reviewer)", text)

    def test_a_tolerated_cell_is_not_named_when_the_round_withholds_for_another_reason(self):
        panel = TAA.PANEL_FULL[:5] + classified("usage_limit")[5:]
        for reasons in ([AA.REASON_HEAD_MOVED], [AA.REASON_NOT_DELIVERED]):
            with self.subTest(reasons=reasons):
                self.assertEqual(AA.no_decision_next(reasons, panel=panel), AA.no_decision_next(reasons))

    def test_a_possibly_forged_panel_names_no_cell_cause(self):
        panel = TAA.PANEL_FULL[:4] + classified("usage_limit")[4:]
        reasons = ["2/6 panel reviewers did not complete", AA.REASON_PANEL_INCONSISTENT]
        nxt, text = AA.no_decision_next(reasons, panel=panel)
        self.assertEqual(nxt, CARD.NEXT_HUMAN)
        self.assertNotIn("Also:", text)
        self.assertNotIn("usage limit", text)

    def test_an_unclassified_all_failed_panel_reads_as_before(self):
        panel = TAA.panel_with(*[(c["model"], c["review_type"]) for c in TAA.PANEL_FULL])
        self.assertEqual(AA.no_decision_next([AA.REASON_NOT_DELIVERED], panel=panel),
                         AA.no_decision_next([AA.REASON_NOT_DELIVERED]))

    def test_the_wording_changes_no_outcome(self):
        # Same event, gate, tolerated set and auto-retry answer with or without
        # the class: it is forgeable, so it may only change what the text says.
        plain = TAA.panel_with(*[(c["model"], c["review_type"]) for c in TAA.PANEL_FULL])
        for max_failed in (0, 1, 6):
            for delivered in (True, False):
                a = AA.decide_gate("low", [], plain, "ok", delivered, TAA.SHA, TAA.SHA, [],
                                   max_failed_reviewers=max_failed)
                b = AA.decide_gate("low", [], USAGE_PANEL, "ok", delivered, TAA.SHA, TAA.SHA, [],
                                   max_failed_reviewers=max_failed)
                self.assertEqual((a[0], a[1], a[3]), (b[0], b[1], b[3]))
                self.assertEqual(len(a[2]), len(b[2]))
                for retry_errored in (False, True):
                    self.assertEqual(AA.auto_retry_eligible(a[2], retry_errored=retry_errored),
                                     AA.auto_retry_eligible(b[2], retry_errored=retry_errored))
        one = TAA.PANEL_FULL[:5] + classified("usage_limit")[5:]
        reason, tolerated = AA.panel_gate(one, max_failed=1)
        self.assertIsNone(reason)
        self.assertEqual(len(tolerated), 1)


if __name__ == "__main__":
    unittest.main()
