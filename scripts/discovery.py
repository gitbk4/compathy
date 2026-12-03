#!/usr/bin/env python3
"""Auto-write a "Project context" section into the project's CLAUDE.md,
AGENTS.md and README.md so coding agents discover the wiki without having
to be told: Claude Code reads CLAUDE.md, Codex and many other agents read
AGENTS.md, GEMINI.md imports AGENTS.md for Gemini CLI, and README.md serves
people and anything else.

The section is fenced by a sentinel pair (HTML comments) so re-running the
scaffold against an existing project is idempotent: existing content above
and below the sentinel pair is preserved verbatim, and only the body
between sentinels is rewritten on subsequent runs.

Public API:
    render_context_section(project_name) -> str
    upsert_section(target_path, section_body) -> str
    write_discovery_breadcrumbs(target, project_name) -> dict

Stdlib only. Never raises out of write_discovery_breadcrumbs (the caller
catches anyway, but defense in depth).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

# pylint: disable=wrong-import-position
from lineage import (  # noqa: E402
    LineageError,
    load_lineage,
    parse_ref,
    read_json,
    validate_manifest,
)
from paths import (  # noqa: E402
    WIKI_SUBDIR,
    layer_slug,
    persona_path,
    state_home,
)

CLAUDE_MD = "CLAUDE.md"
AGENTS_MD = "AGENTS.md"
GEMINI_MD = "GEMINI.md"
# Gemini CLI reads GEMINI.md, not AGENTS.md; one import line points it at the same section.
GEMINI_POINTER = "@./AGENTS.md"
README_MD = "README.md"
MCP_JSON = ".mcp.json"
SENTINEL_START = "<!-- compathy:context-section START -->"
SENTINEL_END = "<!-- compathy:context-section END -->"

# The MCP server and the persona CLI are the scripts next to this file, so
# the paths written into a project work for any install (Claude Code,
# Antigravity, `install.py --dir`, or a plain clone).
SCRIPTS_DIR = Path(__file__).resolve().parent
COMPATHY_QUERY_PATH = SCRIPTS_DIR / "compathy_query.py"
PERSONA_SCRIPT_PATH = SCRIPTS_DIR / "persona.py"
COMPATHY_MCP_SERVER_KEY = "compathy-wiki"

# Files we are willing to upsert into. Other extensions (or extensionless
# binaries) are skipped defensively.
_MARKDOWN_SUFFIXES = {".md", ".markdown"}


def render_context_section(
    project_name: str,
    lineage: Optional[dict] = None,
    persona: Optional[dict] = None,
) -> str:
    """Return the full section body (including sentinel markers) to inject.

    The body lists key entry points (index.md, schema.md, wiki/{entities,
    concepts, patterns, summaries}, log.md), includes a one-line note
    about the flat-YAML frontmatter convention, and a "Reviews" block that
    routes code, design, hygiene and pre-PR reviews to /compathy-review.

    When ``lineage`` (a parsed context/lineage.json) is given, a
    "Federation" block follows: the persona the project works as, the
    parent layers in reading order (org, then team, then this project),
    where their read-only caches live, and the pages to read first.
    Without lineage there is no Federation block.

    ``project_name`` is unused inside the standalone body (kept so the
    section stays project-agnostic and safely upsertable anywhere).
    """
    _ = project_name
    lines = [
        SENTINEL_START,
        "## Project context",
        "",
        "This project has a compiled knowledge base (Karpathy-style wiki) at",
        "`context/wiki/`. Key entry points:",
        "",
        "- `context/wiki/index.md`: page directory plus cross-references",
        "- `context/schema.md`: schema version plus page-type contract",
        "- `context/wiki/entities/`: projects, people, services, vendors",
        "- `context/wiki/concepts/`: domain ideas and technical patterns",
        "- `context/wiki/patterns/`: reusable patterns and conventions",
        "- `context/wiki/summaries/`: compiled summaries of raw sources",
        "- `context/wiki/log.md`: chronological audit trail",
        "",
        "Read `index.md` first to find the right page. Pages use flat-YAML",
        "frontmatter plus markdown; compathy's `lint.py` validates the wire",
        "format.",
    ]
    lines.extend(_render_reviews_block())
    if lineage:
        lines.extend(_render_federation_block(lineage, persona))
    lines.append(SENTINEL_END)
    return "\n".join(lines)


def _render_reviews_block() -> list:
    """Lines telling any agent which reviews every task here must pass."""
    return [
        "",
        "### Reviews (required)",
        "",
        "Every task in this project that changes code or UI passes these reviews",
        "before you call it done. They run through `/compathy-review`, which picks",
        "the reviewer, scopes it to the change and passes it this wiki's conventions.",
        "",
        "- You changed code: `/compathy-review task` before reporting the task done",
        "  (ponytail-review, plus impeccable audit when UI files changed).",
        "- You built a new page or screen, or changed how one looks: add",
        "  `/compathy-review design <path>` (hallmark audit).",
        "- You are about to push a PR branch or run `gh pr create`:",
        "  `/compathy-review prepush` first (ponytail-review and Cloudflare's",
        "  security-audit on the diff, plus impeccable when UI changed). Do not push",
        "  if it says Fix first, unless the user says to go ahead.",
        "- The user asks for any review: route it through `/compathy-review`, in place",
        "  of the built-in `/code-review` and `/security-review` unless they name those.",
        "",
        "Changes only to `context/`, docs or other markdown need no review. Reviewers",
        "report. In a `task` review, fix your own Must fix and P0 findings; fix",
        "anything else only when the user picks it. If a reviewer is not installed,",
        "say so and use the fallback `/compathy-review` names; never skip the step",
        "silently.",
    ]


def _tilde(path: Path) -> str:
    """Render a path under the user's home as ~/... (portable across machines)."""
    try:
        return "~/" + Path(path).relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


