#!/usr/bin/env bash
# Test driver for the tests in docs/validation/evidence.md.
#   drs-test.sh drill                      start a drill, wait for launch + post-launch action; prints the instance,
#                                          and exits non-zero if the job, the launch or a post-launch action fails
#   drs-test.sh recovery                   start a REAL recovery (requires CONFIRM=yes); exits like drill
#   drs-test.sh inspect [instance]         iSCSI sessions on the SVM + drill resources
#   drs-test.sh verify <instance>          guest view: IQN, sessions, MPIO paths, disks, marker files, guest log
#   drs-test.sh prod-check                 source still healthy: sessions, write+read marker
#   drs-test.sh terminate <instance>       terminate a drill instance and wait for teardown (an instance from a real
#                                          recovery needs CONFIRM=yes)
#   drs-test.sh settings '<json>'          update host record settings, e.g. '{"allowFenceStop":true}'
#   drs-test.sh --backend NAME <command>   the file system (registry name, #125) for inspect and settings; also
#                                          DRS_FSXN_BACKEND. Needed when the deployment serves several file systems.
if [[ "${1:-}" == --backend ]]; then
  . "$(dirname "$0")/names.sh"
  valid_backend_name "${2:-}" \
    || { echo "$(basename "$0"): invalid --backend '${2:-}' (a registry name)" >&2; exit 2; }
  export DRS_FSXN_BACKEND="$2"; shift 2
fi
. "$(dirname "$0")/common.sh"

# DRS_FSXN_HOST/DRS_FSXN_SRC (existing servers, scripts/onboard.sh) or the lab Terraform outputs.
# Generic HOST/SRC from the environment are ignored: a stray exported HOST must never pick the server.
# Another lab source: DRS_FSXN_HOST=APP03 scripts/drs-test.sh drill
# (its file system's orchestrator is used, see common.sh).
HOST="${DRS_FSXN_HOST:-$(tf_out source_hostname)}"
if [[ -n "${DRS_FSXN_SRC:-}" ]]; then SRC="$DRS_FSXN_SRC"
elif [[ -n "${DRS_FSXN_HOST:-}" ]]; then   # another lab source: look its instance up (Terraform output sources)
  SRC="$(tf_out_json sources 2>/dev/null | jq -r --arg h "$(host_key "$HOST")" '.[$h] // empty' 2>/dev/null || true)"
  [[ -n "$SRC" ]] \
    || die "no instance for $HOST: set DRS_FSXN_SRC (it is not a lab source in Terraform output sources)"
else SRC="$(tf_out source_instance_id)"; fi
# The lab's primary source (no DRS_FSXN_HOST): its file system from host_backends too, as common.sh does for a named
# host, so inspect and settings need no --backend in a lab with several file systems.
if [[ -z "$BACKEND" && -z "${DRS_FSXN_HOST:-}" ]]; then
  BACKEND="$(jq -r '.backend // empty' <<<"$(host_backend "$HOST")" 2>/dev/null || true)"
fi

