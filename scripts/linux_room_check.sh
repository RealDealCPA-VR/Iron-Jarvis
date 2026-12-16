#!/usr/bin/env bash
# 29-c: the sealed room bubblewrap makes, proved FROM A FROZEN SERVICE (a
# child-process change is verified on the frozen build, never only from
# source): runs `<program> room-check --bubblewrap` and passes only when its
# JSON says "ok": true, names bubblewrap, and every one of the five proofs
# (six keys) is true.
#
#   scripts/linux_room_check.sh <the frozen service program>
#
# scripts/linux_app_check.sh runs it on the INSTALLED package's own service
# ("/opt/Iron Jarvis/resources/daemon/ironjarvis"), after the app's own start
# was checked, so nothing here can change how that start went.
#
# bubblewrap comes in with the package (it recommends it). On a machine that
# installs no recommended packages it is installed here by name, and the log
# says so. When this machine's user-namespace limit (Ubuntu's AppArmor
# setting) stops bubblewrap, the limit is lifted on this throwaway machine for
# this one check, put back after it, and the log says so. A room that still
# cannot start is a failure, never a skip.
set -uo pipefail

prog="${1:?the frozen service program}"
[ -x "$prog" ] || { echo "FAIL: no program at $prog"; exit 1; }
if ! command -v bwrap > /dev/null; then
  echo "bubblewrap did not come with the package (this machine installs no recommended packages): installing it by name"
  sudo apt-get install -y -qq bubblewrap > /dev/null || { echo "FAIL: bubblewrap could not be installed"; exit 1; }
fi
echo "bubblewrap: $(command -v bwrap) ($(bwrap --version 2>&1 | head -1))"

run() {
  timeout 300 "$prog" room-check --bubblewrap 2> room-check.err | tail -1
}

# Prints why it is not proved (and fails), or "ok".
verdict() {
  python3 - "$1" <<'PY'
import json
import sys

WANT = ("inside_file_visible", "outside_file_not_visible", "home_not_visible", "no_network", "stop_kills",
        "nothing_left")
try:
    got = json.loads(sys.argv[1])
except ValueError as exc:
    print(f"room-check did not print its JSON ({exc})")
    sys.exit(1)
proofs = got.get("proofs") or {}
missing = [k for k in WANT if proofs.get(k) is not True]
if got.get("ok") is True and got.get("engine") == "bubblewrap" and not missing:
    print("ok")
    sys.exit(0)
print(f"engine={got.get('engine')!r} error={got.get('error', '')!r} not proved={missing}")
sys.exit(1)
PY
}

summary="${GITHUB_STEP_SUMMARY:-/dev/null}"
out="$(run)"
echo "room-check --bubblewrap: $out"
if ! why="$(verdict "$out")"; then
  limit="$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2> /dev/null || echo none)"
  if [ "$limit" != "1" ]; then
    tail -20 room-check.err
    echo "FAIL: the frozen service's sealed room (bubblewrap): $why" | tee -a "$summary"
    exit 1
  fi
  echo "($why) this machine's user-namespace limit is on: lifting it for this check only"
  sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 > /dev/null
  out="$(run)"
  sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=1 > /dev/null
  echo "room-check --bubblewrap (limit lifted): $out"
  if ! why="$(verdict "$out")"; then
    tail -20 room-check.err
    echo "FAIL: the frozen service's sealed room (bubblewrap), limit lifted: $why" | tee -a "$summary"
    exit 1
  fi
  echo "the frozen service's sealed room (bubblewrap): all five proofs hold, with the user-namespace limit lifted" | tee -a "$summary"
  exit 0
fi
echo "the frozen service's sealed room (bubblewrap): all five proofs hold" | tee -a "$summary"
exit 0