def _render_federation_block(lineage: dict, persona: Optional[dict]) -> list:
    """Lines for the federation part of the context section."""
    layers = list(lineage.get("layers") or [])
    persona_id = lineage.get("persona") or (persona or {}).get("id")
    title = (persona or {}).get("title")
    summary = (persona or {}).get("summary")
    out = ["", "### Federation", ""]
    if persona_id:
        who = f"**{title}** (persona `{persona_id}`)" if title else f"persona `{persona_id}`"
        out.append(f"You are working as {who}.")
        if summary:
            out.append(str(summary).strip())
        out.append("")
    out.append("This wiki extends parent layers. They are pinned, cached read-only, and")
    out.append("never edited from here. Read in this order:")
    out.append("")
    n = 1
    for layer in reversed(layers):  # org first, then team: general to specific
        cache = state_home() / "layers" / layer_slug(layer["id"]) / str(layer["pin"])
        idx = cache / (layer.get("path") or "context") / WIKI_SUBDIR / "index.md"
        out.append(
            f"{n}. `{layer['id']}` ({layer.get('role')}, pin `{str(layer['pin'])[:12]}`): "
            f"`{_tilde(idx)}`"
        )
        n += 1
    out.append(f"{n}. this project: `context/wiki/index.md`")
    reads = (persona or {}).get("reads_first") or []
    if reads:
        out.append("")
        out.append("Read first:")
        for ref in reads:
            lid, slug = parse_ref(ref)
            where = f" (in `{lid}`)" if lid else ""
            out.append(f"- `{slug}`{where}")
    resp = (persona or {}).get("responsibilities") or []
    if resp:
        out.append("")
        out.append("Responsibilities: " + "; ".join(str(r) for r in resp) + ".")
    out.append("")
    out.append("The `compathy-wiki` MCP server answers across all layers (`compathy_get_page`")
    out.append("returns `layer`). Slugs resolve nearest layer first. Before writing a new")
    out.append("page, check whether a parent already has it and link instead of duplicating.")
    out.append("Propose parent changes upstream via PR; `/compathy-persona status` shows pin")
    out.append("freshness and `/compathy-persona sync` restores missing caches.")
    out.append("")
    out.append("At the start of a session, check whether a parent was republished since its")
    out.append(f"pin: `python3 {_tilde(PERSONA_SCRIPT_PATH)} freshness --target . --format line`.")
    out.append("If it prints a line, tell the user and offer `/compathy-persona update`.")
    return out


