#!/usr/bin/env python3
"""Register or remove the Skill-usage PreToolUse hook in ~/.claude/settings.json (idempotent, merge-only).

Never overwrites an unreadable settings file: invalid JSON or a non-object top level exits 1 with no change.
Exit codes: 0 success or no-op, 1 corrupt settings file, 2 unusable arguments.
"""
import argparse, json, os, platform, shutil, sys, tempfile, time

HOOK_MARKER = "log_skill_use.py"
MATCHER = "Skill"


def build_command(script_path, windows):
    """Shell command for the hook. Windows has no python3 launcher, so it uses `python`."""
    interpreter = "python" if windows else "python3"
    return f'{interpreter} "{script_path}"'


def is_ours(command):
    return isinstance(command, str) and HOOK_MARKER in command


def load_settings(path):
    """Return (data, has_content). Raises ValueError for a corrupt, non-object or odd-shaped file."""
    if not os.path.exists(path):
        return {}, False
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if not text.strip():
        return {}, False
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError(f"{path} is not valid JSON: {e}; refusing to modify it") from e
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object; refusing to modify it")
    if "hooks" in data and not isinstance(data["hooks"], dict):
        raise ValueError(f"{path} has a non-object 'hooks' key; refusing to modify it")
    return data, True


def install(settings, command):
    """Return (new_settings, changed). Updates our existing matcher in place, else appends one."""
    hooks = settings.setdefault("hooks", {})
    pre = hooks.setdefault("PreToolUse", [])
    for entry in pre:
        if not isinstance(entry, dict) or entry.get("matcher") != MATCHER:
            continue
        for h in entry.get("hooks", []):
            if isinstance(h, dict) and is_ours(h.get("command")):
                if h["command"] == command:
                    return settings, False
                h["command"] = command  # e.g. the checkout moved: update in place, do not duplicate
                return settings, True
    pre.append({"matcher": MATCHER, "hooks": [{"type": "command", "command": command}]})
    return settings, True


def remove(settings):
    """Return (new_settings, changed). Removes only our command; drops keys left empty by the removal."""
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict) or not isinstance(hooks.get("PreToolUse"), list):
        return settings, False
    changed = False
    kept_entries = []
    for entry in hooks["PreToolUse"]:
        if isinstance(entry, dict) and isinstance(entry.get("hooks"), list):
            before = entry["hooks"]
            after = [h for h in before if not (isinstance(h, dict) and is_ours(h.get("command")))]
            if len(after) != len(before):
                changed = True
                if not after:
                    continue  # the entry existed only for our hook
                entry = dict(entry, hooks=after)
        kept_entries.append(entry)
    if not changed:
        return settings, False
    if kept_entries:
        hooks["PreToolUse"] = kept_entries
    else:
        del hooks["PreToolUse"]
    if not hooks:
        del settings["hooks"]
    return settings, True


def write_atomic(path, settings, has_content):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    if has_content:
        shutil.copy2(path, f"{path}.bak.{int(time.time())}")
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=os.path.basename(path) + ".tmp.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def main(argv=None):
    ap = argparse.ArgumentParser(description=(__doc__ or "").strip().split("\n")[0])
    ap.add_argument("--remove", action="store_true", help="remove only the skill-usage hook")
    ap.add_argument("--settings", default="~/.claude/settings.json", help="settings file (default ~/.claude/settings.json)")
    ap.add_argument("--script", default=None, help="hook script (default: scripts/log_skill_use.py next to this file)")
    args = ap.parse_args(argv)

    settings_path = os.path.abspath(os.path.expanduser(args.settings))
    script = os.path.abspath(args.script or os.path.join(os.path.dirname(os.path.abspath(__file__)), "log_skill_use.py"))
    windows = platform.system() == "Windows" or sys.platform == "win32"
    try:
        settings, has_content = load_settings(settings_path)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"error: cannot read {settings_path}: {e}", file=sys.stderr)
        return 2

    if args.remove:
        new, changed = remove(settings)
        if not changed:
            print(f"unchanged {settings_path}")
            return 0
        write_atomic(settings_path, new, has_content)
        print(f"removed hook from {settings_path}")
        return 0

    new, changed = install(settings, build_command(script, windows))
    if not changed:
        print(f"unchanged {settings_path}")
        return 0
    write_atomic(settings_path, new, has_content)
    print(f"installed hook -> {settings_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
