# Sites Contract

- `Sites/` serves static frontends. Shared files are the `Sites/_shared` unit on `dev/structure`; `Sites/<operation_id>/` belongs to that Operation's stream and may ship in the same PR as its backend. ProductForge implements the Operation's pages for function and correct display. Use plain defaults pending a separate design Operation for look and UX, informed by the planned TasteOS.
- Keep State, Vault content, records and credentials out of pages. Fetch data and submit decisions only to the owning Operation's API; the Operation retains authority.
- Use one private tailnet address, with Tailscale Serve mounting `/` to the loopback Sites server and `/<operation_id>/api` directly to that Operation's loopback backend. Sites never handles or relays API requests. No listener is exposed directly; each mount requires owner authorization. Never use Funnel.
- Use the [sites-publish skill](.agents/skills/sites-publish/SKILL.md) for verification, local serving and publication.
