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
  lab_cleanup     - lab only (ENABLE_LAB_ACTIONS=true): delete the consistency group before `terraform destroy`
  inspect         - test helper: iSCSI LIFs/sessions and drill resources
  ontap_get       - read-only ONTAP REST GET (single or batched) for diagnostics and the status page
  preflight_facts - read-only ONTAP facts for the onboarding preflight (LUNs, volumes, consistency group, iSCSI LIFs)

EventBridge "EC2 Instance State-change Notification" events: `running` maps to early_trigger (#150: start the attach
for a DRS launch without waiting for DRS's post-launch action), every other state to teardown.
"""

import json
import os
import traceback

from .aws import AwsAdapter
from .logic import FailClosed, SafetyError
from .ontap import OntapClient
from .preflight_facts import gather as gather_preflight_facts
from .workflows import Config, Orchestrator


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


def lambda_handler(event, context):
    print(json.dumps({"event": event}))
    orch = _build()

    if event.get("detail-type") == "EC2 Instance State-change Notification":
        detail = event["detail"]
        action = "early_trigger" if detail.get("state") == "running" else "teardown"
        event = {"action": action, "instanceId": detail["instance-id"]}

    action = event.get("action")
    try:
        if action == "prepare":
            return orch.prepare(
                event["instanceId"],
                mode_override=event.get("modeOverride", "auto"),
                allow_fence_stop=event.get("allowFenceStop"),
                snapshot_selection=event.get("snapshotSelection"),
            )
        if action == "open_network":
            return orch.open_network(event["instanceId"], event.get("modeOverride", "auto"))
        if action == "verify_sessions":
            return orch.verify_sessions(event["instanceId"], event.get("modeOverride", "auto"))
        if action == "finalize":
            return orch.finalize(event["instanceId"], event.get("mode", ""), event.get("hostname", ""),
                                 event.get("status", "Success"), event.get("detail", ""))
        if action == "teardown":
            return orch.teardown(event["instanceId"])
        if action == "early_trigger":
            return orch.early_trigger(event["instanceId"])
        if action == "sweep":
            return orch.sweep()
        if action == "register_source":
            return orch.register_source(event["hostname"], event["instanceId"], event.get("iqn"),
                                        event.get("settings"))
        if action == "lab_setup":
            _require_lab_actions(action)
            return orch.lab_setup(event["iqn"], event["igroup"], event["luns"], event.get("consistencyGroup"))
        if action == "lab_cleanup":
            _require_lab_actions(action)
            return orch.lab_cleanup(event["consistencyGroup"])
        if action == "inspect":
            return orch.inspect(event.get("instanceId"))
        if action == "ontap_get":
            # Read-only diagnostics (GET only), e.g. {"path": "/storage/volumes", "params": {...}}, or a batch:
            # {"requests": [{"path": ..., "params": {...}}, ...]} -> list of responses (status page).
            if "requests" in event:
                return [orch.ontap.get(r["path"], **r.get("params", {})) for r in event["requests"]]
            return orch.ontap.get(event["path"], **event.get("params", {}))
        if action == "preflight_facts":
            iqn = event.get("iqn")
            if not isinstance(iqn, str) or not iqn.strip():
                raise ValueError("preflight_facts needs a non-empty 'iqn'")
            for field in ("svm", "consistencyGroup"):
                if event.get(field) is not None and not isinstance(event[field], str):
                    raise ValueError(f"preflight_facts: '{field}' must be a string")
            return gather_preflight_facts(orch.ontap, event.get("svm") or orch.cfg.svm, iqn,
                                          event.get("consistencyGroup") or None)
        raise ValueError(f"unknown action '{action}'")
    except (FailClosed, SafetyError) as e:
        orch.aws.notify(orch.cfg.sns_topic, f"DRS-FSxN {action} FAILED CLOSED", f"{e}\n\n{traceback.format_exc()}")
        raise
