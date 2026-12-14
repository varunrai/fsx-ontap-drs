#!/usr/bin/env bash
# Hermetic tests for scripts/lab-bootstrap.sh and common.sh reboot_and_wait (#328): fake aws and terraform, no AWS.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/lab_common.sh"
printf '#!/bin/sh\nexit 0\n' >"$T/bin/sleep"; chmod +x "$T/bin/sleep"   # the waits need no real time
BASE='{"deploy":"MULTI_AZ_1","cmds":[],"agent":true,"record":null}'
setup_call() { grep -m1 'lambda invoke' "$LOG" | grep -o '{"action":"lab_setup".*}' ; }

# 1) the happy path: renamed, MPIO already claiming, lab_setup with both LUNs in one volume, login, disks, markers
reset "$BASE"; run lab-bootstrap.sh --host APP01
call="$(setup_call)"
[[ $RC -eq 0 ]] && grep -q 'done: APP01 prepared' "$T/out" && ! grep -q '^ec2 reboot-instances' "$LOG" \
  && jq -e '.iqn == "iqn.1991-05.com.microsoft:app01" and .igroup == "ig_app01"
    and ([.luns[].volume] | unique) == ["app01_data"] and ([.luns[].name] | sort) == ["lun0", "lun1"]' <<<"$call" >/dev/null \
  && jq -e '.cmds | any(. == "document:drs-fsxn-LabSetup")' "$STATE" >/dev/null \
  && grep -q 'IscsiTargets.*10.0.1.10,10.0.2.10' "$LOG" && jq -e '.cmds | any(test("drs-marker"))' "$STATE" >/dev/null \
  && ok "bootstrap: lab_setup (one volume, two LUNs), login to both LIFs, disks, markers" || bad "happy path (rc=$RC)"

# 2) MPIO needs two passes: install, reboot, claim, reboot (reboot_and_wait sees the boot time change each time)
reset "$(jq -c '.mpio_states = ["none", "installed", "claimed"]' <<<"$BASE")"; run lab-bootstrap.sh --host APP01
[[ $RC -eq 0 && $(grep -c '^ec2 reboot-instances' "$LOG") -eq 2 ]] && grep -q 'back (boot time' "$T/out" \
  && ok "bootstrap: MPIO in two passes, each followed by a reboot that comes back" || bad "MPIO passes (rc=$RC)"

# 3) reboot_and_wait: the boot time never changes -> dies, MPIO is never left half done silently
reset "$(jq -c '.mpio_states = ["none"] | .boot_stuck = true' <<<"$BASE")"; run lab-bootstrap.sh --host APP01
[[ $RC -ne 0 ]] && grep -q 'did not come back after reboot' "$T/out" && [[ -z "$(setup_call)" ]] \
  && ok "reboot_and_wait: a reboot that never comes back dies before lab_setup" || bad "stuck reboot (rc=$RC)"

# 4) MPIO still not claiming after three passes
reset "$(jq -c '.mpio_states = ["installed"]' <<<"$BASE")"; run lab-bootstrap.sh --host APP01
[[ $RC -ne 0 ]] && grep -q 'MPIO is not claiming iSCSI devices' "$T/out" && [[ $(grep -c '^ec2 reboot-instances' "$LOG") -eq 3 ]] \
  && [[ -z "$(setup_call)" ]] && ok "bootstrap: MPIO never claiming stops after three passes" || bad "MPIO never claims (rc=$RC)"

# 5) never renamed (#320): stops before any MPIO reboot
reset "$BASE"; EXTRA_ENV="FAKE_HOST=WIN-0ABCDEF" run lab-bootstrap.sh --host APP01
[[ $RC -ne 0 ]] && grep -q 'was not renamed to APP01' "$T/out" && ! grep -q '^ec2 reboot-instances' "$LOG" \
  && ok "bootstrap: a host never renamed stops before MPIO" || bad "never renamed (rc=$RC)"

# 6) the guest's IQN is not the one the lab expects: no LUNs are made for it
reset "$BASE"; EXTRA_ENV="FAKE_IQN=iqn.1991-05.com.microsoft:other" run lab-bootstrap.sh --host APP01
[[ $RC -ne 0 ]] && grep -q "source IQN 'iqn.1991-05.com.microsoft:other'" "$T/out" && [[ -z "$(setup_call)" ]] \
  && ok "bootstrap: a wrong IQN stops before lab_setup" || bad "wrong IQN (rc=$RC)"

# 7) a source on the second file system: its backend, Lambda and iSCSI endpoints (#125)
HB='{"APP03":{"backend":"secondary","function":"drs-fsxn-orchestrator","fsx_file_system_id":"fs-0bbbbbbbbbbbbbbbb","iscsi_ips":["10.0.3.10","10.0.4.10"]}}'
reset "$BASE"; EXTRA_ENV="FAKE_HOST=APP03 FAKE_IQN=iqn.1991-05.com.microsoft:app03 FAKE_TF_SOURCES={\"APP03\":\"i-0bbbbbbbbbbbbbbbb\"} FAKE_TF_HOST_BACKENDS=$HB" \
  run lab-bootstrap.sh --host APP03
[[ $RC -eq 0 ]] && jq -e '.backend == "secondary" and .igroup == "ig_app03"' <<<"$(setup_call)" >/dev/null \
  && grep -q 'IscsiTargets.*10.0.3.10,10.0.4.10' "$LOG" && ok "bootstrap: a second file system's backend and endpoints" \
  || bad "second file system (rc=$RC)"

# 8) a host that is not a lab source
reset "$BASE"; run lab-bootstrap.sh --host APP09
[[ $RC -ne 0 ]] && grep -q 'not a lab source' "$T/out" && ! grep -q '^ssm send-command' "$LOG" \
  && ok "bootstrap: an unknown host stops before any SSM call" || bad "unknown host (rc=$RC)"

# #328: the fake aws records every call it does not know; scripts often hide its exit code with || true
if [[ -s "$LOG.unhandled" ]]; then echo "FAIL calls the fake aws does not handle:"; sort -u "$LOG.unhandled" | sed 's/^/    | /'; fail=1
else echo "PASS no call the fake aws does not handle"; fi
exit $fail
