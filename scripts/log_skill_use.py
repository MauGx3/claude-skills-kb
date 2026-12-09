#!/usr/bin/env python3
"""PreToolUse hook: append one line per Skill invocation (skill id + timestamp only).

Fail-open by design: it always exits 0, writes nothing to stdout, and never imports PyYAML.
Log: $SKILL_USAGE_LOG, else ~/.claude/skill-usage.jsonl. Set SKILL_USAGE_DEBUG=1 to see errors on stderr.
Stored fields: ts, skill, source ("hook"), session_id, hostname. Nothing else is read or written.
"""
import datetime
import json
import os
import platform
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # so kb_common imports however the hook is launched


def _debug(msg):
    if os.environ.get("SKILL_USAGE_DEBUG") == "1":
        sys.stderr.write(f"skill-usage: {msg[:200]}\n")


def main():
    raw_in = sys.stdin.read()
    if not raw_in.strip():
        return
    try:
        payload = json.loads(raw_in)
    except ValueError as e:
        _debug(f"ignoring malformed hook payload: {e}")
        return
    if not isinstance(payload, dict) or payload.get("tool_name") != "Skill":
        return
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return
    from kb_common import canonical_skill_id
    skill = canonical_skill_id(tool_input.get("skill"))
    if not skill:
        return
    session_id = payload.get("session_id")
    event = {
        "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "skill": skill,
        "source": "hook",
        "session_id": session_id if isinstance(session_id, str) else "",
        "hostname": platform.node() or "unknown",
    }
    path = os.path.expanduser(os.environ.get("SKILL_USAGE_LOG") or "~/.claude/skill-usage.jsonl")
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # never break a session
        _debug(f"dropped event: {e}")
    sys.exit(0)
