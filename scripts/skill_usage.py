#!/usr/bin/env python3
"""Skill usage report and pruning proposal from the local usage dataset (never committed).

Reads the merged dataset (or the raw hook log), joins it to catalog/skills-catalog.json, and writes
usage/skill-usage.md and usage/skill-usage.json. It never edits config or settings: proposals are text
for a human to apply by hand.
Exit codes: 0 success, 2 no usable data or unreadable inputs.
"""
import argparse, datetime, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import kb_common  # noqa: E402
from collect_usage import parse_ts  # noqa: E402

DEFAULT_EVENTS = "~/.claude/skill-usage-merged.jsonl"
DEDUP_WINDOW = 120  # collect_usage.py default; recorded in the report because the dataset does not carry it
REPO = "MauGx3/claude-skills-kb"
UTC = datetime.timezone.utc
NO_DATA = ("no usage data found — install the hook with ./install.sh hooks and use Claude Code, "
           "or point --transcripts at a directory that has transcripts")

# Skills that must never be proposed for removal. Keys are canonical ids (invoke_as form).
PROTECTED_SKILLS = {
    "skill-router": "meta skill: routes tasks to other skills; rarely invoked directly by design",
    "skill-creator:skill-creator": "meta skill: used only when creating or editing a skill",
    "task-observer:task-observer": "meta skill: records lasting preferences; rarely invoked by design",
    "claude-memory:structured-memory": "meta skill: memory maintenance; rarely invoked by design",
    "setup-audit:setup-audit": "meta skill: setup audits are infrequent by design",
    "loop": "built-in: recurring tasks; low frequency is expected",
    "update-config": "built-in: harness configuration; low frequency is expected",
    "session-start-hook": "hook skill: runs at session start, not via the Skill tool in the usual sense",
}


def iso_date(ts):
    return ts[:10]


def plugin_group(rec):
    if rec.get("plugin"):
        return rec["plugin"]
    return "(built-in)" if rec.get("source") == "builtin" else "(no plugin)"


def esc(s):
    return str(s if s is not None else "").replace("|", "\\|").replace("\n", " ")


def load_events(path, stats):
    """Usable events from a JSONL file. Lines that are blank are skipped; bad lines are counted."""
    events = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                stats["unparseable"] += 1
                continue
            if not isinstance(obj, dict):
                stats["unparseable"] += 1
                continue
            skill = kb_common.canonical_skill_id(obj.get("skill"))
            dt = parse_ts(obj.get("ts"))
            if not skill or dt is None:
                stats["unparseable"] += 1
                continue
            sources = obj.get("sources") if isinstance(obj.get("sources"), list) else [obj.get("source")]
            events.append({
                "dt": dt, "ts": obj["ts"], "skill": skill,
                "session_id": obj["session_id"] if isinstance(obj.get("session_id"), str) else "",
                "hostname": obj["hostname"] if isinstance(obj.get("hostname"), str) else "unknown",
                "sources": [s for s in sources if isinstance(s, str)],
            })
    return events


def available_set(by_invoke, profile_off):
    """Same rule as render_docs.py available(): enabled, and its plugin not turned off by the profile."""
    return {k for k, s in by_invoke.items() if s.get("enabled") and s.get("plugin") not in profile_off}


def removal_blocker(skill_id, routes, avail, overlaps):
    """Return (blocking_reason or None, routes_naming, overlaps_naming). Simulates removing skill_id."""
    avail_wo = avail - {skill_id}
    names, blocker = [], None
    for r in routes:
        slots = [slot for slot in ("use", "then", "alternates") if skill_id in (r.get(slot) or [])]
        if not slots:
            continue
        names.append((r.get("intent", "?"), slots))
        remaining = [x for slot in ("use", "alternates") for x in (r.get(slot) or []) if x != skill_id]
        if not any(x in avail_wo for x in remaining) and not r.get("profile_off_ok") and blocker is None:
            blocker = (f"removing it would leave route '{r.get('intent', '?')}' with no available skill "
                       f"(the route has no other available 'use' or alternate)")
    topics = [t for t, o in overlaps.items() if skill_id in (o.get("others") or [])]
    primaries = [t for t, o in overlaps.items() if o.get("primary") == skill_id]
    if primaries and blocker is None:
        blocker = (f"overlap primary for '{primaries[0].replace('_', ' ')}' — pick a replacement primary "
                   f"from 'others' before removing")
    return blocker, names, topics


