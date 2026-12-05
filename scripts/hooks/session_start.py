#!/usr/bin/env python3
"""Claude Code SessionStart hook: inject a short wiki status brief.

Reads and discards stdin (the SessionStart payload — ``session_id``,
``hook_event_name``, ``source`` — carries nothing this hook needs). Prints a
short status brief built from ``wiki_lint`` plus one fixed reminder line;
that stdout is injected as context for the new session.

This hook must never block a session from starting: any failure while
building the lint brief (missing ``wiki_lint`` module, unreadable config, a
lint crash, ...) is swallowed, noted on stderr, and the fixed reminder line
is still printed. The hook always exits ``0``.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

REMINDER = "Read {schema} before editing the wiki; use the wiki-* skills for every operation."


def _project_dir() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def _schema_path(project_dir: Path) -> str:
    """``<wiki_root>/CLAUDE.md`` as the session should read it; read without ``wiki_lint``."""
    root = "wiki"
    try:
        value = json.loads((project_dir / "wiki.config.json").read_text(encoding="utf-8")).get("wiki_root")
        if isinstance(value, str) and value:
            root = value
    except (OSError, ValueError, AttributeError):
        pass
    schema = Path(root) / "CLAUDE.md"
    if schema.is_absolute():
        try:
            return schema.resolve().relative_to(project_dir.resolve()).as_posix()
        except (OSError, ValueError):
            return str(schema)
    return schema.as_posix()


def build_brief(project_dir: Path) -> str:
    sys.path.insert(0, str(project_dir / "scripts"))
    import wiki_lint  # type: ignore  # may not exist yet; caller handles ImportError

    config_path = project_dir / "wiki.config.json"
    # load_config keeps only the lint settings, so the root is read on its own.
    root = wiki_lint.default_wiki_root(SimpleNamespace(wiki_root=None, config=str(config_path)))
    wiki_root = root if root.is_absolute() else project_dir / root
    config = wiki_lint.load_config(config_path if config_path.exists() else None, wiki_root)
    report = wiki_lint.build_report(wiki_root, config, date.today())
    return wiki_lint.format_brief(report)


def main() -> int:
    try:
        sys.stdin.read()
    except Exception:
        pass

    project_dir = _project_dir()
    output_lines = []
    try:
        brief = build_brief(project_dir)
        if brief:
            output_lines.append(brief)
    except Exception as exc:
        print(f"session_start: skipped wiki status brief ({type(exc).__name__})", file=sys.stderr)

    output_lines.append(REMINDER.format(schema=_schema_path(project_dir)))
    print("\n".join(output_lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
