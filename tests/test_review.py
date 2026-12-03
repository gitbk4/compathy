"""Tests for review.py: reviewer lookup and change scoping."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import review  # noqa: E402


@contextlib.contextmanager
def _home(path: Path):
    old = os.environ.get("HOME")
    os.environ["HOME"] = str(path)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


def _skill(base: Path, name: str) -> None:
    d = base / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")


class TestCheck(unittest.TestCase):
    def test_reports_installed_and_missing(self):
        with tempfile.TemporaryDirectory() as home, _home(Path(home)):
            _skill(Path(home) / ".claude" / "skills", "ponytail-review")
            _skill(Path(home) / ".gemini" / "antigravity" / "skills", "hallmark")
            out = review.check()["reviewers"]
            self.assertTrue(out["ponytail-review"]["installed"])
            self.assertTrue(out["hallmark"]["installed"])
            self.assertIsNone(out["hallmark"]["install"])
            self.assertFalse(out["security-audit"]["installed"])
            self.assertIn("security-audit-skill", out["security-audit"]["install"])

    def test_ignores_reviewers_inside_the_project(self):
        # A branch under review must not supply its own reviewer.
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as td, _home(Path(home)):
            _skill(Path(td) / ".claude" / "skills", "security-audit")
            out = review.scope(Path(td), None, "prepush")
            audit = [r for r in out["run"] if r["skill"] == "security-audit"][0]
            self.assertFalse(audit["installed"])

    def test_finds_plugin_installs(self):
        with tempfile.TemporaryDirectory() as home, _home(Path(home)):
            _skill(Path(home) / ".claude/plugins/cache/ponytail/ponytail/5.3.3/skills", "ponytail-review")
            _skill(Path(home) / ".claude/plugins/cache/impeccable/impeccable/4.10.0/.claude/skills", "impeccable")
            out = review.check()["reviewers"]
            self.assertTrue(out["ponytail-review"]["installed"])
            self.assertTrue(out["impeccable"]["installed"])


class TestScope(unittest.TestCase):
    def _repo(self, td: Path) -> Path:
        _git(td, "init", "-q", "-b", "main")
        (td / "app.py").write_text("x = 1\n", encoding="utf-8")
        _git(td, "add", ".")
        _git(td, "commit", "-qm", "init")
        _git(td, "checkout", "-qb", "feature")
        return td

    def test_code_change_runs_ponytail_only(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as td, _home(Path(home)):
            t = self._repo(Path(td))
            (t / "app.py").write_text("x = 2\n", encoding="utf-8")
            out = review.scope(t, None, "task")
            self.assertEqual(out["base"], "main")
            self.assertEqual(out["changed_files"], ["app.py"])
            self.assertEqual([r["skill"] for r in out["run"]], ["ponytail-review"])

    def test_ui_change_adds_impeccable_and_prepush_adds_security(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as td, _home(Path(home)):
            t = self._repo(Path(td))
            (t / "page.tsx").write_text("export default 1\n", encoding="utf-8")
            _git(t, "add", ".")
            _git(t, "commit", "-qm", "page")
            out = review.scope(t, None, "prepush")
            self.assertEqual(out["ui_files"], ["page.tsx"])
            self.assertFalse(out["uncommitted"])
            self.assertEqual([r["skill"] for r in out["run"]],
                             ["ponytail-review", "security-audit", "impeccable"])

    def test_bad_base_warns(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as td, _home(Path(home)):
            t = self._repo(Path(td))
            out = review.scope(t, "no-such-ref", "code")
            self.assertIsNone(out["base"])
            self.assertIn("warning", out)

    def test_outside_git_lists_wiki_patterns(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as td, _home(Path(home)):
            t = Path(td)
            pat = t / "context" / "wiki" / "patterns"
            pat.mkdir(parents=True)
            (t / "context" / "wiki" / "index.md").write_text("# i\n", encoding="utf-8")
            (pat / "technical-patterns.md").write_text("# p\n", encoding="utf-8")
            out = review.scope(t, None, "design")
            self.assertFalse(out["git"])
            self.assertTrue(out["wiki"]["has_wiki"])
            self.assertEqual(out["wiki"]["patterns"], ["context/wiki/patterns/technical-patterns.md"])
            self.assertEqual([r["skill"] for r in out["run"]], ["hallmark"])


class TestCli(unittest.TestCase):
    def test_target_before_or_after_subcommand(self):
        with tempfile.TemporaryDirectory() as td:
            for argv in (["--target", td, "check"], ["check", "--target", td],
                         ["scope", "--target", td, "--kind", "task"]):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(review.main(argv), 0)
                self.assertIn("{", out.getvalue())


if __name__ == "__main__":
    unittest.main()
