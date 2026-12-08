#!/usr/bin/env python3
"""Windows test of the post-launch claim (#150, #200): prints a self-contained PowerShell script.

The trigger's once/claim logic needs Windows PowerShell 5.1 (Get-Process start times, File CreateNew). Run it on any
lab Windows instance through SSM; every case runs in a child powershell.exe in %TEMP%\\fsxn200 and is removed after:

  python3 scripts/tests/post_launch_claim_windows.py > /tmp/t.ps1
  aws ssm send-command --instance-ids <i-...> --document-name AWS-RunPowerShellScript \\
    --parameters "$(jq -Rs '{commands: (split("\\n")), executionTimeout: ["900"]}' /tmp/t.ps1)"

Output: one PASS/FAIL line per case; the command fails when any case fails. Lab run 9 (#188): 13/13 PASS; against the
code before #200 the takeover cases C, D, H, I fail with "started no attach within 15 minutes".
"""
import os

SSM = os.path.join(os.path.dirname(__file__), "..", "..", "modules", "orchestrator", "ssm")


def sleeper(var):
    return (f"${var} = Start-Process powershell -ArgumentList '-NoProfile','-Command','Start-Sleep 300' -PassThru "
            "-WindowStyle Hidden; Start-Sleep 1\n")


def owner_json(var):
    return (f"(@{{ owner = @{{ pid = ${var}.Id; startTicks = (Get-Process -Id ${var}.Id).StartTime.ToUniversalTime()"
            ".Ticks } } | ConvertTo-Json -Compress)")


DEAD = sleeper("p") + "$j=" + owner_json("p") + "; Stop-Process -Id $p.Id -Force; $p.WaitForExit(); Set-Content $M $j; "
CLAIMED = "$r = Get-Content $M -Raw | ConvertFrom-Json; if ($r.owner.pid -eq $PID) {"
# name: (body, expected exit code, text the output must contain, text it must not contain)
CASES = {
    "A_fresh_claim": ("Enter-FsxnTriggerClaim $M; " + CLAIMED + " 'CLAIMED' }; exit 0", 0, "CLAIMED", None),
    "B_live_owner_waits": (sleeper("p") + "Set-Content $M " + owner_json("p") + "; Enter-FsxnTriggerClaim $M",
                           1, "started no attach within 15 minutes", "taking over"),
    "C_dead_owner_takeover": (DEAD + "Enter-FsxnTriggerClaim $M; " + CLAIMED[:-3]
                              + " -and (Test-Path ($M + '.takeover'))) { 'TOOKOVER' }; exit 0", 0, "TOOKOVER", None),
    "D_legacy_old_takeover": ("New-Item -ItemType File $M -Force | Out-Null; (Get-Item $M).LastWriteTimeUtc = "
                              "(Get-Date).ToUniversalTime().AddMinutes(-5); Enter-FsxnTriggerClaim $M; " + CLAIMED
                              + " 'TOOKOVER' }; exit 0", 0, "TOOKOVER", None),
    "E_legacy_fresh_waits": ("New-Item -ItemType File $M -Force | Out-Null; Enter-FsxnTriggerClaim $M",
                             1, "started no attach within 15 minutes", "taking over"),
    "F_dead_owner_token_exists_waits": (DEAD + "New-Item -ItemType File ($M + '.takeover') -Force | Out-Null; "
                                        "Enter-FsxnTriggerClaim $M", 1, "started no attach within 15 minutes",
                                        "taking over the stale claim"),
    "G_execution_started_waits_for_result": ("Set-Content $M '{\"executionId\":\"exec-1\",\"region\":\"r\"}'; "
                                             "Enter-FsxnTriggerClaim $M", 0, "finished: Success", None),
    "H_once_block_returns_on_stale": (DEAD + "Wait-FsxnTriggerOwner $M; 'RETURNED'; exit 0", 0, "RETURNED", None),
    "I_live_owner_too_old_takeover": (sleeper("p") + "Set-Content $M " + owner_json("p") + "; (Get-Item $M)"
                                      ".LastWriteTimeUtc = (Get-Date).ToUniversalTime().AddSeconds(-30); "
                                      "$script:FsxnOnceOwnerMaxAge = 10; Enter-FsxnTriggerClaim $M; " + CLAIMED
                                      + " 'TOOKOVER' }; Stop-Process -Id $p.Id -Force; exit 0", 0, "TOOKOVER", None),
    "J_takeover_reuses_owner_token": (sleeper("p") + "$j = (@{ owner = @{ pid = $p.Id; startTicks = (Get-Process -Id "
                                      "$p.Id).StartTime.ToUniversalTime().Ticks }; token = 'tok-dead-1' } | ConvertTo-Json "
                                      "-Compress); Stop-Process -Id $p.Id -Force; $p.WaitForExit(); Set-Content $M $j; "
                                      "Enter-FsxnTriggerClaim $M; $r = Get-Content $M -Raw | ConvertFrom-Json; if ($r.token "
                                      "-eq 'tok-dead-1' -and $script:FsxnClaimToken -eq 'tok-dead-1') { 'SAMETOKEN' }; exit 0",
                                      0, "SAMETOKEN", None),
    "K_fresh_claim_has_token": ("Enter-FsxnTriggerClaim $M; $r = Get-Content $M -Raw | ConvertFrom-Json; if ("
                                "$script:FsxnClaimToken -match '^[0-9a-f-]{36}$' -and $r.token -eq $script:FsxnClaimToken) "
                                "{ 'TOKEN' }; exit 0", 0, "TOKEN", None),
    "L_stale_sets_flag": (DEAD + "Wait-FsxnTriggerOwner $M; if ($script:FsxnStaleClaim) { 'FLAG' }; exit 0", 0, "FLAG", None),
    "M_hung_owner_stopped": (sleeper("p") + "Set-Content $M " + owner_json("p") + "; (Get-Item $M).LastWriteTimeUtc = "
                             "(Get-Date).ToUniversalTime().AddSeconds(-30); $script:FsxnOnceOwnerMaxAge = 10; "
                             "Enter-FsxnTriggerClaim $M; Start-Sleep 1; if (-not (Get-Process -Id $p.Id -ErrorAction "
                             "SilentlyContinue)) { 'STOPPED' }; exit 0", 0, "STOPPED", None),
}


