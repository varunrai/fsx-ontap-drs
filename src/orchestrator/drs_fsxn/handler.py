"""Lambda entrypoint.

Actions (event["action"]):
  prepare         - detect drill/recovery, build clones or fence + rotate IQN (post-launch Automation)
  open_network    - allow iSCSI for the instance after the guest switched IQN (post-launch Automation)
  verify_sessions - gate after guest login: only the assigned IQN may be logged in, else re-isolate
  finalize        - containment check (also on failure) + notification (post-launch Automation)
  early_trigger   - #150: an instance is running; if it is an isolated DRS launch, start the EarlyTrigger Automation
  teardown        - remove drill FlexClones/igroup/snapshot for an instance
  sweep           - scheduled cleanup of drills whose instance is gone (alerts on expired ones)
  register_source - onboarding: create/update the host record after validating its LUNs
  lab_setup       - lab only (ENABLE_LAB_ACTIONS=true): create LUNs, prod igroup, maps and optional consistency group
  lab_cleanup     - lab only (ENABLE_LAB_ACTIONS=true): delete the consistency group and purge deleted drill clones from the recovery queue before `terraform destroy`
  lab_release_ladder - lab only (ENABLE_LAB_ACTIONS=true): detach the locked snapshot ladder so lab-down can wait
                    out the existing locks (#180)
  inspect         - test helper: iSCSI LIFs/sessions and drill resources
  ontap_get       - read-only ONTAP REST GET (single or batched) for diagnostics and the status page
  preflight_facts - read-only ONTAP facts for the onboarding preflight (LUNs, volumes, consistency group, iSCSI LIFs)
  ensure_ladder   - onboarding (#180): set the locked snapshot ladder on a host's volumes and take a first locked
                    snapshot; never removes a policy or shortens a lock
  restore_luns    - operator only (#180, scripts/restore-lun.sh): restore a stopped host's LUNs in place from a
                    snapshot after keeping the current state as pre_restore_<epoch>; needs confirmHostname
  ladder_check    - EventBridge hourly (#180): snapshot growth per protected volume; a jump sets the host's anomaly,
                    extends the verified-good lock and alerts
  clear_anomaly   - operator only (#180): clear a host's anomaly after checking it; needs confirmHostname and a reason

EventBridge "EC2 Instance State-change Notification" events: `running` maps to early_trigger (#150: start the attach
for a DRS launch without waiting for DRS's post-launch action), every other state to teardown.
"""

import json
import os
import traceback

from .aws import AwsAdapter
from .logic import FailClosed, SafetyError
from .ontap import OntapClient
from .preflight_facts import gather as gather_preflight_facts, parse_request as parse_preflight_request
from .workflows import Config, Orchestrator


LAB_ACTIONS = frozenset({"lab_setup", "lab_cleanup", "lab_release_ladder"})


def _build():
    cfg = Config.from_env()
    aws = AwsAdapter()
    secret = aws.secret_json(os.environ["ONTAP_SECRET_ARN"])
    ontap = OntapClient(
        os.environ["ONTAP_HOST"], secret["username"], secret["password"],
        verify_tls=os.environ.get("ONTAP_VERIFY_TLS", "false").lower() == "true",
    )
    return Orchestrator(cfg, ontap, aws)


def _require_lab_actions(action):
    if os.environ.get("ENABLE_LAB_ACTIONS") != "true":
        raise ValueError(f"lab actions are disabled: '{action}' needs ENABLE_LAB_ACTIONS=true (lab deployments only)")


def _from_state_change(event):
    """EventBridge 'EC2 Instance State-change Notification' -> the action event it stands for."""
    detail = event["detail"]
    action = "early_trigger" if detail.get("state") == "running" else "teardown"
    return {"action": action, "instanceId": detail["instance-id"]}


def _ontap_get(orch, event):
    """Read-only diagnostics (GET only), e.g. {"path": "/storage/volumes", "params": {...}}, or a batch:
    {"requests": [{"path": ..., "params": {...}}, ...]} -> list of responses (status page)."""
    if "requests" in event:
        return [orch.ontap.get(r["path"], **r.get("params", {})) for r in event["requests"]]
    return orch.ontap.get(event["path"], **event.get("params", {}))


def _preflight_facts(orch, event):
    svm, iqn, consistency_group = parse_preflight_request(event)
    svm = svm or orch.cfg.svm
    # "svm": which SVM the facts are from; onboard.sh tags only that SVM's volumes for AWS Backup (#222).
    return {**gather_preflight_facts(orch.ontap, svm, iqn, consistency_group), "svm": svm}


def _actions(orch):
    """action name -> function(event). Built per call because the orchestrator is."""
    mode = lambda event: event.get("modeOverride", "auto")  # noqa: E731
    return {
        "prepare": lambda e: orch.prepare(e["instanceId"], mode_override=mode(e),
                                          allow_fence_stop=e.get("allowFenceStop"),
                                          snapshot_selection=e.get("snapshotSelection")),
        "open_network": lambda e: orch.open_network(e["instanceId"], mode(e)),
        "verify_sessions": lambda e: orch.verify_sessions(e["instanceId"], mode(e)),
        "finalize": lambda e: orch.finalize(e["instanceId"], e.get("mode", ""), e.get("hostname", ""),
                                            e.get("status", "Success"), e.get("detail", "")),
        "teardown": lambda e: orch.teardown(e["instanceId"]),
        "early_trigger": lambda e: orch.early_trigger(e["instanceId"]),
        "sweep": lambda e: orch.sweep(),
        "register_source": lambda e: orch.register_source(e["hostname"], e["instanceId"], e.get("iqn"),
                                                          e.get("settings")),
        "lab_setup": lambda e: orch.lab.lab_setup(e["iqn"], e["igroup"], e["luns"], e.get("consistencyGroup")),
        "lab_cleanup": lambda e: orch.lab.lab_cleanup(e["consistencyGroup"]),
        "lab_release_ladder": lambda e: orch.lab.lab_release_ladder(),
        "inspect": lambda e: orch.inspect(e.get("instanceId")),
        "ensure_ladder": lambda e: orch.ensure_ladder(e["hostname"], e["schedules"], e.get("firstSnapshot", True)),
        "restore_luns": lambda e: orch.restore_luns(e["hostname"], e.get("snapshot"), e.get("confirmHostname", ""),
                                                    _strict_bool(e, "dryRun")),
        "ladder_check": lambda e: orch.ladder_check(),
        "clear_anomaly": lambda e: orch.clear_anomaly(e["hostname"], e.get("confirmHostname", ""), e.get("reason", "")),
        "ontap_get": lambda e: _ontap_get(orch, e),
        "preflight_facts": lambda e: _preflight_facts(orch, e),
    }


def _strict_bool(event, key):
    """A JSON true/false or absent (false). Anything else is refused: a quoted "true" must not mean false."""
    value = event.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false, not {value!r}")
    return value


def lambda_handler(event, context):
    print(json.dumps({"event": event}))
    orch = _build()

    if event.get("detail-type") == "EC2 Instance State-change Notification":
        event = _from_state_change(event)

    action = event.get("action")
    try:
        handler = _actions(orch).get(action)
        if handler is None:
            raise ValueError(f"unknown action '{action}'")
        if action in LAB_ACTIONS:
            _require_lab_actions(action)
        return handler(event)
    except (FailClosed, SafetyError) as e:
        orch.aws.notify(orch.cfg.sns_topic, f"DRS-FSxN {action} FAILED CLOSED", f"{e}\n\n{traceback.format_exc()}")
        raise