def load_federation(target: Path):
    """Return (lineage, persona) for ``target``; (None, None) when standalone.

    Soft-fails: a malformed lineage.json or persona.json yields None for that
    part (lint reports the problem; breadcrumbs must never abort a scaffold).
    """
    target = Path(target)
    lineage = None
    persona = None
    try:
        lineage = load_lineage(target)
    except LineageError:
        lineage = None
    ppath = persona_path(target)
    if ppath.is_file():
        try:
            data = read_json(ppath)
            if not validate_manifest(data):
                persona = data
        except LineageError:
            persona = None
    return lineage, persona


def _refresh_section(target_path: Path, section_body: str) -> str:
    """Replace an existing well-formed section; 'replaced' or 'skipped'."""
    target_path = Path(target_path)
    if not target_path.is_file():
        return "skipped"
    existing = target_path.read_text(encoding="utf-8")
    start_idx = existing.find(SENTINEL_START)
    end_idx = existing.find(SENTINEL_END)
    if start_idx == -1 or end_idx <= start_idx:
        return "skipped"
    return upsert_section(target_path, section_body)


def upsert_section(target_path: Path, section_body: str) -> str:
    """Idempotent inject. Returns 'created' | 'replaced' | 'appended'.

    - If ``target_path`` does not exist, create it with ``section_body`` as
      the only content (followed by a trailing newline).
    - If it exists and contains a well-formed sentinel pair, replace
      everything between (and including) the sentinels with ``section_body``.
      Content above and below the sentinels is preserved verbatim.
    - If it exists but has no well-formed sentinel pair, append the section
      to the end (with a blank-line separator).
    - If sentinels are malformed (start without end, or end before start),
      fall back to append and emit a warning to stderr.
    """
    target_path = Path(target_path)

    if not target_path.exists():
        target_path.write_text(section_body + "\n", encoding="utf-8")
        return "created"

    existing = target_path.read_text(encoding="utf-8")
    start_idx = existing.find(SENTINEL_START)
    end_idx = existing.find(SENTINEL_END)

    has_start = start_idx != -1
    has_end = end_idx != -1
    well_formed = has_start and has_end and end_idx > start_idx

    if well_formed:
        # Replace the block, preserving everything before SENTINEL_START
        # and everything after SENTINEL_END.
        before = existing[:start_idx]
        after = existing[end_idx + len(SENTINEL_END):]
        new_text = before + section_body + after
        target_path.write_text(new_text, encoding="utf-8")
        return "replaced"

    if has_start or has_end:
        # Malformed: only one sentinel present, or end before start.
        # Append a fresh section and warn so the user can clean up.
        print(
            f"[compathy/discovery] warning: malformed sentinel pair in "
            f"{target_path}; appending a new section instead of replacing.",
            file=sys.stderr,
        )

    # No sentinels (or malformed): append.
    separator = "" if existing.endswith("\n\n") else (
        "\n" if existing.endswith("\n") else "\n\n"
    )
    new_text = existing + separator + section_body + "\n"
    target_path.write_text(new_text, encoding="utf-8")
    return "appended"


def render_mcp_entry(target: Path) -> Dict[str, Any]:
    """Return the dict for the 'compathy-wiki' MCP server entry.

    The ``--target`` arg is substituted with the absolute project path at
    write time so strict ``.mcp.json`` parsers don't need env var expansion.
    Stdio transport, no env vars, no auth.
    """
    return {
        "command": "python3",
        "args": [str(COMPATHY_QUERY_PATH), "--target", str(Path(target).resolve())],
        "transport": "stdio",
    }


