"""Regression tests for the PR / main CI boundary, without GitHub credentials."""
import subprocess
import unittest
from unittest.mock import patch

import ci_plan


class Selection(unittest.TestCase):
    def setUp(self):
        quiet = patch("ci_plan.print")
        quiet.start()
        self.addCleanup(quiet.stop)
        self.repo = "owner/repo"
        self.pr = {"id": 9, "run_attempt": 2, "head_sha": "tip", "head_repository": {"full_name": self.repo},
                    "event": "pull_request", "conclusion": "success"}
        self.step = {"name": "Verified tree merged", "conclusion": "success"}
        self.job = {"name": "test", "conclusion": "success", "steps": [self.step]}

    def push(self, parents=("base", "tip")):
        return ci_plan.suites("push", "merged", parents, None, self.repo)

    def api(self):
        return patch("ci_plan.github", side_effect=[{"workflow_runs": [self.pr]}, {"jobs": [self.job]}])

    def test_matching_pr_still_rehearses_the_release(self):
        with self.api() as api:
            self.assertEqual(self.push(), ["release"])
            self.assertIn("head_sha=tip", api.call_args_list[0].args[0])
            api.assert_called_with("repos/owner/repo/actions/runs/9/attempts/2/jobs")

    def test_unverified_merge_runs_everything(self):
        for changes in ({"head_repository": {"full_name": "fork/repo"}}, {"head_repository": None},
                        {"head_sha": "stale"}, {"event": "push"}, {"conclusion": "failure"},
                        {"conclusion": None}):
            with self.subTest(changes=changes), patch.dict(self.pr, changes), self.api():
                self.assertEqual(self.push(), ci_plan.FULL)
        for changes in ({"name": "Verified tree old"}, {"conclusion": "skipped"}):
            with self.subTest(changes=changes), patch.dict(self.step, changes), self.api():
                self.assertEqual(self.push(), ci_plan.FULL)
        for changes in ({"name": "unrelated"}, {"conclusion": "failure"}, {"steps": []}):
            with self.subTest(changes=changes), patch.dict(self.job, changes), self.api():
                self.assertEqual(self.push(), ci_plan.FULL)

    def test_no_evidence(self):
        for response in ({"workflow_runs": []}, {}, subprocess.TimeoutExpired("gh", 15)):
            with patch("ci_plan.github", side_effect=[response]):
                self.assertEqual(self.push(), ci_plan.FULL)

    def test_direct_push_and_pr_never_reuse(self):
        with patch("ci_plan.github") as api:
            self.assertEqual(self.push(["base"]), ["packages", "playback", "release"])
            self.assertEqual(ci_plan.suites("pull_request", "tree", [], None, self.repo),
                             ["packages", "playback"])
            for code in (0, 1, 128):
                with patch("subprocess.run", return_value=subprocess.CompletedProcess([], code)):
                    result = ci_plan.suites("pull_request", "tree", [], "base", self.repo)
                    self.assertEqual(result, [] if code == 0 else ["packages", "playback"])
            api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
