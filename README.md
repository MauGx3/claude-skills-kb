# Claude Skills Knowledge Base

Configuration, documentation and memory for every skill on this Claude account. It is
written so agents in **Claude Code** and **claude.ai** pick the right skill on the first try.

**Snapshot (2026-11-07):** 75 plugins · 387 skill files · **323 skills enabled** in Claude Code · 49 slash commands · 27 subagents.

## What's here

| Path | Purpose | Audience |
|---|---|---|
| `CLAUDE.md` | Compact routing rules (~490 tokens, capped at 2,500 chars because it loads in every session) | Claude Code agents |
| `AGENTS.md` | Generated from CLAUDE.md for other harnesses and claude.ai Project instructions | Any agent |
| `docs/ROUTING.md` | 88 intent → skill routes, overlap resolution, MCP dependencies, subagents | Agents and humans |
| `docs/CATALOG.md` | Every plugin, skill, command and subagent, grouped into 14 categories, with ✅/⬜ enabled flags | Reference |
| `catalog/skills-catalog.json` | Machine-readable catalog: id, plugin, description, enabled flag, allowed tools, path | Scripts and agents |
| `catalog/enabled-skills.txt` | The skill list the session exposed to the model; the source of the enabled flags | Maintenance |
| `catalog/builtin-skills.json` | Built-in harness skills that have no SKILL.md on disk | Maintenance |
| `config/skills-config.yaml` | **Main configuration file:** rules, categories, routes, overlap primaries, MCP dependencies | Edit this |
| `memory/` | Structured memory files (`claude-memory:structured-memory` format) | Claude Code memory |
| `skills/skill-router/` | An installable skill that routes a task to the right skill | Claude Code |
| `scripts/build_catalog.py` | Rescans the plugin folders and rebuilds the JSON catalog | Maintenance |
| `scripts/render_docs.py` | Renders CATALOG.md and ROUTING.md, and checks every routed ID exists and is enabled | Maintenance |
| `scripts/find_skill.py` | Keyword search: `python3 scripts/find_skill.py "merge pdf"` | Agents |
| `config/plugin-profile.yaml` | Plugins to turn off for a smaller context baseline, with reasons | Edit this |
| `scripts/plugin_profile.py` | Applies the profile with `claude plugin disable` (dry run by default) | Setup |
| `tests/` | Installer, renderer, profile and search tests (`python3 -m unittest discover -s tests`) | Maintenance |
| `install.sh` | Installs into `~/.claude` or a project; `plugins` mode applies the profile | Setup |
| `scripts/log_skill_use.py` | Hook: appends one line per Skill invocation (skill id + timestamp only) | Hook |
| `scripts/collect_usage.py` | Merges the hook log and transcripts into one deduplicated dataset | Usage analytics |
| `scripts/skill_usage.py` | Usage report and pruning proposal (git-ignored `usage/` output) | Usage analytics |
| `scripts/kb_common.py` | Shared skill-id alias map and loaders | Maintenance |
| `scripts/install_hooks.py` | Registers or removes the usage hook in `settings.json` (`./install.sh hooks`) | Setup |
| `desktop/instructions.md` | Instructions for the desktop app's Chat/Cowork tabs (edit by hand) | Claude desktop |
| `desktop/skill-router.zip` | Uploadable skill with a chat-only routing table (generated) | Claude desktop |

## Install

All projects (adds the guide to `~/.claude/CLAUDE.md` and installs the skill-router skill):

```bash
./install.sh user
```

One project (adds CLAUDE.md, `.claude/skills/skill-router` and the memory files):

```bash
./install.sh project /path/to/repo
```

Turn off the plugins in `config/plugin-profile.yaml` (dry run first, then apply, then restart Claude Code):

```bash
./install.sh plugins
```

```bash
./install.sh plugins --apply
```

**claude.ai:** paste `AGENTS.md` into a Project's custom instructions, or upload `docs/ROUTING.md` as Project knowledge.

## Claude desktop app (Chat and Cowork tabs)

The **Code** tab of the desktop app is Claude Code, so `./install.sh user` already covers it. The **Chat** and **Cowork** tabs read their setup from your claude.ai account instead:

