#!/usr/bin/env python3
"""Move a source into ``wiki/raw/``, or a blocked one out of the inbox.

Claude Code applies the ``Edit(./wiki/raw/**)`` deny rule in
``.claude/settings.json`` to shell commands too, so a plain ``mv`` into or out
of ``wiki/raw/`` is refused. These two moves are the only ones the workflows
need, and this script makes them deterministic:

``admit SOURCE [NAME]``
    Move ``SOURCE`` from ``<wiki_root>/raw/inbox/`` or ``.staging/`` to
    ``<wiki_root>/raw/NAME`` (default: the source's file name). The exact bytes
    being moved are scanned again with ``privacy_preflight``, honouring the
    owner-approved allowlist for the destination path, so nothing reaches
    ``raw/`` uncleared even if the file changed after an earlier scan. An
    existing destination is never overwritten: raw files are add-only.

    A binary source (a PDF, an office document, an image) cannot be scanned as
    text, so it is refused unless ``--extracted-text PATH`` names a UTF-8 text
    extraction of it under ``.staging/``. That text is scanned in its place,
    with the allowlist matched against the destination path and the text's
    sha256, and the binary moves only when the text is clear.

``block SOURCE``
    Move a blocked ``SOURCE`` from ``<wiki_root>/raw/inbox/`` to
    ``.staging/blocked/``, out of git's reach, until the owner decides.

Findings are reported as category, reason code and line only, never the value.

Usage::

    python3 scripts/raw_move.py admit wiki/raw/inbox/notes.md 2026-09-10-notes.md
    python3 scripts/raw_move.py admit .staging/2026-12-04-call.md
    python3 scripts/raw_move.py admit wiki/raw/inbox/scan.pdf 2026-12-04-scan.pdf \
        --extracted-text .staging/2026-12-04-scan.txt
    python3 scripts/raw_move.py block wiki/raw/inbox/notes.md

Exit ``0`` moved, ``2`` blocked by the scan (nothing moved), ``1`` refused or
error (nothing moved), including a binary source given without its extracted text.

Python 3.9+ standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))

import privacy_preflight  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]


class MoveError(Exception):
    pass


def wiki_root(repo_root: Path) -> Path:
    try:
        name = json.loads((repo_root / "wiki.config.json").read_text(encoding="utf-8")).get("wiki_root")
    except (OSError, ValueError, AttributeError):
        name = None
    return repo_root / (name if isinstance(name, str) and name else "wiki")


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.relative_to(folder.resolve())
        return True
    except ValueError:
        return False


def _source(argument: str, allowed: dict) -> Path:
    source = Path(argument)
    source = (source if source.is_absolute() else Path.cwd() / source).resolve()
    if not any(_inside(source, folder) for folder in allowed.values()):
        raise MoveError(f"{argument} is not under {' or '.join(allowed)}")
    if not source.is_file():
        raise MoveError(f"{argument} is not a file")
    return source


def _is_binary(path: Path) -> bool:
    return privacy_preflight.is_binary_path(path) or privacy_preflight.is_binary_bytes(path.read_bytes())


def _scan(source: Path, destination: Path, repo_root: Path, what: str = "the source") -> dict:
    """Scan the text in ``source`` as though it sat at ``destination``."""
    try:
        text = source.read_bytes().decode("utf-8")
    except UnicodeError:
        raise MoveError(f"{what} is not valid UTF-8; convert it in .staging/ first") from None
    if not text.strip():
        raise MoveError(f"{what} is empty")
    return privacy_preflight.scan_text_for_path(text, str(destination), repo_root)


def admit(argument: str, name, repo_root: Path, extracted_text=None) -> dict:
    root = wiki_root(repo_root)
    raw_dir = root / "raw"
    source = _source(argument, {
        f"{root.name}/raw/inbox/": raw_dir / "inbox",
        ".staging/": repo_root / ".staging",
    })
    if _inside(source, repo_root / ".staging" / "blocked"):
        raise MoveError("files in .staging/blocked/ wait for the owner's decision")
    relative = PurePosixPath(name or source.name)
    if (
        not relative.parts
        or relative.is_absolute()
        or any(part in ("", ".", "..") for part in relative.parts)
        or relative.parts[0] == "inbox"
    ):
        raise MoveError(f"invalid destination name {relative}: a path relative to {root.name}/raw/, not in inbox/")
    destination = raw_dir.joinpath(*relative.parts)
    if destination.exists():
        raise MoveError(f"{root.name}/raw/{relative} already exists; raw files are add-only, choose another name")
    binary = _is_binary(source)
    if binary:
        if extracted_text is None:
            raise MoveError(
                "a binary source cannot be scanned; extract its text to .staging/ and pass --extracted-text"
            )
        text_source = _source(extracted_text, {".staging/": repo_root / ".staging"})
        if _inside(text_source, repo_root / ".staging" / "blocked"):
            raise MoveError("files in .staging/blocked/ wait for the owner's decision")
        if _is_binary(text_source):
            raise MoveError("the extracted text is itself binary")
        record = _scan(text_source, destination, repo_root, "the extracted text")
    elif extracted_text is not None:
        raise MoveError("--extracted-text is only for a binary source; this one is scanned directly")
    else:
        record = _scan(source, destination, repo_root)
    result = {
        "command": "admit",
        "source": source.relative_to(repo_root).as_posix(),
        "destination": destination.relative_to(repo_root).as_posix(),
        "status": record["status"],
        "findings": [
            {key: item[key] for key in ("category", "reason_code", "line")} for item in record["findings"]
        ],
    }
    if binary:
        result["extracted_text"] = text_source.relative_to(repo_root).as_posix()
        result["text_sha256"] = record["source"]["sha256"]
        result["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    else:
        result["sha256"] = record["source"]["sha256"]
        result["line_count"] = record["source"]["line_count"]
    if record["status"] == "blocked":
        return result
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(destination))
    result["status"] = "moved"
    return result


def block(argument: str, repo_root: Path) -> dict:
    root = wiki_root(repo_root)
    source = _source(argument, {f"{root.name}/raw/inbox/": root / "raw" / "inbox"})
    destination = repo_root / ".staging" / "blocked" / source.name
    if destination.exists():
        raise MoveError(f".staging/blocked/{source.name} already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(destination))
    return {
        "command": "block",
        "source": source.relative_to(repo_root).as_posix(),
        "destination": destination.relative_to(repo_root).as_posix(),
        "status": "moved",
    }


def render(result: dict) -> str:
    if result["status"] == "blocked":
        lines = [f"raw move: blocked, {result['source']} not moved"]
        lines += [f"  - line {f['line']}: {f['category']}/{f['reason_code']}" for f in result["findings"]]
        return "\n".join(lines)
    if "extracted_text" in result:
        extra = f" (sha256 {result['sha256']}; text scanned from {result['extracted_text']})"
    elif "sha256" in result:
        extra = f" (sha256 {result['sha256']}, {result['line_count']} lines)"
    else:
        extra = ""
    return f"raw move: {result['source']} -> {result['destination']}{extra}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Move a source into wiki/raw/, or a blocked one out of the inbox.")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    commands = parser.add_subparsers(dest="command", required=True)
    admit_parser = commands.add_parser("admit", help="scan and move a cleared source into wiki/raw/")
    admit_parser.add_argument("source")
    admit_parser.add_argument("name", nargs="?", default=None, help="destination path relative to wiki/raw/")
    admit_parser.add_argument(
        "--extracted-text", metavar="PATH", default=None,
        help="for a binary source: a UTF-8 text extraction of it under .staging/, scanned in its place",
    )
    block_parser = commands.add_parser("block", help="move a blocked inbox file to .staging/blocked/")
    block_parser.add_argument("source")
    args = parser.parse_args(argv)
    try:
        if args.command == "admit":
            result = admit(args.source, args.name, REPO_ROOT, args.extracted_text)
        else:
            result = block(args.source, REPO_ROOT)
    except (MoveError, OSError, privacy_preflight.AllowlistError) as error:
        message = str(error) if isinstance(error, (MoveError, privacy_preflight.AllowlistError)) else type(error).__name__
        if args.format == "json":
            print(json.dumps({"command": args.command, "status": "error", "error": message}))
        else:
            print(f"raw move: refused ({message})", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False) if args.format == "json" else render(result))
    return 2 if result["status"] == "blocked" else 0


if __name__ == "__main__":
    sys.exit(main())
