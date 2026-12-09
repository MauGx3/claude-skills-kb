"""Shared helpers for the skills knowledge base scripts.

Importing this module has no side effects: no file reads, no prints. YAML is imported lazily,
so the usage hook (scripts/log_skill_use.py) can use canonical_skill_id() without loading PyYAML.
"""
import json
import os

# Skill-id aliases: a raw id -> the catalog's invoke_as id. Used by build_catalog.py, the usage
# hook, the transcript parser and the report, so they can never disagree about what a skill is.
ALIASES = {"startup-hook-skill": "session-start-hook",
           "sp-global:earnings-preview-single": "sp-global:earnings-preview-beta"}


def canonical_skill_id(raw):
    """Strip whitespace and apply the alias map. Returns "" for non-strings and empty values."""
    if not isinstance(raw, str):
        return ""
    s = raw.strip()
    return ALIASES.get(s, s) if s else ""


def repo_root():
    """KB_ROOT if set, else the repository root (parent of this scripts/ directory)."""
    return os.environ.get("KB_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_catalog(root):
    with open(os.path.join(root, "catalog", "skills-catalog.json"), encoding="utf-8") as f:
        return json.load(f)


def load_enabled(root):
    path = os.path.join(root, "catalog", "enabled-skills.txt")
    with open(path, encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip() and not line.startswith("#")}


def load_profile(root):
    import yaml  # lazy: keep the hook free of PyYAML
    path = os.path.join(root, "config", "plugin-profile.yaml")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_config(root):
    import yaml
    with open(os.path.join(root, "config", "skills-config.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)