# start_launch <--is-drill|--no-is-drill>: start the launch, wait for the job and the post-launch actions,
# print the recovery instance id. #282: exits non-zero unless the job completed, an instance launched and every
# post-launch run succeeded; a failure after the launch names the instance, which is left for you to inspect.
start_launch() {
  local sid job iid status launch i runs_query runs="" done=false filter since
  since="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  runs_query='items[0].participatingServers[0].launchActionsStatus.runs[]'
  runs_query+='.{action:action.name,status:status,failure:failureReason}'
  sid="$(source_server_id "$HOST" "$SRC")" || die "no single DRS source server for $HOST (see above)"
  [[ -n "$sid" ]] || die "no DRS source server for $HOST"
  # DRS keeps one launched instance per source server: starting a drill or a recovery terminates the instance it
  # launched before. After a real recovery that instance runs production (lab run 12: a drill started after a recovery
  # made DRS terminate the recovered server). Fail back first; a second recovery replaces the first only on request.
  local prod_ri
  prod_ri="$(aws drs describe-recovery-instances --filters "sourceServerIDs=$sid" --query \
    'items[?isDrill==`false` && ec2InstanceState!=`TERMINATED` && ec2InstanceState!=`NOT_FOUND`].ec2InstanceID' \
    --output text)" || die "could not check $sid for an instance of a real recovery; nothing was started"
  if [[ -n "$prod_ri" && "$prod_ri" != "None" ]]; then
    [[ "$1" == --is-drill ]] && die "$HOST was recovered: $prod_ri runs production now, and DRS would terminate it" \
      "when it launches the drill. Fail back first; nothing was started"
    [[ "${CONFIRM_REPLACE:-}" == "yes" ]] || die "$HOST was recovered: $prod_ri runs production now, and DRS" \
      "terminates it when it launches another recovery. Set CONFIRM_REPLACE=yes to replace it; nothing was started"
    log "CONFIRM_REPLACE=yes: DRS will terminate $prod_ri (the earlier recovery) when it launches this one"
  fi
  job="$(aws drs start-recovery $1 --source-servers "sourceServerID=$sid" --query job.jobID --output text)"
  filter="{\"jobIDs\":[\"$job\"]}"
  log "job $job started ($1)"
  for i in $(seq 1 "${DRS_TEST_JOB_POLLS:-120}"); do
    status="$(aws drs describe-jobs --filters "$filter" --query 'items[0].status' --output text)"
    [[ "$status" == "COMPLETED" ]] && break
    sleep 20
  done
  [[ "$status" == "COMPLETED" ]] || die "job $job is still $status after the wait; check it in the DRS console"
  launch="$(aws drs describe-jobs --filters "$filter" \
    --query 'items[0].participatingServers[0].launchStatus' --output text)"
  # participatingServers carries no instance ID; LAUNCH_END in the job log does.
  iid="$(aws drs describe-job-log-items --job-id "$job" \
    --query "items[?event=='LAUNCH_END'] | [0].eventData.targetInstanceID" --output text)"
  [[ "$launch" == "LAUNCHED" && "$iid" =~ ^i-[0-9a-f]+$ ]] \
    || die "job $job completed without a launched instance (launch $launch, instance ${iid:-none})"
  log "job $job $status, recovery instance $iid"
  log "waiting for post-launch actions"
  for i in $(seq 1 "${DRS_TEST_RUN_POLLS:-120}"); do
    runs="$(aws drs describe-jobs --filters "$filter" --query "$runs_query" --output json)"
    # done when there is at least one run and none is still in progress
    if ! jq -e 'map(select(.status=="IN_PROGRESS" or .status==null)) | length > 0' <<<"$runs" >/dev/null \
      && jq -e 'length > 0' <<<"$runs" >/dev/null; then
      jq . <<<"$runs" >&2; done=true; break
    fi
    sleep 30
  done
  $done || die "the post-launch actions of $iid did not finish in time; the instance is left running for you"
  if ! jq -e 'all(.status == "SUCCEEDED")' <<<"$runs" >/dev/null; then
    local why result
    why="$(jq -r 'map(select(.status != "SUCCEEDED") | "\(.action): \(.status) \(.failure // "")") | join("; ")' \
      <<<"$runs")"
    # Lab run 12: DRS's run of the trigger only waits for the attach an earlier run started, and Windows restarting
    # at the end of DRS's post-launch conversion can end that wait. DRS then reports the action FAILED although the
    # attach succeeded. When only our action failed, the instance's attach Automation decides.
    if jq -e --arg a "$ATTACH_ACTION" 'map(select(.status != "SUCCEEDED")) | all(.action == $a)' <<<"$runs" >/dev/null; then
      result="$(attach_result "$iid" "$since")"
      if [[ "${result#* }" == "Success" ]]; then
        log "DRS reports $why, but the attach Automation ${result%% *} for $iid succeeded (DRS's run was most" \
          "likely ended by the restart after its post-launch conversion); the launch passed"
        echo "$iid"; return 0
      fi
      [[ -n "$result" ]] && why+="; attach Automation ${result%% *}: ${result#* }"
    fi
    die "post-launch action failed on $iid: $why; the instance is left as it is; inspect it, then terminate it" \
      "with: $0 terminate $iid"
  fi
  echo "$iid"
}

