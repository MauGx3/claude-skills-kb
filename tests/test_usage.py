"""Tests for the skill-usage pipeline (hook logger, collector, report, hook installer).

Run: python3 -m unittest discover -s tests -v
Every test uses temporary trees and a temporary HOME, so the real ~/.claude is never read or written.
"""
import ast, datetime, io, json, os, shutil, subprocess, sys, tempfile, time, unittest
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)
import kb_common  # noqa: E402
import install_hooks  # noqa: E402

UTC = datetime.timezone.utc
PY = sys.executable


def run(args, env=None, stdin=None):
    e = dict(os.environ, **(env or {}))
    return subprocess.run([PY, *args], input=stdin, capture_output=True, text=True, env=e, cwd=ROOT)


def ago(days, base=None):
    base = base or datetime.datetime.now(UTC)
    return (base - datetime.timedelta(days=days)).isoformat(timespec="seconds")


def at(day_offset_seconds):
    """Fixed timestamp for merge tests (a day in the past, so the window never excludes it)."""
    base = datetime.datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
    return (base + datetime.timedelta(seconds=day_offset_seconds)).isoformat(timespec="seconds")


def skill(i, plugin=None, enabled=True, source=None):
    plugin = plugin if plugin is not None else (i.split(":")[0] if ":" in i else None)  # "p:a" belongs to plugin p
    rec = {"id": i, "invoke_as": i, "name": i.split(":")[-1], "plugin": plugin, "description": "",
           "enabled": enabled}
    if source:
        rec["source"] = source
    return rec


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")


