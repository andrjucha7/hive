"""Tests for the round features: the Gemini guard default, the board, file overlap,
the fast lane and the rebase after a merge. Run: python3 -m unittest discover -s tests -v
"""
import json
import textwrap
import unittest
from pathlib import Path

from test_hive import HiveCase, sh

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]


def commit(cwd, name, text, push_to):
    (cwd / name).write_text(text)
    sh(["git", "add", name], cwd)
    sh(GIT + ["commit", "-q", "--allow-empty-message", "-m", ""], cwd)  # as in a slice worktree
    sh(["git", "push", "-q", "origin", push_to], cwd)


class DefaultGuard(HiveCase):
    def run_line(self):
        return [l for l in self.hc_log.read_text().splitlines() if l.startswith("run ")][-1]

    def test_guard_reviews_on_gemini_neon_in_pi_by_default(self):
        (self.bin / "pi").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "pi").chmod(0o755)
        r = self.hive("spawn", "s1", "--role", "guard")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--model google-ai-ultra/gemini-4-neon:high", self.run_line())
        self.assertEqual(self.state("s1")["reviewed_by"], "pi:google-ai-ultra/gemini-4-neon")

    def test_a_pi_section_without_effort_keeps_high(self):
        (self.bin / "pi").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "pi").chmod(0o755)
        (self.main / ".hive.toml").write_text(self.TOML + '[agents.guard]\ncmd = "pi"\n'
                                              'model = "google-ai-ultra/gemini-4-neon"\n')
        self.assertEqual(self.hive("spawn", "s1", "--role", "guard").returncode, 0)
        self.assertIn("--model google-ai-ultra/gemini-4-neon:high", self.run_line())

    def test_a_claude_guard_section_takes_nothing_from_the_default(self):
        (self.main / ".hive.toml").write_text(self.TOML + '[agents.guard]\ncmd = "claude"\n')
        r = self.hive("spawn", "s1", "--role", "guard")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("exec claude", self.run_line())
        self.assertNotIn("gemini", self.run_line())  # no Pi model leaks into Claude


