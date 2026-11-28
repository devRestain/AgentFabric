# KnowledgeOS Ontology Authoring

## Definition and contents

- Treat this directory as KnowledgeOS-owned vocabulary and alignment authoring material.
- Use TERMS for stable domain vocabulary, RELATIONS for directed relation proposals, and ALIGNMENTS for purpose-bounded mapping proposals.

## Preserve authoritative inputs

- Follow the specification precedence in `../AGENTS.md` (Specification) and keep Core contracts and schemas unchanged.
- Reference Blueprint §5.2 note types and §5.3 properties and relations for existing definitions.
- Use `knowledgeos.domain` for new domain vocabulary while retaining existing Blueprint identifiers.
- Keep the Blueprint authoritative until a spec change updates it.

## Author and use meanings

- Distinguish a proposed definition from an adopted executable contract or published domain package.
- Record participants, purpose, direction, exact source pins, loss, transforms, and review evidence for any future alignment.
- Require each participant's explicit adoption before treating a cross-domain mapping as operative.
- Keep canonical note evidence in the existing Vault and persistent review or adoption records in owner-controlled State.
- Preserve the current Core namespace, recipient admission, and Experience assertion scope when consulting shared definitions.
- Keep this directory free of a second machine-state source and store unrelated probes in `Tmp/`.

## Skills

- `Operations/KnowledgeOS/.agents/skills/knowledgeos-dev/SKILL.md` (`knowledgeos-dev`): before a substantive Ontology change (read `PROJECT_STATE.md` first, record the evidence there and validate the ledger).
