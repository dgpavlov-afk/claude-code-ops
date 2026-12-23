"""Offline tests. Everything runs in temporary folders; ~/.claude is never touched."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
import permission_guard as guard  # noqa: E402
import shared_memory as shared  # noqa: E402


class Guard(unittest.TestCase):
    def decide(self, tool, **tool_input):
        return guard.decide(tool, tool_input)[0]

    def test_denies_listed_domains(self):
        for domain in guard.FINANCE_DOMAINS:
            self.assertEqual(self.decide("navigate", url=f"https://{domain}/x"), "deny", domain)

    def test_asks_before_risky_actions(self):
        self.assertEqual(self.decide("Bash", command="rm -rf build"), "ask")
        self.assertEqual(self.decide("Bash", command="git push origin main --force"), "ask")
        self.assertEqual(self.decide("mcp__mail__send_message", to="a@example.com"), "ask")
        self.assertEqual(self.decide("navigate", url="http://203.0.113.9/login"), "ask")

    def test_allows_ordinary_work(self):
        self.assertEqual(self.decide("Bash", command="git status"), "allow")
        self.assertEqual(self.decide("navigate", url="http://localhost:3000"), "allow")

    def run_hook(self, stdin):
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home, "USERPROFILE": home}
            return subprocess.run([sys.executable, str(ROOT / "hooks/permission_guard.py")],
                                  input=stdin, capture_output=True, env=env, timeout=30).stdout

    def test_hook_protocol(self):
        out = json.loads(self.run_hook(json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "git status"}}).encode()))
        self.assertEqual(out["hookSpecificOutput"]["decision"]["behavior"], "allow")

    def test_unreadable_input_never_allows(self):
        self.assertEqual(self.run_hook(b"not json"), b"")


class SharedMemory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        values = {"HOME": home, "GLOBAL": home / "memory", "PROJECTS": home / "projects",
                  "BACKUPS": home / "backups", "INDEX": home / "memory" / "MEMORY.md"}
        for name, value in values.items():
            self.addCleanup(setattr, shared, name, getattr(shared, name))
            setattr(shared, name, value)

    def project(self, name, fact):
        mem = shared.PROJECTS / name / "memory"
        mem.mkdir(parents=True)
        (mem / "fact.md").write_text(fact, encoding="utf-8")
        (mem / "MEMORY.md").write_text(f"- [{name}](fact.md)\n", encoding="utf-8")
        return mem

    def test_conflicting_facts_are_both_kept(self):
        for name in ("one", "two"):
            self.project(name, f"fact from {name}")
            self.assertEqual(shared.link_project(shared.PROJECTS / name), "new")
        self.assertEqual((shared.GLOBAL / "fact.md").read_text(), "fact from one")
        self.assertEqual((shared.GLOBAL / "fact-2.md").read_text(), "fact from two")
        self.assertIn("[two](fact-2.md)", shared.INDEX.read_text())
        self.assertEqual(len(list((shared.BACKUPS / "memory").iterdir())), 2)

    def test_linked_projects_see_each_other(self):
        for name in ("one", "two"):
            shared.link_project(shared.PROJECTS / name)
        (shared.PROJECTS / "one/memory/new.md").write_text("shared")
        self.assertEqual((shared.PROJECTS / "two/memory/new.md").read_text(), "shared")
        self.assertEqual(shared.link_project(shared.PROJECTS / "one"), "linked")

    def test_unexpected_subfolder_is_not_removed(self):
        mem = self.project("one", "x")
        (mem / "sub").mkdir()
        (mem / "sub/keep.md").write_text("keep")
        self.assertEqual(shared.link_project(shared.PROJECTS / "one"), "skipped")
        self.assertEqual((mem / "sub/keep.md").read_text(), "keep")


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hub = Path(tmp.name) / "hub"
        shutil.copytree(ROOT / "recovery/example", self.hub)
        self.passport = self.hub / "production/passports/ep01.json"
        cfg = self.hub / "production/config.json"
        data = json.loads(cfg.read_text(encoding="utf-8"))
        data["project_roots"] = [str(self.hub)]
        cfg.write_text(json.dumps(data), encoding="utf-8")

    def run_cli(self, *args, stdin=""):
        env = {**os.environ, "CHECKPOINT_HUB": str(self.hub), "PYTHONIOENCODING": "utf-8"}
        return subprocess.run([sys.executable, str(ROOT / "recovery/checkpoint.py"), *map(str, args)],
                              input=stdin, capture_output=True, text=True, env=env, timeout=30)

    def state(self):
        return json.loads((self.hub / "production/current-state.json").read_text(encoding="utf-8"))

    def test_finished_work_is_not_repeated(self):
        self.assertEqual(self.run_cli("check-existing", self.passport, "S01").returncode, 10)
        self.assertEqual(self.run_cli("check-existing", self.passport, "S02").returncode, 0)
        self.assertEqual(self.run_cli("check-existing", self.passport, "S99").returncode, 2)

    def test_verify_trusts_the_disk_not_the_record(self):
        (self.hub / "episode/shots/S01.txt").unlink()  # recorded as done, but gone
        r = self.run_cli("verify", self.passport)
        self.assertEqual(r.returncode, 4)
        self.assertIn("S01", r.stdout)
        self.assertEqual(self.run_cli("check-existing", self.passport, "S01").returncode, 0)

    def test_next_session_receives_the_checkpoint(self):
        self.assertEqual(self.run_cli("checkpoint", "--stage", "render", "--next", "Check S02 audio").returncode, 0)
        r = self.run_cli("hook", "session-start", stdin=json.dumps({"cwd": str(self.hub), "source": "resume"}))
        context = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Check S02 audio", context)

    def test_compaction_keeps_the_next_step(self):
        before = self.state()["next_step"]
        self.run_cli("hook", "pre-compact", stdin=json.dumps({"cwd": str(self.hub), "trigger": "auto"}))
        after = self.state()
        self.assertEqual(after["next_step"], before)
        self.assertEqual(after["last_checkpoint"]["event"], "pre_compact")

    def test_hook_is_silent_in_other_folders(self):
        r = self.run_cli("hook", "session-start", stdin=json.dumps({"cwd": tempfile.gettempdir()}))
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_example_is_valid(self):
        r = self.run_cli("validate")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
