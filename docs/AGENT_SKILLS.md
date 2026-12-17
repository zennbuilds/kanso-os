# Portable coding-agent skills

`agent-skills/` is the single tracked source of reusable domain playbooks;
`scripts/agent_skills.py` validates and exports each skill package into a
coding tool's discovery directory. There is no replacement harness, shared agent
daemon or dependency on one model SDK. Skills are instructions and ordinary
files, separate from executable desktop plugins and from the companion's
optional JSON bridges.

## Available skills

| Skill | Purpose |
| --- | --- |
| [`desktop-theme`](../agent-skills/desktop-theme/SKILL.md) | Coordinated light/dark theme authoring, contrast validation, wallpaper provenance and `theme_engine.py` compilation |
| [`desktop-vm`](../agent-skills/desktop-vm/SKILL.md) | Disposable KVM lab workflow: session claim, deploy/activate, UI/visual checks and release |
| [`desktop-settings-ui`](../agent-skills/desktop-settings-ui/SKILL.md) | Kanso OS Settings stack: backend adapters, `defaults.json`, `CURRENT_SCHEMA` migrations, UI/motion rules and tests |

## Discovery and export policy

Discovery directories (`.agents/skills/`, `.claude/skills/`, etc.) are
intentionally **not** committed to Git so `agent-skills/` remains the single
source of truth without duplicate copies or export conflicts. Agents working in
this repository can read `agent-skills/<skill>/SKILL.md` directly via
progressive disclosure, or export on demand into any target workspace:

```sh
python3 scripts/agent_skills.py profiles
python3 scripts/agent_skills.py validate agent-skills/desktop-theme
python3 scripts/agent_skills.py export desktop-theme /path/to/project --agent codex --dry-run
python3 scripts/agent_skills.py export desktop-theme /path/to/project --all
```

The explicit export writes only skill subdirectories. It refuses existing
skills and symlinked discovery parents, preserves project instructions and never
launches, installs, signs into or changes settings inside an agent app. Shared
paths are written once when multiple profiles use the same location. Add future
procedures as ordinary Agent Skills packages and use this exporter unchanged.
The desktop installer does not silently register skills into existing projects.

| Coding tool | Project discovery directory | Official contract |
| --- | --- | --- |
| Codex | `.agents/skills/` | [Build skills](https://learn.chatgpt.com/docs/build-skills) |
| Claude Code | `.claude/skills/` | [Skills](https://code.claude.com/docs/en/skills) |
| Cursor | `.cursor/skills/` | [Agent Skills](https://cursor.com/docs/context/skills) |
| Antigravity IDE/CLI | `.agents/skills/` | [Skills](https://antigravity.google/docs/skills) |
| OpenCode | `.opencode/skills/` | [Agent Skills](https://opencode.ai/docs/skills/) |
| GitHub Copilot | `.github/skills/` | [Agent skills](https://docs.github.com/en/copilot/concepts/agents/about-agent-skills) |
| Cline | `.cline/skills/` | [Skills](https://docs.cline.bot/customization/skills) |
| Amp | `.agents/skills/` | [Skills](https://ampcode.com/docs/customize/skills) |
| Windsurf/Cascade | `.windsurf/skills/` | [Skills](https://docs.devin.ai/desktop/cascade/skills) (legacy path retained) |
| Goose | `.agents/skills/` | [Block's exporter compatibility](https://block.github.io/trailblaze/CLI/) |

These are packaging targets, checked against vendor documentation on 2026-10-22.
Actual discovery/invocation can depend on installed versions, enabled skills,
workspace policy and product surface. Export regression tests verify identical
skill content and references, conflicts and nonmutating dry-runs. They do not
claim live authenticated acceptance in all ten tools. A tool with no compatible
skill discovery can still read `SKILL.md` explicitly. Roo Code, Aider and Gemini
CLI are intentionally outside the requested profiles.
