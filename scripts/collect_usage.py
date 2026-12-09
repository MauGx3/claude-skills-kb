#!/usr/bin/env python3
"""Merge hook-log events and transcript Skill invocations into one deduplicated, local dataset.

Transcript lines are read as a filter: each line yields only skill id, timestamp and session id.
Message text is never copied. Output: ~/.claude/skill-usage-merged.jsonl by default.
"""
import argparse, datetime, json, os, pathlib, platform, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kb_common import canonical_skill_id  # noqa: E402

DEFAULT_LOG = "~/.claude/skill-usage.jsonl"
DEFAULT_TRANSCRIPTS = "~/.claude/projects"
DEFAULT_OUT = "~/.claude/skill-usage-merged.jsonl"


def parse_ts(value):
    """Aware datetime (UTC) from an ISO-8601 string, or None. Accepts a trailing 'Z'."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:  # naive timestamps are not written by the logger; treat as local time
        dt = dt.astimezone()
    return dt.astimezone(datetime.timezone.utc)


def new_stats():
    return {"hook_events": 0, "transcript_events": 0, "merged_events": 0, "collapsed_duplicates": 0,
            "dropped_unparseable": 0, "skipped_no_skill_field": 0, "timestamp_fallback_to_mtime": 0,
            "transcript_files_scanned": 0, "transcript_files_unreadable": 0,
            "first_event": None, "last_event": None}


def load_hook_log(path, stats):
    """Events from the hook log. Every non-blank line counts toward hook_events; bad ones are dropped."""
    events = []
    if not path.exists():
        return events
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.strip():
                continue
            stats["hook_events"] += 1
            try:
                obj = json.loads(line)
            except ValueError:
                stats["dropped_unparseable"] += 1
                continue
            skill = canonical_skill_id(obj.get("skill")) if isinstance(obj, dict) else ""
            dt = parse_ts(obj.get("ts")) if isinstance(obj, dict) else None
            if not skill or dt is None:
                stats["dropped_unparseable"] += 1
                continue
            events.append({"dt": dt, "ts": obj["ts"], "skill": skill, "source": "hook",
                           "session_id": obj.get("session_id") if isinstance(obj.get("session_id"), str) else "",
                           "hostname": obj.get("hostname") if isinstance(obj.get("hostname"), str) else "unknown"})
    return events


def scan_transcripts(root, stats):
    """Skill tool-use blocks from every *.jsonl under root. Everything except id + timestamp is discarded."""
    events = []
    for path in sorted(root.rglob("*.jsonl")):
        stats["transcript_files_scanned"] += 1
        session_id = path.stem
        try:
            fh = open(path, encoding="utf-8", errors="replace")
        except OSError as e:
            stats["transcript_files_unreadable"] += 1
            print(f"warning: cannot read {path}: {e}", file=sys.stderr)
            continue
        with fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                message = obj.get("message") if isinstance(obj, dict) else None
                content = message.get("content") if isinstance(message, dict) else None
                if not isinstance(content, list):
                    continue
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("name") != "Skill":
                        continue
                    tool_input = block.get("input")
                    skill = canonical_skill_id(tool_input.get("skill") if isinstance(tool_input, dict) else None)
                    if not skill:
                        stats["skipped_no_skill_field"] += 1
                        continue
                    stats["transcript_events"] += 1
                    dt = parse_ts(obj.get("timestamp"))
                    if dt is None:
                        stats["timestamp_fallback_to_mtime"] += 1
                        dt = datetime.datetime.fromtimestamp(path.stat().st_mtime, datetime.timezone.utc)
                        ts = dt.isoformat(timespec="seconds")
                    else:
                        ts = obj["timestamp"]
                    events.append({"dt": dt, "ts": ts, "skill": skill, "source": "transcript",
                                   "session_id": session_id, "hostname": platform.node() or "unknown"})
    return events


def merge(events, window_seconds):
    """Sort, then collapse events within window_seconds of the last KEPT event for the same (session, skill).

    Collapsing only ever lowers counts, never raises them, so a skill is never looked less used than it was.
    """
    events = sorted(events, key=lambda e: (e["dt"], e["session_id"], e["skill"]))
    kept, last_kept = [], {}
    for e in events:
        key = (e["session_id"], e["skill"])
        prev = last_kept.get(key)
        if prev is not None and (e["dt"] - prev["dt"]).total_seconds() <= window_seconds:
            if e["source"] not in prev["sources"]:
                prev["sources"].append(e["source"])
            continue
        e = dict(e, sources=[e["source"]])
        kept.append(e)
        last_kept[key] = e
    for e in kept:
        e["sources"] = sorted(e["sources"])
    return kept


def write_merged(kept, out_path):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        for e in kept:
            row = {"ts": e["ts"], "skill": e["skill"], "source": e["source"],
                   "session_id": e["session_id"], "hostname": e["hostname"], "sources": e["sources"]}
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=(__doc__ or "").strip().split("\n")[0])
    ap.add_argument("--log", default=None, help="hook log (default: $SKILL_USAGE_LOG or ~/.claude/skill-usage.jsonl)")
    ap.add_argument("--transcripts", default=DEFAULT_TRANSCRIPTS, help="transcripts directory (default ~/.claude/projects)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="merged output (default ~/.claude/skill-usage-merged.jsonl)")
    ap.add_argument("--dedup-window-seconds", type=int, default=120)
    ap.add_argument("--root", default=None, help="accepted for consistency with the other scripts")
    ap.add_argument("--json", action="store_true", help="print merge statistics as JSON")
    args = ap.parse_args(argv)

    log = pathlib.Path(os.path.expanduser(args.log or os.environ.get("SKILL_USAGE_LOG") or DEFAULT_LOG))
    transcripts = pathlib.Path(os.path.expanduser(args.transcripts))
    out = pathlib.Path(os.path.expanduser(args.out))
    if log.exists() and not log.is_file():
        print(f"error: --log is not a file: {log}", file=sys.stderr); return 2
    if transcripts.exists() and not transcripts.is_dir():
        print(f"error: --transcripts is not a directory: {transcripts}", file=sys.stderr); return 2

    stats = new_stats()
    events = load_hook_log(log, stats)
    if transcripts.is_dir():
        events += scan_transcripts(transcripts, stats)
    kept = merge(events, args.dedup_window_seconds)

    stats["merged_events"] = len(kept)
    stats["collapsed_duplicates"] = (stats["hook_events"] + stats["transcript_events"]
                                     - stats["dropped_unparseable"] - stats["merged_events"])
    if kept:
        stats["first_event"], stats["last_event"] = kept[0]["ts"], max(kept, key=lambda e: e["dt"])["ts"]

    try:
        write_merged(kept, out)
    except OSError as e:
        print(f"error: cannot write {out}: {e}", file=sys.stderr); return 2

    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        for k, v in stats.items():
            print(f"{k}: {v}")
        print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
