#!/usr/bin/env python3
"""Check the committed knowledge base for drift. Read-only: it never writes or commits.

What it compares (all committed files; nothing is re-scanned from the machine):
  1. catalog/enabled-skills.txt  vs  catalog/skills-catalog.json
     - IDs in the enabled list that the catalog does not know (skill removed/renamed, or stale catalog)
     - catalog `enabled` flags that disagree with the list (catalog not rebuilt after the list changed)
  2. config/plugin-profile.yaml names that match no plugin in the catalog (plugin renamed or removed)
  3. Routing, overlaps and CLAUDE.md IDs, validated by `render_docs.py --check`
     (the same rules render_docs.py uses, not a copy of them)

It cannot regenerate the live session's skill list: that list only comes from a real Claude Code
session. A clean result means the committed files agree with each other, not that they match today's plugins.

Usage: python3 scripts/drift_check.py [--root DIR] [--json]
Exit code: 0 = no drift, 1 = drift found, 2 = could not run.
"""
import argparse, json, os, subprocess, sys
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))


def read(path):
    with open(path) as f:
        return f.read()


def load_enabled(path):
    return {l.strip() for l in read(path).splitlines() if l.strip() and not l.startswith("#")}


def check(root):
    cat = json.loads(read(f"{root}/catalog/skills-catalog.json"))
    enabled = load_enabled(f"{root}/catalog/enabled-skills.txt")
    profile = yaml.safe_load(read(f"{root}/config/plugin-profile.yaml")) or {}

    flags = {s["invoke_as"]: s.get("enabled", False) for s in cat.get("skills", [])}
    flags.update({c["id"]: c.get("enabled", False) for c in cat.get("commands", [])})
    plugins = {r.get("plugin") for r in cat.get("skills", []) + cat.get("commands", [])}
    plugins |= {p.get("name") for p in cat.get("plugins", [])}

    env = dict(os.environ, KB_ROOT=root)
    r = subprocess.run([sys.executable, os.path.join(HERE, "render_docs.py"), "--check"],
                       capture_output=True, text=True, env=env)
    if r.returncode != 0 and "INVALID IDS" not in r.stdout:
        raise RuntimeError(f"render_docs.py --check failed:\n{r.stdout}{r.stderr}")
    route_breaking = [l.strip() for l in r.stdout.splitlines()[1:] if l.strip()] if r.returncode else []

    return {
        "missing_from_catalog": sorted(enabled - set(flags)),
        "enabled_to_disabled": sorted(i for i, e in flags.items() if e and i not in enabled),
        "disabled_to_enabled": sorted(i for i, e in flags.items() if not e and i in enabled),
        "profile_unknown_plugins": sorted(d["name"] for d in profile.get("disable", []) or []
                                          if d["name"] not in plugins),
        "route_breaking": route_breaking,
    }


LABELS = {
    "missing_from_catalog": "In enabled-skills.txt but not in the catalog (removed, renamed, or catalog stale)",
    "enabled_to_disabled": "Catalog says enabled, enabled-skills.txt does not list it",
    "disabled_to_enabled": "Listed in enabled-skills.txt, catalog says disabled",
    "profile_unknown_plugins": "plugin-profile.yaml names a plugin the catalog does not have",
    "route_breaking": "Routing / overlaps / CLAUDE.md problems (render_docs.py --check)",
}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=os.path.dirname(HERE), help="knowledge-base root (default: this repo)")
    ap.add_argument("--json", action="store_true", help="print a JSON report instead of text")
    a = ap.parse_args()
    try:
        drift = check(os.path.abspath(a.root))
    except (OSError, ValueError, RuntimeError, yaml.YAMLError) as e:
        print(f"drift check could not run: {e}", file=sys.stderr)
        return 2
    found = any(drift.values())
    if a.json:
        print(json.dumps({"drift_found": found, "drift": drift}, indent=2))
    elif not found:
        print("No drift: enabled-skills.txt, the catalog, the plugin profile and routing agree.")
    else:
        print("Drift found. Committed files disagree with each other:")
        for k, items in drift.items():
            if items:
                print(f"\n{LABELS[k]} ({len(items)}):")
                for i in items:
                    print(f"  - {i}")
        print("\nFix: refresh catalog/enabled-skills.txt from a live session, run "
              "scripts/build_catalog.py then scripts/render_docs.py, and commit.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
