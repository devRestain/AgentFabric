/state version=1
/project id=productforge
/status value=active
/checkpoint revision=UNKNOWN dirty=true updated=2026-12-02T09:58:55Z
/goal phase=history id=FOUNDATION state=complete action="Prepare the specifications repository Manager profile Temporal binding and notice transport for the first spec loop"
/goal phase=history id=SPEC_LOOP state=complete action="Implement the spec round graph the readiness gate and Korean progress notices on Host Temporal"
/goal phase=history id=BUILD_LOOP state=complete action="Implement the build segment graph from dispatch plans with pi-worker panes integration review and evaluation for every change lane"
/goal phase=current id=SPEC_FLOW state=active action="Mature specs by levels with Dialogue-pane steering classify change lanes with the System 1 tool and open Manager-driven Specs PRs"
/accept id=FOUNDATION.A1 state=pass action="Specify modes graphs gates roles runtime binding notices and effects" evidence=E_SPEC
/accept id=FOUNDATION.A2 state=pass action="Create Vaults/Specs as a local Git repository with its AGENTS layout ID record and approval rules" evidence=E_SPECS_REPO
/accept id=FOUNDATION.A3 state=pass action="Author the spec-git skill for project branches task worktrees under Tmp/worktrees/Vaults/Specs and direct PRs to main" evidence=E_SPECS_REPO
/accept id=FOUNDATION.A4 state=pass action="Create the blacksmith Hermes profile with steer input mode no-notify pull collection and repository-tracked skills" evidence=E_BLACKSMITH
/accept id=FOUNDATION.A5 state=pass action="Create the productforge namespace on Host Temporal and pin the SDK temporalio-langgraph LangGraph and Server versions in the owner binding" evidence=E_TEMPORAL_BINDING
/accept id=FOUNDATION.A6 state=pass action="Deliver one status notice through the Host outbound Discord transport with the ProductForge bot" evidence=E_NOTICE
/accept id=FOUNDATION.A8 state=pass action="Select ExOps ingress exposure authentication and mode-appropriate browser protections and advertise optional pages only when implemented" evidence=E_EXOPS_SELECTION
/accept id=SPEC_LOOP.A1 state=pass action="Run spec round loops with interactive provider panes to ready budget exhausted and needs human endings" evidence=E_SPEC_LOOP
/accept id=SPEC_LOOP.A2 state=pass action="Resume after Worker loss without re-running completed nodes or duplicating panes and notices" evidence=E_SPEC_LOOP_RESUME
/accept id=SPEC_LOOP.A5 state=pass action="Render Discord notices as short Korean text from static templates" evidence=E_NOTICE_TEMPLATES
/accept id=SPEC_LOOP.A6 state=pass action="Reach the TypeSafe API with the owner key stored only in the ProductForge State" evidence=E_SYSTEM1_KEY
/accept id=SPEC_LOOP.A7 state=pass action="Show Korean node summaries and run progress in every notice without a separate translation model" evidence=E_NOTICE_PROGRESS
/accept id=BUILD_LOOP.A1 state=pass action="Run a build segment from a dispatch plan with pi-worker panes integration checks round and macro review and AC evaluation" evidence=E_BUILD_LOOP
/accept id=BUILD_LOOP.A2 state=pass action="Run a single-task lane 0 segment from an approved Specs commit citing acceptance criteria without spec work or macro review" evidence=E_BUILD_LANE0
/accept id=SPEC_FLOW.A1 state=not_run action="Open a spec PR only after the readiness gate and macro review pass on the exact digest" evidence=E_SPEC_PR
/accept id=SPEC_FLOW.A2 state=pass action="Resume a ProductForge workflow after a Host Temporal service restart" evidence=E_SPEC_RESTART
/accept id=SPEC_FLOW.A3 state=not_run action="Mature one whole-project spec through skeleton behavior and acceptance levels with steering records written by the Dialogue pane" evidence=E_SPEC_LEVELS
/accept id=SPEC_FLOW.A4 state=pass action="Propose change lanes from System 1 tool judgments and run lane 1 spec deltas with one write and one review" evidence=E_CHANGE_LANES
/accept id=SPEC_FLOW.A5 state=not_run action="Drive a first real project with blacksmith from interview through steering a human-approved Specs PR a build segment and an implementation PR" evidence=E_REAL_PROJECT
/accept id=FOUNDATION.A9 state=pass action="Configure the Specs remote upstreams and a main ruleset requiring the human approval" evidence=E_SPECS_REMOTE
/evidence id=E_SPEC class=static result=pass source=SPEC.md observed="Author the behavior specification for modes graphs gates roles runtime binding notices and effects"
/evidence id=E_FEASIBILITY class=runtime result=pass source=docs/evidence/2026-11-30-feasibility.md observed="Observe prototype spec round workflows on dev and Host Temporal survive Worker loss and service restart with interactive provider panes"
/evidence id=E_HERMES_HC class=runtime result=pass source=docs/evidence/2026-11-30-feasibility.md observed="Observe interrupt input mode turn hc notes into turn redirects while no-notify pull collection stays clean"
/evidence id=E_HOST_TEMPORAL class=deployment result=pass source="python3 Runtimes/Temporal-runtime/service.py status" observed="Install Host Temporal on linux/amd64 observe cluster health SERVING on loopback 7233 and stop it with its data kept"
/evidence id=E_NOTICE class=external_service result=pass source="docs/evidence/2026-11-30-foundation.md;SPEC.md" observed="Deliver one notice to the owner channel with HTTP 200 and receive the same message id for a repeated idempotency key"
/evidence id=E_SPEC_LOOP class=runtime result=pass source="docs/evidence/2026-11-30-spec-loop.md;tests/test_workflows.py" observed="Complete a live spec round to ready with agy codex and claude panes and macro review with gate ready on the exact digest while workflow tests cover budget exhausted and needs human endings"
/evidence id=E_SPEC_LOOP_RESUME class=runtime result=pass source=docs/evidence/2026-11-30-spec-loop.md observed="Reattach a retried activity to the still-working pane after a live Worker kill with no duplicate pane or notice"
/evidence id=E_SPEC_RESTART class=runtime result=pass source="docs/evidence/2026-12-01-flow-and-build.md" observed="Complete a level round and a change workflow across a Host Temporal stop and start with no failed workflow task activity or retry"
/evidence id=E_SPEC_PR class=external_service result=not_run source=none observed="Leave the Manager-driven Specs PR unclaimed until blacksmith runs a real project"
/evidence id=E_NOTICE_TEMPLATES class=external_service result=pass source="config/notice-templates.ko.json;tests/test_notice_templates.py" observed="Deliver four template-rendered Korean notices to the owner channel with HTTP 200 while tests render every emitted event without fallback"
/evidence id=E_SYSTEM1_KEY class=external_service result=pass source="docs/evidence/2026-11-30-spec-loop.md;src/productforge/system_one.py" observed="List TypeSafe models with the owner key read from the 0600 State file while an invalid key returns 401 and no question request is sent"
/evidence id=E_NOTICE_PROGRESS class=runtime result=pass source="docs/evidence/2026-11-30-spec-loop.md;config/notice-templates.ko.json" observed="Deliver live spec round and macro notices with step bars rounds elapsed time and Korean summaries written by the existing provider nodes"
/evidence id=E_BUILD_LOOP class=runtime result=pass source="docs/evidence/2026-12-01-flow-and-build.md" observed="Run a two-task segment on an external target through workers integration checks reviews and macro review to remaining_work with real defects found and a reset resuming after the failed step and judge acceptance by the reviewer alone in a later segment"
/evidence id=E_BUILD_LANE0 class=runtime result=pass source="docs/evidence/2026-12-01-flow-and-build.md" observed="Complete a single-task lane 0 segment without macro review to pass with all fourteen cited criteria met"
/evidence id=E_EXECUTORS class=runtime result=pass source="docs/evidence/2026-12-02-executors-and-skills.md;config/executors.json;tests/test_executors.py" observed="Probe every harness with bound role skills and none other and complete a two-task build segment through agy pi and Claude Code roles to pass"
/evidence id=E_BLACKSMITH_SETTINGS class=runtime result=pass source="docs/evidence/2026-12-02-executors-and-skills.md;hermes/blacksmith/config.json;tests/test_blacksmith.py" observed="Apply the tracked blacksmith settings with backup and observe a clean check eight Manager skills five toolsets and model gpt-6.2-sol"
/evidence id=E_SPEC_LEVELS class=runtime result=not_run source="docs/evidence/2026-12-01-flow-and-build.md" observed="Complete a level 0 round with its level record and derive STEER while no Dialogue steering conversation has run"
/evidence id=E_CHANGE_LANES class=external_service result=pass source="docs/evidence/2026-12-01-flow-and-build.md" observed="Classify four requests with System 1 and run lane 1 changes to needs_human with an INTERVIEW question and to ready_for_pr on the exact digest in a scratch clone"
/evidence id=E_REAL_PROJECT class=external_service result=not_run source=none observed="Leave the end-to-end real project unclaimed until the owner chooses one"
/evidence id=E_WIKI_PUBLICATION class=deployment result=pass source="../../Sites/productforge/site.json;../../Sites/productforge/_source/index.md" observed="Serve the landing six wiki pages and an evidence source page with HTTP 200 over the tailnet Sites after restarting the static server"
/evidence id=E_WIKI_DEVICE class=device result=pass source=user_request observed="Read the published ProductForge wiki as the owner and accept its look"
/evidence id=E_EXOPS_SELECTION class=deployment result=pass source="tailscale serve status" observed="Observe tailnet-only Tailscale Serve proxying the loopback static Sites server with only the tailnet host allowed"
/evidence id=E_ADOPTION class=deployment result=not_run source=none observed="Defer operational adoption until owner acceptance"
/evidence id=E_HOST class=device result=not_run source=none observed="Defer another physical host until required"
/evidence id=E_SPECS_REPO class=static result=pass source="../../Vaults/Specs/AGENTS.md;.agents/skills/spec-git/SKILL.md;docs/evidence/2026-11-30-foundation.md" observed="Create the local Specs repository with its contract and author the spec-git skill"
/evidence id=E_BLACKSMITH class=runtime result=pass source="hermes/blacksmith/SOUL.md;hermes/blacksmith/config.json;docs/evidence/2026-11-30-foundation.md" observed="Install the blacksmith profile and launcher and observe steer input mode and OSC 7501 status in a probe session"
/evidence id=E_TEMPORAL_BINDING class=deployment result=pass source="config/runtime-binding.json;docs/evidence/2026-11-30-foundation.md" observed="Observe the registered productforge namespace with 720h retention on Host Temporal and the pinned packages resolving together"
/evidence id=E_SPECS_REMOTE class=external_service result=pass source=docs/evidence/2026-11-30-foundation.md observed="Observe the SpecHub remote tracked by main and the active ruleset requiring one approval with stale approval dismissal"
/blocker id=B_SPECS_REMOTE state=resolved action="Create the Specs GitHub repository remote upstreams and the main ruleset requiring the human approval" source=user_request
/blocker id=B_DISCORD_BOT state=resolved action="Create the ProductForge Discord bot place its token under States/System/Notify/bots and choose the notice channel" source=user_request
/decision id=D_SCOPE state=accepted action="Build a planning-to-implementation agent workflow whose targets are AgentFabric Operations or external programs" source=user_request
/decision id=D_MANAGER state=accepted action="Use one Hermes profile blacksmith as Manager with modes derived from Vaults/Specs and PR state" source=user_request
/decision id=D_DURABILITY state=accepted action="Keep loops retries budgets and waits in Temporal over temporalio-langgraph graphs with only the in-memory checkpointer" source="user_request;SPEC.md"
/decision id=D_INTERACTIVE state=accepted action="Run every provider as an interactive hc pane instead of headless print modes" source="user_request;docs/evidence/2026-11-30-feasibility.md"
/decision id=D_ROLES state=accepted action="Assign roles per config/executors.json Neon xhigh and medium spec drafts GPT-6.2 Sol issues Sonnet 5.5 issue review Opus 5.5 macro review Hydrogen Neon and GPT-6.2 Sol build tiers Sonnet and Opus build review Opus Dialogue with Claude models in Claude Code" source="user_request;docs/evidence/2026-12-02-executors-and-skills.md"
/decision id=D_SYSTEM1 state=accepted action="Bind System 1 to the TypeSafe System One model Jev through the owner API key without gate authority" source=user_request
/decision id=D_SPECS_REPO state=accepted action="Keep specifications in the separate Vaults/Specs repository with direct PRs to main under the spec-git skill and register it in the root repository map" source=user_request
/decision id=D_APPROVAL state=accepted action="Let the machine account IridiumScape author branches and PRs and approve only with the human GitHub account" source=user_request
/decision id=D_WORKTREES state=accepted action="Place every worktree under Tmp/worktrees with Vaults/Specs or External/repo prefixes for repositories other than AgentFabric" source=user_request
/decision id=D_NOTICES state=accepted action="Send status-only Discord notices through the Host outbound transport and leave every control to Herdr App and GitHub" source=user_request
/decision id=D_NOTICE_TEMPLATES state=accepted action="Write Discord notices as short Korean lines from editable static templates and keep model prose out of Discord" source=user_request
/decision id=D_KOREAN_SUMMARY state=accepted action="Have the existing provider nodes write their summaries in Korean instead of adding a translation model to the notice bot" source=user_request
/decision id=D_MUTE_STARTS state=accepted action="Mute every node start notice and keep the muted list in the notice template file" source=user_request
/decision id=D_SPEC_LEVELS state=accepted action="Mature a new spec as one whole-project document through skeleton behavior and acceptance levels with parallel rounds only at the last level" source=user_request
/decision id=D_DIALOGUE_PANE state=accepted action="Hold interview and steering conversations in the Opus Dialogue pane opened by skill so the Manager stays an operator" source=user_request
/decision id=D_CHANGE_LANES state=accepted action="Route requests on approved specs through lanes 0 to 3 confirmed by the user with spec changes still needing human approval" source=user_request
/decision id=D_SYSTEM1_TOOL state=accepted action="Use System 1 only as a tool the Manager calls with code mapping its answers to a proposal the user confirms and never inside a graph or a gate" source=user_request
/decision id=D_SPECS_POLICY_BRANCH state=accepted action="Change Specs repository policy only on the persistent contract branch with its own PR to SpecHub main" source=user_request
/decision id=D_SYSTEM1_DATA state=accepted action="Send System 1 only the lane intake request requirement titles and cited criteria and never target program output" source=user_request
/decision id=D_ONE_PROJECT state=accepted action="Run one project at a time with one named blacksmith session per project" source=user_request
/decision id=D_STEER state=accepted action="Run blacksmith with steer input mode and collect children with no-notify panes and hc wait" source="user_request;docs/evidence/2026-11-30-feasibility.md"
/decision id=D_BLACKSMITH_ACCESS state=accepted action="Run blacksmith as the program of its named hc terminal without a kept shell enter it with hc attach and collect child panes by name" source="user_request;docs/evidence/2026-12-02-blacksmith-access.md"
/decision id=D_SKILL_BINDING state=accepted action="Bind each role to its used skills as one injected role brief with harness skill discovery off and its denied skills named as prohibited" source="user_request;config/executors.json"
/decision id=D_EXECUTOR_REGISTRY state=accepted action="Declare harnesses model aliases efforts and role executors as harness model effort in config/executors.json so a new model or harness is a config change" source="user_request;config/executors.json"
/decision id=D_BLACKSMITH_SETTINGS state=accepted action="Keep the blacksmith profile settings with reasons in hermes/blacksmith/config.json applied and checked by productforge.blacksmith" source="user_request;hermes/blacksmith/config.json"
/decision id=D_NO_CLI state=accepted action="Add no user-facing CLI and operate through skills and existing CLIs" source=user_request
/decision id=D_HOST_PLATFORM state=accepted action="Select the Host Temporal image platform from the Docker daemon architecture" source=../../Host/temporal/service.py
/decision id=D_EXOPS_SURFACES state=accepted action="Expose only read-only static Sites on the private tailnet through the existing Tailscale Serve with no extra login no control ingress and a static ledger-explaining status page and restart the static server after manifest-changing merges" source=user_request
/scope id=S_WIKI_PUBLICATION state=in action="Publish the ProductForge landing and wiki with source and spec references actual and planned flows and accessible diagrams through the owner tailnet Sites"
/scope id=S_CONCURRENT state=out action="Run several projects concurrently"
/scope id=S_CONTROLS state=out action="Offer Discord or Web controls or merge PRs on the user behalf"
/scope id=S_LIVE state=out action="Change KnowledgeOS or live Vaults other than Specs from ProductForge work"
/handoff state=incomplete action="Run a first real project with blacksmith through interview Dialogue steering a SpecHub PR a build segment and an implementation PR then publish the ProductForge wiki on the tailnet"
