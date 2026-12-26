---
name: sites-publish
description: Check and serve AgentFabric static frontends locally, or publish Sites and direct Operation API mounts on the private tailnet with owner authorization.
---

# Sites Publish

Follow `Sites/AGENTS.md` for ownership and exposure policy and `branch-flow`
for changes on the owning stream.

## Check and preview

From the checkout root with host Python 3.12+:

```sh
make -C Sites check
make -C Sites serve PORT=<unused-worktree-port>
```

Check the hub and changed pages, including assets and narrow layouts when a
browser is available; the check does not read URLs inside JavaScript. Publish a page
before the hub links to it, and remove the link before the page. Use loopback and stop the preview after the check. The
server reads files on request; ordinary file changes do not require a restart, but changes to
`operationkit` do.
The standalone equivalent is `PYTHONPATH=OperationKit/src python3 -B -m
operationkit.sites --root Sites --host 127.0.0.1 --port <port>`;
`--allowed-host` adds exact Host authorities. If using a container, publish
its port to host loopback only.

## Private tailnet

Only with explicit owner authorization for each mount, use one Tailscale
Serve address. Start Sites with `TAILNET_HOST=<host>.<tailnet>.ts.net`, or pass
that authority to `--allowed-host`. Keep both listeners on host loopback:

```sh
tailscale serve --bg --set-path=/ http://127.0.0.1:<sites-port>
tailscale serve --bg --set-path=/<operation_id>/api http://127.0.0.1:<backend-port>/api
```

Serve strips the API mount prefix, so the target ends in `/api`. The backend
must allow the tailnet `Host` authority and exact HTTPS `Origin`
(`https://<host>.<tailnet>.ts.net`) in its own ExOps policy. Sites never relays
API requests. This mount configuration has not been exercised live. Never use
Funnel. Report local preview separately from any authorized live verification.
