"""Tests for install.py's reviewer notice."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import install  # noqa: E402


def _notice(home: Path) -> str:
    out = io.StringIO()
    with mock.patch.dict(os.environ, {"HOME": str(home)}), contextlib.redirect_stdout(out):
        install.print_missing_reviewers()
    return out.getvalue()


class TestMissingReviewers(unittest.TestCase):
    def test_lists_missing_reviewers_with_install_text(self):
        with tempfile.TemporaryDirectory() as home:
            d = Path(home) / ".claude" / "skills" / "hallmark"
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text("---\nname: hallmark\n---\n", encoding="utf-8")
            text = _notice(Path(home))
            self.assertIn("(3 of 4)", text)
            self.assertIn("security-audit-skill --skill security-audit", text)
            self.assertNotIn("hallmark (", text)

    def test_says_so_when_all_are_installed(self):
        with tempfile.TemporaryDirectory() as home:
            for name in ("ponytail-review", "hallmark", "impeccable", "security-audit"):
                d = Path(home) / ".claude" / "skills" / name
                d.mkdir(parents=True)
                (d / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")
            self.assertIn("all four reviewers are installed", _notice(Path(home)))


if __name__ == "__main__":
    unittest.main()