class Board(HiveCase):
    def in_slice(self, sid):
        return {"HIVE_MAIN": str(self.main), "HIVE_SLICE": sid, "HIVE_ROLE": "worker"}

    def test_lines_are_short_and_one_per_key(self):
        r = self.hive("board", "decision", "D-1 " + "x" * 121)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("120 characters", r.stderr)
        self.assertEqual(self.hive("board", "decision", "D-1 notes are deleted one at a time").returncode, 0)
        self.assertEqual(self.hive("board", "decision", "D-1 notes are deleted in bulk").returncode, 0)
        self.assertEqual(self.hive("board", "decision", "D-2 no undo").returncode, 0)
        self.hive("set", "s1", "status=building")
        self.hive("board", "blocked", "waits for the API of s2", "--slice", "s1")
        self.hive("board", "blocked", "waits for s3", "--slice", "s1")
        self.assertEqual(self.hive("board").stdout.splitlines(),
                         ["decision · queen · D-1 notes are deleted in bulk", "decision · queen · D-2 no undo",
                          "blocked · s1 · waits for s3"])
        self.assertNotEqual(self.hive("board", "merged", "x").returncode, 0)  # hive writes merged lines

    def test_a_slice_sees_decisions_and_lines_on_its_own_files(self):
        for sid in ("a", "b", "c"):
            self.hive("set", sid, "status=building")
        r = self.hive("board", "touches", "--files", "src/notes/*", env=self.in_slice("a"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.hive("board", "touches", "--files", "src/notes/api.py", env=self.in_slice("b"))
        self.hive("board", "touches", "--files", "docs/x.md", env=self.in_slice("c"))
        self.hive("board", "decision", "D-3 keep the old route")
        seen = self.hive("board", env=self.in_slice("b")).stdout
        self.assertIn("touches · a · changes src/notes/*", seen)
        self.assertIn("D-3", seen)
        self.assertNotIn("docs/x.md", seen)
        self.assertEqual(self.state("a")["files"], ["src/notes/*"])
        self.assertIn("docs/x.md", self.hive("board", "--all", env=self.in_slice("b")).stdout)

    def test_only_the_queen_clears_it(self):
        self.hive("board", "decision", "D-1 x")
        self.assertNotEqual(self.hive("board", "clear", env=self.in_slice("a")).returncode, 0)
        self.assertEqual(self.hive("board", "clear").returncode, 0)
        self.assertIn("empty", self.hive("board").stdout)

    def test_spawn_queues_a_slice_whose_files_overlap_an_open_one(self):
        r = self.hive("spawn", "s1", "--task", "x", "--files", "src/notes/api.py,src/db.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("touches · s1 · changes src/db.py, src/notes/api.py", self.hive("board").stdout)
        r = self.hive("spawn", "s2", "--task", "y", "--files", "src/notes/*")
        self.assertEqual(r.returncode, 75)
        self.assertIn("files overlap with s1 (src/notes/*)", r.stdout)
        self.assertIn("blocked · s2 · worker: files overlap with s1", self.hive("board").stdout)
        r = self.hive("spawn", "s3", "--task", "z", "--files", "docs/readme.md", "--force")
        self.assertEqual(r.returncode, 0, r.stderr)
        # once s1 is merged, s2 starts, and its blocked line goes away
        st = self.state("s1")
        st["status"] = "merged"
        (self.home / "state/demo/slices/s1/state.json").write_text(json.dumps(st))
        self.assertEqual(self.hive("spawn", "s2", "--force").returncode, 0)
        self.assertNotIn("blocked · s2", self.hive("board").stdout)


class FastLane(HiveCase):
    TOML = HiveCase.TOML.replace('high_risk = ["db/*"]', 'high_risk = ["db/*"]\nui_paths = ["ui/*"]')
    OK = {"slice": "s1", "status": "pr-open", "pr": 7, "fast": True, "open_hm": 0,
          "reviewed_by": "pi:google-ai-ultra/gemini-4-neon", "branch": "hive/s1", "base": "main", "pushed_sha": "abc123"}

    def setUp(self):
        super().setUp()
        self.gh_log = self.tmp / "gh.log"
        self.gh_log.write_text("")
        self.view = self.tmp / "view.json"
        (self.bin / "gh").write_text(textwrap.dedent(f"""\
            #!/bin/sh
            echo "$@" >> {self.gh_log}
            case "$1 $2" in
              "pr view") cat {self.view} ;;
              "pr merge") exit 0 ;;
            esac
        """))
        (self.bin / "gh").chmod(0o755)
        self.pr_says()
        self.put(self.OK)

    def pr_says(self, files=("src/a.py",), checks=({"name": "ci", "conclusion": "SUCCESS"},),
                mergeable="MERGEABLE"):
        self.view.write_text(json.dumps({
            "number": 7, "url": "https://github.com/me/demo/pull/7", "title": "s1 Notes", "state": "OPEN",
            "isDraft": False, "mergeable": mergeable, "headRefOid": "abc123",
            "files": [{"path": f} for f in files], "statusCheckRollup": list(checks),
            "additions": 1, "deletions": 0, "changedFiles": len(files)}))

    def put(self, st):
        d = self.home / "state/demo/slices" / st["slice"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "state.json").write_text(json.dumps(st))

    def test_merges_a_slice_that_passes_every_check(self):
        r = self.hive("merge", "s1", env={"HIVE_ROLE": "queen"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Merged s1 (#7): s1 Notes. Undo: hive revert s1", r.stdout)
        self.assertIn("pr merge 7 -R me/demo --squash --match-head-commit abc123", self.gh_log.read_text())
        st = self.state("s1")
        self.assertEqual((st["status"], st["after_merge"]), ("merged", True))
        self.assertIn("merged · s1 · merged #7", self.hive("board").stdout)

    def test_any_failed_check_sends_it_to_the_founder(self):
        cases = [
            ({"files": ["ui/Form.tsx"]}, {}, "UI paths (ui/Form.tsx)"),
            ({"files": ["db/0009.sql"]}, {}, "high-risk paths"),
            ({"checks": [{"name": "ci", "conclusion": "FAILURE"}]}, {}, "CI is not green (ci)"),
            ({}, {"reviewed_by": "claude"}, "no review by a second model"),
            ({}, {"open_hm": 2}, "2 open H/M findings"),
            ({}, {"fast": False}, "not on the fast lane"),
            ({"mergeable": "CONFLICTING"}, {}, "merge conflicts"),
            ({}, {"pushed_sha": "def456"}, "not the commit hive tested"),
        ]
        for view, state, why in cases:
            with self.subTest(why=why):
                self.pr_says(**view)
                self.put(self.OK | state)
                r = self.hive("merge", "s1")
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assertIn("needs the founder's sign-off", r.stdout)
                self.assertIn(why, r.stdout)
                st = self.state("s1")
                self.assertFalse(st["fast"])
                self.assertIn(why, st["fast_off"])
        self.assertNotIn("pr merge", self.gh_log.read_text())

    def test_workers_and_guards_cannot_merge(self):
        r = self.hive("merge", "s1", env={"HIVE_ROLE": "guard", "HIVE_SLICE": "s1"})
        self.assertNotEqual(r.returncode, 0)
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "hive merge s1"}})
        r = self.hive("hook", "pretool", env={"HIVE_ROLE": "worker", "HIVE_SLICE": "s1"}, stdin=payload)
        self.assertEqual(r.returncode, 2)
        r = self.hive("hook", "pretool", env={"HIVE_ROLE": "queen"}, stdin=payload)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_report_says_how_it_merges(self):
        out = self.hive("report", "s1").stdout
        self.assertIn("- merge: fast lane", out)
        self.assertIn("open H/M findings: 0 · reviewed by pi:google-ai-ultra/gemini-4-neon", out)


class RebaseAfterMerge(HiveCase):
    TOML = HiveCase.TOML + '[agents.guard]\ncmd = "claude"\n'

    def setUp(self):
        super().setUp()
        (self.bin / "gh").write_text("#!/bin/sh\necho '{}'\n")
        (self.bin / "gh").chmod(0o755)
        self.wt = self.tmp / "wt-s2"
        sh(["git", "worktree", "add", "-q", "-b", "hive/s2", str(self.wt), "origin/main"], self.main)
        commit(self.wt, "s2.txt", "s2\n", "hive/s2")
        d = self.home / "state/demo/slices"
        for sid, st in {"s1": {"status": "merged", "after_merge": True, "pr": 1},
                        "s2": {"status": "pr-open", "pr": 2, "branch": "hive/s2", "base": "main",
                               "worktree": str(self.wt)}}.items():
            (d / sid).mkdir(parents=True, exist_ok=True)
            (d / sid / "state.json").write_text(json.dumps({"slice": sid, **st}))

    def hc_text(self):
        return self.hc_log.read_text() if self.hc_log.exists() else ""

    def test_clean_rebase_is_pushed_without_an_agent(self):
        commit(self.main, "other.txt", "from s1\n", "main")
        r = self.hive("watch", "--once")
        self.assertEqual(r.returncode, 0, r.stderr)
        files = sh(["git", "ls-tree", "-r", "--name-only", "hive/s2"], self.origin).stdout.split()
        self.assertIn("other.txt", files)
        self.assertNotIn("run ", self.hc_text())
        self.assertNotIn("after_merge", self.state("s1"))
        self.assertIn("s2: rebase after s1: clean", (self.home / "state/demo/events.log").read_text())

    def test_conflict_starts_the_guard(self):
        commit(self.main, "s2.txt", "main wrote this\n", "main")
        r = self.hive("watch", "--once")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state("s2")["rebase"], "conflict")
        self.assertIn("Another slice merged and the rebase on main conflicts", self.hc_text())
        self.assertEqual(sh("git status --porcelain", self.wt).stdout.strip(), "")  # rebase aborted
        self.assertIn("s2: the rebase on main conflicts after s1 merged",
                      (self.home / "state/demo/queen-inbox.md").read_text())
        r = self.hive("done", "--rebased", env={"HIVE_MAIN": str(self.main), "HIVE_SLICE": "s2", "HIVE_ROLE": "guard"})
        self.assertEqual(r.returncode, 0, r.stderr)
        st = self.state("s2")
        self.assertEqual(st["status"], "pr-open")
        self.assertNotIn("rebase", st)

    def test_red_tests_after_the_rebase_start_the_guard(self):
        commit(self.main, "RED", "x", "main")
        self.hive("watch", "--once")
        self.assertEqual(self.state("s2")["rebase"], "red")
        self.assertIn("the tests fail after the rebase", self.hc_text())




class WatcherPath(HiveCase):
    def test_no_hc_on_path_is_not_a_crash(self):
        r = self.hive("board", "decision", "D-1 notes are deleted one at a time", env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_the_watcher_gets_the_queens_path(self):
        r = self.hive("queen", "--here", env={"HC_TERMINAL_ID": "t5"})
        self.assertEqual(r.returncode, 0, r.stderr)
        run = [l for l in self.hc_log.read_text().splitlines() if l.startswith("run ")][-1]
        self.assertIn(f"PATH={self.bin}:", run)
        self.assertIn(" watch", run)



class AiCredit(HiveCase):
    def pretool(self, command, role="guard"):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.main)})
        return self.hive("hook", "pretool", env={"HIVE_MAIN": str(self.main), "HIVE_ROLE": role}, stdin=payload)

    def test_a_pr_text_with_an_ai_credit_is_blocked(self):
        body = 'gh pr create --title "S1" --body "Fixes it.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)"'
        r = self.pretool(body)
        self.assertEqual(r.returncode, 2)
        self.assertIn("AI signature", r.stderr)
        (self.main / "report.md").write_text("## Try it\n1. Open the page.\n\nGenerated by Gemini\n")
        self.assertEqual(self.pretool("gh pr edit 3 --body-file report.md").returncode, 2)
        self.assertEqual(self.pretool('gh pr comment 3 --body "Generated with Claude Code"', role="queen").returncode, 2)
        for line in ("Generated with pi", "_Edited by Claude Code_", "Edited by pi.", "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>",
                     "Written with Gemini", "AI-generated summary"):
            (self.main / "c.md").write_text(f"Rebased and pushed.\n\n{line}\n")
            self.assertEqual(self.pretool("gh pr comment 3 --body-file c.md").returncode, 2, line)

    def test_a_commit_message_with_an_ai_trailer_is_blocked(self):
        trailer = "Co-authored-by: Claude Opus 5.5 <noreply@anthropic.com>"
        self.assertEqual(self.pretool(f'git commit -m "Add the list\n\n{trailer}"', role="worker").returncode, 2)
        (self.main / "msg.txt").write_text(f"Add the list\n\n{trailer}\n")
        self.assertEqual(self.pretool("git commit -F msg.txt", role="worker").returncode, 2)
        self.assertEqual(self.pretool("git -C . commit --file=msg.txt", role="worker").returncode, 2)

    def test_commit_messages_stay_empty(self):
        ok = ['git commit --allow-empty-message -m ""', "git commit --allow-empty-message -m ''",
              'git -C . commit --allow-empty-message -m ""', "git commit --amend --no-edit"]
        bad = ['git commit -m "Add the list"', 'git commit --allow-empty-message -m "Add the list"',
               "git commit", "git commit -F msg.txt", "git commit --amend -m x", "git commit -C HEAD~1"]
        for c in ok:
            self.assertEqual(self.pretool(c, role="worker").returncode, 0, c)
        for c in bad:
            r = self.pretool(c, role="worker")
            self.assertEqual(r.returncode, 2, c)
            self.assertIn("--allow-empty-message", r.stderr)

    def test_a_clean_pr_text_passes(self):
        (self.main / "report.md").write_text("## Try it\n1. Open the page.\n")
        self.assertEqual(self.pretool("gh pr create --base main --body-file report.md").returncode, 0)
        self.assertEqual(self.pretool('echo "Generated with Claude Code"').returncode, 0)  # not a PR text
        (self.main / "c.md").write_text("The worker edited 2 lines. Bad signatures still get 401. Reviewed on the preview.\n")
        self.assertEqual(self.pretool("gh pr comment 3 --body-file c.md").returncode, 0)

    def test_hive_sessions_turn_off_the_pr_credit(self):
        r = self.hive("spawn", "s1", "--task", "do s1")
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = Path(json.loads(r.stdout)["worktree"])
        self.assertEqual(json.loads((wt / ".claude/settings.local.json").read_text())["attribution"], {"commit": "", "pr": ""})


