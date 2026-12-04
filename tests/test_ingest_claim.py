from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import ingest_claim  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "ingest_claim.py"
SKILL = REPO_ROOT / ".claude" / "skills" / "wiki-ingest-meetings" / "SKILL.md"


class IngestClaimCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.claims = root / "claims"
        self.wiki = root / "wiki"
        (self.wiki / "raw" / "inbox").mkdir(parents=True)
        (self.wiki / "sources").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, command, owner, *ids, extra=()):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--format",
                "json",
                "--claims-dir",
                str(self.claims),
                "--wiki-root",
                str(self.wiki),
                command,
                "--owner",
                owner,
                *extra,
                *ids,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        statuses = {}
        if result.stdout.strip().startswith("{") and "results" in result.stdout:
            statuses = {item["recording_id"]: item for item in json.loads(result.stdout)["results"]}
        return result.returncode, statuses

    def age_claim(self, recording_id, minutes):
        path = self.claims / f"{recording_id}.json"
        claim = json.loads(path.read_text())
        moment = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        claim["heartbeat_at"] = moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        path.write_text(json.dumps(claim))

    def test_second_run_is_refused_and_batch_narrows(self):
        code, first = self.run_cli("claim", "run-a", "rec-7f3a9c21")
        self.assertEqual(code, 0)
        self.assertEqual(first["rec-7f3a9c21"]["status"], "claimed")

        code, second = self.run_cli("claim", "run-b", "rec-7f3a9c21", "rec-2b8e4d10")
        self.assertEqual(code, 3)
        self.assertEqual(second["rec-7f3a9c21"]["status"], "held")
        self.assertEqual(second["rec-7f3a9c21"]["owner"], "run-a")
        self.assertEqual(second["rec-2b8e4d10"]["status"], "claimed")

    def test_same_owner_renews(self):
        self.run_cli("claim", "run-a", "rec-7f3a9c21")
        code, again = self.run_cli("claim", "run-a", "rec-7f3a9c21")
        self.assertEqual(code, 0)
        self.assertEqual(again["rec-7f3a9c21"]["status"], "renewed")

    def test_recording_already_in_wiki_is_refused_even_untracked(self):
        (self.wiki / "raw" / "2026-10-21-x.txt").write_text(
            "source: recorder transcript (id rec-7f3a9c21)\n"
        )
        code, result = self.run_cli("claim", "run-b", "rec-7f3a9c21")
        self.assertEqual(code, 3)
        self.assertEqual(result["rec-7f3a9c21"]["status"], "written")
        self.assertFalse((self.claims / "rec-7f3a9c21.json").exists())

    def test_source_page_and_inbox_are_scanned(self):
        (self.wiki / "sources" / "page.md").write_text("(recording id `rec-7f3a9c21`)\n")
        (self.wiki / "raw" / "inbox" / "drop.txt").write_text("id rec-2b8e4d10\n")
        code, result = self.run_cli("claim", "run-a", "rec-7f3a9c21", "rec-2b8e4d10")
        self.assertEqual(code, 3)
        self.assertEqual(result["rec-7f3a9c21"]["status"], "written")
        self.assertEqual(result["rec-2b8e4d10"]["status"], "written")

    def test_stale_claim_is_taken_and_old_owner_loses_check(self):
        self.run_cli("claim", "run-a", "rec-7f3a9c21")
        self.age_claim("rec-7f3a9c21", 181)
        code, taken = self.run_cli("claim", "run-b", "rec-7f3a9c21")
        self.assertEqual(code, 0)
        self.assertEqual(taken["rec-7f3a9c21"]["status"], "taken-stale")
        self.assertEqual(taken["rec-7f3a9c21"]["previous_owner"], "run-a")

        code, check = self.run_cli("check", "run-a", "rec-7f3a9c21")
        self.assertEqual(code, 3)
        self.assertEqual(check["rec-7f3a9c21"]["status"], "lost")

    def test_fresh_claim_needs_explicit_take_over(self):
        self.run_cli("claim", "run-a", "rec-7f3a9c21")
        self.age_claim("rec-7f3a9c21", 60)
        code, _ = self.run_cli("claim", "run-b", "rec-7f3a9c21")
        self.assertEqual(code, 3)
        code, taken = self.run_cli("claim", "run-b", "rec-7f3a9c21", extra=("--take-over",))
        self.assertEqual(code, 0)
        self.assertEqual(taken["rec-7f3a9c21"]["status"], "taken-over")

    def test_take_over_never_overrides_written(self):
        (self.wiki / "sources" / "page.md").write_text("recording id `rec-7f3a9c21`\n")
        code, result = self.run_cli("claim", "run-b", "rec-7f3a9c21", extra=("--take-over",))
        self.assertEqual(code, 3)
        self.assertEqual(result["rec-7f3a9c21"]["status"], "written")

    def test_any_call_is_a_heartbeat_for_all_owner_claims(self):
        self.run_cli("claim", "run-a", "rec-7f3a9c21", "rec-2b8e4d10")
        self.age_claim("rec-2b8e4d10", 170)
        self.run_cli("check", "run-a", "rec-7f3a9c21")
        code, _ = self.run_cli("claim", "run-b", "rec-2b8e4d10", extra=("--ttl-minutes", "30"))
        self.assertEqual(code, 3)

    def test_check_detects_a_write_by_a_run_that_never_claimed(self):
        self.run_cli("claim", "run-a", "rec-7f3a9c21")
        code, ok = self.run_cli("check", "run-a", "rec-7f3a9c21")
        self.assertEqual((code, ok["rec-7f3a9c21"]["status"]), (0, "ok"))

        foreign = self.wiki / "sources" / "duplicate.md"
        foreign.write_text("recording id `rec-7f3a9c21`\n")
        code, result = self.run_cli("check", "run-a", "rec-7f3a9c21")
        self.assertEqual(code, 3)
        self.assertEqual(result["rec-7f3a9c21"]["status"], "written")
        self.assertEqual(result["rec-7f3a9c21"]["paths"], [str(foreign)])

    def test_check_ignores_files_this_run_placed(self):
        self.run_cli("claim", "run-a", "rec-7f3a9c21")
        own = self.wiki / "raw" / "mine.txt"
        own.write_text("id rec-7f3a9c21\n")
        code, result = self.run_cli("check", "run-a", "rec-7f3a9c21", extra=("--own", str(own)))
        self.assertEqual((code, result["rec-7f3a9c21"]["status"]), (0, "ok"))

    def test_release_only_drops_own_claim(self):
        self.run_cli("claim", "run-a", "rec-7f3a9c21")
        code, result = self.run_cli("release", "run-b", "rec-7f3a9c21")
        self.assertEqual(code, 0)
        self.assertEqual(result["rec-7f3a9c21"]["status"], "not-held")
        self.assertTrue((self.claims / "rec-7f3a9c21.json").exists())

        code, result = self.run_cli("release", "run-a", "rec-7f3a9c21")
        self.assertEqual((code, result["rec-7f3a9c21"]["status"]), (0, "released"))
        self.assertFalse((self.claims / "rec-7f3a9c21.json").exists())

    def test_corrupt_claim_is_held_until_stale(self):
        self.claims.mkdir()
        (self.claims / "rec-7f3a9c21.json").write_text("not json")
        code, result = self.run_cli("claim", "run-b", "rec-7f3a9c21")
        self.assertEqual(code, 3)
        self.assertEqual(result["rec-7f3a9c21"]["status"], "held")

    def test_invalid_recording_id_is_an_error(self):
        code, _ = self.run_cli("claim", "run-a", "../escape")
        self.assertEqual(code, 1)
        self.assertFalse(self.claims.exists())

    def test_wiki_root_comes_from_config_by_default(self):
        self.assertEqual(ingest_claim.wiki_root_name(REPO_ROOT), "wiki")

    def test_text_output(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--claims-dir", str(self.claims), "--wiki-root", str(self.wiki),
             "claim", "--owner", "run-a", "rec-7f3a9c21"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("- rec-7f3a9c21: claimed", result.stdout)


class MeetingsSkillContractTest(unittest.TestCase):
    def test_claim_before_fetch_check_before_write_release_after_marking(self):
        skill = SKILL.read_text(encoding="utf-8")
        claim = skill.index(" claim --owner <run-token>")
        fetch = skill.index("### 3. Retrieve and stage the full transcript")
        check = skill.index(" check --owner <run-token>")
        handoff_write = skill.index("### 4. Hand each transcript to `wiki-ingest`")
        marking = skill.index("### 5. Mark as done in the recorder")
        release = skill.index(" release --owner <run-token>")
        self.assertLess(claim, fetch)
        self.assertLess(handoff_write, check)
        self.assertLess(check, marking)
        self.assertLess(marking, release)


if __name__ == "__main__":
    unittest.main()
