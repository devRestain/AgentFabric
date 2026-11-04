#!/bin/sh
# Optional provisioning; setup-host.sh and executable layout 1.0.0 are independent.
set -eu
command -v python3 >/dev/null 2>&1 || { echo 'bootstrap-host requires preinstalled Python 3.11+' >&2; exit 2; }
exec python3 -B "$(dirname "$0")/bootstrap/bootstrap.py" "$@"
