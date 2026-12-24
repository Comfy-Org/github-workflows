import pathlib
import re
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[3]
WORKFLOW = (ROOT / ".github/workflows/groom.yml").read_text(encoding="utf-8")
BUILDER_BRIEF = (ROOT / ".github/groom/builder.md").read_text(encoding="utf-8")


class TestBuilderBounds(unittest.TestCase):
    @staticmethod
    def builder_step():
        match = re.search(
            r"(?ms)^      - name: Run builder\n(?P<body>.*?)(?=^      - )",
            WORKFLOW,
        )
        if match is None:
            raise AssertionError("groom.yml has no Run builder step")
        return match.group("body")

    def test_brief_requires_a_bounded_feasibility_decision_before_edits(self):
        self.assertIn("After at most 20 inspection tool calls", BUILDER_BRIEF)
        self.assertIn("make one feasibility decision before editing", BUILDER_BRIEF)
        self.assertIn("Only choose `patched` when the exact bounded diff is clear", BUILDER_BRIEF)
        self.assertIn("Reserve enough time to write the control file", BUILDER_BRIEF)
        self.assertIn(
            "If a tool call is denied, do not retry that operation or seek a shell-command substitute",
            BUILDER_BRIEF,
        )

    def test_complete_clean_bail_survives_a_late_cli_failure(self):
        step = self.builder_step()
        recovery = step[step.index('if [ "$STATUS" -ne 0 ]; then'):]
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            clone = root / "repo"
            control = root / "control.json"
            control.write_text('{"status":"bail","summary":"too broad"}', encoding="utf-8")

            def run_recovery(expected):
                result = subprocess.run(
                    ["bash", "-uc", 'STATUS=17; IDX=0; GROOM_CLONE=$1; BUILDER_OUT=$2\n' + recovery,
                     "builder", str(clone), str(control)],
                    cwd=root, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

            with self.subTest("missing checkout"):
                run_recovery(17)
            (clone / ".git").mkdir(parents=True)
            with self.subTest("git status fails"):
                run_recovery(17)
            subprocess.run(["git", "init", "-q", str(clone)], check=True)
            with self.subTest("clean checkout"):
                run_recovery(0)
            with self.subTest("partial patch control"):
                control.write_text('{"status":"patched","summary":"partial"}', encoding="utf-8")
                run_recovery(17)
            control.write_text('{"status":"bail","summary":"too broad"}', encoding="utf-8")
            (clone / "partial").write_text("unfinished", encoding="utf-8")
            with self.subTest("untracked edit"):
                run_recovery(17)
            subprocess.run(["git", "-C", str(clone), "add", "partial"], check=True)
            with self.subTest("staged edit"):
                run_recovery(17)


if __name__ == "__main__":
    unittest.main()
