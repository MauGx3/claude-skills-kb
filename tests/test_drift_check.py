"""Tests for scripts/drift_check.py. Run: python3 -m unittest discover -s tests -v"""
import json, os, shutil, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "drift_check.py")


def skill(i, enabled=True, plugin="p"):
    return {"id": i, "invoke_as": i, "name": i.split(":")[-1], "plugin": plugin,
            "description": "", "enabled": enabled}


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


class Fixture:
    """A tiny knowledge-base tree with the files drift_check.py and render_docs.py read."""

    def __init__(self, skills, enabled, routes=None, disable=(), claude_md="# rules\n"):
        self.root = tempfile.mkdtemp()  # removed by run()
        os.makedirs(f"{self.root}/catalog")
        os.makedirs(f"{self.root}/config")
        write(f"{self.root}/catalog/skills-catalog.json",
              json.dumps({"skills": skills, "commands": [], "plugins": []}))
        write(f"{self.root}/catalog/enabled-skills.txt", "# snapshot\n" + "".join(f"{i}\n" for i in enabled))
        routes = routes if routes is not None else [{"intent": "x", "use": ["p:a"]}]
        cfg = {"version": 1, "routing": routes, "overlaps": {}}
        write(f"{self.root}/config/skills-config.yaml", json.dumps(cfg))  # JSON is valid YAML
        prof = {"version": 1, "disable": [{"name": n, "reason": "t"} for n in disable]}
        write(f"{self.root}/config/plugin-profile.yaml", json.dumps(prof))
        write(f"{self.root}/CLAUDE.md", claude_md)

    def run(self):
        try:
            r = subprocess.run([sys.executable, SCRIPT, "--root", self.root, "--json"],
                               capture_output=True, text=True)
        finally:
            shutil.rmtree(self.root)
        return r.returncode, json.loads(r.stdout), r.stderr


class DriftCheck(unittest.TestCase):
    def test_no_drift(self):
        code, rep, err = Fixture([skill("p:a")], ["p:a"]).run()
        self.assertEqual(code, 0, err)
        self.assertFalse(any(rep["drift"].values()))

    def test_enabled_entry_missing_from_catalog(self):
        code, rep, _ = Fixture([skill("p:a")], ["p:a", "p:gone"]).run()
        self.assertEqual(code, 1)
        self.assertEqual(rep["drift"]["missing_from_catalog"], ["p:gone"])

    def test_catalog_flag_disagrees_with_list(self):
        code, rep, _ = Fixture([skill("p:a"), skill("p:b", enabled=True), skill("p:c", enabled=False)],
                               ["p:a", "p:c"]).run()
        self.assertEqual(code, 1)
        self.assertEqual(rep["drift"]["enabled_to_disabled"], ["p:b"])
        self.assertEqual(rep["drift"]["disabled_to_enabled"], ["p:c"])

    def test_profile_names_unknown_plugin(self):
        code, rep, _ = Fixture([skill("p:a")], ["p:a"], disable=["renamed-plugin"]).run()
        self.assertEqual(code, 1)
        self.assertEqual(rep["drift"]["profile_unknown_plugins"], ["renamed-plugin"])

    def test_route_to_disabled_skill(self):
        code, rep, _ = Fixture([skill("p:a"), skill("p:b", enabled=False)], ["p:a"],
                               routes=[{"intent": "x", "use": ["p:a"], "alternates": ["p:b"]}]).run()
        self.assertEqual(code, 1)
        self.assertTrue(any("p:b" in line for line in rep["drift"]["route_breaking"]))

    def test_real_repo_runs(self):
        r = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True, cwd=ROOT)
        self.assertIn(r.returncode, (0, 1), r.stderr)
        self.assertIn("drift", r.stdout.lower())


if __name__ == "__main__":
    unittest.main()
