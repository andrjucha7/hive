"""S8 (Q22): no round starts on a red main; a red main or nightly opens a fix slice.

`gh run list` and `gh run view` come from a stub that prints the JSON files below,
so nothing touches GitHub.
"""
import json
import textwrap
from datetime import datetime, timedelta, timezone

from test_hive import HiveCase

HEAD = "abc1234def5678"
OLD = "0001112223334"


def run(wf, conclusion, sha=HEAD, status="completed", event="push", rid=1, created="2026-12-18T02:00:00Z"):
    return {"workflowName": wf, "conclusion": conclusion, "headSha": sha, "status": status, "event": event,
            "databaseId": rid, "url": f"https://github.com/me/demo/actions/runs/{rid}", "createdAt": created}


class RedMain(HiveCase):
    TOML = HiveCase.TOML + textwrap.dedent("""
        [ci]
        nightly = ["nightly"]
    """)

    def setUp(self):
        super().setUp()
        self.gh_log = self.tmp / "gh.log"
        self.gh_log.write_text("")
        self.runs = self.tmp / "runs.json"
        self.nightly = self.tmp / "nightly.json"
        self.jobs = self.tmp / "jobs.json"
        (self.bin / "gh").write_text(textwrap.dedent(f"""\
            #!/bin/sh
            echo "$@" >> {self.gh_log}
            case "$1 $2" in
              "run list") case "$*" in *--workflow*) cat {self.nightly} ;; *) cat {self.runs} ;; esac ;;
              "run view") cat {self.jobs} ;;
              *) exit 1 ;;
            esac
        """))
        (self.bin / "gh").chmod(0o755)
        self.ci([run("ci", "success")], [run("nightly", "success", event="schedule", rid=50)])
        self.jobs.write_text(json.dumps({"jobs": [{"name": "unit", "conclusion": "failure"},
                                                  {"name": "lint", "conclusion": "success"}]}))
        self.brief = self.tmp / "brief.md"
        self.brief.write_text("# S1: notes\n\nbuild notes\n")

    def ci(self, runs, nightly=None):
        self.runs.write_text(json.dumps(runs))
        if nightly is not None:
            self.nightly.write_text(json.dumps(nightly))

    def spawn(self, sid="s1", *extra):
        return self.hive("spawn", sid, "--task-file", str(self.brief), *extra)


class SpawnOnRedMain(RedMain):
    def test_green_main_spawns(self):
        r = self.spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--branch main", self.gh_log.read_text())

    def test_failed_run_on_mains_head_refuses_a_new_slice(self):
        self.ci([run("ci", "failure", rid=7), run("deploy", "success", rid=6)])
        r = self.spawn()
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.assertIn("main is red", r.stdout)
        self.assertIn("ci", r.stdout)
        self.assertEqual(self.state("s1")["status"], "queued")

    def test_only_the_latest_completed_run_per_workflow_on_the_head_counts(self):
        # ci failed, then a rerun passed on the same commit; an older commit's failure is history
        self.ci([run("ci", "success", rid=9), run("ci", "failure", rid=8), run("ci", "failure", sha=OLD, rid=3)])
        self.assertEqual(self.spawn().returncode, 0)

    def test_a_running_rerun_does_not_hide_the_failure(self):
        self.ci([run("ci", None, status="in_progress", rid=9), run("ci", "failure", rid=8)])
        self.assertEqual(self.spawn().returncode, 75)

    def test_failed_nightly_refuses_a_new_slice(self):
        self.ci([run("ci", "success")], [run("nightly", "failure", event="schedule", rid=51),
                                         run("nightly", "success", event="schedule", rid=50)])
        r = self.spawn()
        self.assertEqual(r.returncode, 75)
        self.assertIn("nightly", r.stdout)

    def test_a_fix_slice_may_start_on_red(self):
        self.ci([run("ci", "failure")])
        self.assertEqual(self.spawn("s1", "--fix").returncode, 0)
        self.assertTrue(self.state("s1")["fix"])
        self.brief.write_text("[fix] main: ci fails on abc1234\n")
        self.assertEqual(self.spawn("s2").returncode, 0, self.state("s2"))

    def test_gh_error_warns_and_spawns(self):
        self.runs.unlink()  # `cat` fails: gh is offline
        r = self.spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("cannot tell whether main is green", r.stderr)

    def test_guard_and_running_slices_are_not_held(self):
        self.assertEqual(self.spawn().returncode, 0)
        self.ci([run("ci", "failure")])
        self.assertEqual(self.hive("spawn", "s1", "--role", "guard", "--claude").returncode, 0)

    def test_main_branch_comes_from_config(self):
        (self.main / ".hive.toml").write_text(self.TOML.replace("[ci]", '[ci]\nmain_branch = "trunk"'))
        self.spawn()
        self.assertIn("--branch trunk", self.gh_log.read_text())


