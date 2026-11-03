#!/bin/sh
# Generated from contracts/catalog.json:host_layout. Change the catalog first.
set -eu
set -f
umask 077
fail() { printf '%s\n' "$1" >&2; exit 2; }
[ "$#" -ge 1 ] && [ "$#" -le 2 ] || fail 'Usage: sh Core/setup-host.sh /absolute/fabric/root [operation_id]'
fabric_root=$1
operation_id=${2:-}
case "$fabric_root" in
  /*) ;;
  *) fail 'Fabric root must be absolute' ;;
esac
case "$fabric_root" in
  /|*/|*//*|*/./*|*/../*|*/.|*/..) fail 'Fabric root must be a canonical non-root directory' ;;
esac
[ -d "$fabric_root" ] || fail 'Create the intended Fabric root and place Core under it first'
if [ -n "$operation_id" ]; then
  case "$operation_id" in
    [a-z]*) ;;
    *) fail 'Operation ID must begin with a lowercase ASCII letter' ;;
  esac
  case "$operation_id" in
    *[!a-z0-9._-]*|*..*|*.) fail 'Operation ID must be canonical lowercase ASCII' ;;
  esac
  [ "${#operation_id}" -le 96 ] || fail 'Operation ID exceeds the contract bound'
fi
# Check every existing ancestor and planned target before creating anything.
check_path() {
  check_target=$1
  check_cursor=
  check_saved_ifs=$IFS
  IFS=/
  for check_part in $check_target; do
    [ -n "$check_part" ] || continue
    check_cursor=$check_cursor/$check_part
    [ ! -L "$check_cursor" ] || fail "Refuse symlink: $check_cursor"
    if [ -e "$check_cursor" ] && [ ! -d "$check_cursor" ]; then
      fail "Refuse non-directory: $check_cursor"
    fi
  done
  IFS=$check_saved_ifs
}
check_path "$fabric_root"
check_path "$fabric_root/Core/contracts"
[ -f "$fabric_root/Core/contracts/catalog.json" ] || fail 'Place the static seed at the Fabric root/Core directory'
seed_directory=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
[ "$seed_directory" = "$fabric_root/Core" ] || fail 'Run the setup script from the Core seed at this Fabric root'
layout_directories='Operations Runtimes States States/System States/System/Fabric States/Operations Vaults Tmp'
for layout_directory in $layout_directories; do
  check_path "$fabric_root/$layout_directory"
done
if [ -n "$operation_id" ]; then
  operation_directories="Operations/$operation_id Runtimes/$operation_id-runtime States/Operations/$operation_id States/Operations/$operation_id/work States/Operations/$operation_id/artifacts States/Operations/$operation_id/exchange"
  for layout_directory in $operation_directories; do
    check_path "$fabric_root/$layout_directory"
  done
fi
path_config="$fabric_root/States/System/Fabric/paths.json"
expected_config='{"core":"Core","layout_version":"1.0.0","operation_state":"States/Operations","operations":"Operations","runtimes":"Runtimes","system_state":"States/System","temporary":"Tmp","vaults":"Vaults"}'
[ ! -L "$path_config" ] || fail "Refuse symlink config: $path_config"
if [ -e "$path_config" ]; then
  [ -f "$path_config" ] || fail "Refuse non-file config: $path_config"
  printf '%s\n' "$expected_config" | cmp -s - "$path_config" || fail 'Existing shared path configuration differs; reconcile it explicitly'
fi
for layout_directory in $layout_directories; do
  mkdir -p -- "$fabric_root/$layout_directory"
done
if [ -n "$operation_id" ]; then
  for layout_directory in $operation_directories; do
    mkdir -p -- "$fabric_root/$layout_directory"
  done
fi
if [ ! -e "$path_config" ]; then
  (set -C; printf '%s\n' "$expected_config" > "$path_config") || fail 'Path configuration changed concurrently; inspect it before retrying'
fi
printf '%s\n' "Fabric directories and relative shared paths are ready: $fabric_root"
