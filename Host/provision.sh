#!/bin/sh
# Host provisioning for shared Temporal, scoped Hermes, and Discord notify transport.
set -eu
command -v python3 >/dev/null 2>&1 || { echo 'host-provision requires preinstalled Python 3.11+' >&2; exit 2; }
exec python3 -B "$(dirname "$0")/provision.py" "$@"
