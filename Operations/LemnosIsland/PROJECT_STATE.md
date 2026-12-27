/state version=1
/project id=lemnosisland
/status value=planned
/checkpoint revision=c53af5d51ff1cb06ce695a5ec710604729322735 dirty=true updated=2026-12-12T12:47:45Z
/goal phase=current id=RECEIVER state=planned action="Implement Experience admission with owner-durable receipts and admission queries then declare the experience receiver and interop envelope.receiver roles"
/goal phase=next id=PREFERENCE_LAYER state=planned action="Lift implicit owner preferences from decisions into reviewed explicit preference documents"
/accept id=RECEIVER.A1 state=unconfigured action="Specify receiver input output capacity retention recovery and effects" evidence=none
/accept id=RECEIVER.A2 state=unconfigured action="Select trusted host bindings for transport credentials State and Runtime" evidence=none
/accept id=RECEIVER.A3 state=not_run action="Admit experience_submission only under explicit sender grant and recipient policy after envelope profile range semantic pin schema digest size classification expiry and hop checks" evidence=E_RECEIVER
/accept id=RECEIVER.A4 state=not_run action="Commit candidate content identity and the correlated receipt atomically before acknowledgement" evidence=E_RECEIVER
/accept id=RECEIVER.A5 state=not_run action="Replay the same receipt for identical content conflict on changed content and answer admission queries after restart" evidence=E_RECEIVER
/accept id=RECEIVER.A6 state=not_run action="Reject new admissions at capacity without evicting unreviewed candidates" evidence=E_RECEIVER
/accept id=RECEIVER.A7 state=not_run action="Verify admission and admission query with the KnowledgeOS C9 producer" evidence=E_INTEROP
/accept id=RECEIVER.A8 state=not_run action="Declare the experience receiver and interop envelope.receiver ranges and pass the seed check" evidence=E_ADOPTION
/accept id=PREFERENCE_LAYER.A1 state=unconfigured action="Decide pi conversation scope excerpt storage taste-spec location and question frequency with the owner" evidence=none
/accept id=PREFERENCE_LAYER.A2 state=pass action="Preserve the development host Hermes conversation records including the blacksmith profile before removing the Hermes install" evidence=E_HERMES_PRESERVE
/accept id=PREFERENCE_LAYER.A2_MAC state=not_run action="Preserve KnowledgeOS role profile Hermes records on the operating Mac before its Hermes removal at the owner pulled cutover" evidence=none
/accept id=PREFERENCE_LAYER.A3 state=unconfigured action="Specify the first preference slice after the owner confirms the design direction" evidence=none
/evidence id=E_SEED_CHECK class=static result=pass source=config/core-adoption.json observed="Pass python3 Core/tools/seed.py check LemnosIsland with only the kernel range on Core 1.0.0"
/evidence id=E_RECEIVER class=runtime result=not_run source=none observed="Leave receiver behavior unclaimed until it is implemented and tested"
/evidence id=E_INTEROP class=external_service result=not_run source=none observed="Defer exchange with KnowledgeOS until a receiver exists"
/evidence id=E_ADOPTION class=static result=not_run source=none observed="Leave optional profile adoption undeclared until the receiver is implemented"
/evidence id=E_HERMES_PRESERVE class=deployment result=pass source=../../States/Operations/lemnosisland/sources/hermes-20261212/MANIFEST.json observed="Copy 35 conversation record files from the archived Hermes home as confidential L0 sources with a SHA-256 manifest excluding credentials caches installs skills plugins and logs"
/decision id=D_ROLE state=accepted action="Own Experience admission review and promotion while producers keep source records and consumers keep adoption" source=../../Core/docs/OPERATION_RULES.md
/decision id=D_PREFERENCE_LAYER state=accepted action="Grow from work records by lifting implicit owner preferences into explicit documents instead of managing skills only" source=https://github.com/devRestain/AgentFabric/issues/52
/decision id=D_NO_AGENT_SKILLS state=accepted action="Adopt no agent-generated skills or autonomous skill growth as decided in H-D3" source=https://github.com/devRestain/AgentFabric/issues/52
/decision id=D_NAME state=accepted action="Name the Operation LemnosIsland with ID lemnosisland replacing HermesTrace" source=https://github.com/devRestain/AgentFabric/issues/52
/decision id=D_HERMES_RECORDS state=accepted action="Preserve Hermes conversation records unchanged as confidential L0 source copies with a digest manifest and reuse them as sources with derived conversions as decided in H-D6" source=https://github.com/devRestain/AgentFabric/issues/52
/decision id=D_HERMES_TEST_ONLY state=accepted action="Use the preserved Hermes records only as reworked test data and never as an operating source which supersedes D_HERMES_RECORDS" source=user_request
/decision id=D_KERNEL_FIRST state=accepted action="Seed with kernel only and declare experience receiver and interop envelope receiving when the receiver is implemented" source=https://github.com/devRestain/AgentFabric/issues/52
/decision id=D_NO_025_COMPAT state=accepted action="Guarantee no 0.25.0 compatibility and use frozen KnowledgeOS candidates only as test data restructured after the Core experience extension" source=https://github.com/devRestain/AgentFabric/issues/53
/decision id=D_RECEIVER_FIRST state=pending action="Order the receiver goal before the preference layer because KnowledgeOS C9 already addresses lemnosisland" source=none
/decision id=D_DESIGN_DIRECTION state=pending action="Confirm the L0 to L6 ladder with owner review and PR codification the Dreaming cycles the H1 to H5 stages and an owned single-writer bi-temporal SQLite store as the design" source=https://github.com/devRestain/AgentFabric/issues/52
/decision id=D_USER_SOURCES state=pending action="Permit reading user material owned by no Operation such as session folders" source=https://github.com/devRestain/AgentFabric/issues/52
/decision id=D_SOURCE_CLASS state=pending action="Choose owned sources or confidential candidates for personal preference input" source=https://github.com/devRestain/AgentFabric/issues/52
/scope id=S_CODE state=out action="Add no source tests container or Runtime before the receiver slice starts"
/scope id=S_SITES state=out action="Create no Sites namespace because Sites is frozen legacy"
/scope id=S_REVIEW_PROMOTION state=pending action="Plan review promotion and consumer adoption checks as a goal after admission works"
/scope id=S_LIVE state=out action="Leave live State Vault service credential and external activation unchanged"
/blocker id=B_P3 state=open action="Wait for Core record version marking and negotiation as plan step P3 on dev/structure before implementing the receiver" source=https://github.com/devRestain/AgentFabric/issues/53
/handoff state=incomplete action="Wait for Core plan step P3 in main then specify the receiver slice from the Core experience and interop profiles and ReceiverStore and implement and test it with OperationKit InterOps framing against the KnowledgeOS C9 admit and query_admission requests"
