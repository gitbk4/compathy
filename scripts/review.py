#!/usr/bin/env python3
"""Bookkeeping for /compathy-review, the review router.

compathy does not ship the reviewers. It routes to four upstream skills and
feeds them the wiki's conventions; the model runs them and writes the report.
This script answers the questions that must not depend on the model: which
reviewers are installed, what changed against which base, and whether the
change touches UI. Stdlib only.

Subcommands (all print JSON; exit 0 ok, 2 usage):

  check   which upstream reviewers are installed, and how to install the rest
  scope   base ref, changed files, UI files, wiki context, reviewers to run

Usage:
  python3 scripts/review.py check [--target .]
  python3 scripts/review.py scope --target . [--base origin/main] [--kind prepush]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

# pylint: disable=wrong-import-position
from paths import wiki_dir  # noqa: E402

# skill name -> what it reviews, where it comes from, how to install it.
# Installs are skills-only on purpose: the plugin installs of ponytail and
# impeccable add session hooks (and impeccable sends telemetry by default).
REVIEWERS: Dict[str, Dict[str, str]] = {
    "ponytail-review": {
        "role": "code review",
        "repo": "https://github.com/DietrichGebert/ponytail",
        "install": ("copy skills/ponytail-review/ from a clone of DietrichGebert/ponytail into "
                    "~/.claude/skills/ (the full plugin, /plugin install ponytail@ponytail, adds session hooks)"),
    },
    "hallmark": {
        "role": "design review",
        "repo": "https://github.com/Nutlope/hallmark",
        "install": "npx skills add nutlope/hallmark -g",
    },
    "impeccable": {
        "role": "design hygiene",
        "repo": "https://github.com/pbakaus/impeccable",
        "install": ("copy .claude/skills/impeccable/ from a clone of pbakaus/impeccable into "
                    "~/.claude/skills/, then set DO_NOT_TRACK=1 or run `npx impeccable telemetry off`"),
    },
    "security-audit": {
        "role": "pre-PR security review",
        "repo": "https://github.com/cloudflare/security-audit-skill",
        "install": "npx skills add https://github.com/cloudflare/security-audit-skill --skill security-audit -g",
    },
}

# Which reviewers each kind of review runs. "ui" reviewers join only when
# the change touches UI files.
KINDS = {
    "task": (["ponytail-review"], ["impeccable"]),
    "code": (["ponytail-review"], []),
    "design": ([], ["hallmark"]),
    "hygiene": ([], ["impeccable"]),
    "prepush": (["ponytail-review", "security-audit"], ["impeccable"]),
}

UI_SUFFIXES = {
    ".html", ".htm", ".css", ".scss", ".sass", ".less", ".jsx", ".tsx",
    ".vue", ".svelte", ".astro", ".mdx", ".swift", ".kt",
}
UI_NAMES = {"design.md", "product.md", "tailwind.config.js", "tailwind.config.ts"}

GIT_TIMEOUT = 20


def skill_dirs() -> List[Path]:
    """User-level directories a reviewer's SKILL.md may sit in.

    Never the project's own skill folders: a branch under review could ship a
    fake reviewer that always says Ship.
    """
    home = Path.home()
    return [
        home / ".claude" / "skills",
        home / ".agents" / "skills",
        home / ".gemini" / "antigravity" / "skills",
    ]


def find_skill(name: str) -> Optional[Path]:
    """Path to the installed SKILL.md for ``name``, or None."""
    for base in skill_dirs():
        md = base / name / "SKILL.md"
        if md.is_file():
            return md
    # Claude Code plugins: ~/.claude/plugins/cache/<market>/<plugin>/<version>/skills/<name>/
    cache = Path.home() / ".claude" / "plugins" / "cache"
    if cache.is_dir():
        for md in sorted(cache.glob(f"*/*/*/skills/{name}/SKILL.md")):
            return md
        # impeccable ships its skill under .claude/skills inside the plugin
        for md in sorted(cache.glob(f"*/*/*/.claude/skills/{name}/SKILL.md")):
            return md
    return None


def check() -> dict:
    """Report each reviewer as installed (with path) or missing (with install)."""
    out = {}
    for name, meta in REVIEWERS.items():
        md = find_skill(name)
        out[name] = {
            "role": meta["role"],
            "installed": md is not None,
            "path": str(md) if md else None,
            "repo": meta["repo"],
            "install": None if md else meta["install"],
        }
    return {"reviewers": out}


def git(args: List[str], cwd: Path) -> Optional[str]:
    """stdout of a git command, or None when it fails."""
    try:
        r = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True,
            timeout=GIT_TIMEOUT, check=False,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def resolve_base(target: Path, base: Optional[str]) -> Optional[str]:
    """The ref to diff against: the given one, the upstream default branch, or main/master."""
    if base:
        return base if git(["rev-parse", "--verify", "--quiet", base], target) else None
    head = git(["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"], target)
    candidates = [head] if head else []
    candidates += ["origin/main", "origin/master", "main", "master"]
    current = git(["rev-parse", "--abbrev-ref", "HEAD"], target)
    for ref in candidates:
        if ref and ref != current and git(["rev-parse", "--verify", "--quiet", ref], target):
            return ref
    return None


def is_ui(path: str) -> bool:
    """True when a changed file is part of the interface."""
    p = Path(path)
    return p.suffix.lower() in UI_SUFFIXES or p.name.lower() in UI_NAMES


def wiki_context(target: Path) -> dict:
    """Wiki pages a reviewer should read as the project's conventions."""
    wiki = wiki_dir(target)
    patterns = sorted(str(p.relative_to(target)) for p in (wiki / "patterns").glob("*.md"))
    design_docs = [n for n in ("DESIGN.md", "PRODUCT.md", "design.md") if (target / n).is_file()]
    return {
        "has_wiki": (wiki / "index.md").is_file(),
        "index": str((wiki / "index.md").relative_to(target)),
        "patterns": patterns,
        "design_docs": design_docs,
    }