def build_proposal(ctx):
    """Whole-plugin and single-skill tiers, per D7/F7. Returns the prune_proposal dict."""
    catalog, profile, config = ctx["by_invoke"], ctx["profile"], ctx["config"]
    never_ids = ctx["never_ids"]
    disable = {d["name"] for d in profile.get("disable", []) if isinstance(d, dict) and "name" in d}
    manual = {d["name"] for d in profile.get("manual", []) if isinstance(d, dict) and "name" in d}
    keep = {d["name"]: d.get("reason", "") for d in profile.get("keep", []) if isinstance(d, dict) and "name" in d}
    avail = available_set(catalog, disable)
    routes = config.get("routing") or []
    overlaps = config.get("overlaps") or {}
    claude_md = ctx["claude_md"]

    by_plugin = {}
    for k, s in catalog.items():
        if s.get("enabled"):
            by_plugin.setdefault(plugin_group(s), []).append(s)
    used_ids = ctx["used_ids"]
    whole, single, protected, needs = [], [], [], []
    days, start, end = ctx["window_days"], ctx["window_start"][:10], ctx["window_end"][:10]
    all_unused_plugins = set()

    for group, skills in sorted(by_plugin.items()):
        if group.startswith("("):
            continue  # built-in and user-level skills have no plugin to disable
        ids = [s["invoke_as"] for s in skills]
        if any(i in used_ids for i in ids):
            continue  # plugin still in use: only single-skill tier applies
        all_unused_plugins.add(group)
        if group in disable:
            continue  # already off
        if group in keep:
            protected.append({"id": group, "reason": f"kept on purpose in plugin-profile.yaml: {keep[group]}"})
            continue
        if group in manual:
            needs.append({"id": group, "reason": "in plugin-profile.yaml 'manual' list; disable by hand on claude.ai"})
            continue
        prot = [i for i in ids if i in PROTECTED_SKILLS]
        if prot:
            needs.append({"id": group, "reason": f"contains protected skill '{prot[0]}'"})
            continue
        whole.append({
            "plugin": group, "skills_enabled": len(ids), "skills_used": 0,
            "profile_entry": {"name": group, "reason": (
                f"Never used: 0 of {len(ids)} enabled skills invoked in {days} days "
                f"({start} – {end}); coverage {ctx['coverage_days']} days.")},
        })

    for sid in sorted(never_ids):
        rec = catalog[sid]
        group = plugin_group(rec)
        if sid in PROTECTED_SKILLS:
            protected.append({"id": sid, "reason": PROTECTED_SKILLS[sid]})
            continue
        if group in all_unused_plugins:
            continue  # the whole plugin was decided above
        blocker, names, topics = removal_blocker(sid, routes, avail, overlaps)
        if blocker:
            needs.append({"id": sid, "reason": blocker})
            continue
        single.append({
            "id": sid, "plugin": rec.get("plugin"),
            "removals": {"routes": [n[0] for n in names], "overlaps": topics,
                         "claude_md": f"`{sid}`" in claude_md},
            "route_slots": {n[0]: n[1] for n in names},
        })
    return {"coverage_ok": True, "whole_plugin_candidates": whole, "single_skill_candidates": single,
            "protected": protected, "needs_decision": needs}


