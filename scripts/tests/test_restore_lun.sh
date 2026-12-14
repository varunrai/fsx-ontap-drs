#!/usr/bin/env bash
# Hermetic tests for scripts/restore-lun.sh (#180 phase 5): fake aws and terraform, no network.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/lab_common.sh"
invokes() { grep -c '^lambda invoke' "$LOG" || true; }

reset "$FULL"; run restore-lun.sh --help
[[ $RC -eq 0 && ! -s "$LOG" ]] && grep -q Usage "$T/out" && ok "--help rc 0, no aws call" || bad "--help (rc=$RC)"
reset "$FULL"; run restore-lun.sh
[[ $RC -eq 2 && ! -s "$LOG" ]] && ok "no args rc 2" || bad "no args (rc=$RC)"
reset "$FULL"; run restore-lun.sh --hostname 'APP01;rm' --yes
[[ $RC -eq 2 && $(invokes) -eq 0 ]] && ok "bad hostname rc 2, no invoke" || bad "bad hostname (rc=$RC)"
reset "$FULL"; run restore-lun.sh --hostname APP01 --snapshot 'x"y' --yes
[[ $RC -eq 2 && $(invokes) -eq 0 ]] && ok "bad snapshot name rc 2, no invoke" || bad "bad snapshot (rc=$RC)"
reset "$FULL"; run restore-lun.sh --hostname APP01
[[ $RC -eq 2 && $(invokes) -eq 0 ]] && grep -q -- '--yes' "$T/out" && ok "no --yes: rc 2, nothing invoked, says --yes" || bad "no --yes (rc=$RC)"

reset "$FULL"; run restore-lun.sh --hostname app01.corp.local --dry-run
p="$(grep '^lambda invoke' "$LOG" | head -1)"
[[ $RC -eq 0 && $(invokes) -eq 1 ]] && grep -q '"dryRun":true' <<<"$p" && grep -q '"confirmHostname":"APP01"' <<<"$p" \
  && grep -q '"hostname":"APP01"' <<<"$p" && ! grep -q '"snapshot"' <<<"$p" && grep -q 'lun0' "$T/out" \
  && ok "--dry-run: one dry-run invoke with the normalised host, plan printed" || bad "dry run (rc=$RC $p)"

reset "$FULL"; run restore-lun.sh --hostname APP01 --snapshot drsfsxn_hourly.2026-12-08_0905 --yes
first="$(grep '^lambda invoke' "$LOG" | sed -n 1p)"; second="$(grep '^lambda invoke' "$LOG" | sed -n 2p)"
[[ $RC -eq 0 && $(invokes) -eq 2 ]] && grep -q '"dryRun":true' <<<"$first" && grep -q '"dryRun":false' <<<"$second" \
  && grep -q '"snapshot":"drsfsxn_hourly.2026-12-08_0905"' <<<"$second" && grep -q '"action":"restore_luns"' <<<"$second" \
  && ok "--yes: plan (dry run) then the restore with the snapshot" || bad "restore (rc=$RC)"
grep -q 'pre_restore_' "$T/out" && grep -qi 'start the instance' "$T/out" && ! grep -q '^ec2 start-instances' "$LOG" \
  && ok "prints the kept state and leaves starting the host to the operator" || bad "after restore"

# #274: the anomaly override reaches both invokes only when asked for
reset "$FULL"; run restore-lun.sh --hostname APP01 --snapshot drsfsxn_hourly.2026-12-08_0905 --allow-after-anomaly --yes
[[ $RC -eq 0 && $(grep -c '"allowAfterAnomaly":true' "$LOG") -eq 2 ]] \
  && ok "--allow-after-anomaly: sent with the plan and the restore" || bad "allow-after-anomaly (rc=$RC)"
reset "$FULL"; run restore-lun.sh --hostname APP01 --yes
[[ $RC -eq 0 ]] && ! grep -q 'allowAfterAnomaly' "$LOG" && ok "no override unless asked for" || bad "override by default"

# review #193: --dry-run wins over --yes (a habitual --yes must not turn a plan into a restore)
reset "$FULL"; run restore-lun.sh --hostname APP01 --dry-run --yes
[[ $RC -eq 0 && $(invokes) -eq 1 ]] && ! grep -q '"dryRun":false' "$LOG" && ok "--dry-run --yes: plan only" || bad "dry-run wins (rc=$RC)"
reset "$FULL"; run restore-lun.sh --hostname APP01 --dry-run
grep -qi 'not listed' "$T/out" && ok "plan warns that LUNs it does not list (a deleted one) are not restored" || bad "unlisted LUN note"
reset "$(jq -c '.restore_error="restore of APP01 refused: its instance is running, not stopped"' <<<"$FULL")"
run restore-lun.sh --hostname APP01 --yes
[[ $RC -eq 1 && $(invokes) -eq 1 ]] && grep -q 'not stopped' "$T/out" && ok "Lambda refusal: rc 1, no restore call, reason shown" || bad "refusal (rc=$RC)"
# #281: a profile whose default output is text must not turn the refusal into a success
reset "$(jq -c '.restore_error="restore of APP01 refused: its instance is running, not stopped" | .default_output="text"' <<<"$FULL")"
run restore-lun.sh --hostname APP01 --yes
[[ $RC -eq 1 && $(invokes) -eq 1 ]] && grep -q 'not stopped' "$T/out" && grep -q '^lambda invoke.*--output json' "$LOG" \
  && ok "text default output: the Lambda error still fails (rc 1)" || bad "text default output (rc=$RC)"
# #328: the fake aws records every call it does not know; scripts often hide its exit code with || true
if [[ -s "$LOG.unhandled" ]]; then echo "FAIL calls the fake aws does not handle:"; sort -u "$LOG.unhandled" | sed 's/^/    | /'; fail=1
else echo "PASS no call the fake aws does not handle"; fi
exit $fail
