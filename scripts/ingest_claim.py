#!/usr/bin/env python3
"""Claim recordings for one ingest run so parallel runs never ingest the same one.

A recorder's "ingested" marker lands only after the wiki write, so two runs
started minutes apart both see the same recording as new. Before fetching, a
run claims the recordings it will ingest; a claim is a small JSON file per
recording id under the main checkout's gitignored ``tmp/ingest-claims/``,
shared by linked worktrees. A recording whose id already appears in a file
under ``<wiki_root>/raw/`` or ``<wiki_root>/sources/`` (tracked or not) is
refused as ``written``: an earlier or parallel run got that far without
marking it in the recorder.

Usage::

    python3 scripts/ingest_claim.py claim --owner RUN [--ttl-minutes 180] [--take-over] ID [ID ...]
    python3 scripts/ingest_claim.py check --owner RUN [--own PATH ...] ID [ID ...]
    python3 scripts/ingest_claim.py release --owner RUN ID [ID ...]

``RUN`` is a token unique to this run, reused on every call. Every claim or
check call is a heartbeat for all of the run's claims; a claim with no
heartbeat for ``--ttl-minutes`` (default 180) is stale and may be taken.

Exit ``0`` every id granted, ``3`` at least one refused (continue with the
granted ids only), ``1`` error (stop the batch).

Python 3.9+ standard library only.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile

SCRIPT_REPO_ROOT = Path(__file__).resolve().parents[1]
RECORDING_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{5,127}$")
DEFAULT_TTL_MINUTES = 180
SCAN_DIRS = ("raw", "sources")
GRANTED = {"claimed", "renewed", "taken-stale", "taken-over", "ok", "released", "not-held"}


class ClaimError(Exception):
    pass


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def parse_iso(value: str):
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def main_checkout(repo_root: Path) -> Path:
    """The main worktree, so linked worktrees share one claims directory and wiki scan."""
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return repo_root
    return Path(result.stdout.strip()).parent


def wiki_root_name(repo_root: Path) -> str:
    try:
        config = json.loads((repo_root / "wiki.config.json").read_text(encoding="utf-8"))
        name = config.get("wiki_root")
        return name if isinstance(name, str) and name else "wiki"
    except (OSError, ValueError):
        return "wiki"


def default_wiki_roots(repo_root: Path) -> list:
    roots = []
    for base in (repo_root, main_checkout(repo_root)):
        root = base / wiki_root_name(base)
        if root.resolve() not in {item.resolve() for item in roots}:
            roots.append(root)
    return roots


def find_written(recording_ids: list, wiki_roots: list, own: set) -> dict:
    """Map each recording id to the raw/ and sources/ files that already contain it."""
    needles = {recording_id: recording_id.encode("utf-8") for recording_id in recording_ids}
    hits = {recording_id: [] for recording_id in recording_ids}
    for root in wiki_roots:
        for sub in SCAN_DIRS:
            base = root / sub
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*")):
                if not path.is_file() or path.resolve() in own:
                    continue
                try:
                    content = path.read_bytes()
                except OSError as exc:
                    raise ClaimError(f"cannot read {path}: {exc.strerror}") from exc
                for recording_id, needle in needles.items():
                    if needle in content:
                        hits[recording_id].append(str(path))
    return hits


def read_claim(path: Path) -> dict:
    """An empty dict when the claim vanished; the file's mtime stands in for a corrupt heartbeat."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        try:
            mtime = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).replace(microsecond=0)
        except FileNotFoundError:
            return {}
        payload = {"owner": "unknown (unreadable claim)", "heartbeat_at": iso(mtime)}
    return payload


def write_atomic(path: Path, payload: dict) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".claim-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True)
        handle.write("\n")
    os.replace(tmp_name, path)


def claim_payload(recording_id: str, owner: str, moment: datetime, claimed_at=None) -> dict:
    return {
        "recording_id": recording_id,
        "owner": owner,
        "claimed_at": claimed_at or iso(moment),
        "heartbeat_at": iso(moment),
        "host": socket.gethostname(),
        "checkout": str(SCRIPT_REPO_ROOT),
    }


def create_exclusive(path: Path, payload: dict) -> bool:
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True)
        handle.write("\n")
    return True