class KB:
    """A tiny knowledge-base tree with the files skill_usage.py and render_docs.py read."""

    def __init__(self, skills, routing=None, overlaps=None, disable=(), manual=(), keep=None, claude_md="# rules\n"):
        self.root = tempfile.mkdtemp()
        os.makedirs(f"{self.root}/catalog")
        os.makedirs(f"{self.root}/config")
        cat = {"generated_at": "2026-12-01T00:00:00+00:00", "counts": {"skills": len(skills)},
               "skills": skills, "commands": [], "agents": [], "plugins": []}
        self._w("catalog/skills-catalog.json", json.dumps(cat))
        self._w("catalog/enabled-skills.txt", "".join(s["invoke_as"] + "\n" for s in skills if s["enabled"]))
        cfg = {"version": 1, "rules": [], "categories": {}, "routing": routing or [], "overlaps": overlaps or {},
               "mcp_dependencies": {"connected": [], "failed_this_session": [], "skills_needing_mcp": {}, "note": ""}}
        self._w("config/skills-config.yaml", json.dumps(cfg))  # JSON is valid YAML
        prof = {"version": 1, "disable": [{"name": n, "reason": "t"} for n in disable],
                "manual": [{"name": n, "action": "by hand"} for n in manual],
                "keep": [{"name": n, "reason": r} for n, r in (keep or {}).items()]}
        self._w("config/plugin-profile.yaml", json.dumps(prof))
        self._w("CLAUDE.md", claude_md)

    def _w(self, rel, text):
        with open(os.path.join(self.root, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def report(self, events_path, *extra):
        r = run([os.path.join(SCRIPTS, "skill_usage.py"), "--events", events_path, "--root", self.root, "--json",
                 *extra])
        return r, (json.loads(r.stdout) if r.returncode == 0 else None)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


def merged_row(skill_id, ts, session="s1", sources=("hook",)):
    return {"ts": ts, "skill": skill_id, "source": sources[0], "session_id": session, "hostname": "H",
            "sources": sorted(sources)}


class HookLogger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.log = os.path.join(self.tmp, "nested", "skill-usage.jsonl")
        self.env = {"SKILL_USAGE_LOG": self.log, "HOME": self.tmp}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def hook(self, payload, env=None):
        stdin = payload if isinstance(payload, str) else json.dumps(payload)
        return run([os.path.join(SCRIPTS, "log_skill_use.py")], env=env or self.env, stdin=stdin)

    def lines(self):
        if not os.path.exists(self.log):
            return []
        return [json.loads(x) for x in read(self.log).splitlines() if x.strip()]

    def test_1_hook_logger_writes_one_json_line(self):
        r = self.hook({"session_id": "s1", "tool_name": "Skill", "tool_input": {"skill": "superpowers:systematic-debugging"}})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        rows = self.lines()
        self.assertEqual(len(rows), 1)
        self.assertEqual(set(rows[0]), {"ts", "skill", "source", "session_id", "hostname"})
        self.assertEqual(rows[0]["skill"], "superpowers:systematic-debugging")
        self.assertEqual(rows[0]["source"], "hook")
        self.assertEqual(rows[0]["session_id"], "s1")
        ts = datetime.datetime.fromisoformat(rows[0]["ts"])
        self.assertLess(abs((datetime.datetime.now(UTC) - ts).total_seconds()), 60)

    def test_1b_alias_and_whitespace_are_canonicalised(self):
        self.hook({"session_id": "s", "tool_name": "Skill", "tool_input": {"skill": "startup-hook-skill"}})
        self.hook({"session_id": "s", "tool_name": "Skill", "tool_input": {"skill": "  superpowers:writing-plans  "}})
        self.assertEqual([r["skill"] for r in self.lines()], ["session-start-hook", "superpowers:writing-plans"])

    def test_2_empty_stdin_exits_zero(self):
        r = self.hook("")
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertFalse(os.path.exists(self.log))

    def test_3_malformed_payloads_exit_zero_and_write_nothing(self):
        bad = ["not json", {"tool_name": "Skill"}, {"tool_name": "Skill", "tool_input": {}},
               {"tool_name": "Skill", "tool_input": {"skill": ""}}, {"tool_name": "Skill", "tool_input": {"skill": 42}},
               {"tool_name": "Skill", "tool_input": "oops"}]
        for payload in bad:
            r = self.hook(payload)
            self.assertEqual((r.returncode, r.stdout), (0, ""), payload)
        self.assertEqual(self.lines(), [])

    def test_4_ignores_non_skill_tools(self):
        r = self.hook({"tool_name": "Bash", "tool_input": {"command": "ls", "skill": "superpowers:writing-plans"}})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.lines(), [])

    def test_5_unwritable_log_drops_silently(self):
        blocker = os.path.join(self.tmp, "afile")
        open(blocker, "w").close()  # a file where a directory is needed: makedirs fails
        r = self.hook({"session_id": "s", "tool_name": "Skill", "tool_input": {"skill": "p:a"}},
                      env={"SKILL_USAGE_LOG": os.path.join(blocker, "skill-usage.jsonl")})
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_6_hook_is_fast(self):
        start = time.perf_counter()
        r = self.hook({"session_id": "s", "tool_name": "Skill", "tool_input": {"skill": "p:a"}})
        self.assertEqual(r.returncode, 0)
        self.assertLess(time.perf_counter() - start, 1.0)  # generous bound; the 100 ms goal is a manual check


class Collector(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "merged.jsonl")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def collect(self, log=None, transcripts=None, window=None):
        args = [os.path.join(SCRIPTS, "collect_usage.py"), "--log", log or os.path.join(self.tmp, "none.jsonl"),
                "--transcripts", transcripts or os.path.join(self.tmp, "no-transcripts"), "--out", self.out, "--json"]
        if window is not None:
            args += ["--dedup-window-seconds", str(window)]
        r = run(args)
        return r, (json.loads(r.stdout) if r.returncode == 0 else None)

    def merged(self):
        return [json.loads(x) for x in read(self.out).splitlines() if x.strip()]

    def test_7_transcript_parser_extracts_skill_ids(self):
        tdir = os.path.join(self.tmp, "t")
        rows = [
            {"type": "message", "timestamp": at(0), "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "p:a"}}]}},
            {"type": "message", "timestamp": at(300), "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "p:b"}}]}},
            {"type": "message", "timestamp": at(400), "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}},
            "this is not json",
            {"type": "summary"},
            {"type": "message", "timestamp": at(500), "message": {"content": "plain string"}},
            {"type": "message", "timestamp": at(600), "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {}}]}},
            {"type": "message", "timestamp": "not-a-date", "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "p:c"}}]}},
            {"type": "message", "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "p:d"}}]}},
        ]
        jsonl(os.path.join(tdir, "proj", "sess1.jsonl"), rows)
        r, stats = self.collect(transcripts=tdir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(stats["transcript_events"], 4)
        self.assertEqual(stats["skipped_no_skill_field"], 1)
        self.assertEqual(stats["timestamp_fallback_to_mtime"], 2)
        self.assertEqual(stats["transcript_files_scanned"], 1)
        self.assertEqual(stats["transcript_files_unreadable"], 0)
        merged = self.merged()
        self.assertEqual(sorted(m["skill"] for m in merged), ["p:a", "p:b", "p:c", "p:d"])
        self.assertTrue(all(m["session_id"] == "sess1" and m["sources"] == ["transcript"] for m in merged))

    def test_9_dedup_collapses_twins_and_keeps_chains(self):
        tdir = os.path.join(self.tmp, "t")
        log = os.path.join(self.tmp, "hook.jsonl")
        jsonl(log, [
            {"ts": at(0), "skill": "p:a", "source": "hook", "session_id": "s1", "hostname": "H"},
            {"ts": at(0), "skill": "p:x", "source": "hook", "session_id": "s3", "hostname": "H"},
            {"ts": at(100), "skill": "p:x", "source": "hook", "session_id": "s3", "hostname": "H"},
            {"ts": at(250), "skill": "p:x", "source": "hook", "session_id": "s3", "hostname": "H"},
        ])
        jsonl(os.path.join(tdir, "s1.jsonl"), [
            {"timestamp": at(30), "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "p:a"}}]}},
            {"timestamp": at(130), "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "p:a"}}]}},
        ])
        jsonl(os.path.join(tdir, "s2.jsonl"), [
            {"timestamp": at(130), "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "p:a"}}]}},
        ])
        r, stats = self.collect(log=log, transcripts=tdir)
        self.assertEqual(r.returncode, 0, r.stderr)
        # s1: hook@0 keeps; transcript@30 collapses into it; transcript@130 is 130 s after the kept event, so kept.
        # s2 transcript@130 is a different session, so kept. Chain s3: 0 and 250 kept; 100 collapses into 0.
        s1 = sorted(m["ts"] for m in self.merged() if m["session_id"] == "s1")
        self.assertEqual(s1, [at(0), at(130)])
        twin = [m for m in self.merged() if m["session_id"] == "s1" and m["ts"] == at(0)][0]
        self.assertEqual(twin["sources"], ["hook", "transcript"])
        self.assertEqual(sorted(m["ts"] for m in self.merged() if m["session_id"] == "s3"), [at(0), at(250)])
        self.assertEqual(stats["merged_events"], 5)  # 7 events in, 2 collapsed
        self.assertEqual(stats["collapsed_duplicates"], 2)

    def test_10_merge_stats_shape_and_identity(self):
        log = os.path.join(self.tmp, "hook.jsonl")
        jsonl(log, [{"ts": at(0), "skill": "p:a", "source": "hook", "session_id": "s", "hostname": "H"}, "{torn"])
        r, stats = self.collect(log=log)
        expected = {"hook_events", "transcript_events", "merged_events", "collapsed_duplicates", "dropped_unparseable",
                    "skipped_no_skill_field", "timestamp_fallback_to_mtime", "transcript_files_scanned",
                    "transcript_files_unreadable", "first_event", "last_event"}
        self.assertTrue(expected.issubset(stats))
        self.assertEqual(stats["hook_events"] + stats["transcript_events"] - stats["merged_events"]
                         - stats["dropped_unparseable"], stats["collapsed_duplicates"])

    def test_11_torn_line_is_tolerated(self):
        log = os.path.join(self.tmp, "hook.jsonl")
        jsonl(log, ['{"ts": "2026-12-01T10:00:00+00:00", "skill": "p:a", "source": "ho',
                    {"ts": at(0), "skill": "p:a", "source": "hook", "session_id": "s", "hostname": "H"}])
        r, stats = self.collect(log=log)
        self.assertEqual(r.returncode, 0)
        self.assertEqual((stats["merged_events"], stats["dropped_unparseable"]), (1, 1))

    def test_12_missing_inputs_are_zero_not_errors(self):
        r, stats = self.collect()
        self.assertEqual(r.returncode, 0)
        self.assertEqual((stats["merged_events"], stats["transcript_files_scanned"]), (0, 0))
        r2 = run([os.path.join(SCRIPTS, "skill_usage.py"), "--events", os.path.join(self.tmp, "nope.jsonl")])
        self.assertEqual(r2.returncode, 2)
        self.assertIn("no usage data", r2.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "usage")))


class Report(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def events(self, rows):
        path = os.path.join(self.tmp, "merged.jsonl")
        jsonl(path, rows)
        return path

    def test_13_classifies_used_never_used_unknown(self):
        kb = KB([skill("p:a"), skill("p:b"), skill("p:c", enabled=False), skill("q:d")])
        try:
            ev = self.events([merged_row("p:a", ago(10 - i)) for i in range(3)]
                             + [merged_row("p:c", ago(5)), merged_row("zzz:gone", ago(4)), merged_row("zzz:gone", ago(3))])
            r, rep = kb.report(ev)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(rep["totals"]["unique_skills_used"], 3)
            self.assertEqual(rep["totals"]["enabled_never_used"], 2)
            self.assertEqual([x["id"] for x in rep["never_used"]], ["p:b", "q:d"])
            self.assertEqual([(x["id"], x["count"]) for x in rep["unknown"]], [("zzz:gone", 2)])
            used = {x["id"]: x for x in rep["per_skill"]}
            self.assertEqual(used["p:a"]["count"], 3)
            self.assertFalse(used["p:c"]["enabled"])
            pp = {x["plugin"]: x for x in rep["per_plugin"]}
            self.assertEqual((pp["p"]["skills_enabled"], pp["p"]["skills_used"], pp["p"]["skills_never_used"]), (2, 1, 1))
            self.assertEqual((pp["q"]["skills_never_used"], pp["q"]["all_unused"]), (1, True))
        finally:
            kb.cleanup()

    def test_14_window_filtering(self):
        kb = KB([skill("p:a"), skill("p:old")])
        try:
            old, recent = ago(100), ago(5)  # compute once: two calls can differ by a second
            ev = self.events([merged_row("p:a", old), merged_row("p:a", recent), merged_row("p:old", old)])
            r, rep = kb.report(ev)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(rep["per_skill"][0]["count"], 1)
            self.assertEqual(rep["per_skill"][0]["first_used"], recent)
            self.assertIn("p:old", [x["id"] for x in rep["never_used"]])
            self.assertEqual(rep["coverage"]["first_event"], old)
        finally:
            kb.cleanup()

    def test_15_refuses_proposal_when_coverage_short(self):
        kb = KB([skill("p:a"), skill("p:b")])
        try:
            ev = self.events([merged_row("p:a", ago(5)), merged_row("p:a", ago(0))])
            r, rep = kb.report(ev)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(rep["prune_proposal"]["coverage_ok"])
            self.assertEqual(rep["prune_proposal"]["whole_plugin_candidates"], [])
            r2, rep2 = kb.report(ev, "--allow-short-coverage")
            self.assertTrue(rep2["prune_proposal"]["coverage_ok"])
            # Markdown mode carries the warning and omits the proposal section
            md = os.path.join(self.tmp, "out")
            r3 = run([os.path.join(SCRIPTS, "skill_usage.py"), "--events", ev, "--root", kb.root, "--out-dir", md])
            self.assertEqual(r3.returncode, 0, r3.stderr)
            text = read(os.path.join(md, "skill-usage.md"))
            self.assertIn("## Coverage warning", text)
            self.assertIn("is below the 30-day minimum", text)
            self.assertNotIn("## Prune proposal", text)
        finally:
            kb.cleanup()

    def test_16_empty_datasets_exit_two_and_write_nothing(self):
        for body in ["", "\n\n   \n"]:
            path = self.events([])
            with open(path, "w") as f:
                f.write(body)
            r = run([os.path.join(SCRIPTS, "skill_usage.py"), "--events", path, "--out-dir", os.path.join(self.tmp, "u")])
            self.assertEqual(r.returncode, 2)
            self.assertIn("no usage data", r.stderr)
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "u")))

    def test_17_proposal_guards(self):
        skills = [skill("p:used"), skill("p:unused"),
                  skill("r:x"), skill("r:y"),
                  skill("s:x"), skill("s:y"),
                  skill("t:x"),
                  skill("u:x"),
                  skill("w:x"), skill("skill-router", plugin="w")]
        kb = KB(skills, disable=["s"], manual=["t"], keep={"u": "keep on purpose"})
        try:
            ev = self.events([merged_row("p:used", ago(40)), merged_row("p:used", ago(0))])
            r, rep = kb.report(ev)
            self.assertEqual(r.returncode, 0, r.stderr)
            p = rep["prune_proposal"]
            self.assertTrue(p["coverage_ok"])
            whole = [c["plugin"] for c in p["whole_plugin_candidates"]]
            self.assertEqual(whole, ["r"])
            self.assertRegex(p["whole_plugin_candidates"][0]["profile_entry"]["reason"],
                             r"^Never used: 0 of 2 enabled skills invoked in 90 days \(\d{4}-\d{2}-\d{2} – \d{4}-\d{2}-\d{2}\); coverage \d+ days\.$")
            single = [c["id"] for c in p["single_skill_candidates"]]
            self.assertIn("p:unused", single)
            self.assertNotIn("p:used", single)
            self.assertFalse({"s:x", "s:y", "t:x", "u:x", "w:x", "r:x"} & set(single))
            needs = {n["id"]: n["reason"] for n in p["needs_decision"]}
            self.assertIn("t", needs)
            self.assertIn("manual", needs["t"])
            self.assertIn("w", needs)
            self.assertIn("skill-router", needs["w"])
            prot = {x["id"] for x in p["protected"]}
            self.assertIn("u", prot)
            self.assertIn("skill-router", prot)
            self.assertNotIn("skill-router", single)
        finally:
            kb.cleanup()

    def test_18_routes_need_fallbacks_and_match_render_docs(self):
        skills = [skill("p:used"), skill("p:only"), skill("p:gone"), skill("p:kept"), skill("p:clean")]
        routing = [
            {"intent": "Do X", "use": ["p:only"]},
            {"intent": "Do Y", "use": ["p:gone"], "alternates": ["p:kept", "p:clean"]},
        ]
        overlaps = {"topic": {"primary": "p:gone", "others": ["p:kept"]}}
        kb = KB(skills, routing=routing, overlaps=overlaps)
        try:
            ev = self.events([merged_row("p:used", ago(40)), merged_row("p:used", ago(0)), merged_row("p:kept", ago(1))])
            r, rep = kb.report(ev)
            self.assertEqual(r.returncode, 0, r.stderr)
            p = rep["prune_proposal"]
            needs = {n["id"]: n["reason"] for n in p["needs_decision"]}
            self.assertIn("Do X", needs["p:only"])
            self.assertIn("overlap primary", needs["p:gone"])
            clean = {c["id"]: c for c in p["single_skill_candidates"]}
            self.assertEqual(clean["p:clean"]["removals"]["routes"], ["Do Y"])
            self.assertNotIn("p:gone", clean)
            # Cross-check: apply the removal to a copy and let the real validator accept it.
            routing[1]["alternates"] = ["p:kept"]
            cfg_path = os.path.join(kb.root, "config", "skills-config.yaml")
            with open(cfg_path, "w") as f:
                f.write(json.dumps({"version": 1, "rules": [], "categories": {}, "routing": routing,
                                    "overlaps": overlaps,
                                    "mcp_dependencies": {"connected": [], "failed_this_session": [],
                                                         "skills_needing_mcp": {}, "note": ""}}))
            check = run([os.path.join(SCRIPTS, "render_docs.py"), "--check"], env={"KB_ROOT": kb.root})
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        finally:
            kb.cleanup()


class HookInstaller(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.settings = os.path.join(self.tmp, "dir with space", "settings.json")
        self.script = os.path.join(ROOT, "scripts", "log_skill_use.py")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def install(self, *extra):
        return run([os.path.join(SCRIPTS, "install_hooks.py"), "--settings", self.settings, "--script", self.script, *extra])

    def data(self):
        return json.loads(read(self.settings))

    def test_19_install_merges_idempotent_and_removes_only_ours(self):
        r = self.install()  # (a) no settings file: created
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("installed hook", r.stdout)
        cmd = self.data()["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("log_skill_use.py", cmd)
        self.assertTrue(cmd.startswith("python3 \""))
        self.assertIn(" ", self.settings)  # the path with a space is double-quoted in the command
        with open(self.settings, "rb") as f:
            before = f.read()
        r2 = self.install()  # (b) idempotent
        self.assertIn("unchanged", r2.stdout)
        with open(self.settings, "rb") as f:
            self.assertEqual(f.read(), before)
        # (c) existing keys and hooks are preserved
        data = self.data()
        data["enabledPlugins"] = {"zizi-skills@synced": False}
        data["hooks"]["SessionStart"] = [{"matcher": "x", "hooks": [{"type": "command", "command": "echo hi"}]}]
        data["hooks"]["PreToolUse"].insert(0, {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo bash"}]})
        with open(self.settings, "w") as f:
            json.dump(data, f)
        self.assertEqual(self.install().returncode, 0)
        after = self.data()
        self.assertEqual(after["enabledPlugins"], {"zizi-skills@synced": False})
        self.assertEqual(after["hooks"]["SessionStart"], data["hooks"]["SessionStart"])
        self.assertEqual(after["hooks"]["PreToolUse"][0]["matcher"], "Bash")
        # (e) --remove removes only the skill-usage matcher
        r3 = self.install("--remove")
        self.assertEqual(r3.returncode, 0)
        self.assertNotIn("log_skill_use.py", read(self.settings))
        self.assertEqual(self.data()["hooks"]["PreToolUse"], [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo bash"}]}])
        self.assertIn("unchanged", self.install("--remove").stdout)

    def test_19b_remove_drops_keys_left_empty(self):
        self.install()
        self.install("--remove")
        self.assertEqual(self.data(), {})

    def test_19c_corrupt_settings_are_left_untouched(self):
        os.makedirs(os.path.dirname(self.settings))
        with open(self.settings, "w") as f:
            f.write("{not json")
        r = self.install()
        self.assertEqual(r.returncode, 1)
        self.assertEqual(read(self.settings), "{not json")

    def test_19d_windows_command_uses_python_launcher(self):
        cmd = install_hooks.build_command("C:\\Users\\Mauricio Gioachini\\kb\\scripts\\log_skill_use.py", windows=True)
        self.assertEqual(cmd, 'python "C:\\Users\\Mauricio Gioachini\\kb\\scripts\\log_skill_use.py"')
        self.assertTrue(install_hooks.build_command("/x/y.py", windows=False).startswith('python3 "'))


class Hygiene(unittest.TestCase):
    def test_20_gitignore_covers_usage_outputs(self):
        lines = [l.strip() for l in read(os.path.join(ROOT, ".gitignore")).splitlines()]
        self.assertIn("usage/", lines)
        self.assertIn("skill-usage*.jsonl", lines)
        if shutil.which("git") and os.path.isdir(os.path.join(ROOT, ".git")):
            r = subprocess.run(["git", "check-ignore", "usage/skill-usage.md"], cwd=ROOT, capture_output=True)
            self.assertEqual(r.returncode, 0)

    def test_21_alias_map_is_single_source(self):
        self.assertEqual(kb_common.ALIASES, {"startup-hook-skill": "session-start-hook",
                                             "sp-global:earnings-preview-single": "sp-global:earnings-preview-beta"})
        src = read(os.path.join(SCRIPTS, "build_catalog.py"))
        self.assertIn("from kb_common import ALIASES", src)
        tree = ast.parse(src)
        assigned = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)
                    and any(getattr(t, "id", None) == "ALIASES" for t in n.targets)]
        self.assertEqual(assigned, [], "build_catalog.py must not redefine ALIASES")
        self.assertEqual(kb_common.canonical_skill_id("startup-hook-skill"), "session-start-hook")
        self.assertEqual(kb_common.canonical_skill_id("superpowers:writing-plans"), "superpowers:writing-plans")
        self.assertEqual(kb_common.canonical_skill_id(""), "")
        self.assertEqual(kb_common.canonical_skill_id(None), "")
        self.assertEqual(kb_common.canonical_skill_id("  loop  "), "loop")
        self.assertTrue(set(kb_common.ALIASES.values()).isdisjoint(kb_common.ALIASES.keys()))  # no alias chains

    def test_22_privacy_no_prompt_or_transcript_text_is_stored(self):
        secrets = ["hunter2", "confidential client name", "secret-project"]
        tmp = tempfile.mkdtemp()
        try:
            env = {"SKILL_USAGE_LOG": os.path.join(tmp, "log.jsonl"), "HOME": tmp}
            payload = {"session_id": "s1", "tool_name": "Skill", "cwd": "/home/x/secret-project",
                       "transcript_path": "/home/x/.claude/projects/secret-project/s1.jsonl",
                       "tool_input": {"skill": "p:a", "prompt": "my password is hunter2", "args": "confidential client name"}}
            run([os.path.join(SCRIPTS, "log_skill_use.py")], env=env, stdin=json.dumps(payload))
            logline = json.loads(read(env["SKILL_USAGE_LOG"]))
            self.assertEqual(set(logline), {"ts", "skill", "source", "session_id", "hostname"})
            tdir = os.path.join(tmp, "t", "proj-secret-project")
            jsonl(os.path.join(tdir, "s1.jsonl"), [
                {"timestamp": at(0), "message": {"content": [
                    {"type": "text", "text": "the hunter2 password and the confidential client name"},
                    {"type": "tool_use", "name": "Skill", "input": {"skill": "p:a"}}]}}])
            merged = os.path.join(tmp, "merged.jsonl")
            run([os.path.join(SCRIPTS, "collect_usage.py"), "--log", env["SKILL_USAGE_LOG"], "--transcripts",
                 os.path.join(tmp, "t"), "--out", merged, "--json"])
            kb = KB([skill("p:a")])
            try:
                out = os.path.join(tmp, "report")
                run([os.path.join(SCRIPTS, "skill_usage.py"), "--events", merged, "--root", kb.root, "--out-dir", out])
                blobs = [read(p) for p in (merged, env["SKILL_USAGE_LOG"], os.path.join(out, "skill-usage.md"),
                                           os.path.join(out, "skill-usage.json"))]
                for blob in blobs:
                    for s in secrets:
                        self.assertNotIn(s, blob)
            finally:
                kb.cleanup()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