def markdown(summary, argv):
    L = []
    cov = summary["coverage"]
    cc = summary["catalog_counts"] or {}
    L += ["# Skill usage report", "",
          f"Generated {summary['generated_at']} by scripts/skill_usage.py — local data only, not committed.", "",
          "## Data sources", "",
          f"- Catalog: generated {summary['catalog_generated_at']}; plugins {cc.get('plugins', '?')}, "
          f"skills {cc.get('skills', '?')}, enabled {cc.get('skills_enabled', '?')}.",
          f"- Events: {cov['events_total']} merged events; dedup {'on, window ' + str(cov['dedup_window_seconds']) + ' s' if cov['dedup'] else 'off (raw hook log)'}.",
          f"- Coverage: {cov['first_event']} to {cov['last_event']} ({cov['coverage_days']} day(s)).",
          f"- Window: {summary['window_days']} days ({summary['window_start'][:10]} – {summary['window_end'][:10]}).",
          f"- Sessions: {cov['sessions']}. Hostnames: {', '.join(cov['hostnames']) or 'none'}.",
          f"- Sources: {', '.join(f'{k} {v}' for k, v in sorted(cov['source_counts'].items())) or 'none'}.",
          f"- Unparseable event lines skipped: {cov['unparseable_event_lines']}.", ""]
    if cov["coverage_days"] < summary["window_days"] or not summary["prune_proposal"]["coverage_ok"]:
        L += ["## Coverage warning", "",
              f'Data covers {cov["coverage_days"]} day(s); the window is {summary["window_days"]} days. '
              '"Never used" below means "not seen in the '
              f'{cov["coverage_days"]} day(s) we have", not "never used in {summary["window_days"]} days."', ""]
        if not summary["prune_proposal"]["coverage_ok"]:
            L += [f"Coverage is below the {summary['min_coverage_days']}-day minimum for pruning proposals; "
                  "the proposal section is omitted (override with --allow-short-coverage).", ""]
    L += ["## Most used", "", "| Skill | Plugin | Invocations | First used | Last used |", "|---|---|---|---|---|"]
    for r in summary["per_skill"][:25]:
        L.append(f"| `{esc(r['id'])}` | {esc(r['group'])} | {r['count']} | "
                 f"{iso_date(r['first_used'])} | {iso_date(r['last_used'])} |")
    if not summary["per_skill"]:
        L.append("| _none in window_ | | | | |")
    t = summary["totals"]
    L += ["", "## Never used (enabled skills)", "",
          f"{t['enabled_never_used']} of {t['enabled_skills']} enabled skills never used in the window "
          f"({summary['window_days']} days, {summary['window_start'][:10]} – {summary['window_end'][:10]}).", "",
          "| Skill | Plugin |", "|---|---|"]
    for r in summary["never_used"]:
        mark = " ⏸ profile-off" if r["profile_off"] else ""
        L.append(f"| `{esc(r['id'])}`{mark} | {esc(r['group'])} |")
    L += ["", "## Usage by plugin", "", "| Plugin | Enabled skills | Used | Never used | All unused? |", "|---|---|---|---|---|"]
    for r in summary["per_plugin"]:
        L.append(f"| {esc(r['plugin'])} | {r['skills_enabled']} | {r['skills_used']} | "
                 f"{r['skills_never_used']} | {'yes' if r['all_unused'] else 'no'} |")
    L += ["", "## Unknown skill ids", ""]
    if summary["unknown"]:
        L += ["| Skill id | Invocations | First seen | Last seen |", "|---|---|---|---|"]
        for r in summary["unknown"]:
            L.append(f"| `{esc(r['id'])}` | {r['count']} | {iso_date(r['first_seen'])} | {iso_date(r['last_seen'])} |")
        L += ["", "A non-empty list means the catalog is stale or a skill was renamed: re-run scripts/build_catalog.py."]
    else:
        L.append("None — every observed skill id is in the catalog.")
    p = summary["prune_proposal"]
    if p["coverage_ok"]:
        L += ["", "## Prune proposal", "", "### Whole-plugin candidates", ""]
        if not p["whole_plugin_candidates"]:
            L.append("None.")
        for c in p["whole_plugin_candidates"]:
            e = c["profile_entry"]
            L += [f"- `{esc(c['plugin'])}` — {c['skills_used']} of {c['skills_enabled']} enabled skills used in "
                  f"{summary['window_days']} days.", "", "  ```yaml", f"  - name: {e['name']}",
                  f"    reason: \"{e['reason']}\"", "  ```", "",
                  "  Apply after review: paste the entry under `disable:` in config/plugin-profile.yaml, then "
                  "`./install.sh plugins` (dry run), `./install.sh plugins --apply`, and restart Claude Code.", ""]
        L += ["### Single-skill candidates", ""]
        if not p["single_skill_candidates"]:
            L.append("None.")
        for c in p["single_skill_candidates"]:
            rm = c["removals"]
            L.append(f"- `{esc(c['id'])}` (plugin `{esc(c['plugin'] or '(none)')}`) — never used in "
                     f"{summary['window_days']} days.")
            if rm["routes"]:
                parts = [f'intent "{esc(i)}" ({", ".join(c["route_slots"][i])})' for i in rm["routes"]]
                L.append(f"  - Remove from `config/skills-config.yaml` routes: {'; '.join(parts)}.")
            else:
                L.append("  - Remove from `config/skills-config.yaml` routes: none.")
            L.append(f"  - Remove from `config/skills-config.yaml` overlaps: "
                     f"{', '.join(rm['overlaps']) if rm['overlaps'] else 'none'}.")
            L.append(f"  - Mentioned in `CLAUDE.md`: {'yes — remove the mention' if rm['claude_md'] else 'no'}.")
            L.append("  - Note: removing it from routing does not uninstall it; it stays invocable if named explicitly.")
        L += ["", "### Protected / needs a human decision", ""]
        items = p["protected"] + p["needs_decision"]
        if not items:
            L.append("None.")
        for it in items:
            L.append(f"- `{esc(it['id'])}` — {esc(it['reason'])}")
    L += ["", "## How this was computed", "",
          f"Window: last {summary['window_days']} days, ending at generation time. An event is one `Skill` tool "
          "invocation attempt, counted at PreToolUse or from a transcript Skill tool-use block. "
          f"Duplicate events of the same skill in the same session within {DEDUP_WINDOW} s are counted once "
          "(dedup on: merged dataset). Minimum coverage for proposals: "
          f"{summary['min_coverage_days']} days. Coverage is last minus first event, in whole days. "
          "Session counts include subagent sessions. Command: `" + " ".join(argv) + "`.", ""]
    return "\n".join(L)


