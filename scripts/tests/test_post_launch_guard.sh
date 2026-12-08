#!/usr/bin/env bash
# Hermetic check that the PostLaunchTrigger SSM document starts with the isolated-SG guard,
# before the guest library preamble and before Clear-FsxnPersistentTarget (I-2).
HERE="$(cd "$(dirname "$0")" && pwd)"
MOD="$HERE/../../modules/orchestrator"
fail=0
ok() { echo "PASS $1"; }; bad() { echo "FAIL $1"; fail=1; }

G="$MOD/ssm/post-launch-guard.ps1.tftpl"
grep -q '${isolated_sg_name}' "$G" && grep -q '${isolated_sg_id}' "$G" && ok "guard templated with isolated SG name and id" || bad "guard template vars"
grep -q 'api/token' "$G" && grep -q 'security-groups' "$G" && ok "guard reads IMDSv2 security groups" || bad "guard IMDS"
grep -q 'exit 1' "$G" && ! grep -q 'Clear-Fsxn\|Set-Content\|Restart' "$G" && ok "guard exits non-zero and makes no changes" || bad "guard side effects"

# The document concatenates guard, preamble, trigger commands in that order.
S="$MOD/ssm.tf"
LINE="$(grep -n 'runCommand = concat(local.ssm_client, local.post_launch_once, local.post_launch_guard, local.guest_preamble' "$S" | cut -d: -f1)"
CLR="$(grep -n 'Clear-FsxnPersistentTarget)' "$S" | cut -d: -f1)"
[ -n "$LINE" ] && [ -n "$CLR" ] && [ "$LINE" -lt "$CLR" ] && ok "guard precedes preamble and Clear-FsxnPersistentTarget" || bad "guard ordering"
grep -q 'isolated_sg_name *= *aws_security_group.isolated.name' "$S" && grep -q 'isolated_sg_id *= *aws_security_group.isolated.id' "$S" \
  && ok "guard wired to the module's isolated SG" || bad "guard wiring"
# #150: the once-per-instance block runs first; it only reads (IMDS, its marker) and waits, it changes nothing.
O="$MOD/ssm/post-launch-once.ps1"
! grep -qE 'Set-Content|New-Item|Remove-Item|Clear-Fsxn|Restart|Start-SSMAutomationExecution|exit 3010' "$O" \
  && ok "once block makes no changes" || bad "once block side effects"
# #200: the claim is its own file, defined after the guard and the preamble, called after the reboot step.
K="$MOD/ssm/post-launch-claim.ps1"
grep -q "'CreateNew'" "$K" && grep -q 'Wait-FsxnTriggerOwner \$Marker' "$K" \
  && ok "marker is created atomically; a losing run waits for the owner" || bad "marker creation"
grep -q 'startTicks' "$K" && grep -q 'startTicks' "$O" && ok "claim records the owner process; waiters check it" || bad "owner process"
grep -q "\.takeover', 'CreateNew'" "$K" && grep -q "\.takeover'" "$O" \
  && ok "a stale claim is taken over once per instance (CreateNew token)" || bad "takeover token"
grep -qE '^function Enter-FsxnTriggerClaim' "$K" && [ "$(grep -cvE '^\s*(#|$)' "$K")" -gt 0 ] && ! grep -qE '^[^ #f}]' "$K" \
  && ok "claim file defines a function only" || bad "claim file has top-level statements"
grep -q 'local.guest_preamble, local.post_launch_claim, \[' "$S" && ok "claim defined after guard and preamble" || bad "claim order"
M="$(grep -n 'Enter-FsxnTriggerClaim \$onceMarker' "$S" | cut -d: -f1)"
[ -n "$M" ] && [ "$CLR" -lt "$M" ] && ok "marker created after the reboot step (a rebooting run is rerun by SSM)" || bad "marker order"
grep -q 'FsxnStaleClaim = $true;.*; return }' "$O" && ok "waiting returns on a stale owner instead of failing" || bad "stale return"
grep -q 'if (-not $script:FsxnStaleClaim -and ((Clear-FsxnPersistentTarget)' "$S" \
  && ok "a takeover skips the reboot step (the owner passed it; its attach made new logins)" || bad "takeover reboot skip"
grep -q 'token = $token' "$K" && grep -q '$token = \[string\]$old.token' "$K" \
  && grep -q 'Start-FsxnAutomation .* -ClientToken $script:FsxnClaimToken' "$S" \
  && grep -q 'ClientToken = $ClientToken' "$MOD/ssm/ssm-client.ps1" \
  && ok "the attach starts with the claim's ClientToken; a takeover reuses it" || bad "client token"
# #163: the SSM client only defines functions and makes no changes; the trigger no longer imports AWSPowerShell itself.
C="$MOD/ssm/ssm-client.ps1"
! grep -qE 'Set-Content|New-Item|Remove-Item|Clear-Fsxn|Restart|exit ' "$C" && ! grep -vE '^\s*(#|$)' "$C" | grep -qvE '^(function |\$script:FsxnSsmClient = \$null|\s|\})' \
  && ok "ssm client defines functions only and makes no changes" || bad "ssm client side effects"
! grep -q '{{' "$C" && ok "ssm client has no SSM parameter syntax" || bad "ssm client braces"
! grep -q 'Import-Module AWSPowerShell' "$S" "$O" && grep -q 'Start-FsxnAutomation' "$S" && grep -q 'Get-FsxnAutomation' "$O" \
  && ok "trigger and once block use the SDK client" || bad "trigger still imports AWSPowerShell"
exit $fail
