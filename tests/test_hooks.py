from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GUARD_WRITE = REPO_ROOT / "scripts" / "hooks" / "guard_write.py"
SESSION_START = REPO_ROOT / "scripts" / "hooks" / "session_start.py"
PRE_COMMIT = REPO_ROOT / "scripts" / "hooks" / "pre-commit"

GIT_ENV_EXTRA = {
    "GIT_AUTHOR_NAME": "Test User",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test User",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def _git_env(base: dict) -> dict:
    env = dict(base)
    env.update(GIT_ENV_EXTRA)
    return env


def _copy_template_scripts(dest: Path) -> None:
    """Copy wiki.config.json, scripts/ and a minimal wiki/ into dest."""
    shutil.copy(REPO_ROOT / "wiki.config.json", dest / "wiki.config.json")
    shutil.copytree(REPO_ROOT / "scripts", dest / "scripts")
    (dest / "wiki" / "raw" / "inbox").mkdir(parents=True, exist_ok=True)
    (dest / "wiki" / "entities").mkdir(parents=True, exist_ok=True)
    (dest / "wiki" / "sources").mkdir(parents=True, exist_ok=True)
    (dest / "wiki" / "concepts").mkdir(parents=True, exist_ok=True)
    (dest / "wiki" / "synthesis").mkdir(parents=True, exist_ok=True)
    (dest / "wiki" / "_templates").mkdir(parents=True, exist_ok=True)
    for name in ("source.md", "entity.md", "concept.md", "synthesis.md"):
        src = REPO_ROOT / "wiki" / "_templates" / name
        if src.exists():
            shutil.copy(src, dest / "wiki" / "_templates" / name)


def _run_guard_write(payload: dict, project_dir: Path):
    env = dict(os.environ)
    env["CLAUDE_PROJECT_DIR"] = str(project_dir)
    return subprocess.run(
        [sys.executable, str(project_dir / "scripts" / "hooks" / "guard_write.py")],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
    )


class GuardWriteTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.project_dir = Path(self.tempdir.name)
        _copy_template_scripts(self.project_dir)

    def _payload(self, tool_name: str, tool_input: dict) -> dict:
        return {
            "session_id": "s1",
            "cwd": str(self.project_dir),
            "hook_event_name": "PreToolUse",
            "tool_name": tool_name,
            "tool_input": tool_input,
            "tool_use_id": "t1",
        }

    def test_write_into_raw_is_blocked(self):
        payload = self._payload("Write", {"file_path": "wiki/raw/x.md", "content": "hello"})
        result = _run_guard_write(payload, self.project_dir)
        self.assertEqual(result.returncode, 2)
        self.assertIn("add-only", result.stderr)

    def test_write_into_raw_inbox_is_blocked(self):
        payload = self._payload("Write", {"file_path": "wiki/raw/inbox/x.md", "content": "hello"})
        result = _run_guard_write(payload, self.project_dir)
        self.assertEqual(result.returncode, 2)
        self.assertIn("add-only", result.stderr)

    def test_clean_edit_outside_raw_is_allowed(self):
        payload = self._payload(
            "Edit",
            {
                "file_path": "wiki/entities/x.md",
                "old_string": "old",
                "new_string": "clean, unremarkable text",
            },
        )
        result = _run_guard_write(payload, self.project_dir)
        self.assertEqual(result.returncode, 0)

    def test_write_with_secret_is_blocked_and_value_not_echoed(self):
        secret = "AKIA" + "ABCDEFGH12345678"
        payload = self._payload(
            "Write", {"file_path": "wiki/entities/x.md", "content": f"key: {secret}"}
        )
        result = _run_guard_write(payload, self.project_dir)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(secret, result.stdout)
        self.assertNotIn(secret, result.stderr)

    def test_multiedit_with_private_key_is_blocked(self):
        payload = self._payload(
            "MultiEdit",
            {
                "file_path": "wiki/entities/x.md",
                "edits": [
                    {"old_string": "a", "new_string": "clean"},
                    {
                        "old_string": "b",
                        "new_string": "-----BEGIN PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY-----",
                    },
                ],
            },
        )
        result = _run_guard_write(payload, self.project_dir)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("MIIB", result.stdout)

    def _write_allowlist(self, entries: list) -> None:
        allowlist_path = self.project_dir / "wiki" / "privacy-allowlist.json"
        allowlist_path.parent.mkdir(parents=True, exist_ok=True)
        allowlist_path.write_text(
            json.dumps({"schema_version": 1, "entries": entries}), encoding="utf-8"
        )

    def test_write_matching_allowlisted_path_and_sha_is_allowed(self):
        content = "This is off the record.\n"
        self._write_allowlist(
            [
                {
                    "path": "wiki/entities/allowed.md",
                    "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    "reason_codes": ["explicit-no-record-en"],
                    "approved_by": "Owner Name",
                    "date": "2026-09-10",
                }
            ]
        )
        payload = self._payload("Write", {"file_path": "wiki/entities/allowed.md", "content": content})
        result = _run_guard_write(payload, self.project_dir)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_write_with_unlisted_finding_alongside_allowlisted_one_is_blocked(self):
        content = "This is off the record.\nPassword: correcthorsebattery\n"
        self._write_allowlist(
            [
                {
                    "path": "wiki/entities/allowed2.md",
                    "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    "reason_codes": ["explicit-no-record-en"],
                    "approved_by": "Owner Name",
                    "date": "2026-09-10",
                }
            ]
        )
        payload = self._payload("Write", {"file_path": "wiki/entities/allowed2.md", "content": content})
        result = _run_guard_write(payload, self.project_dir)
        self.assertEqual(result.returncode, 2)
        self.assertIn("labelled-secret", result.stderr)
        self.assertNotIn("explicit-no-record", result.stderr)
        self.assertNotIn("correcthorsebattery", result.stdout)
        self.assertNotIn("correcthorsebattery", result.stderr)

    def test_write_with_different_content_at_allowlisted_path_is_still_blocked(self):
        allowlisted_content = "This is off the record.\n"
        self._write_allowlist(
            [
                {
                    "path": "wiki/entities/allowed3.md",
                    "sha256": hashlib.sha256(allowlisted_content.encode("utf-8")).hexdigest(),
                    "reason_codes": ["explicit-no-record-en"],
                    "approved_by": "Owner Name",
                    "date": "2026-09-10",
                }
            ]
        )
        different_content = "This is off the record too.\n"
        payload = self._payload(
            "Write", {"file_path": "wiki/entities/allowed3.md", "content": different_content}
        )
        result = _run_guard_write(payload, self.project_dir)
        self.assertEqual(result.returncode, 2)

    def test_unrelated_tool_is_allowed(self):
        payload = self._payload("Bash", {"command": "ls"})
        result = _run_guard_write(payload, self.project_dir)
        self.assertEqual(result.returncode, 0)

    def test_malformed_json_exits_one(self):
        env = dict(os.environ)
        env["CLAUDE_PROJECT_DIR"] = str(self.project_dir)
        result = subprocess.run(
            [sys.executable, str(self.project_dir / "scripts" / "hooks" / "guard_write.py")],
            input="not valid json{{{",
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(result.returncode, 1)


class SessionStartTests(unittest.TestCase):
    def test_prints_reminder_and_stays_short(self):
        env = dict(os.environ)
        env["CLAUDE_PROJECT_DIR"] = str(REPO_ROOT)
        result = subprocess.run(
            [sys.executable, str(SESSION_START)],
            input=json.dumps({"session_id": "s1", "hook_event_name": "SessionStart", "source": "startup"}),
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(result.returncode, 0)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertLessEqual(len(lines), 5)
        self.assertIn("Read wiki/CLAUDE.md", result.stdout)

    def test_a_configured_wiki_root_is_used_by_the_brief_and_the_scripts(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            _copy_template_scripts(project)
            (project / "wiki").rename(project / "kb")
            config = json.loads((project / "wiki.config.json").read_text(encoding="utf-8"))
            config["wiki_root"] = "kb"
            (project / "wiki.config.json").write_text(json.dumps(config), encoding="utf-8")
            (project / "kb" / "LOG.md").write_text("# Log\n", encoding="utf-8")
            (project / "kb" / "INDEX.md").write_text("# Index\n\n- [[note]]\n", encoding="utf-8")
            (project / "kb" / "concepts" / "note.md").write_text(
                '---\ntitle: "Note"\npage_type: concept\nreliability: medium\nsensitivity: personal\n'
                'sources: ["conversation:2026-12-01"]\ncreated: 2026-12-01\nupdated: 2026-12-01\ntags: []\n---\n\n# Note\n',
                encoding="utf-8",
            )
            env = dict(os.environ, CLAUDE_PROJECT_DIR=str(project))
            brief = subprocess.run(
                [sys.executable, str(project / "scripts" / "hooks" / "session_start.py")],
                input="{}", capture_output=True, text=True, env=env,
            )
            self.assertIn("Read kb/CLAUDE.md", brief.stdout)
            brief = subprocess.run(
                [sys.executable, str(project / "scripts" / "hooks" / "session_start.py")],
                input="{}", capture_output=True, text=True, env=env,
            )
            self.assertIn("Wiki: 1 page", brief.stdout)
            self.assertIn("Read kb/CLAUDE.md", brief.stdout)
            for argv in (["wiki_lint.py", "--brief"], ["wiki_claims.py"], ["wiki_review.py", "queue"]):
                with self.subTest(script=argv[0]):
                    result = subprocess.run(
                        [sys.executable, str(project / "scripts" / argv[0]), *argv[1:]],
                        capture_output=True, text=True, cwd=project,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_links_written_from_the_repository_root_use_the_configured_root(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            _copy_template_scripts(project)
            (project / "wiki").rename(project / "kb")
            config = json.loads((project / "wiki.config.json").read_text(encoding="utf-8"))
            config["wiki_root"] = "kb"
            (project / "wiki.config.json").write_text(json.dumps(config), encoding="utf-8")
            (project / "kb" / "LOG.md").write_text("# Log\n", encoding="utf-8")
            (project / "kb" / "INDEX.md").write_text("# Index\n\n- [[kb/concepts/note]]\n- [[source]]\n", encoding="utf-8")
            (project / "kb" / "raw" / "talk.md").write_text("talk\n", encoding="utf-8")
            (project / "kb" / "sources" / "source.md").write_text(
                '---\ntitle: "Talk"\npage_type: source\nreliability: medium\nsensitivity: personal\n'
                'sources: ["kb/raw/talk.md"]\ncreated: 2026-12-01\nupdated: 2026-12-01\ntags: []\n---\n\n'
                "# Talk\n\nSee [[kb/concepts/note]].\n",
                encoding="utf-8",
            )
            (project / "kb" / "concepts" / "note.md").write_text(
                '---\ntitle: "Note"\npage_type: concept\nreliability: medium\nsensitivity: personal\n'
                'sources: ["kb/sources/source.md"]\ncreated: 2026-12-01\nupdated: 2026-12-01\ntags: []\n---\n\n'
                "# Note\n\nFrom [[kb/sources/source]].\n",
                encoding="utf-8",
            )
            lint = subprocess.run(
                [sys.executable, str(project / "scripts" / "wiki_lint.py"), "--format", "json"],
                capture_output=True, text=True, cwd=project,
            )
            report = json.loads(lint.stdout)
            self.assertEqual(
                {key: value for key, value in report["errors"].items() if value}, {}, lint.stdout
            )
            related = subprocess.run(
                [sys.executable, str(project / "scripts" / "wiki_search.py"), "--related-to", "kb/sources/source",
                 "--relation", "cites", "--format", "json"],
                capture_output=True, text=True, cwd=project,
            )
            self.assertEqual(related.returncode, 0, related.stdout + related.stderr)
            self.assertEqual([row["subject"] for row in json.loads(related.stdout)], ["note"])

    def test_ignores_stdin_content_gracefully(self):
        env = dict(os.environ)
        env["CLAUDE_PROJECT_DIR"] = str(REPO_ROOT)
        result = subprocess.run(
            [sys.executable, str(SESSION_START)],
            input="not json at all",
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("Read wiki/CLAUDE.md", result.stdout)


class AfterWriteTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.project_dir = Path(self.tempdir.name).resolve()
        _copy_template_scripts(self.project_dir)
        wiki = self.project_dir / "wiki"
        (wiki / "LOG.md").write_text("# Wiki Log\n\n## [2026-12-01] bootstrap | created\n", encoding="utf-8")
        (wiki / "INDEX.md").write_text("# Index\n", encoding="utf-8")

    def _run(self, payload, command=None):
        env = dict(os.environ)
        env["CLAUDE_PROJECT_DIR"] = str(self.project_dir)
        argv = ["sh", "-c", command] if command else [
            sys.executable, str(self.project_dir / "scripts" / "hooks" / "after_write.py")
        ]
        return subprocess.run(
            argv,
            input=payload if isinstance(payload, str) else json.dumps(payload),
            capture_output=True, text=True, env=env, cwd=self.project_dir, timeout=60,
        )

    def _payload(self, file_path, tool="Edit", cwd=None, event="PostToolUse"):
        return {
            "session_id": "s1",
            "cwd": str(cwd or self.project_dir),
            "hook_event_name": event,
            "tool_name": tool,
            "tool_input": {"command": str(file_path)} if tool == "Bash" else {"file_path": str(file_path)},
            "tool_use_id": "t1",
        }

    def _context(self, result) -> str:
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolUse")
        return output["additionalContext"]

    def test_log_write_on_a_clean_wiki_passes(self):
        for payload in (
            self._payload("wiki/LOG.md"),
            self._payload(self.project_dir / "wiki" / "LOG.md", tool="Write", cwd="/"),
            self._payload("wiki/LOG.md", tool="MultiEdit"),
            self._payload("printf '\\n## [2026-12-04] ingest | x\\n' >> wiki/LOG.md", tool="Bash"),
            self._payload('echo x | tee -a "wiki/LOG.md" && git add -A', tool="Bash"),
        ):
            with self.subTest(payload=payload):
                self.assertEqual(
                    self._context(self._run(payload)), "Wiki post-write check: lint passed, 0 errors on 0 pages."
                )

    def test_other_writes_tools_and_payloads_are_silent(self):
        for payload in (
            self._payload("wiki/INDEX.md"),
            self._payload("wiki/concepts/LOG.md"),
            self._payload("other/LOG.md"),
            self._payload("wiki/LOG.md", cwd="relative/dir"),
            self._payload("wiki/LOG.md", tool="Read"),
            self._payload("wiki/LOG.md", event="PreToolUse"),
            self._payload("tail -5 wiki/LOG.md", tool="Bash"),
            self._payload("grep ingest wiki/LOG.md > /tmp/out.txt", tool="Bash"),
            self._payload("cp wiki/LOG.md wiki/LOG.md.bak", tool="Bash"),
            {"hook_event_name": "PostToolUse", "tool_name": "Edit"},
            [],
            "not json at all",
        ):
            with self.subTest(payload=payload):
                result = self._run(payload)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "")

    def test_errors_are_reported_as_counts_without_page_details(self):
        page = self.project_dir / "wiki" / "concepts" / "private-subject.md"
        page.write_text(
            '---\ntitle: "Unindexed draft"\npage_type: concept\nreliability: medium\nsensitivity: personal\n'
            'sources: ["conversation:2026-12-01"]\ncreated: 2026-12-01\nupdated: 2026-12-01\ntags: []\n---\n\n'
            "# Unindexed draft\n\nSee [[nowhere-page]].\n",
            encoding="utf-8",
        )
        message = self._context(self._run(self._payload("wiki/LOG.md")))
        self.assertIn("lint reports errors on 1 page.", message)
        self.assertIn("Elsewhere: broken_wikilinks=1, missing_index_entries=1.", message)
        self.assertIn("leave them unless you know they are yours", message)
        self.assertIn("python3 scripts/wiki_lint.py --wiki-root wiki", message)
        for detail in ("private-subject", "Unindexed draft", "nowhere-page"):
            self.assertNotIn(detail, message)

    def test_errors_are_split_between_this_entry_and_elsewhere(self):
        head = (
            '---\ntitle: "T"\npage_type: concept\nreliability: medium\nsensitivity: personal\n'
            'sources: ["conversation:2026-12-01"]\ncreated: 2026-12-01\nupdated: 2026-12-01\ntags: []\n---\n\n'
        )
        concepts = self.project_dir / "wiki" / "concepts"
        (concepts / "mine.md").write_text(head + "# Mine\n\nSee [[nowhere]].\n", encoding="utf-8")
        (concepts / "theirs.md").write_text(head + "# Theirs\n\nSee [[mine]].\n", encoding="utf-8")
        (self.project_dir / "wiki" / "INDEX.md").write_text("# Index\n\n- [[mine]]\n- [[theirs]]\n", encoding="utf-8")
        entry = "\n## [2026-12-01] bootstrap | created\n\n## [2026-12-05] ingest | note\n\nCreated: [[mine]]\n"
        payloads = (
            {**self._payload("wiki/LOG.md"), "tool_input": {"file_path": "wiki/LOG.md", "old_string": "x", "new_string": entry}},
            {**self._payload("wiki/LOG.md", tool="Write"), "tool_input": {"file_path": "wiki/LOG.md", "content": "# Wiki Log\n" + entry}},
            self._payload(f"printf '{entry}' >> wiki/LOG.md", tool="Bash"),
        )
        for payload in payloads:
            with self.subTest(tool=payload["tool_name"]):
                message = self._context(self._run(payload))
                self.assertIn("On the pages this log entry names: broken_wikilinks=1;", message)
                self.assertNotIn("Elsewhere", message)
        (concepts / "theirs.md").write_text(head + "# Theirs\n\nSee [[mine]] and [[gone]].\n", encoding="utf-8")
        message = self._context(self._run(payloads[0]))
        self.assertIn("On the pages this log entry names: broken_wikilinks=1;", message)
        self.assertIn("Elsewhere: broken_wikilinks=1.", message)

    def test_a_lint_failure_is_reported_not_raised(self):
        (self.project_dir / "wiki.config.json").write_text("{not json", encoding="utf-8")
        message = self._context(self._run(self._payload("wiki/LOG.md")))
        self.assertIn("could not run (ConfigError)", message)
        self.assertIn("python3 scripts/wiki_lint.py", message)

    def test_configured_command_runs_the_hook(self):
        settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        group, = settings["hooks"]["PostToolUse"]
        for tool in ("Edit", "Write", "MultiEdit", "Bash"):
            self.assertRegex(tool, f"^(?:{group['matcher']})$")
        handler, = group["hooks"]
        message = self._context(self._run(self._payload("wiki/LOG.md"), command=handler["command"]))
        self.assertIn("lint passed", message)


@unittest.skipUnless(shutil.which("git"), "git not available")
class PreCommitTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.repo = Path(self.tempdir.name)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "Test User"], check=True)

        _copy_template_scripts(self.repo)
        subprocess.run(
            ["git", "-C", str(self.repo), "config", "core.hooksPath", "scripts/hooks"], check=True
        )
        os.chmod(self.repo / "scripts" / "hooks" / "pre-commit", 0o755)

    def _git(self, *args, env=None, check=False):
        full_env = _git_env(dict(os.environ))
        if env:
            full_env.update(env)
        return subprocess.run(
            ["git", "-C", str(self.repo)] + list(args),
            capture_output=True,
            text=True,
            env=full_env,
            check=check,
        )

    def _write_page(self, rel_path: str, extra_body: str = "Nothing sensitive here.") -> Path:
        path = self.repo / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "---\n"
            'title: "Test Page"\n'
            "page_type: entity\n"
            "reliability: medium\n"
            "sensitivity: personal\n"
            'sources: ["sources/x.md"]\n'
            "created: 2026-01-01\n"
            "updated: 2026-01-01\n"
            "tags: []\n"
            "---\n\n"
            "# Test Page\n\n"
            f"{extra_body}\n",
            encoding="utf-8",
        )
        return path

    def test_committing_clean_page_succeeds(self):
        self._write_page("wiki/entities/clean.md")
        self._git("add", "wiki/entities/clean.md", check=True)
        result = self._git("commit", "-m", "add clean page")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_scan_reads_the_staged_version_not_the_working_tree(self):
        token = "Bear" + "er " + "ZZtestFAKEtokenNOTreal0123456789"
        page = self._write_page("wiki/entities/shared.md")
        self._git("add", "wiki/entities/shared.md", check=True)
        self._git("commit", "-q", "-m", "base", check=True)

        # Another session's unstaged hunk holds a finding; my staged hunk is clean.
        page.write_text(page.read_text(encoding="utf-8") + "\nMy line.\n", encoding="utf-8")
        self._git("add", "wiki/entities/shared.md", check=True)
        page.write_text(page.read_text(encoding="utf-8") + f"\nTheirs: {token}\n", encoding="utf-8")
        result = self._git("commit", "-m", "mine only")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        # A staged finding blocks even after it is removed from the working tree.
        page.write_text(page.read_text(encoding="utf-8"), encoding="utf-8")
        self._git("add", "wiki/entities/shared.md", check=True)
        self._write_page("wiki/entities/shared.md")
        result = self._git("commit", "-m", "staged token")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bearer-token", result.stdout + result.stderr)
        self.assertNotIn("ZZtest", result.stdout + result.stderr)

    def test_committing_staging_area_fails(self):
        staging = self.repo / ".staging" / "draft.md"
        staging.parent.mkdir(parents=True, exist_ok=True)
        staging.write_text("draft content\n", encoding="utf-8")
        self._git("add", "-f", ".staging/draft.md", check=True)
        result = self._git("commit", "-m", "add staging")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(".staging/", result.stdout + result.stderr)

    def test_modifying_committed_raw_file_requires_override(self):
        raw = self.repo / "wiki" / "raw" / "a.md"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text("original raw content\n", encoding="utf-8")
        self._git("add", "wiki/raw/a.md", check=True)
        self._git("commit", "-m", "add raw a.md", check=True)

        raw.write_text("modified raw content\n", encoding="utf-8")
        self._git("add", "wiki/raw/a.md", check=True)

        blocked = self._git("commit", "-m", "modify raw without override")
        self.assertNotEqual(blocked.returncode, 0)

        allowed = self._git("commit", "-m", "modify raw with override", env={"WIKI_ALLOW_RAW_CHANGE": "1"})
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_inbox_is_a_drop_zone_and_the_move_into_raw_is_allowed(self):
        inbox = self.repo / "wiki" / "raw" / "inbox" / "note.md"
        inbox.parent.mkdir(parents=True, exist_ok=True)
        inbox.write_text("dropped source\n", encoding="utf-8")
        self._git("add", "wiki/raw/inbox/note.md", check=True)
        self._git("commit", "-m", "drop a source into the inbox", check=True)

        # The owner may still edit or remove an inbox file without any override.
        inbox.write_text("dropped source, corrected by the owner\n", encoding="utf-8")
        self._git("add", "wiki/raw/inbox/note.md", check=True)
        edited = self._git("commit", "-m", "fix inbox file")
        self.assertEqual(edited.returncode, 0, edited.stderr)

        # The documented ingest step (mv inbox -> raw) is a rename in git terms.
        target = self.repo / "wiki" / "raw" / "note.md"
        inbox.rename(target)
        self._git("add", "-A", "wiki/raw", check=True)
        moved = self._git("commit", "-m", "ingest: move note into raw")
        self.assertEqual(moved.returncode, 0, moved.stderr)

        # Once outside the inbox, a rename is a change to a cleared source.
        target.rename(self.repo / "wiki" / "raw" / "renamed.md")
        self._git("add", "-A", "wiki/raw", check=True)
        renamed = self._git("commit", "-m", "rename a cleared source")
        self.assertNotEqual(renamed.returncode, 0)
        self.assertIn("add-only", renamed.stdout + renamed.stderr)

    def test_a_binary_file_is_committed_without_a_text_scan(self):
        # The hook cannot extract text; ingest scanned it before raw_move.py admitted it.
        pdf = self.repo / "wiki" / "raw" / "inbox" / "scan.pdf"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(b"%PDF-1.7\x00binary")
        self._git("add", "wiki/raw/inbox/scan.pdf", check=True)
        result = self._git("commit", "-m", "drop a scan into the inbox")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_renamed_page_with_new_content_is_scanned(self):
        page = self._write_page("wiki/entities/before.md", extra_body="\n".join(f"Line {n}." for n in range(30)))
        self._git("add", "wiki/entities/before.md", check=True)
        self._git("commit", "-q", "-m", "base", check=True)

        secret = "AKIA" + "ABCDEFGH12345678"
        renamed = page.with_name("after.md")
        self._git("mv", "wiki/entities/before.md", "wiki/entities/after.md", check=True)
        renamed.write_text(renamed.read_text(encoding="utf-8") + f"aws_key: {secret}\n", encoding="utf-8")
        self._git("add", "wiki/entities/after.md", check=True)
        self.assertTrue(self._git("diff", "--cached", "--name-status").stdout.startswith("R"))
        result = self._git("commit", "-m", "rename and edit")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("wiki/entities/after.md", result.stdout + result.stderr)
        self.assertNotIn(secret, result.stdout + result.stderr)

    @unittest.skipUnless(
        (REPO_ROOT / "scripts" / "privacy_preflight.py").exists(),
        "scripts/privacy_preflight.py not present yet",
    )
    def test_committing_secret_fails_without_leaking_it(self):
        secret = "AKIA" + "ABCDEFGH12345678"
        self._write_page("wiki/entities/secret.md", extra_body=f"aws_key: {secret}")
        self._git("add", "wiki/entities/secret.md", check=True)
        result = self._git("commit", "-m", "add secret page")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(secret, result.stdout)
        self.assertNotIn(secret, result.stderr)


if __name__ == "__main__":
    unittest.main()