def main(argv=None):
    argv = list(sys.argv if argv is None else ["skill_usage.py", *argv])  # argv[0] is only for the report's command line
    ap = argparse.ArgumentParser(description=(__doc__ or "").strip().split("\n")[0])
    ap.add_argument("--events", default=None, help="merged dataset (default ~/.claude/skill-usage-merged.jsonl)")
    ap.add_argument("--log", default=None, help="raw hook log instead of a merged file (dedup off in the report)")
    ap.add_argument("--window-days", type=int, default=90)
    ap.add_argument("--min-coverage-days", type=int, default=30)
    ap.add_argument("--allow-short-coverage", action="store_true", help="allow a proposal below the coverage minimum")
    ap.add_argument("--out-dir", default=None, help="directory for skill-usage.md/.json (default <repo>/usage)")
    ap.add_argument("--out", default=None, help="exact Markdown path (JSON is written next to it)")
    ap.add_argument("--json", action="store_true", help="print the JSON summary to stdout and write no files")
    ap.add_argument("--root", default=None, help="KB root (default KB_ROOT or repo root)")
    args = ap.parse_args(argv[1:])
    if args.window_days <= 0 or args.min_coverage_days < 0:
        print("error: --window-days must be > 0 and --min-coverage-days >= 0", file=sys.stderr)
        return 2

    root = args.root or kb_common.repo_root()
    try:
        catalog = kb_common.load_catalog(root)
        config = kb_common.load_config(root) or {}
        profile = kb_common.load_profile(root) or {}
        with open(os.path.join(root, "CLAUDE.md"), encoding="utf-8") as f:
            claude_md = f.read()
    except FileNotFoundError as e:
        print(f"error: missing knowledge-base file: {e.filename}", file=sys.stderr)
        return 2
    except Exception as e:  # invalid JSON/YAML: name the problem, print no partial report
        print(f"error: cannot load catalog or config under {root}: {e}", file=sys.stderr)
        return 2

    if args.log:
        events_path, dedup = os.path.expanduser(args.log), False
    else:
        events_path, dedup = os.path.expanduser(args.events or DEFAULT_EVENTS), True
    if not os.path.exists(events_path):
        print(NO_DATA, file=sys.stderr)
        return 2
    stats = {"unparseable": 0}
    try:
        events = load_events(events_path, stats)
    except OSError as e:
        print(f"error: cannot read {events_path}: {e}", file=sys.stderr)
        return 2
    if not events:
        print(NO_DATA, file=sys.stderr)
        return 2

    now = datetime.datetime.now(UTC)
    window_start = now - datetime.timedelta(days=args.window_days)
    first = min(events, key=lambda e: e["dt"])
    last = max(events, key=lambda e: e["dt"])
    coverage_days = (last["dt"] - first["dt"]).days
    coverage_ok = coverage_days >= args.min_coverage_days or args.allow_short_coverage

    by_invoke = {s["invoke_as"]: s for s in catalog["skills"]}
    by_id = {s["id"]: s for s in catalog["skills"]}
    per, unknown = {}, {}
    in_window = [e for e in events if window_start <= e["dt"] <= now]
    for e in in_window:
        rec = by_invoke.get(e["skill"]) or by_id.get(e["skill"])
        bucket_map, key = (per, rec["invoke_as"]) if rec else (unknown, e["skill"])
        b = bucket_map.setdefault(key, {"count": 0, "first": e, "last": e})
        b["count"] += 1
        if e["dt"] < b["first"]["dt"]:
            b["first"] = e
        if e["dt"] > b["last"]["dt"]:
            b["last"] = e

    used_ids = set(per)
    per_skill = []
    for key, b in per.items():
        rec = by_invoke[key]
        per_skill.append({"id": key, "plugin": rec.get("plugin"), "group": plugin_group(rec),
                          "enabled": bool(rec.get("enabled")),
                          "count": b["count"], "first_used": b["first"]["ts"], "last_used": b["last"]["ts"],
                          "_last": b["last"]["dt"]})
    per_skill.sort(key=lambda r: r["id"])
    per_skill.sort(key=lambda r: (r["count"], r["_last"]), reverse=True)
    for r in per_skill:
        del r["_last"]

    enabled = {s["invoke_as"]: s for s in catalog["skills"] if s.get("enabled")}
    disable = {d["name"] for d in profile.get("disable", []) if isinstance(d, dict) and "name" in d}
    never_ids = [k for k in enabled if k not in used_ids]
    never_used = sorted(({"id": k, "plugin": enabled[k].get("plugin"), "group": plugin_group(enabled[k]), "enabled": True,
                          "profile_off": enabled[k].get("plugin") in disable} for k in never_ids),
                        key=lambda r: (r["group"], r["id"]))

    groups = {}
    for k, s in enabled.items():
        g = groups.setdefault(plugin_group(s), {"enabled": 0, "used": 0})
        g["enabled"] += 1
        g["used"] += k in used_ids
    per_plugin = sorted(({"plugin": g, "skills_enabled": v["enabled"], "skills_used": v["used"],
                          "skills_never_used": v["enabled"] - v["used"], "all_unused": v["used"] == 0}
                         for g, v in groups.items()),
                        key=lambda r: (-r["skills_never_used"], r["plugin"]))

    unknown_list = sorted(({"id": k, "count": b["count"], "first_seen": b["first"]["ts"], "last_seen": b["last"]["ts"],
                            "_last": b["last"]["dt"]} for k, b in unknown.items()),
                          key=lambda r: r["id"])
    unknown_list.sort(key=lambda r: r["count"], reverse=True)
    for r in unknown_list:
        del r["_last"]

    sessions = {e["session_id"] for e in events if e["session_id"]}
    hostnames = sorted({e["hostname"] for e in events if e["hostname"] != "unknown"})
    if any(e["hostname"] == "unknown" for e in events):
        hostnames.append("unknown")
    source_counts = {}
    for e in events:
        for s in e["sources"]:
            source_counts[s] = source_counts.get(s, 0) + 1

    ctx = {"by_invoke": by_invoke_map(catalog), "profile": profile, "config": config, "claude_md": claude_md,
           "never_ids": never_ids, "used_ids": used_ids, "coverage_days": coverage_days,
           "window_days": args.window_days, "window_start": window_start.isoformat(timespec="seconds"),
           "window_end": now.isoformat(timespec="seconds")}
    proposal = build_proposal(ctx) if coverage_ok else {"coverage_ok": False, "whole_plugin_candidates": [],
                                                        "single_skill_candidates": [], "protected": [],
                                                        "needs_decision": []}
    summary = {
        "generated_at": now.isoformat(timespec="seconds"),
        "repo": REPO,
        "catalog_generated_at": catalog.get("generated_at"),
        "catalog_counts": catalog.get("counts", {}),
        "window_days": args.window_days,
        "window_start": ctx["window_start"],
        "window_end": ctx["window_end"],
        "min_coverage_days": args.min_coverage_days,
        "coverage": {"first_event": first["ts"], "last_event": last["ts"], "coverage_days": coverage_days,
                     "sessions": len(sessions), "hostnames": hostnames, "events_total": len(events),
                     "dedup": dedup, "dedup_window_seconds": DEDUP_WINDOW if dedup else None,
                     "source_counts": source_counts, "unparseable_event_lines": stats["unparseable"]},
        "totals": {"unique_skills_used": len(used_ids) + len(unknown), "enabled_skills": len(enabled),
                   "enabled_never_used": len(never_used), "unknown_ids": len(unknown_list)},
        "per_skill": per_skill,
        "never_used": never_used,
        "per_plugin": per_plugin,
        "unknown": unknown_list,
        "prune_proposal": proposal,
    }

    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    md_path = os.path.expanduser(args.out) if args.out else os.path.join(args.out_dir or os.path.join(root, "usage"), "skill-usage.md")
    json_path = os.path.splitext(md_path)[0] + ".json"
    os.makedirs(os.path.dirname(os.path.abspath(md_path)), exist_ok=True)
    text = markdown(summary, argv)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(text)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"wrote {md_path}")
    print(f"wrote {json_path}")
    return 0


def by_invoke_map(catalog):
    """All catalog records keyed by invoke_as (the id the Skill tool and the routing use)."""
    return {s["invoke_as"]: s for s in catalog["skills"]}


if __name__ == "__main__":
    sys.exit(main())
