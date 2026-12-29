"""Hermetic orchestration tests for validate.py, scoped to the supersession-guard and
fail-closed-status-publishing cluster (cursor-review findings on validate.py:214/314)."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lib  # noqa: E402
import validate  # noqa: E402


class FakeGitHub:
    repo = "Comfy-Org/example"

    def __init__(self, *, protected=True, changed_files=None, current_override=None,
                 pending_publish_ok=True, diff=None):
        self.protected = protected
        self._changed_files = changed_files if changed_files is not None else []
        self.current_override = current_override
        self.pending_publish_ok = pending_publish_ok
        self._diff = diff
        self.diff_requests = []
        self.statuses = []
        self.deleted_comments = []
        self.upserted_comments = []
        self.pr = {
            "number": 17,
            "state": "open",
            "head": {"sha": "abc123"},
            "base": {"ref": "main"},
            "body": "## Cost impact\nnone",
            "labels": [],
            "changed_files": 0,
        }

    def get(self, path, *, paginate=False):
        if path.endswith("/pulls/17"):
            return dict(self.pr)
        raise AssertionError(f"unexpected GitHub request: {path}")

    def branch_is_protected(self, branch):
        return self.protected

    def publish_status(self, sha, state, description, target_url, *, critical=False):
        self.statuses.append((sha, state, description, critical))
        if state == "pending":
            return self.pending_publish_ok
        return True

    def changed_files(self, pr, declared_count=None):
        # Entries are mutated in place by the recovery path, so hand out the real dicts
        # inside a fresh list — exactly what the live method does.
        return list(self._changed_files)

    def pull_request_diff(self, pr):
        self.diff_requests.append(pr)
        return self._diff

    def upsert_marker_comment(self, pr, body):
        self.upserted_comments.append((pr, body))

    def delete_marker_comment(self, pr):
        self.deleted_comments.append(pr)

    def current_pr_target(self, pr):
        if self.current_override is not None:
            return self.current_override
        return (self.pr["head"]["sha"], self.pr["base"]["ref"], self.pr["body"],
                frozenset(lbl["name"] for lbl in self.pr["labels"]))


def event():
    return {
        "workflow_run": {
            "event": "pull_request",
            "head_sha": "abc123",
            "pull_requests": [{"number": 17}],
        }
    }


def validator(github):
    # Patterns arrive COMPILED in production (main() builds them with lib.parse_patterns),
    # so compile them here too: the pre-existing raw-string list never reached first_match
    # because every test's changed-file list was empty, and a test that does reach it with
    # raw strings dies on `'str' object has no attribute 'search'` rather than on its claim.
    return validate.Validator(github, lib.parse_patterns(r"posthog\.capture"),
                              True, True, "run-url", "cost-exempt")


class SupersessionGuard(unittest.TestCase):
    def test_passes_through_when_pr_is_unchanged(self):
        github = FakeGitHub()
        self.assertEqual(validator(github).run(event()), 0)
        self.assertEqual([s[1] for s in github.statuses], ["pending", "success"])
        self.assertEqual(github.deleted_comments, [17])

    def test_fails_closed_without_publishing_when_refetch_fails(self):
        github = FakeGitHub(current_override=None)

        # current_override=None is indistinguishable from "not set" on the fake, so force it
        # by monkeypatching the method directly for this one test.
        github.current_pr_target = lambda pr: None

        self.assertEqual(validator(github).run(event()), 0)
        self.assertEqual([s[1] for s in github.statuses], ["pending"])
        self.assertEqual(github.deleted_comments, [])

    def test_fails_closed_when_body_changed_since_validation(self):
        github = FakeGitHub()
        github.current_override = ("abc123", "main", "## Cost impact\nCHANGED", frozenset())

        self.assertEqual(validator(github).run(event()), 0)
        self.assertEqual([s[1] for s in github.statuses], ["pending"])
        self.assertEqual(github.deleted_comments, [])

    def test_fails_closed_when_labels_changed_since_validation(self):
        github = FakeGitHub()
        github.current_override = ("abc123", "main", github.pr["body"], frozenset({"cost-exempt"}))

        self.assertEqual(validator(github).run(event()), 0)
        self.assertEqual([s[1] for s in github.statuses], ["pending"])
        self.assertEqual(github.deleted_comments, [])

    def test_marker_comment_is_not_deleted_before_the_guard_runs(self):
        # Regression for the ordering bug: delete_marker_comment used to run before
        # _guard_supersession, so a superseded pass could erase a newer run's failure comment.
        github = FakeGitHub()
        github.current_override = ("def456", "main", github.pr["body"], frozenset())

        self.assertEqual(validator(github).run(event()), 0)
        self.assertEqual(github.deleted_comments, [])


class FailClosedStatusPublishing(unittest.TestCase):
    """These four publish `error`, not `failure`, since the honesty fix: each is this gate
    unable to reach a verdict (PR fetch failed, PR resolution ambiguous, branch protection
    unreadable, wrong triggering event), never a finding about the PR's cost impact. Leaving
    them as `failure` contradicted the contract the module docstring states. The exit code is
    unchanged at 1, so fail-closed behaviour is identical."""

    def test_unreadable_branch_protection_publishes_error_on_head_sha(self):
        github = FakeGitHub(protected=None)

        self.assertEqual(validator(github).run(event()), 1)
        self.assertEqual(github.statuses, [("abc123", "error",
                                            github.statuses[0][2], True)])

    def test_pr_fetch_failure_publishes_error_on_head_sha(self):
        github = FakeGitHub()
        github.pr = None  # type: ignore[assignment]

        def get(path, *, paginate=False):
            return None

        github.get = get

        self.assertEqual(validator(github).run(event()), 1)
        self.assertEqual([s[1] for s in github.statuses], ["error"])
        self.assertEqual(github.statuses[0][0], "abc123")

    def test_missing_base_branch_publishes_error_on_head_sha(self):
        github = FakeGitHub()
        github.pr["base"] = {"ref": ""}

        self.assertEqual(validator(github).run(event()), 1)
        self.assertEqual([s[1] for s in github.statuses], ["error"])

    def test_non_pull_request_workflow_run_publishes_error_before_any_pr_lookup(self):
        github = FakeGitHub()

        def get(path, *, paginate=False):
            raise AssertionError("must not look up the PR before checking wr_event")

        github.get = get
        bad_event = event()
        bad_event["workflow_run"]["event"] = "push"

        self.assertEqual(validator(github).run(bad_event), 1)
        self.assertEqual(github.statuses, [("abc123", "error", github.statuses[0][2], True)])


class MergeRaceBeforeValidate(unittest.TestCase):
    """Regression for the merge-queue race: the signal workflow runs on a PR that merges
    (closing it) before this workflow_run executes, so the open-PR lookup finds zero — not
    because the result is ambiguous, but because it is moot. Observed live on
    ComfyUI_frontend's 2026-11-24 merge of PR #24114: run 45391308799 hard-failed with
    'Expected exactly one open PR ... found 0' even though SOFT_FAIL=true."""

    def test_already_merged_pr_skips_cleanly_without_publishing_a_status(self):
        github = FakeGitHub()
        github.pr["state"] = "closed"
        github.pr["merged_at"] = "2026-11-24T09:06:53Z"

        self.assertEqual(validator(github).run(event()), 0)
        self.assertEqual(github.statuses, [])
        self.assertEqual(github.upserted_comments, [])
        self.assertEqual(github.deleted_comments, [])

    def test_already_merged_pr_via_fork_fallback_also_skips_cleanly(self):
        github = FakeGitHub()
        github.pr["state"] = "closed"
        github.pr["merged_at"] = "2026-11-24T09:06:53Z"

        def get(path, *, paginate=False):
            if path.endswith("/commits/abc123/pulls"):
                return [{"number": 17, "base": {"repo": {"full_name": github.repo}}}]
            if path.endswith("/pulls/17"):
                return dict(github.pr)
            raise AssertionError(f"unexpected GitHub request: {path}")

        github.get = get
        fork_event = {"workflow_run": {"event": "pull_request", "head_sha": "abc123",
                                        "pull_requests": []}}

        self.assertEqual(validator(github).run(fork_event), 0)
        self.assertEqual(github.statuses, [])

    def test_closed_without_merging_still_fails_closed(self):
        # A closed-but-not-merged PR is genuine ambiguity (abandoned PR, not a merge race):
        # there is no "the result is moot, it already merged" justification to skip silently.
        github = FakeGitHub()
        github.pr["state"] = "closed"
        github.pr["merged_at"] = None

        self.assertEqual(validator(github).run(event()), 1)
        self.assertEqual([s[1] for s in github.statuses], ["error"])

    def test_two_merged_candidates_is_still_ambiguous_and_fails_closed(self):
        github = FakeGitHub()
        github.pr["state"] = "closed"
        github.pr["merged_at"] = "2026-11-24T09:06:53Z"

        def get(path, *, paginate=False):
            if path.endswith("/pulls/17") or path.endswith("/pulls/18"):
                return dict(github.pr)
            raise AssertionError(f"unexpected GitHub request: {path}")

        github.get = get
        two_candidates = event()
        two_candidates["workflow_run"]["pull_requests"] = [{"number": 17}, {"number": 18}]

        self.assertEqual(validator(github).run(two_candidates), 1)
        self.assertEqual([s[1] for s in github.statuses], ["error"])

    def test_merged_candidate_with_failed_lookup_still_fails_closed(self):
        github = FakeGitHub()
        github.pr["state"] = "closed"
        github.pr["merged_at"] = "2026-11-24T09:06:53Z"

        def get(path, *, paginate=False):
            if path.endswith("/pulls/17"):
                return dict(github.pr)
            if path.endswith("/pulls/18"):
                return None
            raise AssertionError(f"unexpected GitHub request: {path}")

        github.get = get
        two_candidates = event()
        two_candidates["workflow_run"]["pull_requests"] = [{"number": 17}, {"number": 18}]

        self.assertEqual(validator(github).run(two_candidates), 1)
        self.assertEqual([s[1] for s in github.statuses], ["error"])


FORK = "forker/example"
BRANCH = "feat/x y"


def fork_pr(number, *, sha="abc123", repo=FORK, ref=BRANCH, base="Comfy-Org/example",
            state="open", merged_at=None):
    """One PR object as the pulls list/get endpoints shape it, for the fork fallback."""
    return {
        "number": number, "state": state, "merged_at": merged_at,
        "head": {"sha": sha, "ref": ref, "repo": {"full_name": repo} if repo else None},
        "base": {"ref": "main", "repo": {"full_name": base}},
        "body": "## Cost impact\nnone", "labels": [], "changed_files": 0,
    }


def fork_event():
    return {"workflow_run": {"event": "pull_request", "head_sha": "abc123",
                             "pull_requests": [], "head_branch": BRANCH,
                             "head_repository": {"full_name": FORK,
                                                 "owner": {"login": "forker"}}}}


OPEN_LISTING = "/repos/Comfy-Org/example/pulls?state=open&per_page=100"
BRANCH_LISTING = ("/repos/Comfy-Org/example/pulls?state=all&head=forker%3Afeat%2Fx+y"
                  "&per_page=100")


class OpenPrListingFallback(unittest.TestCase):
    """BE-30306: a fork run can arrive with empty workflow_run.pull_requests AND an empty
    commit->PR association. The fallback must read the COMPLETE open-PR list for this repo,
    because a commit status is keyed by SHA: an open sibling PR at the same commit on another
    branch shares the status, and resolving only the run's own branch would let whichever
    run finished last paint the other one green (validate.py review thread r5074945476)."""

    _SAME = object()

    def _github(self, *, assoc=(), listing=(), branch_listing=(), refetch=None,
                relisting=_SAME):
        """``relisting`` (default: ``listing`` again) answers every open-PR listing read
        after the first, i.e. the uniqueness recheck immediately before success."""
        github = FakeGitHub()
        github.requests = []
        refetch = refetch or {}
        listing_reads = []

        def get(path, *, paginate=False):
            github.requests.append((path, paginate))
            if path.endswith("/commits/abc123/pulls"):
                return list(assoc) if isinstance(assoc, tuple) else assoc
            if path == OPEN_LISTING:
                self.assertTrue(paginate, "the open-PR listing must be read in full")
                answer = listing if not listing_reads or relisting is self._SAME else relisting
                listing_reads.append(path)
                return list(answer) if isinstance(answer, tuple) else answer
            if path == BRANCH_LISTING:
                self.assertTrue(paginate)
                return list(branch_listing) if isinstance(branch_listing, tuple) else branch_listing
            for number, data in refetch.items():
                if path.endswith(f"/pulls/{number}"):
                    return data
            raise AssertionError(f"unexpected GitHub request: {path}")

        github.get = get
        return github

    def _run(self, github, event_payload=None):
        errors = []
        with mock.patch.object(validate, "error", side_effect=errors.append):
            rc = validator(github).run(event_payload or fork_event())
        return rc, errors

    def assertFailedClosed(self, github, rc, errors, fragment):
        self.assertEqual(rc, 1)
        self.assertEqual(github.statuses, [("abc123", "error", mock.ANY, True)])
        self.assertTrue(any(fragment in e for e in errors), errors)

    def test_unique_fork_pr_resolves_from_the_complete_open_listing(self):
        # Real shape: frontend run 52211116406 / #26137, association empty, one open match.
        github = self._github(listing=(fork_pr(9, sha="other"), fork_pr(17)),
                              refetch={17: fork_pr(17)})
        rc, errors = self._run(github)
        self.assertEqual((rc, errors), (0, []))
        self.assertEqual([s[1] for s in github.statuses], ["pending", "success"])
        self.assertIn((OPEN_LISTING, True), github.requests)

    def test_match_beyond_the_first_page_is_found(self):
        # gh --paginate concatenates every page; a 30-entry default page would miss #17.
        listing = tuple(fork_pr(1000 + i, sha=f"s{i}") for i in range(250)) + (fork_pr(17),)
        github = self._github(listing=listing, refetch={17: fork_pr(17)})
        self.assertEqual(self._run(github), (0, []))

    def test_same_sha_sibling_on_another_branch_fails_closed(self):
        for sibling in (fork_pr(18, ref="feat/other"), fork_pr(18, repo="someone/else"),
                        fork_pr(18, repo="Comfy-Org/example", ref="main-copy")):
            with self.subTest(sibling=sibling["head"]):
                github = self._github(listing=(fork_pr(17), sibling),
                                      refetch={17: fork_pr(17), 18: sibling})
                rc, errors = self._run(github)
                self.assertFailedClosed(github, rc, errors, "2 open PRs share head abc123")

    def test_stale_closed_association_does_not_hide_the_open_pr(self):
        # The association returns only an abandoned PR from the same fork branch and omits
        # the new open one (review thread r5074945492).
        stale = fork_pr(16, state="closed")
        github = self._github(assoc=(stale,), listing=(fork_pr(17),),
                              refetch={16: stale, 17: fork_pr(17)})
        rc, errors = self._run(github)
        self.assertEqual((rc, errors), (0, []))
        self.assertEqual([s[1] for s in github.statuses], ["pending", "success"])

    def test_stale_closed_association_plus_sibling_still_fails_closed(self):
        stale = fork_pr(16, state="closed")
        github = self._github(assoc=(stale,), listing=(fork_pr(17), fork_pr(18, ref="b2")),
                              refetch={16: stale})
        rc, errors = self._run(github)
        self.assertFailedClosed(github, rc, errors, "share head abc123")

    def test_unique_match_from_a_different_fork_or_branch_fails_closed(self):
        for imposter in (fork_pr(17, repo="someone/else"), fork_pr(17, ref="feat/other"),
                         fork_pr(17, repo=None), fork_pr(17, base="someone/else")):
            with self.subTest(head=imposter["head"], base=imposter["base"]):
                github = self._github(listing=(imposter,), refetch={17: imposter})
                rc, errors = self._run(github)
                self.assertFailedClosed(github, rc, errors, "does not come from forker/example")

    def test_event_without_head_identity_fails_closed(self):
        payload = fork_event()
        del payload["workflow_run"]["head_repository"]
        github = self._github(listing=(fork_pr(17),))
        rc, errors = self._run(github, payload)
        self.assertFailedClosed(github, rc, errors, "does not name its head repository")

    def test_failed_reads_fail_closed_with_their_own_cause(self):
        cases = {
            "association": (dict(assoc=None), "commit->PR association"),
            "listing": (dict(listing=None), "open-PR listing"),
            "refetch": (dict(listing=(fork_pr(17),), refetch={17: None}), "re-read PR #17"),
            "branch": (dict(branch_listing=None), "head-branch PR lookup"),
        }
        for name, (kwargs, fragment) in cases.items():
            with self.subTest(name):
                github = self._github(**kwargs)
                rc, errors = self._run(github)
                self.assertFailedClosed(github, rc, errors, fragment)
                self.assertFalse(any("found 0" in e for e in errors), errors)

    def test_malformed_bodies_fail_closed_without_raising(self):
        cases = {
            "association object": dict(assoc={"message": "x"}),
            "association item": dict(assoc=("17",)),
            "listing object": dict(listing={"message": "x"}),
            "listing item": dict(listing=(fork_pr(9, sha="other"), 17)),
            "refetch list": dict(listing=(fork_pr(17),), refetch={17: [fork_pr(17)]}),
            "branch item": dict(branch_listing=("x",)),
        }
        for name, kwargs in cases.items():
            with self.subTest(name):
                github = self._github(**kwargs)
                rc, errors = self._run(github)
                self.assertEqual(rc, 1)
                self.assertEqual([s[1] for s in github.statuses], ["error"])

    def test_candidate_refetch_returning_a_list_fails_closed(self):
        github = self._github(assoc=(fork_pr(17),), refetch={17: [fork_pr(17)]})
        rc, errors = self._run(github)
        self.assertFailedClosed(github, rc, errors, "Could not read candidate PR #17")

    def test_merged_before_listing_skips_without_a_status(self):
        # Review thread r5074945482: the open-only lookup could never see the merge race.
        merged = fork_pr(17, state="closed", merged_at="2026-12-28T10:00:00Z")
        github = self._github(branch_listing=(fork_pr(12, sha="old", state="closed"), merged))
        rc, errors = self._run(github)
        self.assertEqual((rc, errors), (0, []))
        self.assertEqual(github.statuses, [])
        self.assertIn((BRANCH_LISTING, True), github.requests)

    def test_closed_unmerged_or_two_matches_on_the_branch_fail_closed(self):
        merged = fork_pr(17, state="closed", merged_at="2026-12-28T10:00:00Z")
        for branch_listing in ((fork_pr(17, state="closed"),),
                               (merged, fork_pr(18, state="closed")),
                               (fork_pr(17, state="closed", repo="someone/else",
                                        merged_at="2026-12-28T10:00:00Z"),)):
            with self.subTest(n=len(branch_listing)):
                github = self._github(branch_listing=branch_listing)
                rc, errors = self._run(github)
                self.assertFailedClosed(github, rc, errors, "found 0 open")

    def test_merge_between_listing_and_refetch_skips_cleanly(self):
        merged = fork_pr(17, state="closed", merged_at="2026-12-28T10:00:00Z")
        github = self._github(listing=(fork_pr(17),), refetch={17: merged})
        self.assertEqual(self._run(github), (0, []))
        self.assertEqual(github.statuses, [])

    def test_close_or_push_between_listing_and_refetch_fails_closed(self):
        for moved in (fork_pr(17, state="closed"), fork_pr(17, sha="newer")):
            with self.subTest(state=moved["state"], sha=moved["head"]["sha"]):
                github = self._github(listing=(fork_pr(17),), refetch={17: moved})
                rc, errors = self._run(github)
                self.assertFailedClosed(github, rc, errors, "while it was being resolved")

    # ── review threads r5080725341 / r5080725357 / r5080725362 (head baf891a) ──────────

    MALFORMED_ENTRIES = {
        "empty head": {"number": 18, "head": {}},
        "string head": {"number": 18, "head": "invalid"},
        "missing head": {"number": 18},
        "null sha": {"number": 18, "head": {"sha": None}},
        "integer sha": {"number": 18, "head": {"sha": 5}},
        "empty sha": {"number": 18, "head": {"sha": ""}},
        "missing number": {"head": {"sha": "other"}},
        "string number": {"number": "18", "head": {"sha": "other"}},
        "boolean number": {"number": True, "head": {"sha": "other"}},
    }

    def test_malformed_listing_entry_fails_closed_instead_of_being_filtered(self):
        # r5080725341: a valid #17 next to {"number": 18, "head": {}} used to publish
        # pending + success, because the filter dropped #18 without ever learning its SHA;
        # a string head raised AttributeError and wrote no status at all.
        for name, entry in self.MALFORMED_ENTRIES.items():
            with self.subTest(name):
                github = self._github(listing=(fork_pr(17), entry), refetch={17: fork_pr(17)})
                rc, errors = self._run(github)
                self.assertFailedClosed(github, rc, errors, "open-PR listing")

    def test_malformed_branch_lookup_entry_fails_closed_before_matching(self):
        merged = fork_pr(17, state="closed", merged_at="2026-12-28T10:00:00Z")
        for name, entry in self.MALFORMED_ENTRIES.items():
            with self.subTest(name):
                github = self._github(branch_listing=(merged, entry))
                rc, errors = self._run(github)
                self.assertFailedClosed(github, rc, errors, "head-branch PR lookup")

    def test_non_object_identity_fields_fail_closed_without_raising(self):
        def mangled(where, value):
            pr = fork_pr(17)
            if where == "head.repo":
                pr["head"]["repo"] = value
            else:
                pr["base"] = value if where == "base" else {"ref": "main", "repo": value}
            return pr

        for where in ("head.repo", "base", "base.repo"):
            for value in ("forker/example", ["x"], 7):
                with self.subTest(where=where, value=value):
                    pr = mangled(where, value)
                    github = self._github(listing=(pr,), refetch={17: pr})
                    rc, errors = self._run(github)
                    self.assertFailedClosed(github, rc, errors, "does not come from")

    def test_merge_at_a_changed_head_during_lookup_fails_closed(self):
        # r5080725362: #17 moved abc123 -> newer and then merged between the listing and the
        # re-read. That merge says nothing about abc123, so it is not the merged sentinel.
        for moved in (fork_pr(17, sha="newer", state="closed",
                              merged_at="2026-12-28T10:00:00Z"),
                      fork_pr(17, repo="someone/else", state="closed",
                              merged_at="2026-12-28T10:00:00Z"),
                      fork_pr(17, ref="feat/other", state="closed",
                              merged_at="2026-12-28T10:00:00Z")):
            with self.subTest(head=moved["head"]):
                github = self._github(listing=(fork_pr(17),), refetch={17: moved})
                rc, errors = self._run(github)
                self.assertFailedClosed(github, rc, errors, "while it was being resolved")

    def test_success_rereads_the_listing_immediately_before_publishing(self):
        github = self._github(listing=(fork_pr(17),), refetch={17: fork_pr(17)})
        self.assertEqual(self._run(github), (0, []))
        reads = [i for i, req in enumerate(github.requests) if req == (OPEN_LISTING, True)]
        self.assertEqual(len(reads), 2, github.requests)
        self.assertEqual([s[1] for s in github.statuses], ["pending", "success"])

    def test_warn_only_success_rechecks_listing_before_comment_or_status(self):
        pr = dict(fork_pr(17), body="")
        for listing, expected in [((pr,), "success"), ((pr, fork_pr(18)), "error")]:
            with self.subTest(expected=expected):
                github = self._github(listing=(pr,), relisting=listing, refetch={17: pr})
                github.pr = pr
                github._changed_files = [{"filename": "app.py", "patch": "+posthog.capture()"}]
                gate = validator(github)
                gate.enforce = gate.soft_fail = False
                self.assertEqual(gate.run(fork_event()), int(expected == "error"))
                self.assertEqual([s[1] for s in github.statuses], ["pending", expected])
                self.assertEqual(len(github.upserted_comments), int(expected == "success"))

    def test_unreadable_candidate_state_cannot_fall_through_to_listing(self):
        for candidate in ({}, {"state": "unknown"}, {"state": []}):
            with self.subTest(candidate=candidate):
                github = self._github(assoc=(fork_pr(18),), listing=(fork_pr(17),),
                                      refetch={18: candidate, 17: fork_pr(17)})
                rc, errors = self._run(github)
                self.assertFailedClosed(github, rc, errors, "Could not read candidate PR #18")
                self.assertNotIn((OPEN_LISTING, True), github.requests)

    def test_late_duplicate_head_fails_closed_instead_of_success(self):
        # r5080725357: a second PR opened at abc123 after the listing would otherwise inherit
        # #17's success, because commit statuses are keyed by SHA, not by PR.
        late = fork_pr(18, repo="someone/else", ref="copy")
        github = self._github(listing=(fork_pr(17),), relisting=(fork_pr(17), late),
                              refetch={17: fork_pr(17)})
        rc, errors = self._run(github)
        self.assertEqual(rc, 1)
        self.assertEqual([s[:2] for s in github.statuses],
                         [("abc123", "pending"), ("abc123", "error")])
        self.assertTrue(any("2 open PRs share head abc123" in e for e in errors), errors)
        self.assertEqual(github.deleted_comments, [])

    def test_drift_on_the_recheck_fails_closed(self):
        cases = {
            "unreadable": None,
            "malformed": (fork_pr(17), {"number": 18, "head": {}}),
            "selected PR gone": (),
            "selected PR moved": (fork_pr(17, sha="newer"),),
            "replaced by another PR": (fork_pr(19),),
            "head identity changed": (fork_pr(17, repo="someone/else"),),
        }
        for name, relisting in cases.items():
            with self.subTest(name):
                github = self._github(listing=(fork_pr(17),), relisting=relisting,
                                      refetch={17: fork_pr(17)})
                rc, errors = self._run(github)
                self.assertEqual(rc, 1)
                self.assertEqual([s[1] for s in github.statuses], ["pending", "error"])
                self.assertTrue(errors, "drift must be reported")
                self.assertNotIn("success", [s[1] for s in github.statuses])

    def test_event_resolved_pr_does_not_pay_for_a_listing_recheck(self):
        # The recheck is scoped to the listing fallback; the same-repo path keeps its cost.
        github = FakeGitHub()
        self.assertEqual(validator(github).run(event()), 0)
        self.assertEqual([s[1] for s in github.statuses], ["pending", "success"])


class GitHubGetPagination(unittest.TestCase):
    def test_paginated_get_passes_the_flag_and_parses_the_merged_array(self):
        github = validate.GitHub("Comfy-Org/example")
        calls = []

        class Proc:
            returncode, stdout, stderr = 0, '[{"number": 1}, {"number": 2}]', ""

        def run(args, stdin=None):
            calls.append(args)
            return Proc()

        github._run = run
        self.assertEqual(github.get(OPEN_LISTING, paginate=True), [{"number": 1}, {"number": 2}])
        self.assertEqual(calls, [["--paginate", OPEN_LISTING]])


class PendingStatusWriteFailure(unittest.TestCase):
    def test_failed_pending_write_is_treated_as_critical_and_short_circuits(self):
        github = FakeGitHub(pending_publish_ok=False)

        def changed_files(pr, declared_count=None):
            raise AssertionError("must not scan the diff once the pending write fails")

        github.changed_files = changed_files

        self.assertEqual(validator(github).run(event()), 1)
        self.assertEqual([s[1] for s in github.statuses], ["pending"])
        self.assertTrue(github.statuses[0][3], "pending write must be published as critical")


class OmittedPatchRecovery(unittest.TestCase):
    """Regression cluster for the live defect measured on a consumer repo, 2026-11-25.

    `GET .../pulls/{n}/files` omits a file's `patch` past GitHub's per-file render ceiling
    and does not flag the omission, so one large generated file took the whole gate out:
    8 of the 10 red `Telemetry cost contract` statuses across 339 open PRs were
    "could not verify", every one of them a single unreadable generated client or large
    JSON fixture, and all 8 were substantively clean. The whole-PR unified diff carries
    that content — verified up to an 18.3 MB diff whose largest fixture (+289,490 lines)
    has no API patch — so these must now be scanned, not skipped.
    """

    # One readable file, one whose `patch` GitHub omitted. Shape of the live failures.
    DIFF = (
        "diff --git a/svc/handler.go b/svc/handler.go\n"
        "index f3c4..b228 100644\n"
        "--- a/svc/handler.go\n"
        "+++ b/svc/handler.go\n"
        "@@ -1,2 +1,3 @@\n"
        " package svc\n"
        "+// nothing cost-sensitive here\n"
        "diff --git a/svc/ingest.gen.go b/svc/ingest.gen.go\n"
        "index aaaa..bbbb 100644\n"
        "--- a/svc/ingest.gen.go\n"
        "+++ b/svc/ingest.gen.go\n"
        "@@ -4874,2 +4874,3 @@ func (e Body) Valid() bool {\n"
        " \tswitch e {\n"
        "+\tcase \"agent_free_use\":\n"
    )

    def files(self):
        return [
            {"filename": "svc/handler.go", "additions": 1, "status": "modified",
             "patch": "@@ -1,2 +1,3 @@\n package svc\n+// nothing cost-sensitive here\n"},
            # additions > 0 and NO `patch` key — the live omission.
            {"filename": "svc/ingest.gen.go", "additions": 1, "status": "modified"},
        ]

    def test_omitted_patch_is_recovered_and_the_check_reaches_a_real_verdict(self):
        github = FakeGitHub(changed_files=self.files(), diff=self.DIFF)

        self.assertEqual(validator(github).run(event()), 0)
        self.assertEqual([s[1] for s in github.statuses], ["pending", "success"])
        self.assertEqual(github.diff_requests, [17])
        self.assertEqual(github.upserted_comments, [])

    def test_recovery_still_catches_a_violation_hiding_in_the_omitted_file(self):
        # The load-bearing one: recovery must be a real scan, not a way to go green.
        # The matching line exists ONLY in the file whose patch was omitted.
        diff = self.DIFF.replace('+\tcase "agent_free_use":',
                                 '+\tposthog.capture("agent_turn", nil)')
        github = FakeGitHub(changed_files=self.files(), diff=diff)
        github.pr["body"] = "No cost section here."
        github.current_override = ("abc123", "main", "No cost section here.", frozenset())

        self.assertEqual(validator(github).run(event()), 1)
        self.assertEqual([s[1] for s in github.statuses], ["pending", "failure"])
        self.assertIn("ingest.gen.go", github.upserted_comments[0][1])

    def test_unreadable_diff_reports_error_not_failure(self):
        # GitHub answers 406 on a diff too large even for this endpoint. That is still a
        # cannot-verify, and it must not wear the same state as a real violation.
        github = FakeGitHub(changed_files=self.files(), diff=None)

        self.assertEqual(validator(github).run(event()), 1)
        self.assertEqual([s[1] for s in github.statuses], ["pending", "error"])
        self.assertNotIn("failure", [s[1] for s in github.statuses])
        self.assertIn("could not verify", github.statuses[-1][2].lower())

    def test_binary_file_still_fails_closed_after_recovery(self):
        # A genuine binary has no hunk in the unified diff either, so it must remain
        # unreadable rather than be passed as recovered-and-clean.
        files = self.files() + [
            {"filename": "assets/logo.png", "additions": 4, "status": "added"}]
        diff = self.DIFF + ("diff --git a/assets/logo.png b/assets/logo.png\n"
                            "index 0000..aaaa 100644\n"
                            "Binary files /dev/null and b/assets/logo.png differ\n")
        github = FakeGitHub(changed_files=files, diff=diff)

        self.assertEqual(validator(github).run(event()), 1)
        self.assertEqual([s[1] for s in github.statuses], ["pending", "error"])
        self.assertIn("logo.png", github.upserted_comments[0][1])
        # ...and the recovered file is NOT named as unreadable any more.
        self.assertNotIn("ingest.gen.go", github.upserted_comments[0][1])

    def test_no_diff_request_when_every_patch_is_present(self):
        # The fallback costs an extra API call on a potentially huge diff; it must only
        # fire when something is actually missing.
        github = FakeGitHub(changed_files=self.files()[:1], diff=self.DIFF)

        self.assertEqual(validator(github).run(event()), 0)
        self.assertEqual(github.diff_requests, [])


class RecoveredFragmentCoverage(unittest.TestCase):
    """A recovered fragment is only a complete scan if it accounts for every added line the
    changed-files API independently reported. Otherwise a truncated or mis-split section
    would be scanned as if whole — the exact free pass `unscannable_files` exists to deny."""

    DIFF = ("diff --git a/svc/big.go b/svc/big.go\n"
            "--- a/svc/big.go\n"
            "+++ b/svc/big.go\n"
            "@@ -1,1 +1,2 @@\n"
            " package svc\n"
            "+// only one added line here\n")

    def test_short_fragment_leaves_the_file_unscannable(self):
        # API says 900 additions; the recovered section shows 1. Something is truncated, so
        # the honest result is `error`, not a clean scan of a tenth of the file.
        github = FakeGitHub(
            changed_files=[{"filename": "svc/big.go", "additions": 900, "status": "modified"}],
            diff=self.DIFF)

        self.assertEqual(validator(github).run(event()), 1)
        self.assertEqual([s[1] for s in github.statuses], ["pending", "error"])
        self.assertIn("big.go", github.upserted_comments[0][1])

    def test_exact_coverage_is_accepted(self):
        github = FakeGitHub(
            changed_files=[{"filename": "svc/big.go", "additions": 1, "status": "modified"}],
            diff=self.DIFF)

        self.assertEqual(validator(github).run(event()), 0)
        self.assertEqual([s[1] for s in github.statuses], ["pending", "success"])


class LogInjectionSafety(unittest.TestCase):
    """Filenames are PR-controlled and reach `::warning::` output in a privileged,
    fork-triggerable workflow_run job. git permits a newline in a path, so an unescaped name
    can open a new runner command — forging annotations, registering a mask, or suppressing
    the `::error::` that carries the real verdict."""

    HOSTILE = "x\n::stop-commands::tok"

    def test_log_safe_neutralises_newlines_and_percent(self):
        rendered = validate.log_safe(self.HOSTILE)
        self.assertNotIn("\n", rendered)
        self.assertNotIn("\r", rendered)
        self.assertNotIn("::stop-commands::tok", rendered.split("\\n")[0])
        self.assertNotIn("%0A", validate.log_safe("a%0Ab"))

    def test_hostile_filename_never_reaches_a_raw_log_line(self):
        import io
        import contextlib

        github = FakeGitHub(
            changed_files=[{"filename": self.HOSTILE, "additions": 3, "status": "added"}],
            diff=None)
        buffer = io.StringIO()
        with contextlib.redirect_stderr(buffer):
            self.assertEqual(validator(github).run(event()), 1)

        for line in buffer.getvalue().split("\n"):
            self.assertFalse(line.startswith("::stop-commands::"),
                             f"forged workflow command: {line!r}")
        self.assertEqual([s[1] for s in github.statuses], ["pending", "error"])


class WholePrDiffDecoding(unittest.TestCase):
    """`pull_request_diff` reads repository bytes, not JSON. Text-mode subprocess decoding
    would crash on a non-UTF-8 fixture and would rewrite a lone \\r into a real newline."""

    class FakeProc:
        def __init__(self, stdout, returncode=0, stderr=b""):
            self.stdout, self.returncode, self.stderr = stdout, returncode, stderr

    def _github(self, payload, returncode=0):
        github = validate.GitHub("Comfy-Org/example")
        github._run_bytes = lambda args: self.FakeProc(payload, returncode)
        github._run = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("the diff must be read as bytes, never through text-mode _run"))
        return github

    def test_non_utf8_bytes_do_not_raise(self):
        # A Latin-1 fixture with no NUL is a text file to git. Strict decoding raised
        # UnicodeDecodeError here, killing the validator AFTER the `pending` write and
        # leaving that non-terminal status as the PR's last word.
        payload = ("diff --git a/svc/x.go b/svc/x.go\n+++ b/svc/x.go\n@@ -1 +1 @@\n+caf"
                   ).encode("utf-8") + b"\xe9\n"
        text = self._github(payload).pull_request_diff(17)
        self.assertIsNotNone(text)
        self.assertIn("svc/x.go", lib.split_unified_diff(text))

    def test_lone_carriage_return_is_not_turned_into_a_newline(self):
        # Universal-newline translation would split one added line in two and strip the
        # second half's `+`, so `added_lines` drops it — a detection bypass.
        payload = (b"diff --git a/svc/x.go b/svc/x.go\n+++ b/svc/x.go\n@@ -1 +1,2 @@\n"
                   b"+foo();\rposthog.capture('billable')\n")
        text = self._github(payload).pull_request_diff(17)
        added = lib.added_lines(lib.split_unified_diff(text)["svc/x.go"])
        self.assertEqual(len(added), 1, f"line was split: {added!r}")
        self.assertIn("posthog.capture", added[0])

    def test_unavailable_diff_returns_none(self):
        self.assertIsNone(self._github(b"", returncode=1).pull_request_diff(17))

    def test_empty_diff_returns_none(self):
        self.assertIsNone(self._github(b"").pull_request_diff(17))



class PublishStatusRetry(unittest.TestCase):
    class Proc:
        def __init__(self, rc, err=""):
            self.returncode, self.stderr = rc, err

    def _gh(self, results):
        github = validate.GitHub("Comfy-Org/example")
        calls = []
        def run(args, stdin=None):
            calls.append(args)
            return results[min(len(calls) - 1, len(results) - 1)]
        github._run = run
        return github, calls

    def setUp(self):
        self._sleep = validate.time.sleep
        validate.time.sleep = lambda s: None

    def tearDown(self):
        validate.time.sleep = self._sleep

    def test_transient_502_is_retried_then_succeeds(self):
        gh, calls = self._gh([self.Proc(1, "gh: Server Error (HTTP 502)"), self.Proc(0)])
        self.assertTrue(gh.publish_status("sha", "success", "d", "u"))
        self.assertEqual(len(calls), 2)

    def test_persistent_5xx_gives_up_after_bounded_attempts(self):
        gh, calls = self._gh([self.Proc(1, "HTTP 503")])
        self.assertFalse(gh.publish_status("sha", "success", "d", "u"))
        self.assertEqual(len(calls), validate.STATUS_PUBLISH_ATTEMPTS)

    def test_non_transient_error_is_not_retried(self):
        gh, calls = self._gh([self.Proc(1, "HTTP 403 forbidden")])
        self.assertFalse(gh.publish_status("sha", "success", "d", "u"))
        self.assertEqual(len(calls), 1)

if __name__ == "__main__":
    unittest.main()
