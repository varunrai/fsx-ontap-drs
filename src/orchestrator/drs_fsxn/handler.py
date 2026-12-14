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

#125: the Lambda serves every backend (FSx for ONTAP file system) of the registry (backends.py; without BACKENDS_PARAM
the one backend "default" from ONTAP_HOST / ONTAP_SECRET_ARN / SVM_NAME / PARAM_PREFIX). router.py sends each action to
the backend of its host; register_source, inspect, ontap_get, preflight_facts and the lab actions take an optional
"backend" (default: the only backend, else "default").
"""

import json
import os
import time
import traceback

from .aws import AwsAdapter
from .backends import load_registry
from .logic import FailClosed, SafetyError
from .ontap import OntapClient
from .preflight_facts import gather as gather_preflight_facts, parse_request as parse_preflight_request
from .router import Router
from .workflows import Config


LAB_ACTIONS = frozenset({"lab_setup", "lab_cleanup", "lab_release_ladder"})

# #328: kept while the Lambda container stays warm. The boto3 clients, and each ONTAP secret for at most
# SECRET_TTL_SECONDS; an ONTAP 401 (a rotated password) drops the secrets so the next event reads them again. The
# backend registry and the host records are still read on every event.
SECRET_TTL_SECONDS = 300
_CACHE = {"aws": None, "secrets": {}}


def _reset():
    """Forget the warm-container cache (tests, and after an ONTAP 401)."""
    _CACHE["aws"] = None
    _CACHE["secrets"].clear()


def _aws():
    if _CACHE["aws"] is None:
        _CACHE["aws"] = AwsAdapter()
    return _CACHE["aws"]


def _secret(aws, arn):
    now = time.time()
    hit = _CACHE["secrets"].get(arn)
    if hit and now - hit[0] < SECRET_TTL_SECONDS:
        return hit[1]
    secret = aws.secret_json(arn)
    _CACHE["secrets"][arn] = (now, secret)
    return secret


def _build():
    """The Router over the backend registry. A backend's secret is read, and its ONTAP client built, on first use."""
    cfg = Config.from_env()
    aws = _aws()
    verify_tls = os.environ.get("ONTAP_VERIFY_TLS", "false").lower() == "true"

    def make_ontap(backend):
        secret = _secret(aws, backend.secret_arn)
        return OntapClient(backend.ontap_host, secret["username"], secret["password"], verify_tls=verify_tls)

    return Router(cfg, load_registry(os.environ, aws), aws, make_ontap)


def _require_lab_actions(action):
    if os.environ.get("ENABLE_LAB_ACTIONS") != "true":
        raise ValueError(f"lab actions are disabled: '{action}' needs ENABLE_LAB_ACTIONS=true (lab deployments only)")


def _from_state_change(event):
    """EventBridge 'EC2 Instance State-change Notification' -> the action event it stands for."""
    detail = event["detail"]
    action = "early_trigger" if detail.get("state") == "running" else "teardown"
    return {"action": action, "instanceId": detail["instance-id"]}


def _ontap_get(router, event):
    """Read-only diagnostics (GET only), e.g. {"path": "/storage/volumes", "params": {...}}, or a batch:
    {"requests": [{"path": ..., "params": {...}}, ...]} -> list of responses (status page)."""
    orch = router.backend(event.get("backend"))
    if "requests" in event:
        return [orch.ontap.get(r["path"], **r.get("params", {})) for r in event["requests"]]
    return orch.ontap.get(event["path"], **event.get("params", {}))


def _preflight_facts(router, event):
    orch = router.backend(event.get("backend"))
    svm, iqn, consistency_group = parse_preflight_request(event)
    # #242: with several backends a backend is one SVM; another SVM here would read (and onboard.sh would tag) the
    # volumes of an SVM the named backend does not serve.
    if svm and router.multi and svm != orch.cfg.svm:
        raise ValueError(f"svm {svm!r} is not the SVM of backend {orch.cfg.backend!r} ({orch.cfg.svm!r}); "
                         "leave svm out or name the backend that serves it")
    svm = svm or orch.cfg.svm
    # "svm": which SVM the facts are from; onboard.sh tags only that SVM's volumes for AWS Backup (#222).
    return {**gather_preflight_facts(orch.ontap, svm, iqn, consistency_group), "svm": svm}


def _actions(orch):
    """action name -> function(event). Built per call because the router is. `orch` is the Router (router.py)."""
    lab = lambda event: orch.backend(event.get("backend")).lab  # noqa: E731
    mode = lambda event: event.get("modeOverride", "auto")  # noqa: E731
    return {
        "prepare": lambda e: orch.prepare(e["instanceId"], mode_override=mode(e),
                                          allow_fence_stop=e.get("allowFenceStop"),
                                          snapshot_selection=e.get("snapshotSelection"),
                                          execution_id=e.get("executionId")),
        "open_network": lambda e: orch.open_network(e["instanceId"], mode(e)),
        "verify_sessions": lambda e: orch.verify_sessions(e["instanceId"], mode(e)),
        "finalize": lambda e: orch.finalize(e["instanceId"], e.get("mode", ""), e.get("hostname", ""),
                                            e.get("status", "Success"), e.get("detail", "")),
        "teardown": lambda e: orch.teardown(e["instanceId"]),
        "early_trigger": lambda e: orch.early_trigger(e["instanceId"]),
        "sweep": lambda e: orch.sweep(),
        "register_source": lambda e: orch.register_source(e["hostname"], e["instanceId"], e.get("iqn"),
                                                          e.get("settings"), backend=e.get("backend"),
                                                          drop=e.get("drop")),
        "lab_setup": lambda e: lab(e).lab_setup(e["iqn"], e["igroup"], e["luns"], e.get("consistencyGroup")),
        "lab_cleanup": lambda e: lab(e).lab_cleanup(e["consistencyGroup"]),
        "lab_release_ladder": lambda e: lab(e).lab_release_ladder(),
        "inspect": lambda e: orch.inspect(e.get("instanceId"), backend=e.get("backend")),
        "ensure_ladder": lambda e: orch.ensure_ladder(e["hostname"], e["schedules"], e.get("firstSnapshot", True)),
        "restore_luns": lambda e: orch.restore_luns(e["hostname"], e.get("snapshot"), e.get("confirmHostname", ""),
                                                    _strict_bool(e, "dryRun"), _strict_bool(e, "allowAfterAnomaly")),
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
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    if callable(remaining):  # #290: lets ladder_check and sweep skip backends they have no time left for
        orch.deadline = time.time() + float(remaining()) / 1000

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
        _forget_secrets_on_auth_error(e)
        orch.aws.notify(orch.cfg.sns_topic, f"DRS-FSxN {action} FAILED CLOSED", f"{e}\n\n{traceback.format_exc()}")
        raise
    except Exception as e:
        _forget_secrets_on_auth_error(e)
        raise


def _forget_secrets_on_auth_error(error):
    """An ONTAP 401 anywhere in the failure: the cached password may have been rotated; read it again next time."""
    if "HTTP 401" in str(error) or "HTTP 401" in str(error.__cause__ or ""):
        _CACHE["secrets"].clear()
