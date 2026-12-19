"""Tests for the gates that live in hive (decision H-1): `hive done` runs the tests itself,
pushes and opens the PR; git hooks in every worktree enforce the commit and push rules.
Run: python3 -m unittest discover -s tests -v
"""
import json
import textwrap
import unittest
from pathlib import Path

from test_hive import HiveCase, sh

EMPTY = ["git", "commit", "-q", "--allow-empty-message", "-m", ""]


class Gates(HiveCase):
    def setUp(self):
        super().setUp()
        self.gh_log = self.tmp / "gh.log"
        self.gh_log.write_text("")
        (self.bin / "gh").write_text(textwrap.dedent(f"""\
            #!/bin/sh
            echo "$@" >> {self.gh_log}
            case "$1 $2" in
              "pr create") echo https://github.com/me/demo/pull/12 ;;
            esac
        """))
        (self.bin / "gh").chmod(0o755)
        brief = self.tmp / "brief.md"
        brief.write_text("# S1: notes\n\nbuild notes\n")
        r = self.hive("spawn", "s1", "--task-file", str(brief))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.wt = Path(json.loads(r.stdout)["worktree"])
        self.summary = self.tmp / "summary.md"
        self.summary.write_text("## What you can do now\nTake notes.\n")

    def role_env(self, role="worker"):
        return {"HIVE_MAIN": str(self.main), "HIVE_SLICE": "s1", "HIVE_ROLE": role}

    def git(self, *args, cwd=None):
        return sh(["git", *args], cwd or self.wt, self.env)

    def commit(self, name, text="x\n"):
        (self.wt / name).write_text(text)
        self.git("add", name)
        r = sh(EMPTY, self.wt, self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def remote_head(self, branch="hive/s1"):
        return sh(["git", "rev-parse", "--verify", "-q", f"refs/heads/{branch}"], self.origin).stdout.strip()

    def local_head(self):
        return self.git("rev-parse", "HEAD").stdout.strip()

    def gh_calls(self):
        return self.gh_log.read_text().splitlines()

    def done(self, *args, role="worker"):
        return self.hive("done", *args, env=self.role_env(role), cwd=self.wt)

    # ---- hive done runs the tests

    def test_done_refuses_red(self):
        self.commit("RED")
        r = self.done("--summary", str(self.summary))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("test ! -e RED", r.stderr)  # names the command and shows the failure
        st = self.state("s1")
        self.assertEqual(st["status"], "building")
        self.assertTrue(st["last_test"].startswith("FAIL"))
        self.assertEqual(self.remote_head(), "")  # nothing pushed
        self.assertEqual(self.gh_calls(), [])

    def test_done_refuses_uncommitted_changes(self):
        self.commit("feature.txt")
        (self.wt / "feature.txt").write_text("changed\n")
        r = self.done("--summary", str(self.summary))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("commit", r.stderr)
        self.assertEqual(self.state("s1")["status"], "building")

    def test_done_refuses_untracked_files(self):
        # an untracked file would count in the test run but not in the pushed branch
        self.commit("feature.txt")
        (self.wt / "forgotten.py").write_text("x = 1\n")
        r = self.done("--summary", str(self.summary))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("forgotten.py", r.stderr)
        self.assertEqual(self.remote_head(), "")

    def test_done_refuses_a_worktree_that_changed_during_the_test_run(self):
        self.commit("feature.txt")
        toml = self.main / ".hive.toml"
        toml.write_text(toml.read_text().replace('test = "test ! -e RED"', 'test = "touch late.txt"'))
        r = self.done("--summary", str(self.summary))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("changed while", r.stderr)
        self.assertEqual(self.remote_head(), "")

    def test_a_timed_out_test_run_logs_text(self):
        self.commit("feature.txt")
        toml = self.main / ".hive.toml"
        toml.write_text(toml.read_text().replace('test = "test ! -e RED"', 'test = "echo partial; sleep 5"')
                        .replace("test_timeout = 60", "test_timeout = 1"))
        r = self.done("--summary", str(self.summary))
        self.assertNotEqual(r.returncode, 0)
        log = (self.tmp / "hivehome/state/demo/slices/s1/test.log").read_text()
        self.assertIn("timed out", log)
        self.assertNotIn("b'", log)

    def test_done_refuses_a_commit_message_that_skipped_the_hook(self):
        (self.wt / "feature.txt").write_text("x\n")
        self.git("add", "feature.txt")
        self.assertEqual(self.git("commit", "-q", "--no-verify", "-m", "sneaky").returncode, 0)
        r = self.done("--summary", str(self.summary))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("commit messages stay empty", r.stderr)
        self.assertEqual(self.remote_head(), "")

    def test_done_records_the_commit_it_tested_and_pushed(self):
        self.commit("feature.txt")
        self.assertEqual(self.done("--summary", str(self.summary)).returncode, 0)
        self.assertEqual(self.state("s1")["pushed_sha"], self.local_head())

    def test_done_has_no_pr_option(self):
        # hive opens the slice's own PR; an agent cannot point it at another one
        self.commit("feature.txt")
        r = self.done("--summary", str(self.summary), "--pr", "42")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("pr", self.state("s1"))

    def test_done_refuses_nothing_committed(self):
        r = self.done("--summary", str(self.summary))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("nothing", r.stderr)

    def test_done_refuses_an_ai_signature_in_the_pr_text(self):
        self.commit("feature.txt")
        self.summary.write_text("Notes.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)\n")
        r = self.done("--summary", str(self.summary))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("AI signature", r.stderr)
        self.assertEqual(self.remote_head(), "")

    # ---- hive done pushes and opens the PR

    def test_done_green_pushes_and_opens_the_pr(self):
        self.commit("feature.txt")
        r = self.done("--summary", str(self.summary))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.remote_head(), self.local_head())
        create = [c for c in self.gh_calls() if c.startswith("pr create")]
        self.assertEqual(len(create), 1, self.gh_calls())
        self.assertIn("--base main", create[0])
        self.assertIn("--head hive/s1", create[0])
        self.assertIn("--title S1: notes", create[0])
        st = self.state("s1")
        self.assertEqual((st["status"], st["pr"]), ("built", 12))
        self.assertTrue(st["last_test"].startswith("pass"))

    def test_worker_done_again_pushes_but_keeps_the_pr_body(self):
        self.commit("feature.txt")
        self.assertEqual(self.done("--summary", str(self.summary)).returncode, 0)
        self.commit("fix.txt")
        r = self.done("--summary", str(self.summary))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.remote_head(), self.local_head())
        self.assertEqual(len([c for c in self.gh_calls() if c.startswith("pr ")]), 1)  # no second create, no edit

    def test_done_skips_a_test_run_hive_already_made_on_this_exact_state(self):
        self.commit("feature.txt")
        self.assertEqual(self.done("--summary", str(self.summary)).returncode, 0)
        log = self.tmp / "hivehome/state/demo/slices/s1/test.log"
        log.unlink()
        self.assertEqual(self.done("--summary", str(self.summary)).returncode, 0)
        self.assertFalse(log.exists())
        self.commit("more.txt")
        self.assertEqual(self.done("--summary", str(self.summary)).returncode, 0)
        self.assertTrue(log.exists())

    def test_guard_done_pushes_after_a_rebase_and_updates_the_pr(self):
        self.commit("feature.txt")
        self.assertEqual(self.done("--summary", str(self.summary)).returncode, 0)
        self.hive("set", "s1", "role=guard", "status=reviewing")
        # the guard rewrites the branch (as a rebase does); hive pushes with a lease
        (self.wt / "review.txt").write_text("fixed\n")
        self.git("add", "review.txt")
        self.assertEqual(sh(["git", "commit", "-q", "--amend", "--no-edit", "--allow-empty-message"], self.wt, self.env).returncode, 0)
        rep = self.tmp / "rep.md"
        rep.write_text("Full report.\n")
        r = self.done("--summary", str(self.summary), "--report", str(rep), "--open-hm", "0", role="guard")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.remote_head(), self.local_head())
        edit = [c for c in self.gh_calls() if c.startswith("pr edit")]
        self.assertEqual(len(edit), 1, self.gh_calls())
        self.assertIn("12", edit[0])
        self.assertIn("--body-file", edit[0])
        self.assertEqual((self.state("s1")["status"], self.state("s1")["pr"]), ("pr-open", 12))

    def test_guard_done_opens_the_pr_when_there_is_none(self):
        self.hive("set", "s1", "role=guard", "status=reviewing")
        self.commit("feature.txt")
        rep = self.tmp / "rep.md"
        rep.write_text("Full report.\n")
        r = self.done("--summary", str(self.summary), "--report", str(rep), "--open-hm", "0", role="guard")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len([c for c in self.gh_calls() if c.startswith("pr create")]), 1)
        self.assertEqual(self.state("s1")["pr"], 12)

    def test_guard_done_refuses_red(self):
        self.hive("set", "s1", "role=guard", "status=reviewing")
        self.commit("RED")
        rep = self.tmp / "rep.md"
        rep.write_text("Full report.\n")
        r = self.done("--summary", str(self.summary), "--report", str(rep), "--open-hm", "0", role="guard")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.state("s1")["status"], "reviewing")
        self.assertEqual(self.remote_head(), "")

    def test_rebased_done_tests_and_pushes(self):
        self.commit("feature.txt")
        self.assertEqual(self.done("--summary", str(self.summary)).returncode, 0)
        self.hive("set", "s1", "role=guard", "status=pr-open", "rebase=conflict")
        self.commit("RED")
        r = self.done("--rebased", role="guard")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.state("s1")["rebase"], "conflict")
        self.git("rm", "-q", "RED")
        self.assertEqual(sh(EMPTY, self.wt, self.env).returncode, 0)
        r = self.done("--rebased", role="guard")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.remote_head(), self.local_head())
        self.assertNotIn("rebase", self.state("s1"))

    # ---- git hooks in the worktree

    def test_commit_msg_hook(self):
        (self.wt / "a.txt").write_text("a\n")
        self.git("add", "a.txt")
        r = self.git("commit", "-q", "-m", "add a")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("empty", r.stderr)
        r = self.git("commit", "-q", "--allow-empty-message", "-m", "",
                     "--trailer", "Co-Authored-By: Claude <noreply@anthropic.com>")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("AI signature", r.stderr)
        r = self.git("commit", "-q", "--allow-empty-message", "-m", "Generated with Claude Code")
        self.assertIn("AI signature", r.stderr)
        self.assertEqual(self.git("commit", "-q", "--allow-empty-message", "-m", "").returncode, 0)
        # amending keeps the empty message
        (self.wt / "b.txt").write_text("b\n")
        self.git("add", "b.txt")
        self.assertEqual(self.git("commit", "-q", "--amend", "--no-edit", "--allow-empty-message").returncode, 0)

    def test_pre_push_hook(self):
        self.commit("feature.txt")
        r = self.git("push", "-q", "origin", "HEAD:refs/heads/hive/s1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("hive pushes", r.stderr)
        self.assertEqual(self.remote_head(), "")

    def test_hooks_stay_in_the_worktree(self):
        (self.main / "m.txt").write_text("m\n")
        sh(["git", "add", "m.txt"], self.main, self.env)
        self.assertEqual(sh(["git", "commit", "-qm", "main keeps its own rules"], self.main, self.env).returncode, 0)
        self.assertEqual(sh(["git", "push", "-q", "origin", "main"], self.main, self.env).returncode, 0)

    def test_the_projects_own_hooks_still_run(self):
        mark = self.tmp / "pre-commit-ran"
        hook = self.main / ".git/hooks/pre-commit"
        hook.write_text(f"#!/bin/sh\ntouch {mark}\n")
        hook.chmod(0o755)
        self.commit("feature.txt")
        self.assertTrue(mark.exists())

    def test_respawn_keeps_the_hooks(self):
        r = self.hive("spawn", "s1", "--role", "guard", "--claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(self.git("commit", "-q", "--allow-empty", "-m", "msg").returncode, 0)


class GatesPreTool(HiveCase):
    def check(self, command):
        self.hive("set", "s1", "branch=hive/s1")
        env = {"HIVE_MAIN": str(self.main), "HIVE_ROLE": "worker", "HIVE_SLICE": "s1"}
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        return self.hive("hook", "pretool", env=env, stdin=payload)

    def test_no_way_around_the_git_hooks(self):
        for cmd in ["HIVE_PUSH=1 git push origin hive/s1", "export HIVE_PUSH=1",
                    'git commit --no-verify --allow-empty-message -m ""', "git push --no-verify",
                    "git config core.hooksPath /dev/null", "git -c core.hooksPath=x commit -m ''",
                    "git config --worktree --unset core.hooksPath",
                    "git -c core.hookspath=/dev/null push origin hive/s1",
                    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hookspath GIT_CONFIG_VALUE_0=/x git push",
                    "GIT_CONFIG_PARAMETERS=\"'core.hookspath'='/x'\" git push"]:
            self.assertEqual(self.check(cmd).returncode, 2, cmd)


    def test_reading_about_the_hooks_is_allowed(self):
        self.assertEqual(self.check("grep -n HIVE_PUSH bin/hive").returncode, 0)

if __name__ == "__main__":
    unittest.main()