def age_minutes(claim: dict, moment: datetime):
    heartbeat = parse_iso(str(claim.get("heartbeat_at", "")))
    return None if heartbeat is None else int((moment - heartbeat).total_seconds() // 60)


def refresh_owner(claims_dir: Path, owner: str, moment: datetime) -> None:
    """Any claim or check call is a heartbeat for every claim this owner holds."""
    for path in claims_dir.glob("*.json"):
        claim = read_claim(path)
        if claim.get("owner") == owner:
            claim["heartbeat_at"] = iso(moment)
            write_atomic(path, claim)


def do_claim(args, claims_dir: Path, wiki_roots: list, moment: datetime) -> list:
    results = []
    ttl = timedelta(minutes=args.ttl_minutes)
    written_by_id = find_written(args.recording_ids, wiki_roots, set())
    for recording_id in args.recording_ids:
        path = claims_dir / f"{recording_id}.json"
        written = written_by_id[recording_id]
        if written:
            results.append({"recording_id": recording_id, "status": "written", "paths": written})
            continue
        if create_exclusive(path, claim_payload(recording_id, args.owner, moment)):
            results.append({"recording_id": recording_id, "status": "claimed"})
            continue
        claim = read_claim(path)
        holder = claim.get("owner")
        age = age_minutes(claim, moment)
        if holder == args.owner:
            write_atomic(path, claim_payload(recording_id, args.owner, moment, claim.get("claimed_at")))
            results.append({"recording_id": recording_id, "status": "renewed"})
            continue
        stale = age is None or age * 60 >= ttl.total_seconds()
        if stale or args.take_over:
            write_atomic(path, claim_payload(recording_id, args.owner, moment))
            confirmed = read_claim(path).get("owner") == args.owner
            status = ("taken-stale" if stale else "taken-over") if confirmed else "held"
            results.append(
                {"recording_id": recording_id, "status": status, "previous_owner": holder, "age_minutes": age}
            )
            continue
        results.append({
            "recording_id": recording_id,
            "status": "held",
            "owner": holder,
            "host": claim.get("host"),
            "checkout": claim.get("checkout"),
            "claimed_at": claim.get("claimed_at"),
            "age_minutes": age,
        })
    return results


def do_check(args, claims_dir: Path, wiki_roots: list, moment: datetime) -> list:
    own = {Path(item).resolve() for item in args.own}
    written_by_id = find_written(args.recording_ids, wiki_roots, own)
    results = []
    for recording_id in args.recording_ids:
        holder = read_claim(claims_dir / f"{recording_id}.json").get("owner")
        if holder != args.owner:
            results.append({"recording_id": recording_id, "status": "lost", "owner": holder})
            continue
        written = written_by_id[recording_id]
        if written:
            results.append({"recording_id": recording_id, "status": "written", "paths": written})
            continue
        results.append({"recording_id": recording_id, "status": "ok"})
    return results


def do_release(args, claims_dir: Path, _wiki_roots: list, _moment: datetime) -> list:
    results = []
    for recording_id in args.recording_ids:
        path = claims_dir / f"{recording_id}.json"
        holder = read_claim(path).get("owner")
        if holder != args.owner:
            results.append({"recording_id": recording_id, "status": "not-held", "owner": holder})
            continue
        path.unlink(missing_ok=True)
        results.append({"recording_id": recording_id, "status": "released"})
    return results


def render(command: str, results: list, output_format: str) -> str:
    if output_format == "json":
        return json.dumps({"command": command, "results": results}, ensure_ascii=False, sort_keys=True)
    lines = [f"ingest claim {command}:"]
    for item in results:
        extra = {key: value for key, value in item.items() if key not in {"recording_id", "status"}}
        detail = " ".join(f"{key}={value}" for key, value in sorted(extra.items()))
        lines.append(f"- {item['recording_id']}: {item['status']}" + (f" ({detail})" if detail else ""))
    return "\n".join(lines)


def render_error(error: str, output_format: str) -> str:
    if output_format == "json":
        return json.dumps({"error": error, "status": "error"}, sort_keys=True)
    return f"ingest claim: error ({error})"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Claim recordings for one ingest run.")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--claims-dir", type=Path, help="default: the main checkout's tmp/ingest-claims/")
    parser.add_argument("--wiki-root", type=Path, action="append", help="default: wiki_root of this and the main checkout; repeatable")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("claim", "claim recordings at batch start"),
        ("check", "re-check claims immediately before the first wiki write"),
        ("release", "drop claims after marking, or after a skip or block decision"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("--owner", required=True, help="token unique to this run, the same on every call")
        command.add_argument("recording_ids", nargs="+", metavar="ID")
        if name == "claim":
            command.add_argument("--ttl-minutes", type=int, default=DEFAULT_TTL_MINUTES)
            command.add_argument("--take-over", action="store_true", help="only on the owner's instruction")
        if name == "check":
            command.add_argument("--own", action="append", default=[], help="a file this run placed; repeatable")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    bad = [item for item in args.recording_ids if not RECORDING_ID.match(item)]
    if bad or not args.owner.strip():
        print(render_error("invalid recording id or owner", args.format))
        return 1
    claims_dir = args.claims_dir or main_checkout(SCRIPT_REPO_ROOT) / "tmp" / "ingest-claims"
    wiki_roots = args.wiki_root or default_wiki_roots(SCRIPT_REPO_ROOT)
    moment = now_utc()
    handler = {"claim": do_claim, "check": do_check, "release": do_release}[args.command]
    try:
        claims_dir.mkdir(parents=True, exist_ok=True)
        if args.command != "release":
            refresh_owner(claims_dir, args.owner, moment)
        results = handler(args, claims_dir, wiki_roots, moment)
    except (OSError, ClaimError) as exc:
        print(render_error(str(exc), args.format))
        return 1
    print(render(args.command, results, args.format))
    return 0 if all(item["status"] in GRANTED for item in results) else 3


if __name__ == "__main__":
    sys.exit(main())