class WatcherOpensFixSlices(RedMain):
    def watch(self):
        r = self.hive("watch", "--once")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_red_main_opens_one_fix_slice_with_the_failure(self):
        self.ci([run("ci", "failure", rid=7)])
        out = self.watch().stdout
        sid = "fix-main-abc1234"
        self.assertIn(sid, out)
        st = self.state(sid)
        self.assertEqual(st["status"], "planned")
        self.assertTrue(st["fix"])
        brief = (self.home / "state/demo/slices" / sid / "brief.md").read_text()
        self.assertTrue(brief.startswith("[fix]"))
        for s in ("ci", "https://github.com/me/demo/actions/runs/7", "unit"):
            self.assertIn(s, brief)
        self.assertNotIn("lint", brief)
        board = (self.home / "state/demo/board.jsonl").read_text()
        self.assertIn(sid, board)
        self.assertIn("main is red", (self.home / "state/demo/events.log").read_text())
        # the queen is told (no live queen here: it lands in her inbox)
        self.assertIn(sid, (self.home / "state/demo/queen-inbox.md").read_text())
        # not spawned
        self.assertNotIn("run --bg", self.hc_log.read_text() if self.hc_log.exists() else "")
        # once per failure
        self.watch()
        self.assertEqual(len([l for l in (self.home / "state/demo/queen-inbox.md").read_text().splitlines() if sid in l]), 1)

    def test_red_nightly_opens_a_dated_fix_slice(self):
        self.ci([run("ci", "success")], [run("nightly", "failure", event="schedule", rid=51)])
        self.watch()
        st = self.state("fix-nightly-2026-12-18")
        self.assertEqual(st["ci"]["workflow"], "nightly")
        self.assertIn("actions/runs/51", st["ci"]["url"])
        self.assertEqual(st["ci"]["jobs"], ["unit"])

    def test_green_opens_nothing(self):
        self.watch()
        self.assertFalse(any(p.name.startswith("fix-") for p in (self.home / "state/demo/slices").iterdir()))


class Quarantine(RedMain):
    def test_quarantine_is_recorded_and_listed(self):
        r = self.hive("quarantine", "tests/test_x.py::test_flaky", "--slice", "fix-main-abc1234", "--days", "3")
        self.assertEqual(r.returncode, 0, r.stderr)
        q = json.loads((self.home / "state/demo/quarantine.json").read_text())
        self.assertEqual(q[0]["test"], "tests/test_x.py::test_flaky")
        self.assertEqual(q[0]["slice"], "fix-main-abc1234")
        out = self.hive("status").stdout
        self.assertIn("tests/test_x.py::test_flaky", out)
        self.assertNotIn("EXPIRED", out)

    def test_at_most_seven_days_and_a_slice(self):
        self.assertNotEqual(self.hive("quarantine", "t1", "--slice", "fix-a", "--days", "8").returncode, 0)
        self.assertNotEqual(self.hive("quarantine", "t1").returncode, 0)
        self.assertEqual(self.hive("quarantine", "t1", "--slice", "fix-a").returncode, 0)
        q = json.loads((self.home / "state/demo/quarantine.json").read_text())
        until = datetime.strptime(q[0]["expires"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        self.assertLess(until - datetime.now(timezone.utc), timedelta(days=7, minutes=1))

    def test_expired_quarantine_is_red_in_status(self):
        old = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "state/demo").mkdir(parents=True, exist_ok=True)
        (self.home / "state/demo/quarantine.json").write_text(json.dumps(
            [{"test": "t1", "slice": "fix-a", "at": old, "expires": old}]))
        out = self.hive("status").stdout
        self.assertIn("EXPIRED", out)
        self.assertIn("t1", out)
        j = json.loads(self.hive("status", "--json").stdout)
        self.assertTrue(j["quarantine"][0]["expired"])


class StatusShowsMain(RedMain):
    def test_status_top_line_says_main_state(self):
        self.assertIn("main: green", self.hive("status").stdout.splitlines()[0])
        self.ci([run("ci", "failure")])
        out = self.hive("status").stdout
        self.assertIn("main: RED", out.splitlines()[0])
        self.assertEqual(json.loads(self.hive("status", "--json").stdout)["main"]["state"], "red")
        self.runs.unlink()
        self.assertIn("main: unknown", self.hive("status").stdout.splitlines()[0])