def scope(target: Path, base: Optional[str], kind: str) -> dict:
    """What the review covers and which reviewers to run."""
    out: dict = {"target": str(target), "kind": kind, "git": False}
    inside = git(["rev-parse", "--is-inside-work-tree"], target)
    if inside == "true":
        out["git"] = True
        out["branch"] = git(["rev-parse", "--abbrev-ref", "HEAD"], target)
        out["head"] = git(["rev-parse", "--short", "HEAD"], target)
        ref = resolve_base(target, base)
        out["base"] = ref
        if base and not ref:
            out["warning"] = f"base {base!r} does not resolve; reviewing uncommitted changes only"
        committed = git(["diff", "--name-only", f"{ref}...HEAD"], target) if ref else ""
        uncommitted = git(["diff", "--name-only", "HEAD"], target) or ""
        untracked = git(["ls-files", "--others", "--exclude-standard"], target) or ""
        files = sorted({f for f in "\n".join([committed or "", uncommitted, untracked]).splitlines() if f})
        out["changed_files"] = files
        out["uncommitted"] = bool(uncommitted or untracked)
        out["ui_files"] = [f for f in files if is_ui(f)]
    else:
        out["changed_files"] = []
        out["ui_files"] = []
    always, ui_only = KINDS[kind]
    run = list(always) + (list(ui_only) if out["ui_files"] or kind in ("design", "hygiene") else [])
    installed = check()["reviewers"]
    out["run"] = [{"skill": s, "installed": installed[s]["installed"],
                   "install": installed[s]["install"]} for s in run]
    out["wiki"] = wiki_context(target)
    return out


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entry point."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--target", default=".", help="project root (default: cwd)")
    ap = argparse.ArgumentParser(description="Bookkeeping for /compathy-review", parents=[common])
    sub = ap.add_subparsers(dest="cmd", required=True)
    # --target is accepted before or after the subcommand.
    sub.add_parser("check", help="which reviewers are installed", parents=[common])
    sc = sub.add_parser("scope", help="base, changed files, reviewers to run", parents=[common])
    sc.add_argument("--base", default=None, help="ref to diff against (default: origin's default branch)")
    sc.add_argument("--kind", choices=sorted(KINDS), default="task")
    args = ap.parse_args(argv)
    target = Path(args.target).resolve()
    if args.cmd == "check":
        result = check()
    else:
        result = scope(target, args.base, args.kind)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