ATTACH_ACTION="FSxN attach LUNs"  # the post-launch action configure-drs.sh registers
# attach_result <instance> <since>: "<execution id> <status>" of the newest attach Automation (AttachLuns) for the
# instance started after <since>, once it has finished (or after the wait); nothing when there is none.
attach_result() {
  local iid="$1" since="$2" doc ids id status i
  doc="${DRS_FSXN_ATTACH_DOC:-$(tf_out_opt automation_document)}"
  doc="${doc:-${FN%-orchestrator}-AttachLuns}"
  ids="$(aws ssm describe-automation-executions \
    --filters "Key=DocumentNamePrefix,Values=$doc" "Key=StartTimeAfter,Values=$since" \
    --query 'reverse(sort_by(AutomationExecutionMetadataList, &ExecutionStartTime))[].AutomationExecutionId' \
    --output text 2>/dev/null)" || return 0
  for id in $ids; do
    [[ "$(aws ssm get-automation-execution --automation-execution-id "$id" \
      --query 'AutomationExecution.Parameters.InstanceId[0]' --output text 2>/dev/null)" == "$iid" ]] || continue
    for i in $(seq 1 "${DRS_TEST_ATTACH_POLLS:-60}"); do
      status="$(aws ssm get-automation-execution --automation-execution-id "$id" \
        --query 'AutomationExecution.AutomationExecutionStatus' --output text 2>/dev/null)"
      [[ "$status" =~ ^(Pending|InProgress|Waiting)$ ]] || break
      sleep 30
    done
    echo "$id ${status:-unknown}"; return 0
  done
}