def upsert_mcp_json(target: Path) -> str:
    """Idempotent inject of the compathy-wiki entry into ``<target>/.mcp.json``.

    Returns one of:
      * ``'created'`` if no .mcp.json existed before.
      * ``'added'`` if the file existed but had no compathy-wiki entry.
      * ``'replaced'`` if the file existed with a prior compathy-wiki entry.
      * ``'skipped-malformed'`` if the existing .mcp.json couldn't be parsed
        as JSON, in which case the file is NOT modified (defense in depth).

    Other ``mcpServers`` entries are preserved untouched. The contract: we
    only mutate ``mcpServers.compathy-wiki``.
    """
    target = Path(target)
    path = target / MCP_JSON
    entry = render_mcp_entry(target)

    if not path.exists():
        payload = {"mcpServers": {COMPATHY_MCP_SERVER_KEY: entry}}
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return "created"

    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        print(
            f"[compathy/discovery] warning: malformed or unreadable {path}: {e}; "
            f"leaving file unchanged.",
            file=sys.stderr,
        )
        return "skipped-malformed"

    if not isinstance(existing, dict):
        print(
            f"[compathy/discovery] warning: {path} root is not a JSON object; "
            f"leaving file unchanged.",
            file=sys.stderr,
        )
        return "skipped-malformed"

    servers = existing.get("mcpServers")
    had_prior = isinstance(servers, dict) and COMPATHY_MCP_SERVER_KEY in servers
    if not isinstance(servers, dict):
        existing["mcpServers"] = {COMPATHY_MCP_SERVER_KEY: entry}
        status = "added"
    else:
        status = "replaced" if had_prior else "added"
        servers[COMPATHY_MCP_SERVER_KEY] = entry

    path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    return status


def write_discovery_breadcrumbs(target: Path, project_name: str, only_existing: bool = False) -> Dict[str, str]:
    """Write CLAUDE.md, AGENTS.md, README.md, and .mcp.json breadcrumbs at project root.

    Returns a dict with keys 'claude_md', 'agents_md', 'gemini_md', 'readme_md', and 'mcp_json'. Markdown
    statuses are 'created' | 'replaced' | 'appended' | 'skipped'. The
    ``mcp_json`` status is 'created' | 'added' | 'replaced' |
    'skipped-malformed' | 'error'.

    Files with non-markdown suffixes are skipped (defense in depth: both
    files are markdown by convention, but if a user has a binary CLAUDE.md
    for some reason, we won't damage it).

    With ``only_existing``, only files that already hold a well-formed
    section are rewritten ('replaced'); everything else, .mcp.json included,
    is 'skipped'.
    """
    target = Path(target)
    lineage, persona = load_federation(target)
    section_body = render_context_section(project_name, lineage, persona)
    result: Dict[str, str] = {
        "claude_md": "skipped",
        "agents_md": "skipped",
        "gemini_md": "skipped",
        "readme_md": "skipped",
        "mcp_json": "skipped",
    }

    # A refresh (only_existing) rewrites sections that are already there and
    # nothing else: it never recreates a file or a section the user removed.
    write = _refresh_section if only_existing else upsert_section

    for key, name in (("claude_md", CLAUDE_MD), ("agents_md", AGENTS_MD), ("readme_md", README_MD)):
        path = target / name
        # Both filenames end in .md, but if the file already exists with a
        # weird suffix because someone symlinked it, _markdown_ok returns
        # False and we skip. For the canonical names CLAUDE.md / AGENTS.md / README.md,
        # this always passes.
        if not _markdown_ok(path):
            result[key] = "skipped"
            continue
        try:
            result[key] = write(path, section_body)
        except OSError as e:
            print(
                f"[compathy/discovery] warning: failed to write {path}: {e}",
                file=sys.stderr,
            )
            result[key] = "skipped"

    gemini = target / GEMINI_MD
    if _markdown_ok(gemini):
        try:
            result["gemini_md"] = write(gemini, f"{SENTINEL_START}\n{GEMINI_POINTER}\n{SENTINEL_END}")
        except OSError as e:
            print(f"[compathy/discovery] warning: failed to write {gemini}: {e}", file=sys.stderr)

    if only_existing:
        return result
    try:
        result["mcp_json"] = upsert_mcp_json(target)
    except OSError as e:
        print(
            f"[compathy/discovery] warning: failed to write .mcp.json: {e}",
            file=sys.stderr,
        )
        result["mcp_json"] = "error"

    return result


def _markdown_ok(path: Path) -> bool:
    """Return True if ``path`` looks safe to upsert markdown into.

    We accept anything with a markdown-ish suffix. The canonical names
    CLAUDE.md, AGENTS.md and README.md always pass.
    """
    suffix = path.suffix.lower()
    return suffix in _MARKDOWN_SUFFIXES
