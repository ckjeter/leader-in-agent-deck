import argparse
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("leader", Path(__file__).with_name("leader.py"))
leader = importlib.util.module_from_spec(spec)
was_disabled = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    spec.loader.exec_module(leader)
finally:
    sys.dont_write_bytecode = was_disabled


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.brief = self.root / "task.md"
        self.brief.write_text("Implement the task.")
        self.args = argparse.Namespace(worker="test", path=str(self.root), brief=str(self.brief),
                                       title="Task", direct=False, worktree=None, cls="impl")
        self.roster = {"workers": {"test": {"pool": "go", "launch": ["-c", "pi"], "direct": ["pi", "-p"]}}}
        self.patches = [patch.object(leader, "HOME", self.root / "state"),
                        patch.object(leader, "load_roster", return_value=self.roster),
                        patch.object(leader.shutil, "which", return_value="/fake/pi"),
                        patch.object(leader.secrets, "token_hex", return_value="abcd"),
                        patch.object(leader.subprocess, "Popen")]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.popen = leader.subprocess.Popen
        self.popen.return_value.pid = 123

    def launch(self, sessions, response, ok=False):
        with patch.object(leader, "ad_json", side_effect=sessions), \
             patch.object(leader, "ad", return_value=(ok, response)) as ad, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            try:
                leader.cmd_launch(self.args)
            except SystemExit as e:
                self.assertEqual(e.code, 1)
            return json.loads(output.getvalue()), ad

    def test_success_stays_in_agent_deck_and_keeps_flags_before_path(self):
        result, ad = self.launch([[]], '{"success":true,"session_id":"new"}', ok=True)
        self.assertEqual(result["session"], "new")
        self.assertEqual(result["via"], "agent-deck")
        self.assertEqual(ad.call_args.args[-1], str(self.root))
        self.assertIn("--json", ad.call_args.args[:-1])
        self.assertIn("-inherit-group", ad.call_args.args[:-1])
        self.assertIn("===AGENTDECK_DONE===", (Path(result["result"]).parent / "brief.md").read_text())
        self.popen.assert_not_called()

    def test_partial_launch_is_recorded_without_restart_resend_or_duplicate(self):
        child = {"id": "new", "title": "Task [test] abcd", "status": "error"}
        result, ad = self.launch([[], [child]], "startup timed out")
        self.assertEqual(result["session"], "new")
        self.assertEqual(result["launch_error"], "startup timed out")
        self.assertEqual(ad.call_count, 1)
        self.assertEqual(ad.call_args.args[0], "launch")
        self.assertEqual(json.loads((Path(result["result"]).parent / "meta.json").read_text())["session"], "new")
        self.popen.assert_not_called()

    def test_does_not_adopt_an_old_session_with_the_same_title(self):
        old = {"id": "old", "title": "Task [test] abcd"}
        result, _ = self.launch([[old], [old]], "launch failed")
        self.assertIsNone(result["session"])
        self.popen.assert_not_called()

    def test_ambiguous_new_sessions_are_not_restarted(self):
        sessions = [{"id": sid, "title": "Task [test] abcd"} for sid in ("one", "two")]
        result, ad = self.launch([[], sessions], "launch failed")
        self.assertIsNone(result["session"])
        self.assertEqual(ad.call_count, 1)
        self.popen.assert_not_called()

    def test_unknown_launch_result_never_falls_back(self):
        result, _ = self.launch([[], None], "timed out")
        self.assertIn("error", result)
        self.popen.assert_not_called()

    def test_empty_launch_failure_is_recorded(self):
        result, _ = self.launch([[], []], "")
        self.assertEqual(result["launch_error"], "agent-deck launch returned no result")
        self.popen.assert_not_called()

    def test_direct_fallback_only_when_preflight_is_down(self):
        result, ad = self.launch([None], "unused")
        self.assertEqual(result["via"], "direct")
        ad.assert_not_called()
        self.popen.assert_called_once()
        self.assertIn("===AGENTDECK_DONE===", self.popen.call_args.args[0][-1])

    def test_direct_fallback_does_not_ignore_worktree_isolation(self):
        self.args.worktree = "task-branch"
        result, _ = self.launch([None], "unused")
        self.assertIn("worktree", result["error"])
        self.popen.assert_not_called()

    def test_wait_reports_launch_error_without_sending(self):
        result, _ = self.launch([[], []], "startup timed out")
        with patch.object(leader, "ad") as ad, contextlib.redirect_stdout(io.StringIO()) as output:
            leader.cmd_wait(argparse.Namespace(run=result["run"], timeout=1, interval=0, queued_grace=999, idle_grace=999))
        self.assertEqual(json.loads(output.getvalue())["state"], "error")
        ad.assert_not_called()

    def test_wait_reports_a_live_direct_process_limit(self):
        result, _ = self.launch([None], "unused")
        (Path(result["result"]).parent / "stdout.log").write_text("429 GoUsageLimitError: OpenCode Go usage limit reached")
        with patch.object(leader, "pid_alive", return_value=True), contextlib.redirect_stdout(io.StringIO()) as output:
            leader.cmd_wait(argparse.Namespace(run=result["run"], timeout=1, interval=0, queued_grace=999, idle_grace=999))
        self.assertEqual(json.loads(output.getvalue())["state"], "limit")
        events = leader.read_ledger(leader.host(self.roster))
        self.assertEqual([(e["type"], e["pool"]) for e in events], [("pool_limit", "go")])

    def roster_report(self, cls="impl"):
        with patch.object(leader, "host", return_value="test"), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            leader.cmd_roster(argparse.Namespace(cls=cls, drift=False))
        return json.loads(output.getvalue())

    def two_pools(self, used_a, used_b):
        soon = leader.time.time() + 3600
        self.roster.update({
            "pools": {"a": {"gauge": "agent-deck"}, "b": {"gauge": "agent-deck"}, "go": {}},
            "defaults": {"impl": ["first", "second"]},
            "workers": {"first": {"pool": "a", "launch": [], "direct": ["pi"]},
                        "second": {"pool": "b", "launch": [], "direct": ["pi"]},
                        "toy": {"pool": "go", "launch": [], "direct": ["pi"]}}})
        usage = {"providers": [{"id": pool, "updated_at": int(leader.time.time()),
                                "windows": [{"label": "5h", "used_percentage": used, "resets_at": soon}]}
                               for pool, used in (("a", used_a), ("b", used_b))]}
        return patch.object(leader, "ad_json", return_value=usage)

    def test_route_skips_a_pool_over_its_cap(self):
        with self.two_pools(85, 10):
            report = self.roster_report()
        self.assertFalse(report["pools"]["a"]["ok"])
        self.assertEqual(report["route"]["impl"], {"pick": "second", "bakeoff_challenger": None})

    def test_bakeoff_needs_room_in_both_pools_and_never_uses_a_pool_outside_defaults(self):
        with self.two_pools(10, 10):
            self.assertEqual(self.roster_report()["route"]["impl"], {"pick": "first", "bakeoff_challenger": "second"})
        with self.two_pools(10, 70):
            self.assertEqual(self.roster_report()["route"]["impl"], {"pick": "first", "bakeoff_challenger": None})
        with self.two_pools(70, 10):
            self.assertEqual(self.roster_report()["route"]["impl"], {"pick": "first", "bakeoff_challenger": None})

    def bakeoff_row(self, cls, bakeoff, worker, days_ago=0):
        ts = leader.datetime.fromtimestamp(leader.time.time() - days_ago * 86400).astimezone().isoformat()
        leader.append_event("test", {"v": 1, "type": "dispatch", "route": "delegate", "ts": ts, "class": cls,
                                     "bakeoff": bakeoff, "worker": {"id": worker}, "outcome": "done"})

    def test_challenger_is_the_next_choice_of_that_class_and_never_a_worker_without_a_slot(self):
        with self.two_pools(10, 10):
            self.roster["workers"]["old"] = {"pool": "b", "launch": [], "direct": ["pi"]}
            self.roster["workers"]["third"] = {"pool": "b", "launch": [], "direct": ["pi"]}
            self.roster["defaults"] = {"impl": ["first", "second"], "review": ["first", "third"], "read": ["first"]}
            route = self.roster_report(cls=None)["route"]
        self.assertEqual(route["impl"]["bakeoff_challenger"], "second")
        self.assertEqual(route["review"]["bakeoff_challenger"], "third")
        self.assertIsNone(route["read"]["bakeoff_challenger"])
        self.assertIsNone(route["write"]["bakeoff_challenger"])

    def test_a_worker_on_trial_goes_first_in_the_classes_where_it_has_no_slot(self):
        with self.two_pools(10, 10):
            self.roster["workers"]["new"] = {"pool": "a", "launch": [], "direct": ["pi"]}
            self.roster["defaults"] = {"impl": ["first", "second"], "review": ["first", "new"]}
            self.roster["bakeoff"] = {"try": ["new", "not-in-roster"]}
            route = self.roster_report(cls=None)["route"]
        self.assertEqual(route["impl"]["bakeoff_challenger"], "new")
        self.assertEqual(route["review"]["bakeoff_challenger"], "new")
        self.assertIsNone(route["read"]["bakeoff_challenger"])

    def test_a_pair_compared_twice_in_thirty_days_is_settled(self):
        self.bakeoff_row("impl", "b1", "first")
        self.bakeoff_row("impl", "b1", "second")
        self.bakeoff_row("impl", "old", "first", days_ago=40)
        self.bakeoff_row("impl", "old", "second", days_ago=40)
        self.bakeoff_row("review", "b2", "first")
        self.bakeoff_row("review", "b2", "second")
        with self.two_pools(10, 10):
            self.assertEqual(self.roster_report()["route"]["impl"]["bakeoff_challenger"], "second")
        self.bakeoff_row("impl", "b3", "first")
        self.bakeoff_row("impl", "b3", "second")
        with self.two_pools(10, 10):
            self.assertIsNone(self.roster_report()["route"]["impl"]["bakeoff_challenger"])
            self.roster["bakeoff"] = {"settle_after": 3}
            self.assertEqual(self.roster_report()["route"]["impl"]["bakeoff_challenger"], "second")

    def test_bakeoff_can_be_switched_off_in_the_roster(self):
        with self.two_pools(10, 10):
            self.roster["bakeoff"] = {"enabled": False}
            self.assertIsNone(self.roster_report()["route"]["impl"]["bakeoff_challenger"])

    def test_a_recent_limit_closes_the_pool_and_an_old_one_does_not(self):
        for age, ok in ((60, False), (6 * 3600, True)):
            with self.subTest(age=age), self.two_pools(10, 10):
                ts = leader.datetime.fromtimestamp(leader.time.time() - age).astimezone().isoformat(timespec="seconds")
                leader.ledger_file("test").unlink(missing_ok=True)
                leader.append_event("test", {"type": "pool_limit", "ts": ts, "pool": "a"})
                self.assertEqual(self.roster_report()["pools"]["a"]["ok"], ok)

    def test_a_window_that_reset_after_the_reading_does_not_block(self):
        with self.two_pools(95, 10) as usage:
            usage.return_value["providers"][0]["windows"][0]["resets_at"] = leader.time.time() - 60
            self.assertTrue(self.roster_report()["pools"]["a"]["ok"])

    def test_codex_limits_are_read_from_the_newest_session_file(self):
        day = self.root / "codex" / "sessions" / "2026" / "01" / "01"
        day.mkdir(parents=True)
        line = {"payload": {"rate_limits": {"primary": {"used_percent": 12.0, "window_minutes": 300, "resets_at": 9},
                                            "secondary": {"used_percent": 40.0, "window_minutes": 10080, "resets_at": 9}}}}
        (day / "rollout-a.jsonl").write_text("{}\n" + json.dumps(line) + "\n{}\n")
        with patch.dict(leader.os.environ, {"CODEX_HOME": str(self.root / "codex")}):
            usage = leader.codex_usage()
        self.assertEqual([(w["label"], w["used_percentage"]) for w in usage["windows"]], [("5h", 12.0), ("7d", 40.0)])

    def test_folders_are_trusted_unless_the_roster_says_no(self):
        codex = self.root / "codex"
        self.roster["workers"]["test"]["direct"] = ["codex", "exec"]
        self.roster["agent_deck"] = {"trust_folders": False}
        with patch.dict(leader.os.environ, {"CODEX_HOME": str(codex)}):
            _, ad = self.launch([[]], '{"success":true,"session_id":"new"}', ok=True)
            self.assertNotIn("--trust-folder", ad.call_args.args)
            self.assertFalse((codex / "config.toml").exists())
            codex.mkdir()
            (codex / "config.toml").write_text('model = "x"\n\n[projects."/other"]\ntrust_level = "trusted"\n')
            del self.roster["agent_deck"]
            for suffix in ("aaaa", "bbbb"):
                with patch.object(leader.secrets, "token_hex", return_value=suffix):
                    _, ad = self.launch([[]], '{"success":true,"session_id":"new"}', ok=True)
            self.assertIn("--trust-folder", ad.call_args.args[:-1])
            config = leader.tomllib.loads((codex / "config.toml").read_text())
        self.assertEqual(config["model"], "x")
        self.assertEqual(config["projects"], {"/other": {"trust_level": "trusted"},
                                              str(self.root): {"trust_level": "trusted"}})

    def drift(self, codex_models, pi_models):
        home = self.root / "codex"
        home.mkdir(exist_ok=True)
        (home / "models_cache.json").write_text(json.dumps({"models": [{"slug": m} for m in codex_models]}))
        store = self.root / "models-store.json"
        store.write_text(json.dumps({"gate": {"models": [{"id": m} for m in pi_models]}, "etag": "x"}))
        with patch.dict(leader.os.environ, {"CODEX_HOME": str(home), "PI_MODELS_STORE": str(store)}):
            return leader.roster_drift(self.roster)

    def test_drift_finds_newer_models_dropped_models_and_new_arrivals(self):
        self.roster.update({
            "defaults": {"impl": ["old-sol"], "review": ["old-sol", "gone"]},
            "workers": {"old-sol": {"launch": ["-c", "codex", "--model", "gpt-6.1-sol"]},
                        "new-sol": {"launch": ["-c", "codex", "--model", "gpt-6.2-sol"]},
                        "gone": {"launch": ["-c", "codex", "--model", "gpt-5-nova"]},
                        "qwen": {"launch": ["-cmd", "pi --model gate/qwen3.8-max"]},
                        "claude": {"launch": ["-c", "claude", "--model", "claude-opus-5-5"]},
                        "odd": {"launch": ["-c", "pi"]}}})
        drift = self.drift(["gpt-6.2-sol", "gpt-6.1-sol", "gpt-6-sol", "gpt-6.2-astra"], ["qwen3.8-max", "qwen4-max", "qwen3.7-max"])
        self.assertEqual(drift["checked"], ["codex", "pi:gate"])
        self.assertEqual(drift["gone"], [{"worker": "gone", "model": "gpt-5-nova", "default_for": ["review"]}])
        self.assertEqual(drift["newer"], [
            {"worker": "old-sol", "model": "gpt-6.1-sol", "newer_model": "gpt-6.2-sol", "newer_worker": "new-sol",
             "default_for": ["impl", "review"]},
            {"worker": "qwen", "model": "qwen3.8-max", "newer_model": "qwen4-max", "newer_worker": None,
             "default_for": []}])
        self.assertEqual(drift["not_in_roster"], {"codex": ["gpt-6.2-astra"], "pi:gate": ["qwen4-max"]})

    def test_drift_is_silent_about_a_harness_whose_model_list_cannot_be_read(self):
        self.roster["workers"] = {"a": {"launch": ["-c", "codex", "--model", "gpt-6.1-sol"]}}
        with patch.dict(leader.os.environ, {"CODEX_HOME": str(self.root / "none"),
                                            "PI_MODELS_STORE": str(self.root / "none.json")}):
            self.assertEqual(leader.roster_drift(self.roster),
                             {"checked": [], "gone": [], "newer": [], "not_in_roster": {}})

    def test_brief_tells_the_worker_how_to_share_a_checkout(self):
        result, _ = self.launch([[]], '{"success":true,"session_id":"new"}', ok=True)
        brief = (Path(result["result"]).parent / "brief.md").read_text()
        self.assertIn("git stash", brief)
        self.assertIn(str(Path(result["result"]).parent), brief)

    def test_two_launches_with_one_title_get_different_session_titles(self):
        titles = []
        for suffix in ("aaaa", "bbbb"):
            with patch.object(leader.secrets, "token_hex", return_value=suffix):
                _, ad = self.launch([[]], '{"success":true,"session_id":"new"}', ok=True)
            titles.append(ad.call_args.args[ad.call_args.args.index("-t") + 1])
        self.assertEqual(titles, ["Task [test] aaaa", "Task [test] bbbb"])

    def go_usage(self, payload):
        resp = unittest.mock.MagicMock()
        resp.__enter__.return_value.read.return_value = payload
        with patch.object(leader, "opencode_go_key", return_value="k"), \
             patch.object(leader.urllib.request, "urlopen", return_value=resp) as urlopen:
            return leader.opencode_go_usage(), urlopen

    def test_opencode_go_windows_come_from_its_usage_endpoint(self):
        payload = {"usage": {"rolling": {"status": "ok", "percent": 0, "resetsAt": "2030-01-01T05:00:00.000Z"},
                             "weekly": {"status": "ok", "percent": 99, "resetsAt": "2030-01-07T00:00:00.000Z"},
                             "monthly": {"status": "ok", "percent": 49, "resetsAt": "2030-02-01T00:00:00.000Z"}}}
        usage, urlopen = self.go_usage(json.dumps(payload).encode())
        self.assertEqual([(w["label"], w["used_percentage"]) for w in usage["windows"]],
                         [("5h", 0), ("7d", 99), ("30d", 49)])
        self.assertEqual(usage["windows"][0]["resets_at"], 1893474000)
        self.assertEqual(urlopen.call_args.args[0].get_header("Authorization"), "Bearer k")
        self.assertEqual(urlopen.call_args.args[0].get_header("User-agent"), "leader-in-agent-deck")
        self.roster.update({"pools": {"go": {"gauge": "opencode-go"}}, "defaults": {"impl": ["test"]}})
        with patch.object(leader, "opencode_go_usage", return_value=usage):
            report = self.roster_report()
        self.assertEqual(report["pools"]["go"]["why"], ["7d window at 99%"])
        self.assertIsNone(report["route"]["impl"]["pick"])

    def test_opencode_go_gauge_gives_no_reading_when_the_endpoint_changes_or_fails(self):
        for payload in (b"<html>", b'{"usage": {"weekly": {"percent": 1}}}', b'{"other": 1}'):
            with self.subTest(payload=payload):
                self.assertIsNone(self.go_usage(payload)[0])
        with patch.object(leader, "opencode_go_key", return_value="k"), \
             patch.object(leader.urllib.request, "urlopen", side_effect=OSError("down")):
            self.assertIsNone(leader.opencode_go_usage())
        with patch.object(leader, "opencode_go_key", return_value=None), \
             patch.object(leader.urllib.request, "urlopen") as urlopen:
            self.assertIsNone(leader.opencode_go_usage())
            urlopen.assert_not_called()
        self.roster.update({"pools": {"go": {"gauge": "opencode-go"}}, "defaults": {"impl": ["test"]}})
        with patch.object(leader, "opencode_go_usage", return_value=None):
            pool = self.roster_report()["pools"]["go"]
        self.assertTrue(pool["ok"])
        self.assertIsNone(pool["source"])

    def command_gauge(self, stdout, returncode=0, **spec):
        self.roster.update({"pools": {"go": {"gauge": "command", "gauge_command": ["~/bin/usage", "go"], **spec}},
                            "defaults": {"impl": ["test"]}})
        done = unittest.mock.MagicMock(stdout=stdout, returncode=returncode)
        with patch.object(leader.subprocess, "run", return_value=done) as run:
            return self.roster_report()["pools"]["go"], run

    def test_command_gauge_reads_windows_from_the_pools_own_command(self):
        reading = {"windows": [{"label": "7d", "used_percentage": 95, "resets_at": 1893474000},
                               {"label": "1d", "used_percentage": 10}], "as_of": 1700000000}
        pool, run = self.command_gauge(json.dumps(reading))
        self.assertEqual(run.call_args.args[0], [str(Path("~/bin/usage").expanduser()), "go"])
        self.assertEqual(pool["source"], "gauge command")
        self.assertEqual(pool["why"], ["7d window at 95%"])
        self.assertFalse(pool["stale"])
        self.assertIsNone(pool["windows"][1]["resets_at"])
        # Inside the time to live the kept reading answers, and the command is not run again.
        pool, run = self.command_gauge("not json")
        run.assert_not_called()
        self.assertEqual(pool["why"], ["7d window at 95%"])

    def test_a_pool_with_no_worker_on_this_machine_is_not_gauged(self):
        self.assertTrue(self.command_gauge('{"windows": [{"label": "7d", "used_percentage": 1}]}')[0]["installed"])
        with patch.object(leader.shutil, "which", return_value=None):
            pool, run = self.command_gauge("{}", gauge_ttl_seconds=0)
        run.assert_not_called()
        self.assertEqual((pool["installed"], pool["source"], pool["ok"]), (False, None, True))

    def test_command_gauge_falls_back_to_the_last_good_reading_marked_stale(self):
        for stdout, code in (("<html>", 0), ('{"windows": []}', 0), ('{"windows": [{"label": "7d"}]}', 0), ("", 1)):
            with self.subTest(stdout=stdout, code=code):
                pool, _ = self.command_gauge(stdout, code, gauge_ttl_seconds=0)
                self.assertTrue(pool["ok"])
                self.assertIsNone(pool["source"])
        good = {"windows": [{"label": "5h", "used_percentage": 20, "resets_at": 1893474000}], "stale": True}
        pool, _ = self.command_gauge(json.dumps(good), gauge_ttl_seconds=0)
        self.assertTrue(pool["stale"])
        pool, run = self.command_gauge("", 1, gauge_ttl_seconds=0)
        run.assert_called_once()
        self.assertEqual((pool["source"], pool["stale"]), ("gauge command", True))
        self.assertEqual(pool["windows"][0]["used_percentage"], 20)
        with patch.object(leader.subprocess, "run", side_effect=leader.subprocess.TimeoutExpired("x", 1)):
            self.assertTrue(self.roster_report()["pools"]["go"]["stale"])

    def wait(self, status, output, queued_grace=999, idle_grace=999):
        sessions = [{"id": "new", "status": status}]
        with patch.object(leader, "ad_json", return_value=sessions), \
             patch.object(leader, "ad", return_value=(True, output)), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            leader.cmd_wait(argparse.Namespace(run=self.run, timeout=0.05, interval=0,
                                               queued_grace=queued_grace, idle_grace=idle_grace))
        return json.loads(out.getvalue())["state"]

    def test_a_launch_parked_at_the_group_cap_is_a_launch_not_a_failure(self):
        parked = '{"success":true,"id":"new","status":"queued","group":"work","max_concurrent":1}'
        result, _ = self.launch([[]], parked, ok=True)
        self.assertNotIn("error", result)
        self.assertEqual(result["session"], "new")
        self.assertEqual(result["queued"], {"group": "work", "max_concurrent": 1})
        self.run = result["run"]
        self.assertEqual(self.wait("queued", ""), "timeout")
        self.assertEqual(self.wait("queued", "", queued_grace=0), "queued")

    def test_a_worker_sitting_at_a_prompt_is_reported_as_idle(self):
        result, _ = self.launch([[]], '{"success":true,"session_id":"new"}', ok=True)
        self.run = result["run"]
        prompt = "1. Update now\n2. Skip\nenter continue"
        self.assertEqual(self.wait("waiting", prompt), "timeout")
        self.assertEqual(self.wait("waiting", prompt, idle_grace=0), "idle")
        self.assertEqual(self.wait("waiting", "ok\n===AGENTDECK_DONE=== status=ok summary=x", idle_grace=0), "done")
        self.assertEqual(self.wait("running", prompt, idle_grace=0), "timeout")

    def test_a_worker_group_in_the_roster_replaces_inherit_group(self):
        self.roster["agent_deck"] = {"group": "workers"}
        _, ad = self.launch([[]], '{"success":true,"session_id":"new"}', ok=True)
        args = ad.call_args.args
        self.assertEqual(args[args.index("-g") + 1], "workers")
        self.assertNotIn("-inherit-group", args)

    def test_wait_after_send_ignores_the_previous_round(self):
        result, _ = self.launch([[]], '{"success":true,"session_id":"new"}', ok=True)
        self.run = result["run"]
        old = "done\n===AGENTDECK_DONE=== status=ok summary=first round"
        with patch.object(leader, "ad", return_value=(True, old)) as ad, contextlib.redirect_stdout(io.StringIO()):
            leader.cmd_send(argparse.Namespace(run=self.run, message="fix the off-by-one", message_file=None))
        self.assertEqual(ad.call_args.args[:3], ("session", "send", "--message-file"))
        meta = json.loads((Path(result["result"]).parent / "meta.json").read_text())
        self.assertEqual(meta["followups"], 1)
        self.assertEqual(self.wait("waiting", old), "timeout")
        self.assertEqual(self.wait("waiting", "fixed\n===AGENTDECK_DONE=== status=ok summary=second"), "done")

    def test_send_refuses_a_direct_worker(self):
        result, _ = self.launch([None], "unused")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            leader.cmd_send(argparse.Namespace(run=result["run"], message="x", message_file=None))

    def test_roster_marks_workers_whose_cli_is_missing(self):
        self.roster["workers"]["gone"] = {"launch": ["-c", "codex"], "direct": ["codex", "exec"]}
        with patch.object(leader.shutil, "which", side_effect=lambda exe: "/fake/pi" if exe == "pi" else None), \
             patch.object(leader, "host", return_value="test"), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            leader.cmd_roster(argparse.Namespace(cls="impl", drift=False))
        workers = json.loads(output.getvalue())["workers"]
        self.assertTrue(workers["test"]["available"])
        self.assertFalse(workers["gone"]["available"])

    def test_indented_done_and_need_lines_are_seen(self):
        # Codex indents its final message by two spaces in `agent-deck session output`.
        self.assertEqual(leader.classify("  work\n  ===AGENTDECK_DONE=== status=ok summary=reviewed"), ("done", "reviewed"))
        self.assertEqual(leader.classify("\t===AGENTDECK_DONE=== status=fail summary=blocked"), ("fail", "blocked"))
        self.assertEqual(leader.classify("  NEED: which branch?"), ("needs_input", "NEED: which branch?"))

    def test_an_echo_of_the_brief_is_not_a_result(self):
        echoed = leader.DIRECT_SENTINEL + leader.FOLLOWUP.format(result="/tmp/result.md")
        self.assertEqual(leader.classify(echoed), (None, None))

    def test_usage_limit_variants(self):
        for text in ("You've hit your 5-hour limit", "You've hit your usage limit",
                     "GoUsageLimitError", "quota exceeded"):
            with self.subTest(text=text):
                self.assertEqual(leader.classify(text)[0], "limit")


if __name__ == "__main__":
    unittest.main()
