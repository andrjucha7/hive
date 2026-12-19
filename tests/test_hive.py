"""Tests for bin/hive. Run: python3 -m unittest discover -s tests -v

Each test gets a throwaway git repo with a bare "origin" and its own HIVE_HOME,
so nothing touches real state, Herdr sessions or GitHub. `hc` and `quota-axi`
are replaced by stubs on PATH.
"""
import json
import socket
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

HIVE = Path(__file__).resolve().parent.parent / "bin" / "hive"


def sh(cmd, cwd, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, shell=isinstance(cmd, str))


class HiveCase(unittest.TestCase):
    TOML = textwrap.dedent("""
        [project]
        name = "demo"
        repo = "me/demo"
        cap = 1
        [commands]
        test = "test ! -e RED"
        test_timeout = 60
        [gate]
        max_red_stops = 2
        [review]
        high_risk = ["db/*"]
        [lanes.contracts]
        serial = true
        [[never]]
        pattern = 'secret\\.yaml'
        reason = "no secrets"
    """)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()  # macOS: /var is a link to /private/var
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.origin = self.tmp / "origin.git"
        self.main = self.tmp / "demo"
        self.home = self.tmp / "hivehome"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.hc_log = self.tmp / "hc.log"
        # stub hc: logs its argv; `ls`/`get` report no live terminals; `run` returns t99
        (self.bin / "hc").write_text(textwrap.dedent(f"""\
            #!/bin/sh
            echo "$@" >> {self.hc_log}
            case "$1" in
              ls) echo '{{"terminals":[]}}' ;;
              get) exit 1 ;;
              run) echo '{{"address":"t99"}}' ;;
            esac
        """))
        (self.bin / "quota-axi").write_text("#!/bin/sh\nexit 1\n")
        # stub gh: no PR yet, `pr create` opens #9, CI has no runs (never the real GitHub)
        (self.bin / "gh").write_text('#!/bin/sh\ncase "$1 $2" in\n  "pr create") echo https://github.com/me/demo/pull/9 ;;\n'
                                    '  "pr view") exit 1 ;;\n  "run list") echo "[]" ;;\nesac\n')
        for f in self.bin.iterdir():
            f.chmod(0o755)
        g = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        self.env = dict(os.environ, HIVE_HOME=str(self.home), PATH=f"{self.bin}:{os.environ['PATH']}", **g)
        for k in ("HIVE_SLICE", "HIVE_ROLE", "HIVE_MAIN", "HIVE_PROJECT", "HC_TERMINAL_ID"):
            self.env.pop(k, None)
        sh(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], self.tmp)
        sh(["git", "init", "-q", "-b", "main", str(self.main)], self.tmp)
        (self.main / ".hive.toml").write_text(self.TOML)
        (self.main / "README").write_text("x\n")
        sh("git add .hive.toml README && git commit -qm init && git remote add origin "
           f"{self.origin} && git push -q origin main", self.main, self.env)

    def hive(self, *args, env=None, stdin=None, cwd=None, exe=HIVE):
        e = dict(self.env, **(env or {}))
        return subprocess.run([str(exe), *args], cwd=cwd or self.main, env=e, text=True,
                              capture_output=True, input="" if stdin is None else stdin)  # never wait on stdin

    def slice_wt(self, sid, *kv):
        """A slice with a worktree and one commit, and a `gh` stub: `hive done` tests, pushes and opens the PR."""
        wt = self.tmp / f"wt-{sid}"
        sh(["git", "worktree", "add", "-q", "-b", f"hive/{sid}", str(wt), "origin/main"], self.main, self.env)
        (wt / f"{sid}.txt").write_text(sid)
        sh(["git", "add", f"{sid}.txt"], wt, self.env)
        sh(["git", "commit", "-q", "--allow-empty-message", "-m", ""], wt, self.env)
        if not (self.bin / "gh").exists():
            (self.bin / "gh").write_text('#!/bin/sh\ncase "$1 $2" in\n  "pr create") echo https://github.com/me/demo/pull/9 ;;\n'
                                        '  "pr view") exit 1 ;;\nesac\n')
            (self.bin / "gh").chmod(0o755)
        self.hive("set", sid, f"worktree={wt}", f"branch=hive/{sid}", "base=main", *kv)
        return wt

    def state(self, sid):
        return json.loads((self.home / "state/demo/slices" / sid / "state.json").read_text())


