# blacksmith access, 2026-12-02

Observations by the orchestrating agent on host `Kyusnotebook` with hc 0.1.21
and Hermes 0.23.5.

## Why the kept-shell launcher was replaced

The earlier launcher ran Hermes inside a kept interactive shell
(`hc run --keep`) so that the terminal address recorded by Hermes sessions
stayed fixed, and restarted Hermes by typing a command into that shell.
Observed problems: after `/exit` the `blacksmith` terminal was left as a plain
zsh; once that terminal ended, the launcher recreated it at a new address
(`t14g` became `t14v`), so the address was not kept anyway.

hc checks with throwaway `sleep` terminals: a child started with a missing or
stale parent address (`HC_TERMINAL_ID=t999`) starts normally but records no
parent, and `hc wait --children all` from that address returns at once
without waiting; closing a terminal attached to another leaves the target
running. ProductForge collects panes by name, so a stable address is not
needed.

## New launcher

`hermes/blacksmith/blacksmith` runs Hermes as the terminal's own program
(through an interactive login of the account shell), never types into a
terminal, and offers `blacksmith`, `blacksmith up` and `blacksmith status`;
entering is `hc attach blacksmith`. Live checks: `up` started Hermes and
resumed the named session `blacksmith-AgentFabric-edb3cfa1`; a second `up`
left one terminal; `/exit` finished the terminal with no shell left and the
next `up` resumed the same session at a new address; killing a terminal
attached through the launcher left Hermes running; `up` from another
directory refused with exit 1.

Killing a running Hermes (as the old terminal was cleaned up) left its chat
marked open in the gateway ("open in another Hermes window"), which blocked a
restart for several minutes until it expired; a normal `/exit` did not.

The legacy `yth` and `tech-lead` Hermes profiles, their terminals and
launchers were deleted at the owner's request (`hermes profile delete`), along
with the shared `hermes-hc-launch` helper.
