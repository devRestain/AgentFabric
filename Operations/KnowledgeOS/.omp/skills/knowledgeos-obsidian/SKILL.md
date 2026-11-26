---
name: knowledgeos-obsidian
description: Owner-authorized Obsidian-side work for KnowledgeOS — deploy the Thin Client plugin payload into a Vault config folder, maintain the Mac and iPhone profile settings and the reference preset without overwriting personal choices, regenerate the Apple Shortcuts, and hand off real-device verification. Use only when the owner explicitly asks an agent to touch Obsidian plugin, profile, Vault-side or device settings; editing thin-client/ or config/obsidian-mobile/ source in the repository is knowledgeos-dev work.
---

# KnowledgeOS Obsidian and Device Work

`Operations/KnowledgeOS/AGENTS.md` owns the boundary: Obsidian GUI, plugin,
profile, device and external-transport operations belong to the user unless
separately authorized for agent execution; themes, CSS snippets and community
plugins are freely user-selected (no allowlist); maintenance preserves
appearance, plugin choices and settings and never restores a reference preset
over them without explicit scope. Blueprint §3.1, §3.5 and §5.7 add that the
KnowledgeOS runtime never writes `.obsidian*` or device-local paths and never
runs Git in the Vault. This skill is the procedure for an authorized agent and
grants no authority: authorization is per scope, so "deploy the plugin" does not
cover editing a profile, enabling a plugin, or syncing the Vault.

## Who owns what

| Item | Owner and handling |
|---|---|
| `thin-client/` (`main.js`, `manifest.json` id `knowledgeos-thin-client`, `styles.css`, `tests/`) | Repository source; changed with `knowledgeos-dev`, tested by `make test TESTS=tests/test_c11_thin_client.py` |
| `config/obsidian-mobile/profile/` | Repository reference preset, not a mirror of personal settings; editing it is a source change and never changes a live profile |
| `config/obsidian-mobile/automation/` (`shortcuts_author.py`, `open-note.applescript`) | Repository tooling |
| Vault `.obsidian-mac/`, `.obsidian-phone/`, templates, dashboards (`Home.md`, `Mobile.md`, `99_System/**`) | The user's, inside the separate Vault repository `Vaults/KnowledgeHub/`; the two config folders are independent and sync does not copy settings between them |

## 1. Deploy the Thin Client (desktop Obsidian only)

Needs an owner request naming the Vault and config folder, and a payload from the
owner-approved revision whose `make test TESTS=tests/test_c11_thin_client.py`
passed.

1. Target `<config folder>/plugins/knowledgeos-thin-client/` in the Vault's
   active Mac config folder (`.obsidian-mac` when the Mac overrides it).
2. Record a hash of the whole Vault Markdown tree and of the plugin's
   `data.json` (endpoint and Owner launchd label, the user's settings).
3. Copy `main.js`, `manifest.json` and `styles.css` from `thin-client/`
   together. Never create, replace or edit `data.json`. Confirm the three
   target files are byte-identical to the source.
4. Reload the plugin in the user's Obsidian (a not-yet-enabled plugin needs the
   user to enable it; editing the enabled-plugin list is a separate settings
   scope). `manifest.json` `version` is what the user should then see.
5. Compare the hashes from step 2: nothing but the three payload files may
   differ.

The phone profile gets no Thin Client (`isDesktopOnly`). The plugin's Owner
**시작** / **중지** commands signal launchd only when the user invokes them; this
skill never invokes them (`knowledgeos-owner` covers the Owner).

## 2. Profile maintenance (Mac `.obsidian-mac`, iPhone `.obsidian-phone`)

Only after the owner names the files or keys to change.

1. Read the live file and, if the owner relates it to the preset, its
   `config/obsidian-mobile/profile/` counterpart; show the difference.
2. Back up each live file before editing (the iPhone profile before any
   switch-over; `.obsidian-mac` is never an iPhone-profile target).
3. Change only the named keys with the smallest diff; leave appearance, theme,
   enabled plugins, other plugin data and workspace layout as found. Do not add
   an updater, reset, build target or sync pipeline (Blueprint §3.5).
4. Update the reference preset only if the owner asks for that separately.
5. Leave the Vault's Git (commit, pull, push) to the owner's sync routine
   unless the owner explicitly asks for it. Report the changed paths so that
   routine carries them: GitHub, then Working Copy Pro on the iPhone. A hidden
   `.obsidian-phone` that the iOS Files app does not show is normal; make no
   new directory link.

Hand the owner these iPhone steps; an agent never performs device GUI:

1. Back up any existing mobile settings before switching.
2. After the Mac push, pull in Working Copy Pro as usual.
3. In iPhone Obsidian set **Settings → Files and links → Override config
   folder** to `.obsidian-phone`, then fully force-quit and reopen the app (or
   toggle Note Toolbar): the installed Note Toolbar 1.25.23 has no
   `onExternalSettingsChange` handler and keeps old settings in memory. Allow
   community plugins if prompted. The start page is `Mobile.md`.

## 3. Apple Shortcuts (three: `KOS 캡처`, `KOS Pull`, `KOS Push`)

```sh
python3 config/obsidian-mobile/automation/shortcuts_author.py \
  --repo-entity-ref <repo-entity.wflow> --wc-actions-ref <wc-actions.wflow> \
  --out-dir <out-dir>
```

Writes the three unsigned `.shortcut` binary plists into `<out-dir>`. The two
`.wflow` inputs are private, non-executed references the owner exports from the
iPhone; keep them out of Git and out of source. Signing, transfer, import and
running on the iPhone are the owner's; no remote delivery or device behavior is
claimed until the owner observes it. The Mac helper
`osascript config/obsidian-mobile/automation/open-note.applescript
[mobile|home|today|note <relative .md path>]` only asks Obsidian to open a note
in `KnowledgeHub` through `obsidian://open`; it is a GUI action, so run it only
when asked.

## 4. Handoff checks

Real Obsidian verification is the owner's unless explicitly delegated. Give the
owner, or perform when delegated, these checks of the installed plugin: sidebar
tab reuse; target switching between notes; the inline function panes, inputs and
search results; a narrow width and the user's theme; the proposal-only
**적용/거절** buttons. For the iPhone profile: toolbar selection by note type
and folder mapping, Shortcuts import and run, Pull and Push. A browser or DOM
stand-in render is not a plugin install or a GUI observation.

## Never

Copy the preset over a live profile or mirror phone and Mac settings; install,
remove, update or enable a plugin or theme the owner did not name; touch
`data.json` of any plugin outside the named keys; run Git in the Vault unasked;
open, import or run Shortcuts on a device; start or stop the Owner.

## Report

Separate `deployment` (payload hashes, reload), `artifact` (Vault Markdown and
untouched-settings hashes before and after), `device` (what was observed in
Obsidian or on the iPhone, or `not_run` with the owner's pending steps), and the
changed Vault paths left for the owner's sync.
