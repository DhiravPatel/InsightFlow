#!/usr/bin/env bash
# Run a command with outbound network blocked at the OS level (IF-SYS-115-V02, ADR-010).
#
#   scripts/run-offline.sh .venv/bin/python -m pytest -q
#
# Mechanisms, tried in order:
#   Linux : `unshare -rn` (unprivileged user+net namespace; only loopback exists)
#           `sudo -n unshare --net` (GitHub runners, where AppArmor blocks unprivileged userns)
#   macOS : `sandbox-exec` with a profile that denies non-loopback outbound traffic
# When OS-level blocking is applied, INSIGHTFLOW_OS_NETWORK_BLOCKED=1 is exported so the
# test `test_os_level_block_is_effective` runs and proves the block works.
# If no mechanism is available the script FAILS, unless INSIGHTFLOW_ALLOW_INPROCESS_ONLY=1,
# in which case only the in-process pytest guard applies and the OS-level test is skipped.
set -euo pipefail

if [[ $# -eq 0 ]]; then
  echo "usage: $0 COMMAND [ARGS...]" >&2
  exit 64
fi

if [[ "${1:-}" == "__inner_linux" ]]; then
  shift
  ip link set lo up 2>/dev/null || true
  export INSIGHTFLOW_OS_NETWORK_BLOCKED=1
  exec "$@"
fi

case "$(uname -s)" in
  Linux)
    if unshare -rn true 2>/dev/null; then
      echo "run-offline: OS-level block = unshare -rn (user+network namespace)" >&2
      exec unshare -rn -- "$0" __inner_linux "$@"
    fi
    if sudo -n true 2>/dev/null && sudo -n unshare --net true 2>/dev/null; then
      echo "run-offline: OS-level block = sudo unshare --net (network namespace)" >&2
      user="$(id -un)"
      # Bring loopback up as root inside the namespace, then drop back to the invoking user.
      exec sudo -n unshare --net -- sh -c '
        ip link set lo up
        user="$1"; shift
        exec sudo -n -u "$user" env PATH="$PATH" HOME="$HOME" INSIGHTFLOW_OS_NETWORK_BLOCKED=1 "$@"
      ' sh "$user" "$@"
    fi
    ;;
  Darwin)
    profile='(version 1)
(allow default)
(deny network-outbound)
(allow network-outbound (remote ip "localhost:*"))
(allow network-outbound (remote unix-socket))'
    if sandbox-exec -p "$profile" true 2>/dev/null; then
      echo "run-offline: OS-level block = sandbox-exec (deny network-outbound except loopback)" >&2
      export INSIGHTFLOW_OS_NETWORK_BLOCKED=1
      exec sandbox-exec -p "$profile" "$@"
    fi
    ;;
esac

if [[ "${INSIGHTFLOW_ALLOW_INPROCESS_ONLY:-0}" == "1" ]]; then
  echo "run-offline: WARNING no OS-level network block available; in-process guard only." >&2
  exec "$@"
fi
echo "run-offline: no OS-level network block available on this host." >&2
echo "  Set INSIGHTFLOW_ALLOW_INPROCESS_ONLY=1 to run with the in-process guard only." >&2
exit 3