class PreToolHook(HiveCase):
    def check(self, command, slice_branch="hive/s1", role="worker"):
        env = {"HIVE_MAIN": str(self.main), "HIVE_ROLE": role}
        if slice_branch:
            self.hive("set", "s1", f"branch={slice_branch}")
            env["HIVE_SLICE"] = "s1"
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        return self.hive("hook", "pretool", env=env, stdin=payload)

    def test_blocks_the_founders_jobs_and_house_rules(self):
        for cmd in ["gh pr merge 12 --squash", "gh-axi pr merge 3", "gh repo edit --visibility public",
                    "gh api -X PATCH repos/me/demo -f allow_auto_merge=true", "gh api repos/me/demo/rulesets -F x=1",
                    "gh secret set X", "git stash", "pkill -f node", "killall make",
                    "chromium --no-sandbox", "git add -A", "git add .", "git commit -am wip",
                    "npx prettier --write .", "git merge origin/main", "cat ~/secret.yaml"]:
            with self.subTest(cmd=cmd):
                r = self.check(cmd)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("hive blocked", r.stderr)

    def test_allows_normal_work(self):
        for cmd in ["git status && make check", "gh pr view 3 --json state", "gh api repos/me/demo/pulls",
                    "git stash push -m keep", "git add src/a.go src/b.go", "kill 1234", "git merge-base origin/main HEAD",
                    "git rebase origin/main", "gh pr create --base main --title x --body y"]:
            with self.subTest(cmd=cmd):
                r = self.check(cmd)
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_push_only_own_branch(self):
        ok = ["git push -u origin hive/s1", "git push origin hive/s1:hive/s1",
              "git push --force-with-lease origin hive/s1", "git push origin refs/heads/hive/s1"]
        bad = ["git push origin main", "git push origin hive/s2", "git push --force origin hive/s1",
               "git push -f origin hive/s1", "git push origin +hive/s1", "git push origin :hive/s1",
               "git push --delete origin hive/s1", "git push --all", "git push --tags", "git push origin HEAD:main"]
        for cmd in ok:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.check(cmd).returncode, 0)
        for cmd in bad:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.check(cmd).returncode, 2)

    def test_push_head_resolves_the_current_branch(self):
        # the main checkout is on main, so HEAD means main: blocked
        self.assertEqual(self.check("git push -u origin HEAD").returncode, 2)
        sh("git switch -qc hive/s1", self.main)
        self.assertEqual(self.check("git push -u origin HEAD").returncode, 0)

    def test_queen_never_pushes(self):
        self.assertEqual(self.check("git push origin hive/s1", slice_branch=None, role="queen").returncode, 2)

    def test_other_tools_pass(self):
        payload = json.dumps({"tool_name": "Edit", "tool_input": {}})
        self.assertEqual(self.hive("hook", "pretool", stdin=payload).returncode, 0)


class StopHook(HiveCase):
    def setUp(self):
        super().setUp()
        self.wt = self.tmp / "wt"
        sh(["git", "worktree", "add", "-q", "-b", "hive/s1", str(self.wt), "origin/main"], self.main, self.env)
        self.hive("set", "s1", f"worktree={self.wt}", "branch=hive/s1", "base=main", "role=worker", "status=building")
        self.envs = {"HIVE_MAIN": str(self.main), "HIVE_SLICE": "s1", "HIVE_ROLE": "worker"}

    def stop(self):
        return self.hive("hook", "stop", env=self.envs, stdin=json.dumps({"stop_hook_active": False}), cwd=self.wt)

    def test_nothing_built_lets_it_stop(self):
        self.assertEqual(self.stop().returncode, 0)
        self.assertNotIn("last_test", self.state("s1"))

    def test_red_blocks_then_green_passes_and_is_cached(self):
        (self.wt / "RED").write_text("x")
        r = self.stop()
        self.assertEqual(r.returncode, 2)
        self.assertIn("is red", r.stderr)
        (self.wt / "RED").unlink()
        (self.wt / "feature.txt").write_text("done")
        self.assertEqual(self.stop().returncode, 0)
        self.assertTrue(self.state("s1")["last_test"].startswith("pass"))
        fp = self.state("s1")["green_fp"]
        self.assertEqual(self.stop().returncode, 0)
        self.assertEqual(self.state("s1")["green_fp"], fp)

    def test_gives_up_after_the_limit(self):
        (self.wt / "RED").write_text("x")
        self.assertEqual(self.stop().returncode, 2)
        self.assertEqual(self.stop().returncode, 0)
        self.assertEqual(self.state("s1")["status"], "red")

    def test_open_question_lets_it_stop(self):
        (self.wt / "RED").write_text("x")
        self.hive("ask", "which colour?", env=self.envs)
        self.assertEqual(self.stop().returncode, 0)

    def test_queen_is_never_gated(self):
        r = self.hive("hook", "stop", env={"HIVE_MAIN": str(self.main), "HIVE_ROLE": "queen"}, stdin="{}")
        self.assertEqual(r.returncode, 0)


