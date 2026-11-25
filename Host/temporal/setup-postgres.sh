#!/bin/sh
set -eu
case "${AF_SCHEMA_DATABASE:?}" in
  temporal) schema_dir=/etc/temporal/schema/postgresql/v12/temporal/versioned ;;
  temporal_visibility) schema_dir=/etc/temporal/schema/postgresql/v12/visibility/versioned ;;
  *) echo 'Unexpected schema database' >&2; exit 2 ;;
esac
sql_tool() {
  temporal-sql-tool --plugin postgres12 --ep postgres -u temporal -p 5432 --db "$AF_SCHEMA_DATABASE" "$@"
}
# The controller inspects PostgreSQL itself, not a possibly stale marker file.
if [ "${AF_SCHEMA_INITIALIZE:?}" = yes ]; then
  sql_tool setup-schema -v 0.0
fi
sql_tool update-schema -d "$schema_dir"