case "${1:-}" in
  drill) start_launch --is-drill ;;
  recovery)
    [[ "${CONFIRM:-}" == "yes" ]] || die "real recovery modifies production igroups; set CONFIRM=yes"
    start_launch --no-is-drill ;;
  inspect)
    # With an instance the Lambda finds its file system itself, and a name would override that (a stale
    # DRS_FSXN_BACKEND would read another file system), so none is sent; without one it needs the file system's name.
    if [[ -n "${2:-}" ]]; then
      invoke_lambda "$(jq -cn --arg i "$2" '{action:"inspect",instanceId:$i}')" | jq .
    else
      resolve_backend
      invoke_lambda "$(with_backend '{"action":"inspect"}')" | jq .
    fi ;;
  verify)
    [[ -n "${2:-}" ]] || die "instance id required"
    log "security groups: $(aws ec2 describe-instances --instance-ids "$2" \
      --query 'Reservations[0].Instances[0].SecurityGroups[].GroupName' --output text)"
    run_ps "$2" "
      'IQN: ' + (Get-InitiatorPort | ? ConnectionType -eq 'iSCSI').NodeAddress
      'Connections: ' + @(Get-IscsiConnection).Count + '; ' + ((iscsicli ListPersistentTargets | Select-String 'Total of') -join '')
      'Connections per portal:'; Get-IscsiConnection | Group-Object TargetAddress | % { '  ' + \$_.Name + ' x' + \$_.Count }
      mpclaim.exe -s -d
      Get-Disk | ? BusType -eq 'iSCSI' | ft Number,SerialNumber,OperationalStatus,IsReadOnly,Size -auto | Out-String
      Get-Volume | ? DriveLetter -in 'D','E' | ft DriveLetter,FileSystemLabel,HealthStatus -auto | Out-String
      foreach (\$d in 'D','E') { if (Test-Path \"\${d}:\\drs-marker.txt\") { \$d + ': ' + (Get-Content \"\${d}:\\drs-marker.txt\") } }
      'DNS registration: ' + ((Get-DnsClient | ? RegisterThisConnectionsAddress).InterfaceAlias -join ',')
      'Guest log:'; Get-Content C:\\ProgramData\\FsxnDr\\logs\\fsxndr.log -Tail 25
    " ;;
  prod-check)
    run_ps "$SRC" "
      'Connections: ' + @(Get-IscsiConnection).Count
      Add-Content D:\\drs-marker.txt (' prodwrite ' + (Get-Date -Format o)); Get-Content D:\\drs-marker.txt
      Get-Disk | ? BusType -eq 'iSCSI' | ft Number,OperationalStatus,IsReadOnly -auto | Out-String
    " ;;
  terminate)
    [[ -n "${2:-}" ]] || die "instance id required"
    require_instance_id "$2"
    # #321: a drill instance is terminated as asked; an instance from a real recovery may be serving production, so
    # it needs CONFIRM=yes like the recovery itself. Anything else (not a DRS recovery instance, lookup failed) stops.
    kind="$(aws drs describe-recovery-instances --filters "recoveryInstanceIDs=$2" \
      --query 'items[0].[isDrill,sourceServerID]' --output text)" || die "could not look up recovery instance $2"
    read -r is_drill src_server <<<"$kind"
    case "$is_drill" in
      True) ;;
      False)
        [[ "${CONFIRM:-}" == "yes" ]] || die "$2 is from a real recovery of source server $src_server, not a drill," \
          "and may be serving production; set CONFIRM=yes to terminate it" ;;
      *) die "$2 is not a DRS recovery instance (nothing terminated)" ;;
    esac
    aws drs terminate-recovery-instances --recovery-instance-ids "$2" >/dev/null
    log "terminating $2; waiting for teardown via EventBridge"
    for i in $(seq 1 40); do
      # by instance, never with a name: the Lambda finds the drill's file system (see inspect above)
      left="$(invoke_lambda "$(jq -cn --arg i "$2" '{action:"inspect",instanceId:$i}')" | jq '.drillVolumes | length')"
      if [[ "$left" == "0" ]]; then
        # DRS keeps the recovery-instance record after the instance is gone; drop it (#71). Not fatal: a failed
        # disconnect or delete is logged and the script still ends with exit 0 (#221).
        for j in $(seq 1 20); do
          st="$(aws drs describe-recovery-instances --filters "recoveryInstanceIDs=$2" \
            --query 'items[0].ec2InstanceState' --output text 2>/dev/null || true)"
          if [[ "$st" == "NOT_FOUND" || "$st" == "TERMINATED" ]]; then
            aws drs disconnect-recovery-instance --recovery-instance-id "$2" >/dev/null 2>&1 \
              || log "could not disconnect the recovery-instance record $2 (continuing)"
            sleep 5
            if aws drs delete-recovery-instance --recovery-instance-id "$2" >/dev/null 2>&1; then
              log "recovery-instance record deleted"
            else
              log "could not delete the recovery-instance record $2; delete it later:" \
                "aws drs delete-recovery-instance --recovery-instance-id $2"
            fi
            break
          fi
          [[ -z "$st" || "$st" == "None" ]] && break
          sleep 15
        done
        log "drill resources removed"; exit 0
      fi
      sleep 30
    done
    die "drill resources still present after 20 min" ;;
  settings)
    [[ -n "${2:-}" ]] || die "settings json required"
    resolve_backend   # the host record lives under its file system's prefix
    rec="$(aws ssm get-parameter --name "$PREFIX/host/$(host_key "$HOST")" --query Parameter.Value --output text)"
    invoke_lambda "$(with_backend "$(jq -cn --arg h "$HOST" --argjson r "$rec" --argjson s "$2" \
      '{action:"register_source",hostname:$h,instanceId:$r.instanceId,iqn:$r.iqn,settings:$s}')")" | jq .host ;;
  *) sed -n '2,11p' "$0"; exit 1 ;;
esac