class SliceFlow(HiveCase):
    def test_ask_answer_done_report(self):
        env = {"HIVE_MAIN": str(self.main), "HIVE_SLICE": "s1", "HIVE_ROLE": "worker"}
        self.slice_wt("s1", "role=worker", "status=building", "terminal=t5")
        r = self.hive("ask", "Q: use A or B? I recommend A", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state("s1")["question"], "Q: use A or B? I recommend A")
        self.assertIn("OPEN QUESTION: ", self.hive("report", "s1").stdout)
        self.assertIn("question.md", self.hive("report", "s1").stdout)
        r = self.hive("answer", "s1", "A")
        self.assertIn("answer saved", r.stdout)  # stub hc: t5 is not live
        self.assertNotIn("question", self.state("s1"))
        self.assertIn("**Answer", (self.home / "state/demo/slices/s1/answers.md").read_text())
        summ = self.tmp / "summary.md"
        summ.write_text("## What you can do now\nx\n")
        r = self.hive("done", "--summary", str(summ), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.state("s1")["status"], self.state("s1")["pr"]), ("built", 9))

    def test_guard_done_records_pr_and_report(self):
        env = {"HIVE_MAIN": str(self.main), "HIVE_SLICE": "s1", "HIVE_ROLE": "guard"}
        self.slice_wt("s1", "role=guard", "status=reviewing")
        rep = self.tmp / "rep.md"
        rep.write_text("Fixed: 2. Deferred: 1.")
        self.assertNotEqual(self.hive("done", env=env).returncode, 0)  # needs --report
        r = self.hive("done", "--summary", str(rep), "--report", str(rep), "--pr", "https://github.com/me/demo/pull/42", env=env)
        self.assertNotEqual(r.returncode, 0)  # needs --open-hm
        self.assertIn("--open-hm", r.stderr)
        r = self.hive("done", "--summary", str(rep), "--report", str(rep), "--pr", "https://github.com/me/demo/pull/42",
                      "--open-hm", "0", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        st = self.state("s1")
        self.assertEqual((st["status"], st["pr"], st["open_hm"]), ("pr-open", 42, 0))

    def test_spawn_queues_on_dependency_and_lane(self):
        brief = self.tmp / "brief.md"
        brief.write_text("build s2")
        r = self.hive("spawn", "s2", "--task-file", str(brief), "--after", "s1")
        self.assertEqual(r.returncode, 75)
        self.assertEqual(self.state("s2")["status"], "queued")
        self.hive("set", "c1", "lane=contracts", "status=building")
        r = self.hive("spawn", "c2", "--task", "migration 0009", "--lane", "contracts")
        self.assertEqual(r.returncode, 75)
        self.assertIn("lane contracts is busy", r.stdout)

    def test_spawn_needs_a_brief(self):
        r = self.hive("spawn", "s3")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no brief", r.stderr)

    def test_spawn_creates_worktree_settings_and_terminal(self):
        r = self.hive("spawn", "s4", "--task", "do s4")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        wt = Path(out["worktree"])
        self.assertEqual(sh("git branch --show-current", wt).stdout.strip(), "hive/s4")
        settings = json.loads((wt / ".claude/settings.local.json").read_text())
        self.assertIn("Stop", settings["hooks"])
        self.assertEqual(sh("git status --porcelain", wt).stdout.strip(), "")  # settings file is excluded
        self.assertEqual(self.state("s4")["terminal"], "t99")
        log = self.hc_log.read_text()
        self.assertIn("--outlive-parent", log)
        self.assertIn("HIVE_SLICE=s4", log)
        # cap is 1, but the stub reports no live terminals, so a second spawn is not capped;
        # cleanup refuses an unmerged slice
        self.assertNotEqual(self.hive("cleanup", "s4").returncode, 0)
        self.assertEqual(self.hive("cleanup", "s4", "--force").returncode, 0)
        self.assertFalse(wt.exists())

    def test_status_lists_slices(self):
        self.hive("set", "s1", "status=planned", "after=s0")
        r = self.hive("status")
        self.assertIn("s1", r.stdout)
        self.assertIn("planned", r.stdout)
        data = json.loads(self.hive("status", "--json").stdout)
        self.assertEqual(data["slices"][0]["after"], "s0")


class FounderReport(HiveCase):
    def env_for(self, role):
        return {"HIVE_MAIN": str(self.main), "HIVE_SLICE": "s1", "HIVE_ROLE": role}

    def test_worker_done_needs_a_summary_for_the_founder(self):
        self.slice_wt("s1", "role=worker", "status=building")
        r = self.hive("done", env=self.env_for("worker"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--summary", r.stderr)
        summ = self.tmp / "summary.md"
        summ.write_text("## What you can do now\nAdd a note.\n")
        r = self.hive("done", "--summary", str(summ), env=self.env_for("worker"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Add a note.", (self.home / "state/demo/slices/s1/summary.md").read_text())
        # a red stop needs no summary
        self.hive("set", "s2", "role=worker", "status=building")
        e = dict(self.env_for("worker"), HIVE_SLICE="s2")
        self.assertEqual(self.hive("done", "--red", env=e).returncode, 0)

    def test_guard_done_needs_summary_and_full_report(self):
        self.slice_wt("s1", "role=guard", "status=reviewing")
        rep, summ = self.tmp / "rep.md", self.tmp / "sum.md"
        rep.write_text("FULL REVIEW BODY")
        summ.write_text("## Try it\n1. Open the page.\n")
        r = self.hive("done", "--report", str(rep), "--pr", "7", env=self.env_for("guard"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--summary", r.stderr)
        r = self.hive("done", "--summary", str(summ), "--report", str(rep), "--pr", "7", "--open-hm", "1",
                      env=self.env_for("guard"))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.hive("report", "s1").stdout
        self.assertIn("1. Open the page.", out)       # the short report is shown
        self.assertNotIn("FULL REVIEW BODY", out)     # the full one stays in the PR
        self.assertIn("report.md", out)

    def test_sessions_get_the_writing_rules(self):
        r = self.hive("spawn", "s4", "--task", "do s4")
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self.hc_log.read_text()
        prompt = Path(log.split("--append-system-prompt-file ")[1].split()[0])
        text = prompt.read_text()
        self.assertIn("You are a hive worker", text)
        self.assertIn("Writing for the founder", text)


class Preview(HiveCase):
    TOML = HiveCase.TOML + textwrap.dedent("""
        [ports]
        env = "PORT"
        min = 20000
        max = 20300
        step = 100
        [preview]
        start = 'echo "$PORT $HIVE_PREVIEW_URL $NAME" > "$HIVE_PREVIEW_OUT"'
        stop = 'echo stopped > "$HIVE_PREVIEW_OUT"'
        idle_hours = 48
        env = { NAME = "pv-{slot}-{slice}" }
        [[preview.slots]]
        name = "p1"
        url = "https://p1.example.test"
        port = 20100
        [[preview.slots]]
        name = "p2"
        url = "https://p2.example.test"
        port = 20200
    """)

    def mk(self, sid):
        wt = self.tmp / f"wt-{sid}"
        sh(["git", "worktree", "add", "-q", "-b", f"hive/{sid}", str(wt), "origin/main"], self.main, self.env)
        self.hive("set", sid, f"worktree={wt}", f"branch=hive/{sid}", "base=main", "status=reviewing")
        return wt

    def start(self, sid):
        out = self.tmp / f"{sid}.out"
        return self.hive("preview", "start", sid, env={"HIVE_PREVIEW_OUT": str(out)}), out

    def test_slots_start_queue_and_stop(self):
        for s in ("a", "b", "c"):
            self.mk(s)
        r, out = self.start("a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(out.read_text().split(), ["20100", "https://p1.example.test", "pv-p1-a"])
        self.assertEqual(self.state("a")["preview"]["url"], "https://p1.example.test")
        r, out = self.start("a")  # a restart keeps the slot
        self.assertIn("p1", out.read_text())
        r, out = self.start("b")
        self.assertIn("https://p2.example.test", out.read_text())
        r, _ = self.start("c")
        self.assertEqual(r.returncode, 75)  # no free slot
        self.assertIn("p1.example.test", self.hive("report", "a").stdout)
        r = self.hive("preview", "stop", "a", env={"HIVE_PREVIEW_OUT": str(self.tmp / "a.out")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.tmp / "a.out").read_text().strip(), "stopped")
        self.assertNotIn("preview", self.state("a"))
        r, out = self.start("c")
        self.assertIn("https://p1.example.test", out.read_text())

    def test_guard_starts_its_own_slice_without_an_argument(self):
        self.mk("a")
        out = self.tmp / "a.out"
        r = self.hive("preview", "start", env={"HIVE_SLICE": "a", "HIVE_PREVIEW_OUT": str(out)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("p1", out.read_text())

    def test_idle_previews_stop_in_the_watcher(self):
        self.mk("a")
        self.start("a")
        st = self.state("a")
        st["preview"]["touched_at"] = "2020-01-01T00:00:00Z"
        (self.home / "state/demo/slices/a/state.json").write_text(json.dumps(st))
        r = self.hive("watch", "--once", env={"HIVE_PREVIEW_OUT": str(self.tmp / "a.out")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("preview", self.state("a"))
        self.assertIn("idle", r.stdout)

    def test_cleanup_stops_the_preview(self):
        self.mk("a")
        self.start("a")
        r = self.hive("cleanup", "a", "--force", env={"HIVE_PREVIEW_OUT": str(self.tmp / "a.out")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.tmp / "a.out").read_text().strip(), "stopped")

    def test_slice_ports_avoid_preview_slots(self):
        for i in range(2):
            r = self.hive("spawn", f"w{i}", "--task", "x", "--force")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn(self.state(f"w{i}")["port"], (20100, 20200))


class Screens(HiveCase):
    def test_screens_go_to_their_own_branch(self):
        env = {"HIVE_MAIN": str(self.main), "HIVE_SLICE": "s1", "HIVE_ROLE": "guard"}
        self.hive("set", "s1", "role=guard", "status=reviewing")
        a, b = self.tmp / "step-1.png", self.tmp / "step-2.png"
        a.write_bytes(b"\x89PNG one")
        b.write_bytes(b"\x89PNG two")
        r = self.hive("screens", str(a), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("![step-1](https://github.com/me/demo/blob/hive-screens/s1/step-1.png?raw=true)", r.stdout)
        r = self.hive("screens", str(b), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        files = sh(["git", "ls-tree", "-r", "--name-only", "hive-screens"], self.origin).stdout.split()
        self.assertEqual(files, ["s1/step-1.png", "s1/step-2.png"])
        self.assertEqual(sh("git branch --show-current", self.main).stdout.strip(), "main")
        self.assertEqual(sh("git status --porcelain", self.main).stdout.strip(), "")


class BugLoop(HiveCase):
    def test_bug_goes_back_to_a_worker(self):
        self.hive("set", "s1", "role=guard", "status=pr-open", "pr=7")
        (self.home / "state/demo/slices/s1/brief.md").write_text("brief")
        r = self.hive("bug", "s1", "the save button does nothing")
        self.assertEqual(r.returncode, 0, r.stderr)
        bugs = (self.home / "state/demo/slices/s1/bugs.md").read_text()
        self.assertIn("the save button does nothing", bugs)
        st = self.state("s1")
        self.assertEqual((st["role"], st["status"]), ("worker", "building"))
        self.assertIn("bugs.md", self.hc_log.read_text())


class QueenRecovery(HiveCase):
    """A queen resumed without hive (plain `claude -r`) must not lose hive's messages silently."""

    WORKER = {"HIVE_SLICE": "s1", "HIVE_ROLE": "worker"}

    def worker_asks(self):
        self.hive("set", "s1", "role=worker", "status=building", "branch=hive/s1", "base=main", "terminal=t5")
        return self.hive("ask", "Q: A or B?", env=dict(self.WORKER, HIVE_MAIN=str(self.main)))

    def inbox(self):
        f = self.home / "state/demo/queen-inbox.md"
        return f.read_text() if f.exists() else ""

    def test_message_to_a_gone_queen_is_kept_and_warned_about(self):
        r = self.worker_asks()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("WARNING", r.stderr)
        self.assertIn("hive queen --here", r.stderr)
        self.assertIn("hive inbox", r.stdout)
        self.assertIn("[hive] question from s1 → ", self.inbox())
        self.assertIn("slices/s1/question.md", self.inbox())
        self.assertNotIn("A or B", self.inbox())  # the full text stays in the file

    def test_status_flags_the_gone_queen_and_inbox_empties_after_reading(self):
        self.worker_asks()
        out = self.hive("status").stdout
        self.assertIn("(GONE)", out)
        self.assertIn("1 missed message", out)
        self.assertIn("question from s1", self.hive("inbox").stdout)
        self.assertIn("no missed messages", self.hive("inbox").stdout)

    def test_queen_here_registers_this_terminal_without_starting_claude(self):
        self.worker_asks()
        r = self.hive("queen", "--here", env={"HC_TERMINAL_ID": "t7"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads((self.home / "state/demo/queen.json").read_text())["terminal"], "t7")
        self.assertIn("label t7 hive.project=demo hive.role=queen", self.hc_log.read_text())
        self.assertIn("safety hook is off", r.stdout)
        self.assertIn("1 missed message", r.stdout)

    def test_help_flag_prints_usage_and_sends_nothing(self):
        self.hive("set", "s1", "role=guard", "status=reviewing", "branch=hive/s1", "base=main", "terminal=t5")
        for flag in ("--help", "-h"):
            r = self.hive("ask", flag, env=dict(self.WORKER, HIVE_MAIN=str(self.main)))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('hive ask "<question>"', r.stdout)
        self.assertFalse((self.home / "state/demo/slices/s1/question.md").exists())
        self.assertEqual(self.inbox(), "")

    def test_live_queen_gets_the_message_directly(self):
        (self.home / "state/demo").mkdir(parents=True, exist_ok=True)
        (self.home / "state/demo/queen.json").write_text('{"terminal": "t7"}')
        (self.bin / "hc").write_text(textwrap.dedent(f"""\
            #!/bin/sh
            echo "$@" >> {self.hc_log}
            case "$1" in
              ls) echo '{{"terminals":[{{"address":"t7"}}]}}' ;;
              get) [ "$2" = t7 ] && echo '{{"state":"live"}}' || exit 1 ;;
            esac
        """))
        r = self.worker_asks()
        self.assertNotIn("WARNING", r.stderr)
        self.assertIn("send t7 [hive] question from s1", self.hc_log.read_text())
        self.assertEqual(self.inbox(), "")
        self.assertNotIn("GONE", self.hive("status").stdout)

    def test_dash_r_starts_the_queen_with_the_flag(self):
        argv = self.tmp / "claude.argv"
        (self.bin / "claude").write_text(f'#!/bin/sh\necho "$@" > {argv}\n')
        (self.bin / "claude").chmod(0o755)
        r = self.hive("-r", env={"HC_TERMINAL_ID": "t7"})
        self.assertEqual(r.returncode, 0, r.stderr)
        got = argv.read_text()
        self.assertIn("--append-system-prompt-file", got)
        self.assertTrue(got.rstrip().endswith("-r"), got)


class MachineConfig(HiveCase):
    def test_machine_file_overrides_the_repo_config(self):
        mf = self.home / "projects" / "demo.toml"
        mf.parent.mkdir(parents=True)
        mf.write_text(textwrap.dedent("""
            [project]
            cap = 2
            [preview]
            start = "true"
            [[preview.slots]]
            name = "local"
            url = "http://localhost:21000"
            port = 21000
        """))
        r = self.hive("config")
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = json.loads(r.stdout)
        self.assertEqual(cfg["config"]["project"]["cap"], 2)               # machine wins
        self.assertEqual(cfg["config"]["project"]["repo"], "me/demo")      # repo kept
        self.assertEqual(cfg["config"]["preview"]["slots"][0]["url"], "http://localhost:21000")
        self.assertEqual(cfg["files"], [str(self.main / ".hive.toml"), str(mf)])

    def test_without_a_machine_file_only_the_repo_counts(self):
        cfg = json.loads(self.hive("config").stdout)
        self.assertEqual(cfg["config"]["project"]["cap"], 1)
        self.assertEqual(cfg["files"], [str(self.main / ".hive.toml")])

    def probe(self, offsets_line):
        with socket.socket() as a:
            a.bind(("127.0.0.1", 0)); port = a.getsockname()[1]
        mf = self.home / "projects" / "demo.toml"
        mf.parent.mkdir(parents=True, exist_ok=True)
        mf.write_text(f"[ports]\nenv = 'PORT'\nmin = {port}\nmax = {port}\nstep = 100\n{offsets_line}\n")
        busy = socket.socket(); self.addCleanup(busy.close)
        busy.bind(("127.0.0.1", port + 1)); busy.listen()
        return self.hive("spawn", "p1", "--task", "do p1")

    def test_by_default_only_the_base_port_is_probed(self):
        r = self.probe("")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_probe_offsets_skip_a_base_with_a_busy_neighbour(self):
        r = self.probe("probe_offsets = [0, 1]")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no free port base", r.stderr)


class Install(unittest.TestCase):
    def test_install_links_the_command_and_the_skill(self):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        root = HIVE.parent.parent
        r = subprocess.run([str(root / "install.sh")], env=dict(os.environ, HOME=str(home)),
                           text=True, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((home / ".local/bin/hive").resolve(), HIVE.resolve())
        skill = home / ".claude/skills/hive"
        self.assertEqual(skill.resolve(), (root / "skill").resolve())
        self.assertTrue((skill / "SKILL.md").read_text().startswith("---\nname: hive\n"))


class AgentChoice(HiveCase):
    """[agents.<role>] picks Claude Code or Pi per role; Pi falls back to Claude when not signed in."""

    def use_pi(self, ready=True, role="guard"):
        self.skills = self.tmp / "skills"
        (self.skills / "rev").mkdir(parents=True)
        mf = self.home / "projects" / "demo.toml"
        mf.parent.mkdir(parents=True, exist_ok=True)
        mf.write_text(textwrap.dedent(f"""
            secret_paths = [".env", "keys/*.pem"]
            [agents.{role}]
            cmd = "pi"
            model = "google-ai-ultra/gemini-4-carbon"
            skills = ["{self.skills}"]
        """))
        (self.bin / "pi").write_text("#!/bin/sh\n" + ("echo ready\nexit 0\n" if ready else "echo not_ready\nexit 1\n"))
        (self.bin / "pi").chmod(0o755)

    def low_quota(self):
        out = json.dumps({"providers": [{"provider": "claude", "quotaSemantics": {"effectiveAvailability": [
            {"scope": "all_models", "effectivePercentRemaining": 3}]}}]})
        (self.bin / "quota-axi").write_text(f"#!/bin/sh\necho '{out}'\n")

    def run_line(self):
        return [l for l in self.hc_log.read_text().splitlines() if l.startswith("run ")][-1]

    def test_guard_runs_in_pi_with_hives_rules_and_skills(self):
        self.use_pi()
        r = self.hive("spawn", "s1", "--role", "guard")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["agent"], "pi")
        line = self.run_line()
        self.assertIn("exec pi --append-system-prompt", line)
        self.assertIn("hive-guard.ts", line)
        self.assertIn("--model google-ai-ultra/gemini-4-carbon", line)
        self.assertIn(f"--skill {self.skills}", line)
        self.assertIn("/skill:rev", line)
        self.assertIn("HIVE_BIN=", line)
        self.assertNotIn("exec claude", line)
        self.assertEqual(self.state("s1")["agent"], "pi")
        self.assertIn("## Running in Pi", (self.home / "state/demo/prompts/guard.md").read_text())

    def test_worker_stays_on_claude(self):
        self.use_pi()
        r = self.hive("spawn", "s2", "--task", "do s2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("exec claude --permission-mode auto", self.run_line())
        self.assertEqual(self.state("s2")["agent"], "claude")
        self.assertNotIn("## Running in Pi", (self.home / "state/demo/prompts/worker.md").read_text())

    def test_pi_not_signed_in_holds_the_guard_and_tells_the_queen(self):
        self.use_pi(ready=False)
        self.hive("set", "s1", "status=built")
        r = self.hive("spawn", "s1", "--role", "guard", "--fast")
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.assertNotIn("run ", self.hc_log.read_text() if self.hc_log.exists() else "")
        self.assertIn("Pi login", self.state("s1")["queued_reason"])
        inbox = (self.home / "state/demo/queen-inbox.md").read_text()
        self.assertIn("the guard waits. Pi is not ready", inbox)
        self.assertIn("`s1 claude`", inbox)
        # the founder replies "s1 claude": the guard runs on Claude once and loses the fast lane
        r = self.hive("spawn", "s1", "--role", "guard", "--claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = self.run_line()
        self.assertIn("exec claude --permission-mode auto", line)
        self.assertIn("with /rev", line)
        st = self.state("s1")
        self.assertEqual((st["agent"], st["reviewed_by"], st["fast"]), ("claude", "claude", False))
        self.assertEqual(st["fast_off"], "reviewed on Claude")

    def test_claude_usage_floor_does_not_hold_a_pi_guard(self):
        self.use_pi()
        self.low_quota()
        self.assertEqual(self.hive("spawn", "s1", "--role", "guard").returncode, 0)
        r = self.hive("spawn", "s2", "--task", "do s2")
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.assertIn("usage limit", r.stdout)

    def test_unknown_agent_is_refused(self):
        self.use_pi()
        mf = self.home / "projects" / "demo.toml"
        mf.write_text(mf.read_text().replace('cmd = "pi"', 'cmd = "gemini"'))
        r = self.hive("spawn", "s1", "--role", "guard")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("agents.guard.cmd", r.stderr)

    def test_pi_reads_of_secret_paths_are_blocked(self):
        self.use_pi()
        env = {"HIVE_MAIN": str(self.main)}
        for path, code in [(".env", 2), ("keys/a.pem", 2), (str(self.main / ".env"), 2),
                           ("README", 0), ("src/env.py", 0)]:
            with self.subTest(path=path):
                payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": path}, "cwd": str(self.main)})
                r = self.hive("hook", "pretool", env=env, stdin=payload)
                self.assertEqual(r.returncode, code, r.stderr)

    def add_to_machine_file(self, text):
        mf = self.home / "projects" / "demo.toml"
        mf.parent.mkdir(parents=True, exist_ok=True)
        mf.write_text((mf.read_text() if mf.exists() else "") + textwrap.dedent(text))

    def test_effort_section_sets_each_roles_claude_effort(self):
        self.add_to_machine_file("""
            [effort]
            worker = "medium"
            guard = "high"
            [agents.guard]
            cmd = "claude"
        """)
        self.assertEqual(self.hive("spawn", "s1", "--task", "do s1").returncode, 0)
        self.assertIn("--effort medium", self.run_line())
        self.assertEqual(self.hive("spawn", "s1", "--role", "guard").returncode, 0)
        self.assertIn("--effort high", self.run_line())

    def test_no_effort_means_no_flag(self):
        self.assertEqual(self.hive("spawn", "s1", "--task", "do s1").returncode, 0)
        self.assertNotIn("--effort", self.run_line())

    def test_agent_effort_wins_and_rides_on_the_pi_model(self):
        self.use_pi()
        self.add_to_machine_file('effort = "xhigh"\n[effort]\nguard = "low"\n')
        self.assertEqual(self.hive("spawn", "s1", "--role", "guard").returncode, 0)
        line = self.run_line()
        self.assertIn("--model google-ai-ultra/gemini-4-carbon:xhigh", line)
        self.assertNotIn("--effort", line)

    def test_a_pi_role_that_runs_on_claude_keeps_its_effort(self):
        self.use_pi(ready=False)
        self.add_to_machine_file('effort = "high"\n')
        self.assertEqual(self.hive("spawn", "s1", "--role", "guard", "--claude").returncode, 0)
        line = self.run_line()
        self.assertIn("exec claude", line)
        self.assertIn("--effort high", line)


class Doctor(HiveCase):
    """`hive doctor`: one ok/warn/fail line per check, non-zero exit when any check fails.
    Runs a copy of hive installed from its own throwaway git repo, so the version check
    never touches the real install or the network."""

    def setUp(self):
        super().setUp()
        self.fake_home = self.tmp / "home"
        self.fake_home.mkdir()
        # the install: a git repo holding bin/hive, with a bare origin of its own
        self.src_origin = self.tmp / "hive-origin.git"
        self.src = self.tmp / "hive-src"
        sh(["git", "init", "-q", "--bare", "-b", "main", str(self.src_origin)], self.tmp)
        sh(["git", "init", "-q", "-b", "main", str(self.src)], self.tmp)
        (self.src / "bin").mkdir()
        shutil.copy2(HIVE, self.src / "bin" / "hive")
        sh(f"git add bin/hive && git commit -qm v1 && git tag v1.0 && git remote add origin {self.src_origin} "
           "&& git push -q origin main --tags", self.src, self.env)
        self.cli("claude", "2.1.0 (Claude Code)")
        self.cli("gh", "gh version 2.80.0")
        self.cli("pi", "pi 0.30")
        self.skill(".claude/skills", "hive")

    def cli(self, name, version, where=None):
        d = where or self.bin
        d.mkdir(parents=True, exist_ok=True)
        f = d / name
        body = f'case "$1" in --version) echo "{version}" ;; auth) exit 0 ;; esac\n'
        f.write_text("#!/bin/sh\n" + body)
        f.chmod(0o755)

    def skill(self, folder, name):
        d = self.fake_home / folder / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\n---\n")

    def roles(self, text):
        (self.main / ".hive.toml").write_text(self.TOML + textwrap.dedent(text))

    def doctor(self):
        # keep the machine's real agent CLIs out of sight: only the stubs in self.bin count
        path = [d for d in self.env["PATH"].split(os.pathsep) if d == str(self.bin)
                or not any((Path(d) / c).exists() for c in ("claude", "pi"))]
        return self.hive("doctor", exe=self.src / "bin" / "hive",
                         env={"HOME": str(self.fake_home), "PATH": os.pathsep.join(path)})

    def line(self, out, needle):
        hits = [l for l in out.splitlines() if needle in l]
        self.assertTrue(hits, f"no line with {needle!r} in:\n{out}")
        return hits[0]

    def test_all_green_exits_zero(self):
        r = self.doctor()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for l in r.stdout.strip().splitlines():
            self.assertRegex(l, r"^(ok|warn|fail) ")
        self.assertNotIn("fail ", r.stdout)
        self.assertTrue(self.line(r.stdout, "gh auth").startswith("ok "))
        self.assertTrue(self.line(r.stdout, "test command").startswith("ok "))

    def test_version_is_the_installs_git_describe(self):
        r = self.doctor()
        head = sh(["git", "rev-parse", "--short", "HEAD"], self.src).stdout.strip()
        l = self.line(r.stdout, "version")
        self.assertTrue(l.startswith("ok "), l)
        self.assertIn("v1.0", l)
        self.assertIn(head, l)

    def test_version_warns_when_behind_main(self):
        other = self.tmp / "hive-other"
        sh(["git", "clone", "-q", str(self.src_origin), str(other)], self.tmp, self.env)
        sh("git commit -q --allow-empty -m v2 && git commit -q --allow-empty -m v3 && git push -q origin main",
           other, self.env)
        r = self.doctor()
        l = self.line(r.stdout, "version")
        self.assertTrue(l.startswith("warn "), l)
        self.assertIn("2 commits behind", l)
        self.assertEqual(r.returncode, 0, r.stdout)  # behind is a warning, not a failure

    def test_version_offline_is_skipped_not_failed(self):
        sh(["git", "remote", "set-url", "origin", str(self.tmp / "gone.git")], self.src)
        r = self.doctor()
        l = self.line(r.stdout, "version")
        self.assertTrue(l.startswith("warn "), l)
        self.assertIn("v1.0", l)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_default_role_clis_by_absolute_path_with_version(self):
        # hive runs the queen and workers in claude and the guard in pi unless [agents] says otherwise
        r = self.doctor()
        l = self.line(r.stdout, "cli claude")
        self.assertTrue(l.startswith("ok "), l)
        self.assertIn(str(self.bin / "claude"), l)
        self.assertIn("2.1.0", l)
        self.assertIn("queen", l)
        self.assertIn("worker", l)
        l = self.line(r.stdout, "cli pi")
        self.assertTrue(l.startswith("ok "), l)
        self.assertIn("guard", l)
        self.assertIn("pi 0.30", l)

    def test_role_clis_come_from_agents_config(self):
        self.roles("""
            [agents.worker]
            cmd = "pi"
            model = "prov/m"
            [agents.guard]
            cmd = "claude"
        """)
        r = self.doctor()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("guard", self.line(r.stdout, "cli claude"))
        self.assertIn("worker", self.line(r.stdout, "cli pi"))

    def test_cli_off_path_does_not_count(self):
        # hive starts CLIs through PATH, so one that only sits in ~/.local/node/bin cannot run
        (self.bin / "pi").rename(self.tmp / "pi.off")
        self.cli("pi", "pi 0.31", where=self.fake_home / ".local/node/bin")
        r = self.doctor()
        self.assertTrue(self.line(r.stdout, "cli pi").startswith("fail "))
        self.assertNotEqual(r.returncode, 0)

    def test_missing_cli_is_red_and_exits_non_zero(self):
        (self.bin / "pi").rename(self.tmp / "pi.off")
        r = self.doctor()
        l = self.line(r.stdout, "cli pi")
        self.assertTrue(l.startswith("fail "), l)
        self.assertIn("guard", l)
        self.assertNotEqual(r.returncode, 0)

    def test_unknown_agent_cmd_fails_and_is_never_run(self):
        self.roles("""
            [agents.worker]
            cmd = "./evil"
        """)
        (self.main / "evil").write_text(f"#!/bin/sh\ntouch {self.tmp / 'ran'}\n")
        (self.main / "evil").chmod(0o755)
        r = self.doctor()
        l = self.line(r.stdout, "agents.worker.cmd")
        self.assertTrue(l.startswith("fail "), l)
        self.assertFalse((self.tmp / "ran").exists())
        self.assertNotEqual(r.returncode, 0)

    def test_pi_not_ready_warns(self):
        (self.bin / "pi").write_text('#!/bin/sh\ncase "$1" in --version) echo pi 0.30 ;; '
                                     'auth) echo "no key for model" >&2; exit 1 ;; esac\n')
        r = self.doctor()
        l = self.line(r.stdout, "guard: pi")
        self.assertTrue(l.startswith("warn "), l)
        self.assertIn("no key for model", l)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_skills_are_checked_in_each_clis_folders(self):
        self.roles("""
            [agents.queen]
            needs_skills = ["hive"]
            [agents.guard]
            skills = ["~/pi-skills"]
            needs_skills = ["rev"]
        """)
        self.skill("pi-skills", "rev")
        r = self.doctor()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.line(r.stdout, "skill hive").startswith("ok "))
        self.assertIn(str(self.fake_home / "pi-skills/rev/SKILL.md"), self.line(r.stdout, "skill rev"))

    def test_a_skill_in_another_clis_folder_does_not_count(self):
        self.roles("""
            [agents.guard]
            skills = ["~/pi-skills"]
            needs_skills = ["hive"]
        """)
        r = self.doctor()  # hive is only in ~/.claude/skills, which this pi guard does not read
        l = self.line(r.stdout, "skill hive")
        self.assertTrue(l.startswith("fail "), l)
        self.assertIn("guard", l)
        self.assertNotEqual(r.returncode, 0)

    def test_unreadable_skill_fails(self):
        self.roles("""
            [agents.queen]
            needs_skills = ["locked"]
        """)
        self.skill(".claude/skills", "locked")
        f = self.fake_home / ".claude/skills/locked/SKILL.md"
        f.chmod(0)
        self.addCleanup(f.chmod, 0o644)
        if os.access(f, os.R_OK):
            self.skipTest("running as root: chmod cannot hide a file")
        r = self.doctor()
        self.assertTrue(self.line(r.stdout, "skill locked").startswith("fail "))
        self.assertNotEqual(r.returncode, 0)

    def test_gh_not_signed_in_fails(self):
        (self.bin / "gh").write_text("#!/bin/sh\necho 'not logged in' >&2\nexit 1\n")
        r = self.doctor()
        self.assertTrue(self.line(r.stdout, "gh auth").startswith("fail "))
        self.assertNotEqual(r.returncode, 0)

    def test_missing_test_command_fails(self):
        (self.main / ".hive.toml").write_text(self.TOML.replace('test = "test ! -e RED"', 'test = ""'))
        r = self.doctor()
        self.assertTrue(self.line(r.stdout, "test command").startswith("fail "))
        self.assertNotEqual(r.returncode, 0)

    def test_test_command_whose_program_is_missing_fails(self):
        (self.main / ".hive.toml").write_text(
            self.TOML.replace('test = "test ! -e RED"', 'test = "CI=1 hivenosuchtool check"'))
        r = self.doctor()
        l = self.line(r.stdout, "test command")
        self.assertTrue(l.startswith("fail "), l)
        self.assertIn("hivenosuchtool", l)
        self.assertNotEqual(r.returncode, 0)

    def test_broken_hive_toml_fails_without_traceback(self):
        (self.main / ".hive.toml").write_text("[project\n")
        r = self.doctor()
        self.assertTrue(self.line(r.stdout, "project").startswith("fail "), r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
