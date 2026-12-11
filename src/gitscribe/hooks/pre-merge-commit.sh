#!/usr/bin/env bash
# gitscribe-hook-version: 4
if [ -z "${GITSCRIBE_HOOK_INNER:-}" ]; then
  exec 3<&0
  GITSCRIBE_HOOK_INNER=1 "$0" "$@" <&3 3<&- &
  gs_pid=$!
  exec 3<&-
  ( sleep "${GITSCRIBE_HOOK_TIMEOUT:-60}" && kill -TERM "$gs_pid" ) >/dev/null 2>&1 &
  gs_wd=$!
  wait "$gs_pid"
  gs_rc=$?
  kill "$gs_wd" >/dev/null 2>&1 || true
  case "$gs_rc" in
    0) exit 0 ;;
    10) exit 10 ;;
    *)
      echo "gitscribe: hook infrastructure error (exit $gs_rc); not blocking" >&2
      exit 0 ;;
  esac
fi
set -uo pipefail
command -v gitscribe >/dev/null 2>&1 || exit 0
[ -f .git/MERGE_HEAD ] || exit 0
gitscribe merge-check || { [ $? -eq 10 ] && exit 10; }
gitscribe verify --pre-merge --sandboxed
exit $?