1. **Instructions:** paste `desktop/instructions.md` into **Settings → Your Claude → Instructions**. It names only skills that exist in chat; the Claude Code version (`CLAUDE.md`) refers to tools chat doesn't have.
2. **Skill router:** upload `desktop/skill-router.zip` in **Customize → Skills**, then turn it on. It bundles a chat-only routing table, so it works without this repo. Skills need **code execution and file creation** turned on.
3. **Memory:** in **Settings → Your Claude → Your memory → Manage**, tell Claude anything from `memory/` you want it to keep, or ask it in a chat.
4. **Plugins:** turn plugins on or off in **Customize → Plugins**. This is account-wide: it also removes them from Claude Code, and a project can't turn them back on. To have a plugin off by default in Claude Code but on for some projects, use `./install.sh plugins` instead.

`scripts/render_docs.py` regenerates `desktop/skill-router/` and the zip, and fails if `desktop/instructions.md` names a skill that chat doesn't have or grows past 2,500 characters. Edit `desktop/instructions.md` by hand; the rest of `desktop/` is generated.

## Update after plugin changes

```bash
python3 scripts/build_catalog.py
```

```bash
python3 scripts/render_docs.py
```

To refresh enabled flags, replace `catalog/enabled-skills.txt` with the current session's skill list first.
Change routing only in `config/skills-config.yaml`; the files under `docs/` are generated.

### Weekly drift check

`.github/workflows/drift-check.yml` runs every Monday at 09:00 São Paulo time (12:00 UTC). You can also start it from **Actions → drift-check → Run workflow**, or run it locally:

```bash
python3 scripts/drift_check.py          # add --json for a machine-readable report
```

It fails when the committed files disagree with each other:

- `catalog/enabled-skills.txt` lists an ID that the catalog doesn't have.
- A catalog `enabled` flag doesn't match the list.
- `config/plugin-profile.yaml` names a plugin that the catalog doesn't have.
- A route, an overlap primary or `CLAUDE.md` points to an ID that is unavailable. This uses `render_docs.py --check`.

The check only reads files. It never commits. It also can't see your live plugins: CI has no Claude Code session, so a pass means the files agree with each other, not that they match today's plugins. When it fails, refresh `enabled-skills.txt` from a live session. Then run the two scripts above and commit.

### Skill usage analytics

Shows which enabled skills you actually use, and proposes what to prune. Everything stays on your machine; nothing is sent anywhere and no usage data is committed.

**Install the hook (opt-in, once):**

```bash
./install.sh hooks
```

It adds one `PreToolUse` hook for the `Skill` tool to `~/.claude/settings.json`. Each invocation appends one line to `~/.claude/skill-usage.jsonl` containing only the skill id, timestamp, session id and hostname. Prompt text, conversation content, working directories and file paths are never read or written. Remove it with `./install.sh hooks --remove`.

**Collect and report:**

```bash
python3 scripts/collect_usage.py && python3 scripts/skill_usage.py
```

The first run also reads Claude Code's existing session transcripts, so the first report is useful immediately. Transcripts are read as a filter: only the skill id and timestamp are kept.

Reports are written to `usage/skill-usage.md` and `usage/skill-usage.json` (both git-ignored).

**Review loop:** read the prune proposal in the report. Apply whole-plugin entries by hand in `config/plugin-profile.yaml`, and single-skill removals by hand in `config/skills-config.yaml` and `CLAUDE.md`. Then run `python3 scripts/render_docs.py` and `python3 scripts/drift_check.py`, commit, and restart Claude Code. Nothing is pruned automatically.

**Coverage:** the default window is 90 days. A proposal needs at least 30 days of data; below that the report says "never used" means "not seen in the days we have". Override with `--allow-short-coverage` only if you mean it.

**Retention:** the raw log is not rotated. At about 150 bytes per invocation a year is a few megabytes. Trim old lines by hand if you want to.

## Notes and limits

- The enabled flags come from one Claude Code cloud session. Other surfaces (desktop, claude.ai) may enable a different set.
- Built-in harness skills (`dataviz`, `claude-api`, `code-review`, …) have no files on disk. Their descriptions in `catalog/builtin-skills.json` are summaries.
- MCP connection status in `docs/ROUTING.md` was recorded in a cloud sandbox where many hosts were blocked by the proxy. It is not a statement about your accounts.
- Overlap primaries are judgment calls. Change them in `config/skills-config.yaml → overlaps`.
