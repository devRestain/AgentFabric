/state version=1
/project id=hermestrace
/status value=planned
/checkpoint revision=UNKNOWN dirty=unknown updated=2026-11-25T09:47:53Z
/goal phase=current id=RECEIVER state=planned action="Implement Experience admission with owner-durable receipts and a rebuildable HermesTraceHub Inbox view"
/goal phase=next id=REVIEW_PROMOTION state=planned action="Implement scoped review and promotion authority with consumer-owned adoption"
/accept id=RECEIVER.A1 state=unconfigured action="Specify receiver input output capacity retention recovery and effects" evidence=none
/accept id=RECEIVER.A2 state=unconfigured action="Select trusted host bindings for transport credentials State and Runtime" evidence=none
/accept id=RECEIVER.A3 state=not_run action="Admit experience_submission only under explicit sender grant and recipient policy after envelope pin schema digest size classification expiry and hop checks" evidence=E_RECEIVER
/accept id=RECEIVER.A4 state=not_run action="Commit candidate content identity and correlated owner_durable receipt atomically before acknowledgement" evidence=E_RECEIVER
/accept id=RECEIVER.A5 state=not_run action="Replay the same receipt for identical content conflict on changed content and answer admission queries after restart" evidence=E_RECEIVER
/accept id=RECEIVER.A6 state=not_run action="Reject new admissions at capacity without evicting unreviewed candidates" evidence=E_RECEIVER
/accept id=RECEIVER.A7 state=not_run action="Rebuild the HermesTraceHub Inbox Markdown view from receiver State without using it as admission authority" evidence=E_RECEIVER
/accept id=RECEIVER.A8 state=not_run action="Verify admission and admission query with a real producer Operation" evidence=E_INTEROP
/accept id=RECEIVER.A9 state=unconfigured action="Select ExOps ingress exposure authentication and mode-appropriate browser protections and advertise optional pages only when implemented" evidence=none
/accept id=REVIEW_PROMOTION.A1 state=not_run action="Record attributed assertions and append-only scoped reviews of admitted candidates" evidence=E_REVIEW
/accept id=REVIEW_PROMOTION.A2 state=not_run action="Publish and revoke capability releases under the Core-defined hermestrace promotion authority on CapabilityPromotionReceipt" evidence=E_REVIEW
/accept id=REVIEW_PROMOTION.A3 state=not_run action="Verify that a consumer adopts a promoted capability only through its own exact adoption lock" evidence=E_INTEROP
/evidence id=E_RECEIVER class=runtime result=not_run source=none observed="Leave receiver behavior unclaimed until it is implemented and tested"
/evidence id=E_REVIEW class=semantic result=not_run source=none observed="Leave review and promotion behavior unclaimed until implemented"
/evidence id=E_INTEROP class=external_service result=not_run source=none observed="Defer exchange with producer and consumer Operations until a receiver exists"
/evidence id=E_ADOPTION class=deployment result=not_run source=none observed="Defer operational adoption until owner acceptance"
/evidence id=E_HOST class=device result=not_run source=none observed="Defer another physical host until required"
/decision id=D_ROLE state=accepted action="Own Experience admission review and promotion while producers keep source records and consumers keep adoption" source=../../Core/docs/OPERATION_AUTHORING.md
/decision id=D_PLANNED state=accepted action="Keep HermesTrace planned with documents and Core pins until a working receiver slice is implemented" source=user_request
/decision id=D_PROMOTION_AUTHORITY state=accepted action="Use the hermestrace promotion authority defined by the pinned Core CapabilityPromotionReceipt when publishing capabilities" source=../../Core/contracts/catalog.json
/scope id=S_CODE state=out action="Add no source tests container or Runtime before the receiver slice starts"
/scope id=S_LIVE state=out action="Leave live State Vault service credential and external activation unchanged"
/handoff state=incomplete action="Specify the receiver slice from Core ReceiverStore promises then implement and test it with OperationKit InterOps framing and confirm compatibility with the KnowledgeOS C9 admit and query_admission requests"
