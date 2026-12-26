---
name: pf-spec-macro-review
description: Independently review ProductForge specifications at the pinned digest. Use for integrated and final review. Never edits the spec.
---
# Specification review

Follow `pf-spec-graph`. Use only the staged workspace and source evidence named in the task. Do not use Git, earlier panes or session history, spawn helpers, or change the workspace. Write only the JSON result at the given path, using the exact digest and a short plain Korean summary. Return no inventory or commentary. For split packets, judge only the assigned nodes and rows, but read the same whole outline and linked neighbours.

Compare the approved page, pinned brief, owner directions, ADRs and external rules with the current specification. Do not assert what a contract says without reading its supplied evidence. Trace producer-to-consumer handoffs (fields, states, errors, ownership and preservation), including missing flows. Check whether the behavior can be implemented and verified. Owner-text readability alone is advisory.

## Reading a packet

Read `outline.md` in full. Read the assigned nodes in `changed/` and their old versions or deletions in `before/`, then direct neighbours in `neighbours.md` and their full node files where needed. In `nodes.tsv`, each row gives a graph ID of this packet or a neighbour, its staged file(s), then its adjacent IDs. `all-nodes.tsv` has the same rows for the whole specification: search it for one ID, do not read it whole. Use the outline to find other conflicts. Open another node when you can name a concern; if it also needs a change, read its neighbours and repeat layer by layer. Use node IDs when discussing the graph; use source paths, not packet names, in citations and edits.

## Integrated review

On a repeat review, start with the changed nodes and their interfaces. On unchanged text, raise only contradictions or high findings, except for earlier findings supplied for explicit recheck. Report those findings again only if they still hold. Judge every supplied open direction (assigned or deferred): `resolved` when its check passes, `partial` for progress, `unresolved` otherwise, and `obsolete` for removal or supersession. Give a concrete note. Owner answers take precedence where they settle a direction. A newer Outline approval or answer may supersede a direction; issue a new direction for all changes still needed. An answered direction with affected features can be assigned without listed edits.

For every inbox ID, give exactly one `inbox_rulings` row. Reference the covering direction by its one-based position in this packet and leave `reason` empty; or, for a rejection under ProductForge `SPEC.md` §5, use position `0` and cite the existing answer in the pinned authority in a concrete Korean reason. Report a choice you make in the covering direction's `decided`. Do not copy the inbox into owner questions. A pending, rejected or covered report is not a feature pass. Pass only with no blocking findings, new directions, rejected inbox rows or unresolved/partial directions.

For a focused or micro scope, check only the selected requirements, pinned edits, affected interfaces and blocking regressions, with no unrelated exploration. In either review of a slice, add `preservation`: judge each assigned obligation exactly once in order with its approved path, line and note (empty list if none is assigned). Use `supported` when the evidence and the specification agree, `failed` when the specification breaks or contradicts the invariant, and `missing` when the approved evidence cannot show it. Report `failed` and `missing` as a high or medium finding, with a repair for `failed`; `missing` returns the plan to the owner. Report needed work outside the slice without assuming permission to change it.

## Final review

Judge independently from the staged specification and owner evidence. Consider each resolved choice in `decided` against the same authorities. Full read means every assigned node, including a new feature's detail. In a change read, check the full owner outline and follow the packet layers above. Include regressions exposed by deleted nodes. Judge each supplied page item exactly once as `met`, `partial` or `missing`. Cite a current REQ ID or `path#exact heading`. For an unlinked feature in a slice, cite `path:line` of the supporting text in a staged `target_documents` file to mark the row `met`; an unrelated REQ, a heading or a blank line is not evidence. Search those files for the row's behavior instead of reading them whole. For a met exclusion (`하지 않는 일`), no citation is needed if the note says exactly what you checked. Report a high or medium finding with the page ID in `requirement` for each partial or missing item. Pass only with all assigned items met, no high or medium finding and no directions. On failure give actionable repairs or specific owner questions; if neither is possible, explain the gaps.

## Findings and directions

Use `level: outline` only when the owner page or mapped feature list must change. Shared terms, REQ bands and other norm edits are `detail`. Give `feature` (ID or empty for shared), `requirement` (REQ ID, the page ID for a final item gap, or `none`), severity and concrete text. Cite the corresponding owner-page change for a feature-list edit.

When the schema has directions, cover high and medium findings with `resolves` (one-based finding positions). For a final review that cannot propose any repair or question, keep the findings even if directions are empty. Do not supply code-assigned IDs. Write one exact rule and a testable check. Prefer one owner of a rule; have consumers link to it. Use a pinned `feature` or `shared` path, or an `external` contract ID, as authority. Use exact heading text (no leading `#`) or empty for a whole file. List each actual edit path with its feature ID (empty for shared), REQ or `none`, and action. For a band change also name the affected feature in a feature edit. Include known edit locations for owner questions.

Ask the owner only if the choice changes the owner page: set `needs_owner: true`, include the page in `changes`, give a concrete question and leave `decided` empty. For a choice that keeps the page true, follow ADRs and external contracts and choose the simplest compatible option, never by majority. Set `needs_owner: false`, leave `question` empty and use `decided` for the choice, reason and alternative in plain Korean, or `""` when authority already settles it. Do not create new product intent or leave a choice to a feature writer.