if __name__ == "__main__":
    unittest.main()


class MergeOrder(HiveCase):
    """After a merge hive rebases only the next PR to merge; the others wait until they are next."""
    TOML = HiveCase.TOML + '[agents.guard]\ncmd = "claude"\n'

    def setUp(self):
        super().setUp()
        self.gh_log = self.tmp / "gh.log"
        self.gh_log.write_text("")
        self.view = self.tmp / "view.json"
        self.view.write_text("{}")
        (self.bin / "gh").write_text(textwrap.dedent(f"""\
            #!/bin/sh
            echo "$@" >> {self.gh_log}
            case "$1 $2" in
              "pr view") cat {self.view} ;;
              "pr merge") exit 0 ;;
            esac
        """))
        (self.bin / "gh").chmod(0o755)
        self.put("s1", status="merged", after_merge=True, pr=1)
        self.wts = {}
        # b's PR is older (#4) than a's (#5): b merges first
        for sid, number in (("a", 5), ("b", 4)):
            self.wts[sid] = self.tmp / f"wt-{sid}"
            sh(["git", "worktree", "add", "-q", "-b", f"hive/{sid}", str(self.wts[sid]), "origin/main"], self.main)
            commit(self.wts[sid], f"{sid}.txt", f"{sid}\n", f"hive/{sid}")
            self.put(sid, status="pr-open", pr=number, branch=f"hive/{sid}", base="main",
                     worktree=str(self.wts[sid]))

    def put(self, sid, **st):
        d = self.home / "state/demo/slices" / sid
        d.mkdir(parents=True, exist_ok=True)
        (d / "state.json").write_text(json.dumps({"slice": sid, **st}))

    def remote_files(self, branch):
        return sh(["git", "ls-tree", "-r", "--name-only", branch], self.origin).stdout.split()

    def events(self):
        return (self.home / "state/demo/events.log").read_text()

    def test_a_merge_rebases_only_the_next_pr(self):
        commit(self.main, "other.txt", "from s1\n", "main")
        r = self.hive("watch", "--once")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("other.txt", self.remote_files("hive/b"))
        self.assertNotIn("other.txt", self.remote_files("hive/a"))  # left alone: its CI keeps running
        self.assertIn("b: rebase after s1: clean", self.events())
        self.assertNotIn("a: rebase after", self.events())
        self.assertNotIn("after_merge", self.state("s1"))

    def test_a_slice_with_an_open_question_or_bug_is_not_next(self):
        for flag in ({"question": True}, {"bugs_open": True}):
            with self.subTest(flag=flag):
                self.put("b", **{**self.state("b"), **flag})
                r = self.hive("status")
                self.assertIn("next to merge: a (#5)", r.stdout)
        commit(self.main, "other.txt", "from s1\n", "main")
        self.hive("watch", "--once")
        self.assertIn("other.txt", self.remote_files("hive/a"))
        self.assertNotIn("other.txt", self.remote_files("hive/b"))

    def test_status_shows_the_next_pr(self):
        r = self.hive("status")
        self.assertIn("next to merge: b (#4)", r.stdout)
        data = json.loads(self.hive("status", "--json").stdout)
        self.assertEqual(data["next_merge"], {"slice": "b", "pr": 4})
        self.put("b", **{**self.state("b"), "status": "building"})
        self.put("a", **{**self.state("a"), "status": "reviewed"})
        self.assertIn("next to merge: a (#5)", self.hive("status").stdout)

    def test_a_conflict_on_the_next_pr_starts_its_guard(self):
        commit(self.main, "b.txt", "main wrote this\n", "main")
        self.hive("watch", "--once")
        self.assertEqual(self.state("b")["rebase"], "conflict")
        self.assertNotIn("rebase", self.state("a"))
        self.assertIn("Another slice merged and the rebase on main conflicts", self.hc_log.read_text())

    def merge_view(self, sid, checks=()):
        head = sh(["git", "rev-parse", "HEAD"], self.wts[sid]).stdout.strip()
        self.view.write_text(json.dumps({
            "number": self.state(sid)["pr"], "url": "u", "title": sid, "state": "OPEN", "isDraft": False,
            "mergeable": "MERGEABLE", "headRefOid": head, "files": [{"path": f"{sid}.txt"}],
            "statusCheckRollup": list(checks), "additions": 1, "deletions": 0, "changedFiles": 1}))
        self.put(sid, **{**self.state(sid), "fast": True, "open_hm": 0, "reviewed_by": "pi:x",
                         "last_test": "pass", "pushed_sha": head})  # hive done pushed this head

    def test_merge_rebases_a_pr_that_is_behind_main_first(self):
        commit(self.main, "other.txt", "from s1\n", "main")
        self.merge_view("b")
        r = self.hive("merge", "b", env={"HIVE_ROLE": "queen"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("other.txt", self.remote_files("hive/b"))
        new = sh(["git", "rev-parse", "hive/b"], self.origin).stdout.strip()
        self.assertIn(f"pr merge 4 -R me/demo --squash --match-head-commit {new}", self.gh_log.read_text())
        self.assertEqual(self.state("b")["status"], "merged")

    def test_merge_after_a_rebase_waits_for_ci(self):
        commit(self.main, "other.txt", "from s1\n", "main")
        self.merge_view("b", checks=[{"name": "ci", "conclusion": "SUCCESS"}])
        r = self.hive("merge", "b", env={"HIVE_ROLE": "queen"})
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertIn("CI runs again", r.stdout)
        self.assertIn("other.txt", self.remote_files("hive/b"))
        self.assertNotIn("pr merge", self.gh_log.read_text())
        self.assertEqual(self.state("b")["status"], "pr-open")
        # the next `hive merge` accepts the rebased head: hive recorded it as the commit it pushed
        new = sh(["git", "rev-parse", "hive/b"], self.origin).stdout.strip()
        self.assertEqual(self.state("b")["pushed_sha"], new)

    def test_merge_of_a_pr_that_conflicts_with_main_starts_its_guard(self):
        commit(self.main, "b.txt", "main wrote this\n", "main")
        self.merge_view("b")
        r = self.hive("merge", "b", env={"HIVE_ROLE": "queen"})
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("pr merge", self.gh_log.read_text())
        self.assertEqual(self.state("b")["rebase"], "conflict")
        self.assertIn("Another slice merged and the rebase on main conflicts", self.hc_log.read_text())

    def test_merge_of_a_current_pr_does_not_push(self):
        self.merge_view("b")
        before = sh(["git", "rev-parse", "hive/b"], self.origin).stdout.strip()
        r = self.hive("merge", "b", env={"HIVE_ROLE": "queen"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"--match-head-commit {before}", self.gh_log.read_text())
