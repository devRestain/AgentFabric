# Executor registry, skill binding and blacksmith settings, 2026-12-02

Observations by the orchestrating agent on host `Kyusnotebook`: Hermes 0.23.5,
pi 1.7.0, Antigravity CLI 1.5.22, Claude Code 2.1.334, hc 0.1.21.

## Skill-binding mechanisms per harness

Probes ran interactive panes in a scratch Git directory that held a decoy
`.agents/skills/decoy-skill` and an `AGENTS.md`, and asked each pane to list
its skills and tools.

- **Antigravity.** A custom agent with `inheritCustomizations: false` still
  listed the decoy skill and `herdr-core` (from `~/.agents/skills`);
  `inheritScopes: []` fell back to the default agent. Only
  `excludeDefaultComponents: true` with an explicit `tools` list gave no
  skills, and the agent then created a file and ran a command normally. With
  that setting `preloadSkills` did not load anything, so the role brief is the
  agent body. Agents in `~/.gemini/config/agents/` are found from any
  directory. `hidden: true` broke `--agent` ("plan model not specified"), so
  the agents are not hidden.
- **pi.** `--no-skills` with `--append-system-prompt <file>` gave no skills and
  the brief in the system prompt; repository `AGENTS.md` files still load. A
  separate `--agent-dir` with `auth.json` linked to `~/.pi/agent/auth.json`
  reached both OpenAI Codex and Anthropic (pi locks the link target, so both
  directories share one credential file).
- **Claude Code.** `--disable-slash-commands` gave no skills; it also disables
  slash commands typed in the pane (`/exit` was sent as a message).

## pi's start-up warning and the change it caused

Starting a pi worker on Claude Sonnet 5.5 showed: "Anthropic subscription auth
is active. Third-party harness usage draws from extra usage and is billed per
token, not your Claude plan limits." The four Claude reviewer roles were
therefore moved from pi to Claude Code (`claude auth status`: `claude.ai`
login, first party), keeping model and effort. pi keeps the aliases, and the
warning setting stays on. The remaining pi notice, "This project is not
trusted. Project .pi resources and packages are ignored.", appears only when
the working directory has project resources such as `.agents/skills`; it is
the intended state (`defaultProjectTrust: never`) and did not appear in a
directory without them. pi writes `lastChangelogVersion` into its
`settings.json`, so that file is now merged by key instead of replaced.

Claude Code showed a one-time blocking announcement after an update
("Autocompact now defaults to 400k tokens"); Esc closed it and the new default
applied. Such an announcement would block a worker pane until dismissed.

## Role probes

Each role pane was started with `python -m productforge.executors argv <role>`
and asked for its role, bound skills, prohibited skills and tools. Every pane
named its own role and exactly its bound skills, cited prohibited skills from
its list and reported no other skill: `spec_draft_full` (Neon xhigh, tools
`run_command`, `manage_task`, `read_file`, `write_file`, `edit_file`),
`build_light` (Hydrogen high), `spec_issue_finder` and `build_standard` on pi
(GPT-6.2 Sol, tools read, bash, edit, write, grep, find, ls),
`spec_issue_review` on Claude Code (Sonnet 5.5, tools Bash, Edit, Glob, Grep,
Read, Write and `EndConversation`) and `dialogue` (Opus 5.5).

## Build segment through the new roles

`pf-smoke-build-s4` on the scratch `wc-lite` target (lane 0, two independent
tasks, `max_parallel` 2) completed `pass` with AC-3-1, AC-3-2 and AC-3-3 met.
The launch log recorded: T5 `build_light` on `antigravity:hydrogen:high`, T6
`build_standard` pinned to `pi:gpt-6.2-sol:high`, both task reviews and the
acceptance judgment on `claude:sonnet-5.5:high`, and the integrated review on
`claude:opus-5.5:high`. Both task branches touched only their scope, the
integration merged both, and every pane was removed afterwards.

## blacksmith settings

`python -m productforge.blacksmith apply` backed up the profile, set the
listed keys, opted out of bundled skills and installed `SOUL.md`; `check` then
reported no difference. `skills list` showed the eight tracked skills
(`typesafe-ai` disabled, 0 bundled) and `tools list` only terminal, file,
skills, todo and clarify. A disposable session answered with model
`gpt-6.2-sol` and always-loaded `herdr-core` and `productforge-mode`. The live
session, resumed after `/exit` and `blacksmith up`, restored its stored model
`gpt-6.1-sol`; `/model gpt-6.2-sol` switched it.