def main():
    once = open(os.path.join(SSM, "post-launch-once.ps1")).read().split("$onceHdr = @{}")[0]  # functions only, no IMDS
    claim = open(os.path.join(SSM, "post-launch-claim.ps1")).read()
    lib = (once + "\n" + claim + "\nfunction Get-FsxnAutomation($ExecutionId,$Region){ [pscustomobject]@{Status="
           "'Success';FailureMessage=''} }\n$script:FsxnOnceTries=3; $script:FsxnOnceSleep=1\n")
    ps = ["$ErrorActionPreference='Continue'",
          "$dir = Join-Path $env:TEMP 'fsxn200'; Remove-Item $dir -Recurse -Force -ErrorAction SilentlyContinue; "
          "New-Item -ItemType Directory $dir | Out-Null",
          "$lib = @'", lib, "'@", "$fail = 0"]
    for name, (body, code, want, unwanted) in CASES.items():
        cond = f"$rc -eq {code} -and $out -like '*{want}*'" + (f" -and $out -notlike '*{unwanted}*'" if unwanted else "")
        ps += [f"$M = Join-Path $dir '{name}.json'",
               f"$case = $lib + \"`n`$M = '\" + $M + \"'`n\" + @'\n{body}\n'@",
               f"Set-Content (Join-Path $dir '{name}.ps1') $case",
               f"$out = (& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $dir '{name}.ps1') 2>&1 "
               "| Out-String); $rc = $LASTEXITCODE",
               f"if ({cond}) {{ 'PASS {name}' }} else {{ $fail = 1; 'FAIL {name} rc=' + $rc + ' :: ' + $out }}"]
    ps += ["Get-CimInstance Win32_Process -Filter \"Name='powershell.exe'\" | Where-Object { $_.CommandLine -like "
           "'*Start-Sleep 300*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }",
           "Remove-Item $dir -Recurse -Force -ErrorAction SilentlyContinue", "if ($fail) { exit 1 }"]
    print("\n".join(ps))


if __name__ == "__main__":
    main()
