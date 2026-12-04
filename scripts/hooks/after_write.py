#!/usr/bin/env python3
"""Claude Code PostToolUse hook: lint the wiki when a write finishes.

Every wiki workflow ends by appending its entry to ``<wiki_root>/LOG.md``, so
an ``Edit``, ``Write`` or ``MultiEdit`` of that file marks a finished write, and
so does a ``Bash`` command that redirects or ``tee``s into it (an agent may
append the entry with ``printf ... >> wiki/LOG.md``).
After such an edit this hook runs ``wiki_lint`` over the whole wiki and gives
the agent the result as context: the page count, and for each lint error key
the number of findings. Edits to any other file, and every other tool or
event, pass silently, so partial edits halfway through a workflow are never
linted.

The message carries counts only, never a page path or any page text; the
findings themselves come from ``python3 scripts/wiki_lint.py``, which the
message names. Warnings are left to the session-start brief and to lint.

The edit has already happened when this hook runs, so it never blocks: it
always exits ``0``. A failure to lint (a broken configuration, an unreadable
wiki, a crash) is reported to the agent as context too, with the command to
run instead.
"""

from __future__ import annotations

from datetime import date
import json
import os
import sys
from pathlib import Path
import re

WRITE_TOOLS = ("Write", "Edit", "MultiEdit")
SHELL_WRITE = re.compile(r"(?:>>?|\btee\b(?:\s+-a)?)\s*[\"']?([^\s;|&<>\"']*LOG\.md)(?![\w.])")


def _project_dir(payload: dict) -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd())


def _wiki_root_name(project_dir: Path) -> str:
    try:
        root = json.loads((project_dir / "wiki.config.json").read_text(encoding="utf-8")).get("wiki_root")
        if isinstance(root, str) and root:
            return root
    except (OSError, ValueError, AttributeError):
        pass
    return "wiki"


def finishes_wiki_write(payload, wiki_root: Path) -> bool:
    """True when the payload is a completed file-tool write of ``<wiki_root>/LOG.md``."""
    if not isinstance(payload, dict) or payload.get("hook_event_name") != "PostToolUse":
        return False
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return False
    if payload.get("tool_name") == "Bash" and isinstance(tool_input.get("command"), str):
        targets = SHELL_WRITE.findall(tool_input["command"])
    elif payload.get("tool_name") in WRITE_TOOLS and isinstance(tool_input.get("file_path"), str):
        targets = [tool_input["file_path"]]
    else:
        return False
    log = (wiki_root / "LOG.md").resolve()
    for value in targets:
        target = Path(value)
        if target.name != "LOG.md":
            continue
        if not target.is_absolute():
            cwd = payload.get("cwd")
            if not isinstance(cwd, str) or not Path(cwd).is_absolute():
                continue
            target = Path(cwd) / target
        if target.resolve() == log:
            return True
    return False


def check(project_dir: Path, wiki_root_name: str) -> str:
    sys.path.insert(0, str(project_dir / "scripts"))
    import wiki_lint  # noqa: E402  (deliberate late import: the project's own copy)

    wiki_root = project_dir / wiki_root_name
    if not wiki_root.is_dir():
        raise OSError(f"no wiki root at {wiki_root_name}")
    config = wiki_lint.load_config(project_dir / "wiki.config.json", wiki_root)
    report = wiki_lint.build_report(wiki_root, config, date.today())
    total = report["counts"].get("total", 0)
    pages = f"{total} page{'' if total == 1 else 's'}"
    counts = [f"{key}={len(report['errors'][key])}" for key in wiki_lint.ERROR_KEYS if report["errors"].get(key)]
    if not counts:
        return f"Wiki post-write check: lint passed, 0 errors on {pages}."
    return (
        f"Wiki post-write check: lint reports errors on {pages}: {', '.join(counts)}. "
        f"Run `python3 scripts/wiki_lint.py --wiki-root {wiki_root_name}` for the findings and fix "
        "the ones this write caused before committing."
    )


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        project_dir = _project_dir(payload if isinstance(payload, dict) else {})
        wiki_root_name = _wiki_root_name(project_dir)
        finished = finishes_wiki_write(payload, project_dir / wiki_root_name)
    except Exception as exc:  # noqa: BLE001 - an unreadable payload is not a finished wiki write
        print(f"after_write: ignored the payload ({type(exc).__name__})", file=sys.stderr)
        return 0
    if not finished:
        return 0
    try:
        message = check(project_dir, wiki_root_name)
    except Exception as exc:  # noqa: BLE001 - report, never block: the edit already happened
        message = (
            f"Wiki post-write check could not run ({type(exc).__name__}). "
            "Run `python3 scripts/wiki_lint.py` before committing."
        )
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": message}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
