"""Live status collector for the DRS x FSxN status page.

Read-only. Uses the local AWS CLI (your credentials) for DRS, EC2, FSx, CloudWatch and SSM,
and the orchestrator Lambda's GET-only `ontap_get` action for ONTAP (the SVM is only
reachable from inside the VPC). Output schema: see README.md.
"""

import datetime as dt
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
import types
import weakref
from concurrent.futures import ThreadPoolExecutor

import readiness as readiness_mod
from backends import backend_cfg

DRILL_PREFIX = "drl_"
DRILL_MARKER = "drs-fsxn-drill"
WORKFLOW_STEPS = ["WaitForSsmOnline", "Prepare", "GuestIdentity", "OpenNetwork",
                  "GuestLogin", "VerifySessions", "GuestAttach", "Finalize"]
LIVE_STATES = ("pending", "running")


THROTTLED = re.compile(r"\(429\)|Throttl|Rate exceeded|TooManyRequests", re.I)


class AwsCli:
    """Runs the AWS CLI with credentials resolved once and shared by every call.

    Each `aws` process would otherwise resolve credentials itself; with `aws login` / SSO that is
    a token call per process, and a parallel refresh gets throttled (HTTP 429 on CreateOAuth2Token).
    """

    REFRESH_BEFORE = 300  # seconds before expiry
    MAX_PROCESSES = 6  # aws CLI processes at once, whatever the thread pools ask for

    def __init__(self, region, run=subprocess.run, sleep=time.sleep, function=None):
        self.region, self.function = region, function
        self._run, self._sleep = run, sleep
        self._lock = threading.Lock()
        self._env, self._expires = None, 0.0
        # #328: the collector's pools nest (backends x reads), so bound the aws processes running at once
        self._slots = threading.BoundedSemaphore(self.MAX_PROCESSES)

    def _credentials_env(self):
        with self._lock:
            if self._env is None or time.time() > self._expires - self.REFRESH_BEFORE:
                res = self._run(["aws", "configure", "export-credentials", "--format", "process"],
                                capture_output=True, text=True, timeout=60)
                if res.returncode:
                    raise RuntimeError(f"aws credentials: {res.stderr.strip()[-300:]}")
                c = json.loads(res.stdout)
                env = {k: v for k, v in os.environ.items() if k not in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE")}
                env.update(AWS_ACCESS_KEY_ID=c["AccessKeyId"], AWS_SECRET_ACCESS_KEY=c["SecretAccessKey"])
                if c.get("SessionToken"):
                    env["AWS_SESSION_TOKEN"] = c["SessionToken"]
                else:
                    env.pop("AWS_SESSION_TOKEN", None)
                exp = c.get("Expiration")
                self._expires = (dt.datetime.fromisoformat(exp.replace("Z", "+00:00")).timestamp() if exp
                                 else time.time() + 3600)
                self._env = env
            return self._env

    def call(self, service, op, *args):
        cmd = ["aws", service, op, "--region", self.region, "--output", "json", *args]
        for attempt in range(4):
            env = self._credentials_env()
            with self._slots:
                res = self._run(cmd, capture_output=True, text=True, timeout=90, env=env)
            if not res.returncode:
                return json.loads(res.stdout or "{}")
            if attempt < 3 and THROTTLED.search(res.stderr or ""):
                self._sleep(1.5 * 2 ** attempt)
                continue
            raise RuntimeError(f"aws {service} {op}: {res.stderr.strip()[-300:]}")

    def invoke(self, function, payload):
        with tempfile.NamedTemporaryFile(suffix=".json") as out:
            meta = self.call("lambda", "invoke", "--function-name", function,
                             "--cli-binary-format", "raw-in-base64-out",
                             "--payload", json.dumps(payload), out.name)
            with open(out.name) as fh:
                body = json.loads(fh.read() or "null")
        if meta.get("FunctionError"):
            msg = body.get("errorMessage") if isinstance(body, dict) else body
            raise RuntimeError(f"lambda {payload.get('action')}: {msg}")
        return body

    def ontap_get(self, requests):
        """GET-only ONTAP reads via the orchestrator Lambda: [{"path", "params"}] -> [{"records": [...]}]."""
        return self.invoke(self.function, {"action": "ontap_get", "requests": requests})


class FunctionCli:
    """A view of one AwsCli (shared credentials) bound to one backend's orchestrator function. `registry` is the
    backend's name in that orchestrator's backend registry (#125): its ONTAP reads name it, so one orchestrator
    serving several file systems reads the right one. None (a deployment of its own) sends no "backend"."""

    def __init__(self, parent, function, registry=None):
        self.parent, self.function, self.registry = parent, function, registry

    def call(self, service, op, *args):
        return self.parent.call(service, op, *args)

    def ontap_get(self, requests):
        payload = {"action": "ontap_get", "requests": requests}
        if self.registry:
            payload["backend"] = self.registry
        return self.parent.invoke(self.function, payload)


class TtlCache:
    """Caches `produce()` for `ttl` seconds; one production at a time, concurrent callers share it.

    An exception from `produce` propagates and leaves any previous value (and its age) untouched.
    """

    def __init__(self, produce, ttl, clock=time.time):
        self._produce, self._ttl, self._clock = produce, ttl, clock
        self._lock = threading.Lock()
        self._value, self._at = None, 0.0

    def get(self):
        with self._lock:
            if self._value is None or self._clock() - self._at > self._ttl:
                self._value = self._produce()
                self._at = self._clock()
            return self._value


# ------------------------------------------------------------------ fetch
# Parallel `aws` processes each refresh SSO/login tokens; more than ~4 at once gets throttled (HTTP 429).
MAX_WORKERS = 4


def _ontap_batch(cli, cfg):
    """All ONTAP reads in one GET-only Lambda invocation (the SVM is only reachable from the VPC)."""
    svm = {"svm.name": cfg["svm"], "max_records": 1000}
    reqs = {
        "lifs": ("/network/ip/interfaces", {**svm, "services": "data_iscsi",
                                            "fields": "name,ip.address,state,location.home_node.name,location.node.name"}),
        "sessions": ("/protocols/san/iscsi/sessions", {**svm, "fields": "initiator,connections,igroups"}),
        "volumes": ("/storage/volumes", {**svm, "is_svm_root": "false",
                                         "fields": "uuid,name,space.size,space.used,space.performance_tier_footprint,"
                                                    "space.capacity_tier_footprint,tiering.policy,clone,comment,qos.policy.name,metric,create_time"}),
        "igroups": ("/protocols/san/igroups", {**svm, "fields": "name,initiators"}),
        "luns": ("/storage/luns", {**svm, "fields": "name,serial_number,space.size,space.used,location.volume.name"}),
        "lunMaps": ("/protocols/san/lun-maps", {**svm, "fields": "lun.name,igroup.name"}),
    }
    body = cli.ontap_get([{"path": path, "params": params} for path, params in reqs.values()])
    return {key: (res or {}).get("records", []) for key, res in zip(reqs, body or [])}


def _snapshot_batch(cli, volumes, luns):
    """(#180) Snapshots with their lock times for every production volume that holds a LUN, in one more GET-only
    invocation: volume name -> records. Drill clones and volumes without LUNs are not read."""
    with_luns = {str(lun.get("name", "")).split("/")[2] for lun in luns or []
                 if str(lun.get("name", "")).startswith("/vol/")}
    vols = [v for v in volumes or [] if v.get("name") in with_luns and v.get("uuid")
            and not (v.get("clone") or {}).get("is_flexclone")]
    if not vols:
        return {}
    body = cli.ontap_get([{"path": f"/storage/volumes/{v['uuid']}/snapshots",
                           "params": {"fields": "name,create_time,snaplock_expiry_time", "max_records": 1000}}
                          for v in vols])
    return {v["name"]: (res or {}).get("records", []) for v, res in zip(vols, body or [])}


def _metrics(cli, cfg, now):
    dims = [{"Name": "FileSystemId", "Value": cfg["fsxId"]}]

    def stat(qid, name, stat="Sum", extra=()):
        return {"Id": qid, "ReturnData": False, "MetricStat": {
            "Metric": {"Namespace": "AWS/FSx", "MetricName": name, "Dimensions": dims + list(extra)},
            "Period": 300, "Stat": stat}}

    queries = [
        stat("rb", "DataReadBytes"), stat("wb", "DataWriteBytes"),
        stat("ro", "DataReadOperations"), stat("wo", "DataWriteOperations"),
        stat("rt", "DataReadOperationTime"), stat("wt", "DataWriteOperationTime"),
        {"Id": "throughput", "Expression": "(rb+wb)/PERIOD(rb)/1048576"},
        {"Id": "iops", "Expression": "(ro+wo)/PERIOD(ro)"},
        {"Id": "latency", "Expression": "IF((ro+wo)>0,(rt+wt)/(ro+wo)*1000,0)"},
    ]
    used = stat("used", "StorageUsed", "Average",
                [{"Name": "StorageTier", "Value": "SSD"}, {"Name": "DataType", "Value": "All"}])
    used["ReturnData"] = True
    queries.append(used)
    pool = stat("pool", "StorageUsed", "Average",  # the capacity pool: no data when the file system has none
                [{"Name": "StorageTier", "Value": "StandardCapacityPool"}, {"Name": "DataType", "Value": "All"}])
    pool["ReturnData"] = True
    queries.append(pool)
    res = cli.call("cloudwatch", "get-metric-data", "--metric-data-queries", json.dumps(queries),
                   "--start-time", (now - dt.timedelta(hours=2)).isoformat(),
                   "--end-time", now.isoformat(), "--scan-by", "TimestampAscending")
    return {r["Id"]: r.get("Values", []) for r in res.get("MetricDataResults", [])}


# #288: a finished execution never changes, so it is read once per client and kept; the others are read again.
FINISHED_EXECUTIONS = {"Success", "Failed", "TimedOut", "Cancelled", "CompletedWithSuccess", "CompletedWithFailure",
                       "Rejected", "Exited"}
MAX_EXECUTION_READS = 40  # uncached executions read per refresh; the rest follow on later refreshes
_EXECUTIONS = weakref.WeakKeyDictionary()  # cli -> {execution id: finished execution}
_EXECUTIONS_LOCK = threading.Lock()


def _automations(cli, doc, now):
    """Every execution of the automation document in the last 24 h, newest first -> (executions, errors).

    #288: no cap shared by all hosts (in a drill of many hosts, or after retries, a host's failed run dropped out of
    the newest 10, and with it its crit alert). Finished executions come from the client's cache; at most
    MAX_EXECUTION_READS others are read per refresh, newest first, and any left over are named in errors.
    #251: one execution that cannot be read (SSM throttles) is left out and named in errors; the others stay."""
    since = (now - dt.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    execs = cli.call("ssm", "describe-automation-executions", "--filters", json.dumps([
        {"Key": "DocumentNamePrefix", "Values": [doc]},
        {"Key": "StartTimeAfter", "Values": [since]}]))["AutomationExecutionMetadataList"]
    execs.sort(key=lambda e: e.get("ExecutionStartTime", ""), reverse=True)
    listed = {f"{doc}|{e.get('AutomationExecutionId')}" for e in execs}
    with _EXECUTIONS_LOCK:
        cache = _EXECUTIONS.setdefault(cli, {})
        for key in [k for k in cache if k.startswith(f"{doc}|") and k not in listed]:
            del cache[key]  # older than the window
        cached = dict(cache)
    out, failed, left, reads = [], [], 0, 0
    for e in execs:
        eid = e["AutomationExecutionId"]
        if f"{doc}|{eid}" in cached:
            out.append(cached[f"{doc}|{eid}"])
            continue
        if reads >= MAX_EXECUTION_READS:
            left += 1
            continue
        reads += 1
        try:
            ex = cli.call("ssm", "get-automation-execution", "--automation-execution-id", eid)["AutomationExecution"]
        except Exception as err:  # noqa: BLE001 - one unread execution must not hide the others
            failed.append(err)
            continue
        out.append(ex)
        if ex.get("AutomationExecutionStatus") in FINISHED_EXECUTIONS:
            with _EXECUTIONS_LOCK:
                _EXECUTIONS.setdefault(cli, {})[f"{doc}|{eid}"] = ex
    errors = [f"automations: {len(failed)} of {len(execs)} executions unread ({failed[0]})"] if failed else []
    if left:
        errors.append(f"automations: {left} older executions not read yet (read on the next refreshes)")
    return out, errors


ERROR_TTL_SECONDS = 30  # #325: how long a launch-settings result with failed reads is reused


class ReadinessFetcher:
    """Per-source-server launch settings for the readiness checks, cached separately from the page's short TTL.

    `get(ids)` returns {"bySource": {sid: {"launchConfig", "launchActions", "launchTemplate", "replicationConfig"}}, "errors": [...]}.
    The whole result is reused for `ttl` seconds unless the set of source server ids changes. A failing read
    leaves only that value None and adds "readiness <sid> <op>: <message>" to errors.
    """

    def __init__(self, cli, ttl=300, clock=time.time):
        self._cli, self._ttl, self._clock = cli, ttl, clock
        self._lock = threading.Lock()
        self._key, self._value, self._at = None, None, 0.0

    def get(self, source_server_ids, version=None):
        """`version` (the onboard.sh progress records) also keys the cache: configure-drs.sh changes the launch
        settings minutes after the source server appeared, so a progress update must refetch them."""
        key = (tuple(sorted({i for i in source_server_ids if i})), version)
        with self._lock:
            # #325: a result with failed reads is kept only briefly, so one throttled call does not hold the unknown
            # checks and the error banner for the full TTL
            ttl = min(self._ttl, ERROR_TTL_SECONDS) if (self._value or {}).get("errors") else self._ttl
            if self._value is None or key != self._key or self._clock() - self._at > ttl:
                self._value, self._key, self._at = self._fetch(key[0]), key, self._clock()
            return self._value

    def _fetch(self, ids):
        errors = []

        def read(sid, service, op, *args):
            try:
                return self._cli.call(service, op, *args)
            except Exception as e:  # noqa: BLE001 - one unreadable setting must not blank the page
                errors.append(f"readiness {sid} {op}: {e}")
                return None

        def one(sid):
            lc = read(sid, "drs", "get-launch-configuration", "--source-server-id", sid)
            rc = read(sid, "drs", "get-replication-configuration", "--source-server-id", sid)
            actions = read(sid, "drs", "list-launch-actions", "--resource-id", sid)
            tpl = None
            if lc and lc.get("ec2LaunchTemplateID"):
                res = read(sid, "ec2", "describe-launch-template-versions", "--launch-template-id",
                           lc["ec2LaunchTemplateID"], "--versions", "$Default")
                tpl = ((res or {}).get("LaunchTemplateVersions") or [{}])[0].get("LaunchTemplateData") if res else None
            return sid, {"launchConfig": lc, "launchActions": (actions or {}).get("items") if actions else None,
                         "launchTemplate": tpl, "replicationConfig": rc}

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            by_source = dict(pool.map(one, ids))
        return {"bySource": by_source, "errors": errors}


def _drs_since(cfg, now):
    # DRS jobs for the readiness "last drill" check (its limit plus a day, at least 31 days); the feed keeps 24 h.
    days = max(31, math.ceil(float(cfg.get("drillMaxAgeDays") or 30)) + 1)
    return (now - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")  # DRS rejects +00:00/microseconds


def fetch_shared(cli, cfg, now=None, automation_docs=()):
    """The reads every backend shares (one account/region), read once, not once per file system: DRS, and the
    executions of each automation document (#251: one orchestrator's file systems share its document; reading it
    once per file system made SSM throttle). out["automations"] = {doc: executions, or None when unread}."""
    now = now or dt.datetime.now(dt.timezone.utc)
    since = _drs_since(cfg, now)
    tasks = {
        "sourceServers": lambda: cli.call("drs", "describe-source-servers")["items"],
        "recoveryInstances": lambda: cli.call("drs", "describe-recovery-instances")["items"],
        "jobs": lambda: cli.call("drs", "describe-jobs", "--filters", json.dumps({"fromDate": since}))["items"],
    }
    docs = sorted({d for d in automation_docs if d})
    for doc in docs:
        tasks[("automations", doc)] = lambda doc=doc: _automations(cli, doc, now)
    out, errors, autos = {}, [], {}
    with ThreadPoolExecutor(max_workers=min(len(tasks), MAX_WORKERS)) as pool:
        futures = {k: pool.submit(fn) for k, fn in tasks.items()}
        for key, fut in futures.items():
            auto = isinstance(key, tuple)
            try:
                value = fut.result()
            except Exception as e:  # noqa: BLE001
                value = None
                errors.append(f"{'automations' if auto else key}: {e}")
            if auto:
                autos[key[1]] = None if value is None else value[0]
                errors.extend(value[1] if value else [])
            else:
                out[key] = value
    out["errors"] = errors
    out["automations"] = autos
    return out


def _host_records(host_params, onboarding_params):
    """Host records (+ stubs for hosts that only have an onboarding progress record) -> (records, stub names, progress)."""
    records = [_json(p.get("Value")) for p in host_params or []]
    progress = {p["Name"].rsplit("/", 1)[-1].upper(): readiness_mod.parse_progress(p.get("Value"))
                for p in onboarding_params or [] if p.get("Name")}
    known = {str(r.get("hostname", "")).upper() for r in records}
    stubs = set()
    for key, prog in sorted(progress.items()):
        if key not in known:
            iid = (prog or {}).get("instanceId")
            records.append({"hostname": key, "instanceId": iid if isinstance(iid, str) else None})
            stubs.add(key)
    return records, stubs, progress


def _server_for(rec, servers):
    """The DRS source server of a host record: by instance id, else by hostname."""
    prod_id = rec.get("instanceId")
    host = rec.get("hostname", "?")
    return next((s for s in servers if _source_instance_id(s) == prod_id), None) or \
        next((s for s in servers if _hostname(s) == host.upper()), None)


def fetch_raw(cli, cfg, now=None, readiness=None, shared=None):
    """Runs every read in parallel; a failing source becomes an entry in raw['errors'].

    `shared` (from fetch_shared) supplies the DRS reads, and the automation executions when it read this backend's
    document; their errors are reported by the caller, not here.

    `readiness` is a ReadinessFetcher shared across refreshes (its own longer cache); without one the launch
    settings are read on every call.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    since = _drs_since(cfg, now)
    tasks = {
        "hostParams": lambda: cli.call("ssm", "get-parameters-by-path", "--path",
                                       f"{cfg['paramPrefix']}/host", "--recursive")["Parameters"],
        "diskReports": lambda: cli.call("ssm", "get-parameters-by-path", "--path",
                                        f"{cfg.get('diskPrefix') or cfg['paramPrefix']}/disks",
                                        "--recursive")["Parameters"],
        "onboardingParams": lambda: cli.call("ssm", "get-parameters-by-path", "--path",
                                             f"{cfg['paramPrefix']}/onboarding", "--recursive")["Parameters"],
        "backupParams": lambda: cli.call("ssm", "get-parameters-by-path", "--path",
                                         f"{cfg['paramPrefix']}/backup", "--recursive")["Parameters"],
        "fileSystem": lambda: cli.call("fsx", "describe-file-systems", "--file-system-ids",
                                       cfg["fsxId"])["FileSystems"][0],
        "metrics": lambda: _metrics(cli, cfg, now),
        "automations": lambda: _automations(cli, cfg["automationDoc"], now),
        "ontap": lambda: _ontap_batch(cli, cfg),
    }
    shared_autos = (shared or {}).get("automations") or {}
    if cfg.get("automationDoc") in shared_autos:
        del tasks["automations"]
    if shared is None:
        tasks.update({
            "sourceServers": lambda: cli.call("drs", "describe-source-servers")["items"],
            "recoveryInstances": lambda: cli.call("drs", "describe-recovery-instances")["items"],
            "jobs": lambda: cli.call("drs", "describe-jobs", "--filters", json.dumps({"fromDate": since}))["items"],
        })
    raw, errors = {}, []
    if shared is not None:
        for key in ("sourceServers", "recoveryInstances", "jobs"):
            raw[key] = shared.get(key)
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {k: pool.submit(fn) for k, fn in tasks.items()}
        for key, fut in futures.items():
            try:
                raw[key] = fut.result()
            except Exception as e:  # noqa: BLE001 - one broken source must not blank the page
                raw[key] = None
                errors.append(f"{key}: {e}")
    raw.update(raw.pop("ontap") or {})
    if "automations" in tasks:
        if raw.get("automations") is not None:
            raw["automations"], auto_errors = raw["automations"]
            errors.extend(auto_errors)
    else:
        raw["automations"] = shared_autos[cfg["automationDoc"]]

    ids = set()
    for p in raw.get("hostParams") or []:
        ids.add(_json(p.get("Value")).get("instanceId"))
    for p in raw.get("onboardingParams") or []:
        iid = (readiness_mod.parse_progress(p.get("Value")) or {}).get("instanceId")
        ids.add(iid if isinstance(iid, str) else None)
    for s in raw.get("sourceServers") or []:
        ids.add(_source_instance_id(s))
    for r in raw.get("recoveryInstances") or []:
        ids.add(r.get("ec2InstanceID"))
    ids = sorted(i for i in ids if isinstance(i, str) and i)
    fs_subnets = (raw.get("fileSystem") or {}).get("SubnetIds", [])
    second = {
        "instances": lambda: [i for r in cli.call("ec2", "describe-instances", "--filters", json.dumps(
            [{"Name": "instance-id", "Values": ids}]))["Reservations"] for i in r["Instances"]] if ids else [],
        "ebs": lambda: cli.call("ec2", "describe-volumes", "--filters", json.dumps(
            [{"Name": "attachment.instance-id", "Values": ids}]))["Volumes"] if ids else [],
        "subnets": lambda: cli.call("ec2", "describe-subnets", "--subnet-ids", *fs_subnets)["Subnets"]
        if fs_subnets else [],
    }
    if raw.get("volumes") is not None:  # without the volume list (already an error) the snapshots stay unread
        second["snapshots"] = lambda: _snapshot_batch(cli, raw.get("volumes"), raw.get("luns"))
    else:
        raw["snapshots"] = None
    with ThreadPoolExecutor(max_workers=min(3, MAX_WORKERS)) as pool:
        futures = {k: pool.submit(fn) for k, fn in second.items()}
        for key, fut in futures.items():
            try:
                raw[key] = fut.result()
            except Exception as e:  # noqa: BLE001
                raw[key] = None
                errors.append(f"{key}: {e}")
    # readiness reads launch settings only for the source servers of this backend's hosts
    records, _stubs, _progress = _host_records(raw.get("hostParams"), raw.get("onboardingParams"))
    mine = {}
    for rec in records:
        ss = _server_for(rec, raw.get("sourceServers") or [])
        if ss and ss.get("sourceServerID"):
            mine[ss["sourceServerID"]] = True
    sids = [s.get("sourceServerID") for s in raw.get("sourceServers") or []
            if shared is None or s.get("sourceServerID") in mine]
    try:
        version = tuple(sorted((p.get("Name"), p.get("Value")) for p in raw.get("onboardingParams") or []))
        raw["readiness"] = (readiness or ReadinessFetcher(cli, ttl=0)).get(sids, version=version)
        errors.extend(raw["readiness"].get("errors") or [])
    except Exception as e:  # noqa: BLE001
        raw["readiness"] = {"bySource": {}, "errors": []}
        errors.append(f"readiness: {e}")
    raw["errors"] = errors
    return raw


# ------------------------------------------------------------------ helpers
def _json(text):
    """Parameter JSON -> dict; anything else (invalid, a list, a number) -> {} so one bad value never fails a page."""
    try:
        doc = json.loads(text or "{}")
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def _source_instance_id(ss):
    return ((ss.get("sourceProperties") or {}).get("identificationHints") or {}).get("awsInstanceID")


def _hostname(ss):
    hints = (ss.get("sourceProperties") or {}).get("identificationHints") or {}
    return (hints.get("hostname") or "").split(".")[0].upper()


def iso_duration_seconds(text):
    """'P1DT2H3M4.5S' -> seconds (DRS lagDuration); the one parser lives in readiness.py (#328)."""
    return readiness_mod.duration_seconds(text)


def parse_drill_comment(comment):
    if not comment or DRILL_MARKER not in comment:
        return None
    return dict(re.findall(r"(\w+)=(\S+)", comment))


def _bytes(value):
    """A byte count from a guest report: a non-negative int (not a bool); anything else is ValueError."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"not a byte count: {value!r}")
    return value


def parse_disk_report(text):
    """Guest disk report (FsxnDr.ps1 Get-FsxnDiskReport) -> (time, {serial: fs info}).

    #287: any guest with the host role can write any report, so its shape is checked: ValueError for a report that
    is not the expected one (build_status skips it and names it in errors), never an exception from deeper down."""
    rep = _json(text)
    disks = rep.get("d")
    if disks is None:
        disks = []
    if not isinstance(disks, list) or not all(isinstance(d, dict) for d in disks):
        raise ValueError("disk list is not a list of objects")
    by_serial = {}
    for d in disks:
        raw_parts = d.get("p") or []
        if not isinstance(raw_parts, list) or not all(isinstance(p, dict) for p in raw_parts):
            raise ValueError("partition list is not a list of objects")
        parts = [p for p in raw_parts if p.get("l")]
        if not all(isinstance(p["l"], str) and isinstance(p.get("lb") or "", str) for p in parts):
            raise ValueError("drive letter or label is not text")
        size = sum(_bytes(p.get("b") or 0) for p in parts)
        free = sum(_bytes(p.get("f") or 0) for p in parts)
        serial, number = d.get("s"), d.get("n")
        if not isinstance(serial, str) or (number is not None and (isinstance(number, bool) or not isinstance(number, int))):
            raise ValueError("disk serial or number has the wrong type")
        by_serial[serial] = {
            "letter": ",".join(p["l"] for p in parts) or None,
            "label": ",".join(p.get("lb") or "" for p in parts) or None,
            "diskNumber": number, "fsSizeGiB": _gib(size) if parts else None,
            "fsUsedGiB": _gib(size - free) if parts else None,
        }
    t = rep.get("t")
    if t is not None and (isinstance(t, bool) or not isinstance(t, (str, int, float))):
        raise ValueError("report time has the wrong type")
    try:
        when = _iso(t)
    except (OverflowError, OSError, ValueError) as e:  # an epoch out of range
        raise ValueError(f"report time {t!r} is not a time") from e
    return (when if isinstance(when, str) else None), by_serial


def _gib(b):
    return round((b or 0) / 1024 ** 3, 1)


def _alert(level, text, kind, ref=None, view="status", focus="instance", since=None):
    """A host alert tagged for the status page's notification bell; `since` is omitted when unknown."""
    a = {"level": level, "text": text, "kind": kind, "ref": ref, "target": {"view": view, "focus": focus}}
    if since:
        a["since"] = since
    return a


def _iso(value):
    """Epoch or ISO-8601 (any offset) -> UTC ISO-8601, so string comparison/sorting is valid."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat()
    parsed = readiness_mod.parse_time(str(value))  # the one ISO parser lives in readiness.py (#328)
    return value if parsed is None else parsed.astimezone(dt.timezone.utc).isoformat()


def _network(groups, sg_ids):
    """Orchestrator SG model: isolated at launch, +drill-iscsi for drills, prod SGs on recovery."""
    ids = {g["GroupId"] for g in groups}
    names = " ".join(g.get("GroupName", "") for g in groups).lower()
    if ids & set(sg_ids.get("drill", [])) or "drill" in names:
        return "drill"
    if ids & set(sg_ids.get("prod", [])) or "prod" in names:
        return "prod"
    if ids & set(sg_ids.get("isolated", [])) or "isolated" in names:
        return "isolated"
    return "prod" if ids else "unknown"


def _workflow(execution):
    if not execution:
        return None
    by_name = {s["StepName"]: s.get("StepStatus", "Pending") for s in execution.get("StepExecutions", [])}
    overall = execution.get("AutomationExecutionStatus", "")
    steps = []
    for name in WORKFLOW_STEPS:
        status = by_name.get(name) or ("Pending" if overall in ("InProgress", "Pending", "Waiting") else "Skipped")
        steps.append({"name": name, "status": status})
    # NotifyFailure/FailExecution exist in every execution (Pending) and only run on the failure path.
    if by_name.get("NotifyFailure") not in (None, "Pending") or overall in ("Failed", "TimedOut", "Cancelled"):
        steps.append({"name": "FailClosed", "status": "Failed"})
    return {"executionId": execution.get("AutomationExecutionId"), "status": overall,
            "started": _iso(execution.get("ExecutionStartTime")), "steps": steps}


# ------------------------------------------------------------------ build
# #286: the reads that decide a host's DR state, health and paths; build_status names the ones that failed.
UNREAD_SOURCES = {
    "ONTAP": ("luns", "lunMaps", "igroups", "sessions"),
    "DRS source servers": ("sourceServers",),
    "DRS recovery instances": ("recoveryInstances",),
    "EC2 instances": ("instances",),
    "host records": ("hostParams",),
}


def build_status(raw, cfg, now=None):
    """The status payload of one file system: FSxN, its volumes, the hosts and the event feed. #328: each section is
    one of the functions below."""
    now = now or dt.datetime.now(dt.timezone.utc)
    errors = list(raw.get("errors") or [])
    volumes, fsxn = _fsxn_view(raw, cfg)
    luns_for_iqn, reports = _ontap_maps(raw, volumes, errors)
    instance_view = _instance_viewer(raw, cfg, fsxn["lifs"], reports, luns_for_iqn)
    automations = raw.get("automations") or []
    latest_wf = {}
    for ex in automations:  # newest first
        iid = ((ex.get("Parameters") or {}).get("InstanceId") or [None])[0]
        if iid and iid not in latest_wf:
            latest_wf[iid] = ex
    hosts = _hosts(raw, cfg, now, volumes, luns_for_iqn, instance_view, latest_wf)
    events = _events(raw, hosts, automations, now)
    counts = {}
    for h in hosts:
        counts[h["readiness"]["state"]] = counts.get(h["readiness"]["state"], 0) + 1

    return {"generatedAt": now.isoformat(), "source": "live", "region": cfg.get("region"),
            "errors": errors, "fsxn": fsxn, "volumes": volumes, "hosts": hosts, "events": events,
            "readiness": {"counts": counts}}


def _fsxn_view(raw, cfg):
    """(volumes, fsxn): the file system box (AZs, nodes, LIFs, capacity, metrics) and its volumes."""
    # ---- FSxN
    fs = raw.get("fileSystem") or {}
    subnet_az = {s["SubnetId"]: s["AvailabilityZone"] for s in raw.get("subnets") or []}
    pref = fs.get("OntapConfiguration", {}).get("PreferredSubnetId")
    azs = [subnet_az.get(pref)] + [subnet_az[s] for s in fs.get("SubnetIds", []) if s != pref and s in subnet_az]
    azs = [a for a in azs if a] or cfg.get("azs") or []
    # ONTAP /cluster/nodes returns nothing on FSxN (L-25): nodes are derived from the iSCSI LIFs.
    # FSxN convention: node -01 lives in the preferred subnet, -02 in the standby subnet.
    node_names = sorted({(l.get("location") or {}).get("home_node", {}).get("name")
                         for l in raw.get("lifs") or []} - {None})
    node_az = {n: (azs[i] if i < len(azs) else None) for i, n in enumerate(node_names)}
    lifs = []
    for l in raw.get("lifs") or []:
        loc = l.get("location") or {}
        home, cur = (loc.get("home_node") or {}).get("name"), (loc.get("node") or {}).get("name")
        lifs.append({"ip": (l.get("ip") or {}).get("address"), "name": l.get("name"), "homeNode": home,
                     "node": cur, "az": node_az.get(home), "state": l.get("state", "unknown"),
                     "home": home == cur, "svm": cfg.get("svm")})
    lifs.sort(key=lambda l: (l["homeNode"] or "", l["ip"] or ""))
    # A node is down when all its home LIFs are down (seen in T-18b: each node's LIF went down during
    # its upgrade); observed on a real failover (#130): a LIF never moves to the partner, it goes down on its home node.
    nodes = [{"name": n, "az": node_az.get(n),
              "state": "up" if any(l["state"] == "up" for l in lifs if l["homeNode"] == n) else "down",
              "takeover": "in_takeover" if any(l["node"] == n and not l["home"] for l in lifs) else None}
             for n in node_names]

    # ---- volumes
    volumes = []
    for v in raw.get("volumes") or []:
        clone = v.get("clone") or {}
        meta = parse_drill_comment(v.get("comment"))
        metric = v.get("metric") or {}
        is_clone = v["name"].startswith(DRILL_PREFIX) and clone.get("is_flexclone") and meta is not None
        space = v.get("space") or {}
        perf, cap = space.get("performance_tier_footprint"), space.get("capacity_tier_footprint")
        volumes.append({
            "name": v["name"], "svm": cfg.get("svm"), "kind": "clone" if is_clone else "prod",
            # where the volume's data lives: None when ONTAP did not report footprints (never a made-up zero)
            "tier": None if perf is None and cap is None else {
                "ssdGiB": _gib(perf or 0), "poolGiB": _gib(cap or 0), "policy": (v.get("tiering") or {}).get("policy")},
            "parent": (clone.get("parent_volume") or {}).get("name") if is_clone else None,
            "sizeGiB": _gib((v.get("space") or {}).get("size")), "usedGiB": _gib((v.get("space") or {}).get("used")),
            "iops": (metric.get("iops") or {}).get("total"),
            "latencyMs": round((metric.get("latency") or {}).get("total", 0) / 1000, 2) if metric else None,
            "throughputMBps": round((metric.get("throughput") or {}).get("total", 0) / 1048576, 1) if metric else None,
            "qos": (v.get("qos") or {}).get("policy", {}).get("name"),
            "owner": (meta or {}).get("instance"), "host": (meta or {}).get("host"),
            "createdAt": _iso(v.get("create_time")),
            "expiresAt": _iso(int(meta["expires"])) if meta and meta.get("expires", "").isdigit() else None,
        })

    m = raw.get("metrics") or {}
    used_bytes = (m.get("used") or [None])[-1]
    pool_bytes = (m.get("pool") or [None])[-1]
    fsxn = {
        "id": fs.get("FileSystemId") or cfg.get("fsxId"),
        "name": next((t["Value"] for t in fs.get("Tags", []) if t["Key"] == "Name"), None),
        "svm": cfg.get("svm"), "deployment": (fs.get("OntapConfiguration") or {}).get("DeploymentType"),
        "lifecycle": fs.get("Lifecycle"), "azs": azs, "nodes": nodes, "lifs": lifs,
        "capacity": {"totalGiB": fs.get("StorageCapacity"),
                     "usedGiB": _gib(used_bytes) if used_bytes is not None
                     else round(sum(v["usedGiB"] for v in volumes), 1),
                     # capacity pool in use (no provisioned size: it grows on demand); None = no data, e.g. no pool in use
                     "poolUsedGiB": _gib(pool_bytes) if pool_bytes is not None else None},
        "throughputCapMBps": (fs.get("OntapConfiguration") or {}).get("ThroughputCapacity"),
        "metrics": {**{k: [round(x, 2) for x in m.get(k, [])] for k in ("throughput", "iops", "latency")},
                    # two hours of each tier, for the trend: a growing pool means data is cooling out of the SSD tier
                    "ssdUsed": [_gib(x) for x in m.get("used", [])], "poolUsed": [_gib(x) for x in m.get("pool", [])]},
    }
    return volumes, fsxn


def _ontap_maps(raw, volumes, errors):
    """(luns_for_iqn, reports): the LUNs an IQN reaches, with drive letters from the guest disk reports. Adds each
    volume's LUNs to `volumes`, and an unreadable disk report to `errors`."""
    # ---- ONTAP mapping helpers
    sessions = raw.get("sessions") or []
    igroups = raw.get("igroups") or []
    igroup_iqns = {g["name"]: [i["name"] for i in g.get("initiators", []) or []] for g in igroups}
    maps_by_igroup = {}
    for mp in raw.get("lunMaps") or []:
        maps_by_igroup.setdefault(mp["igroup"]["name"], []).append(mp["lun"]["name"])
    vol_kind = {v["name"]: v["kind"] for v in volumes}
    lun_info = {l["name"]: {"serial": l.get("serial_number"),
                            "sizeGiB": _gib((l.get("space") or {}).get("size")),
                            "usedGiB": _gib((l.get("space") or {}).get("used"))}
                for l in raw.get("luns") or []}

    # Guest disk reports (<prefix>/disks/<instance-id>): the only source of drive letters.
    reports = {}
    for p in raw.get("diskReports") or []:
        name = str(p.get("Name") or "").rsplit("/", 1)[-1]
        try:
            reports[name] = parse_disk_report(p.get("Value"))
        except ValueError as e:  # #287: one bad report is skipped, the rest of the page stays
            errors.append(f"disk report {name}: unreadable, skipped ({e})")
    latest_fs = {}  # serial -> fs info from the newest report (prod serials move between instances)
    for t, by_serial in sorted(reports.values(), key=lambda r: r[0] or ""):
        latest_fs.update(by_serial)

    def luns_for_iqn(iqn, fs=None):
        out = []
        for g, iqns in igroup_iqns.items():
            if iqn and iqn in iqns:
                for lun in maps_by_igroup.get(g, []):
                    vol = lun.split("/")[2] if lun.startswith("/vol/") else None
                    info = lun_info.get(lun, {})
                    out.append({"lun": lun, "volume": vol, "kind": vol_kind.get(vol, "prod"), "igroup": g,
                                **info, **(fs or {}).get(info.get("serial"), {})})
        return sorted(out, key=lambda l: (l.get("letter") or "~", l["lun"]))

    igroups_by_lun = {}
    for g, luns in maps_by_igroup.items():
        for lun in luns:
            igroups_by_lun.setdefault(lun, []).append(g)
    for v in volumes:
        v["luns"] = sorted(({"lun": path, "name": path.rsplit("/", 1)[-1], **info,
                             "igroups": sorted(igroups_by_lun.get(path, [])),
                             **latest_fs.get(info.get("serial"), {})}
                            for path, info in lun_info.items() if path.startswith(f"/vol/{v['name']}/")),
                           key=lambda l: l["lun"])
    return luns_for_iqn, reports


def _instance_viewer(raw, cfg, lifs, reports, luns_for_iqn):
    """instance_view(iid, role, host record, production): one EC2 instance as the page shows it."""
    sg_ids = cfg.get("securityGroups") or {}
    sessions = raw.get("sessions") or []
    ec2 = {i["InstanceId"]: i for i in raw.get("instances") or []}
    ebs_by_instance = {}
    for vol in raw.get("ebs") or []:
        for att in vol.get("Attachments", []):
            ebs_by_instance.setdefault(att["InstanceId"], []).append(
                {"id": vol["VolumeId"], "device": att.get("Device"), "sizeGiB": vol.get("Size"),
                 "type": vol.get("VolumeType")})

    def instance_view(iid, role, rec, production):
        inst = ec2.get(iid) or {}
        state = (inst.get("State") or {}).get("Name", "not-found")
        ips = [n.get("PrivateIpAddress") for n in inst.get("NetworkInterfaces", []) if n.get("PrivateIpAddress")]
        own = [s for s in sessions if any(((c.get("initiator_address") or {}).get("address")) in ips
                                          for c in s.get("connections", []) or [])]
        iqn = next(((s.get("initiator") or {}).get("name") for s in own), None)
        if not iqn:
            iqn = rec.get("iqn") if production else (
                f"iqn.1991-05.com.microsoft:drill-{iid[2:]}" if role == "drill" else None)
        spt = int(rec.get("sessionsPerTarget") or 2)  # same default as the orchestrator
        paths = []
        for lif in lifs:
            n = sum(1 for s in own for c in s.get("connections", []) or []
                    if ((c.get("interface") or {}).get("ip") or {}).get("address") == lif["ip"])
            paths.append({"lif": lif["ip"], "sessions": n, "expected": spt,
                          "state": "up" if n and lif["state"] == "up" else "down"})
        attached = bool(own) or (production and state in LIVE_STATES)
        report_at, fs = reports.get(iid, (None, {}))
        luns = luns_for_iqn(iqn, fs) if (attached or role == "drill") else []
        tags = {t["Key"]: t["Value"] for t in inst.get("Tags", [])}
        return {
            "role": role, "instanceId": iid, "name": tags.get("Name"), "state": state,
            "az": (inst.get("Placement") or {}).get("AvailabilityZone"), "ips": ips, "iqn": iqn,
            "network": _network(inst.get("SecurityGroups", []), sg_ids) if inst else "unknown",
            "production": production,
            # G-23: a non-production source/recovery is fenced when stopped, or when it is running but its
            # IQN no longer maps any LUN (IQN rotation; e.g. an old source after a partition heals).
            "fenced": not production and role != "drill" and (
                state in ("stopping", "stopped") or (state in LIVE_STATES and not luns)),
            "ebs": sorted(ebs_by_instance.get(iid, []), key=lambda e: e["device"] or ""),
            "paths": paths if state in LIVE_STATES else [],
            "luns": luns if state in LIVE_STATES else [],
            "diskReportAt": report_at,
        }
    return instance_view


def _hosts(raw, cfg, now, volumes, luns_for_iqn, instance_view, latest_wf):
    """Every host record, as the page shows it (_host_entry)."""
    # ---- hosts
    # onboard.sh progress records (<prefix>/onboarding/<HOST>); a host that only has one is mid-onboarding
    records, stubs, progress = _host_records(raw.get("hostParams"), raw.get("onboardingParams"))
    # (#180) restore points: snapshots by volume (None = unread) and backup restore tests by volume name
    snapshots = raw.get("snapshots")
    backup_tests = None if raw.get("backupParams", []) is None else {
        p["Name"].rsplit("/", 1)[-1]: _json(p.get("Value")) or p.get("Value")
        for p in raw.get("backupParams") or [] if p.get("Name")}
    ec2_by_id = {i.get("InstanceId"): i for i in raw.get("instances") or []}
    rd = raw.get("readiness") or {}
    rd_by_source, rd_errors = rd.get("bySource") or {}, rd.get("errors") or []
    servers = raw.get("sourceServers") or []
    ris = raw.get("recoveryInstances") or []
    # #286: a read that failed leaves its key None (the ONTAP batch leaves its keys out). What it decides is then
    # unknown, never a confident ok, protected or unprotected.
    unread = {name for name, keys in UNREAD_SOURCES.items() if any(raw.get(k) is None for k in keys)}
    sh = types.SimpleNamespace(records=records, stubs=stubs, progress=progress, snapshots=snapshots,
                               backup_tests=backup_tests, ec2_by_id=ec2_by_id, rd_by_source=rd_by_source,
                               rd_errors=rd_errors, servers=servers, ris=ris, unread=unread, raw=raw, cfg=cfg, now=now,
                               volumes=volumes, luns_for_iqn=luns_for_iqn, instance_view=instance_view,
                               latest_wf=latest_wf)
    return [_host_entry(rec, sh) for rec in sorted(records, key=lambda r: r.get("hostname", ""))]


def _host_entry(rec, sh):
    """One host: its instances, DR state, alerts and readiness."""
    host = rec.get("hostname", "?")
    prod_id = rec.get("instanceId")
    ss = _server_for(rec, sh.servers)
    my_ris = [r for r in sh.ris if ss and r.get("sourceServerID") == ss.get("sourceServerID")]
    my_ris += [r for r in sh.ris if r.get("ec2InstanceID") == prod_id and r not in my_ris]
    members = {}
    src_id = _source_instance_id(ss) if ss else None
    if src_id:
        members[src_id] = "source"
    for r in my_ris:
        if r.get("ec2InstanceID"):
            members[r["ec2InstanceID"]] = "drill" if r.get("isDrill") else "recovery"
    if prod_id and prod_id not in members:
        members[prod_id] = "source"
    instances = []
    for iid, role in members.items():
        view = sh.instance_view(iid, role, rec, iid == prod_id)
        if view["state"] in ("terminated", "shutting-down") and not sh.latest_wf.get(iid):
            continue
        # DRS keeps a recovery-instance record after EC2 has purged the instance: nothing to show (#71).
        if view["state"] == "not-found" and role != "source":
            continue
        # The attach Automation only legitimately runs on DRS-launched instances. A run against a
        # source/production instance is rejected by prepare (fail closed); it is reported as an event,
        # not as that instance's pipeline or health.
        view["workflow"] = _workflow(sh.latest_wf.get(iid)) if role != "source" else None
        instances.append(view)

    dri = (ss or {}).get("dataReplicationInfo") or {}
    direction = ((ss or {}).get("replicationDirection") or "FAILOVER").lower()
    replication = {
        "sourceServerId": (ss or {}).get("sourceServerID"), "state": dri.get("dataReplicationState"),
        "lagSeconds": iso_duration_seconds(dri.get("lagDuration")),
        "lastSnapshot": _iso(dri.get("lastSnapshotDateTime")), "direction": direction,
        "stagingAz": dri.get("stagingAvailabilityZone"),
        # Failback (reverse replication) replicates the current production (recovery) instance.
        "replicatingInstanceId": src_id if direction == "failover" else prod_id,
    } if ss else None

    live = [i for i in instances if i["state"] in LIVE_STATES]
    # a drill is "started" in DRS for ~15 min (disk conversion) before its instance exists
    drill_job = readiness_mod.active_drill(sh.raw.get("jobs"), (ss or {}).get("sourceServerID"), sh.now)
    prod_role = members.get(prod_id)
    if replication and direction == "failback":
        state = "failback"
    elif sh.unread & {"DRS source servers", "DRS recovery instances"}:
        state = "unknown"  # unprotected, recovered or drilling cannot be told apart without them
    elif prod_role == "recovery":
        state = "recovered"
    elif any(i["role"] == "drill" for i in live) or drill_job:
        state = "drill"
    elif not ss:
        state = "unprotected"
    else:
        state = "protected"

    alerts = _host_alerts(host, live, replication, sh)
    host_vols, host_readiness = _host_readiness(rec, ss, host, state, prod_id, alerts, sh)
    health = "crit" if any(a["level"] == "crit" for a in alerts) else "warn" if alerts else "ok"

    return {
        "hostname": host, "svm": sh.cfg.get("svm"), "iqn": rec.get("iqn"), "state": state, "health": health,
        "alerts": alerts,
        "consistencyGroup": rec.get("consistencyGroup"), "productionInstanceId": prod_id,
        # host record "volumes" is the label -> drive-letter map, not ONTAP volumes
        "volumes": host_vols,
        "driveLetters": rec.get("volumes") or {},
        "replication": replication, "instances": instances, "drillJob": drill_job, "readiness": host_readiness,
    }


def _host_alerts(host, live, replication, sh):
    """The host's alerts from its instances, replication and drill clones (readiness adds its own)."""
    alerts = []
    if sh.unread:
        alerts.append(_alert("warn", f"status not fully known: could not read {', '.join(sorted(sh.unread))}",
                             "unread"))
    for i in live:
        running = (i["workflow"] or {}).get("status") in ("InProgress", "Pending", "Waiting")
        if (i["production"] or i["role"] == "drill") and not running:  # no sessions yet is expected mid-attach
            up = sum(p["sessions"] for p in i["paths"] if p["state"] == "up")
            exp = sum(p["expected"] for p in i["paths"])
            if i["luns"] and up < exp:
                alerts.append(_alert("crit" if up == 0 else "warn",
                                     f"{i['instanceId']}: MPIO {up}/{exp} paths", "mpio", i["instanceId"]))
        if (i["workflow"] or {}).get("status") in ("Failed", "TimedOut"):
            alerts.append(_alert("crit", f"{i['instanceId']}: post-launch failed (fail-closed)", "postlaunch",
                                 i["instanceId"], since=i["workflow"].get("started")))
    for i in live:
        if i["fenced"]:
            alerts.append(_alert("warn", f"{i['instanceId']}: old {i['role']} still running, "
                                         "fenced by IQN rotation (no LUNs) - stop it", "fenced", i["instanceId"]))
    if replication and replication["lagSeconds"] and replication["lagSeconds"] > 300:
        alerts.append(_alert("warn", f"replication lag {int(replication['lagSeconds'])}s", "lag",
                             focus="replication",
                             since=_iso((sh.now - dt.timedelta(seconds=replication["lagSeconds"]))
                                        .replace(second=0, microsecond=0).timestamp())))
    expired_at = [v["expiresAt"] for v in sh.volumes if v["kind"] == "clone" and v["host"] == host
                  and v["expiresAt"] and v["expiresAt"] < sh.now.isoformat()]
    if expired_at:
        alerts.append(_alert("warn", f"{len(expired_at)} drill clone(s) past TTL", "clones",
                             focus="clones", since=min(expired_at)))
    return alerts


def _host_readiness(rec, ss, host, state, prod_id, alerts, sh):
    """(the host's ONTAP volumes, its readiness): the checks of readiness.py, with what could not be read marked
    unknown. A crit check, and a warning on the last drill, are added to `alerts`."""
    sid = (ss or {}).get("sourceServerID")
    settings = sh.rd_by_source.get(sid) or {}
    sid_failed = bool(sid) and (sid not in sh.rd_by_source or any(f"readiness {sid} " in e for e in sh.rd_errors))
    # a failed existing read makes the checks that depend on it unknown, not false drift
    base_unknown = set()
    if sh.raw.get("sourceServers") is None:
        base_unknown |= {"agent", "replication", "launchTemplate", "launchConfig", "postLaunch", "lastDrill"}
    if sh.raw.get("instances") is None:
        base_unknown.add("tag")
    if sh.raw.get("jobs") is None or sh.raw.get("recoveryInstances") is None:
        base_unknown.add("lastDrill")
    if "ONTAP" in sh.unread:  # #286: no LUNs means no volumes, which made these checks "not applicable"
        base_unknown |= {"ladder", "backup"}
    if sh.raw.get("hostParams") is None:  # every host is then a stub: its record is unread, not missing
        base_unknown |= {"record", "ladder", "verified", "anomaly"}
    host_vols = sorted({l["volume"] for l in sh.luns_for_iqn(rec.get("iqn")) if l["volume"]})
    rd_inputs = {
        "volumes": host_vols,
        "snapshots": None if sh.snapshots is None else {v: sh.snapshots.get(v) for v in host_vols},
        "backupTests": None if sh.backup_tests is None else {v: sh.backup_tests.get(v) for v in host_vols},
        "host": host, "drState": state, "progress": sh.progress.get(host.upper()),
        "record": None if host.upper() in sh.stubs else rec, "sourceServer": ss,
        "productionInstance": sh.ec2_by_id.get(prod_id),
        "launchConfig": settings.get("launchConfig"), "launchActions": settings.get("launchActions"),
        "launchTemplate": settings.get("launchTemplate"), "replicationConfig": settings.get("replicationConfig"),
        "drillJobs": sh.raw.get("jobs") or [],
        "unknown": {k for k in ("launchConfig", "launchActions", "launchTemplate")
                    if sid_failed and settings.get(k) is None},
    }
    # launchActions feeds the postLaunch check
    if "launchActions" in rd_inputs["unknown"]:
        rd_inputs["unknown"] = (rd_inputs["unknown"] - {"launchActions"}) | {"postLaunch"}
    rd_inputs["unknown"] |= base_unknown
    host_readiness = readiness_mod.evaluate(rd_inputs, sh.cfg, sh.now)
    for c in host_readiness["checks"]:
        if c["status"] == "crit":
            alerts.append(_alert("crit", f"readiness: {c['label']}: {c['text']}", "readiness", c["id"],
                                 view="readiness", focus="check"))
        elif c["status"] == "warn" and c["id"] == "lastDrill":
            alerts.append(_alert("warn", f"readiness: {c['label']}: {c['text']}", "readiness", c["id"],
                                 view="readiness", focus="check"))
    return host_vols, host_readiness


def _events(raw, hosts, automations, now):
    """The event feed: DRS jobs and attach Automations of the last 24 hours, newest first."""
    # ---- events
    events = []
    for j in raw.get("jobs") or []:
        level = "error" if j.get("status") == "COMPLETED" and any(
            s.get("launchStatus") == "FAILED" for s in j.get("participatingServers", [])) else "info"
        events.append({"time": _iso(j.get("creationDateTime")), "level": level,
                       "text": f"DRS {j.get('type', '').lower()} job {j.get('jobID')} "
                               f"({j.get('initiatedBy', '').lower()}) {j.get('status', '').lower()}"})
    sources = {i["instanceId"] for h in hosts for i in h["instances"] if i["role"] == "source"}
    for ex in automations:
        iid = ((ex.get("Parameters") or {}).get("InstanceId") or ["?"])[0]
        st = ex.get("AutomationExecutionStatus", "")
        if iid in sources:
            events.append({"time": _iso(ex.get("ExecutionStartTime")), "level": "warn",
                           "text": f"attach Automation started for production instance {iid}: "
                                   f"{'rejected (fail-closed), production untouched' if st != 'Success' else st}"})
            continue
        events.append({"time": _iso(ex.get("ExecutionStartTime")),
                       "level": "error" if st in ("Failed", "TimedOut") else "info",
                       "text": f"post-launch attach on {iid}: {st}"})
    # jobs are read for 31 days (readiness "last drill"); the feed shows the last 24 hours
    day_ago = (now - dt.timedelta(hours=24)).isoformat()
    events = sorted([e for e in events if e["time"] and e["time"] >= day_ago],
                    key=lambda e: e["time"], reverse=True)[:25]
    return events


# ------------------------------------------------------------------ several file systems
def fs_health(fsxn, read_failed):
    """ok / warn / crit / unknown for one file system box (header chips and group dots)."""
    if read_failed:
        return "unknown"
    cap = fsxn.get("capacity") or {}
    pct = (cap.get("usedGiB") or 0) / cap["totalGiB"] * 100 if cap.get("totalGiB") else 0
    if pct >= 85:
        return "crit"
    latency = (fsxn.get("metrics") or {}).get("latency") or []
    if (pct >= 70 or (latency and latency[-1] > 5)
            or any(n.get("takeover") for n in fsxn.get("nodes") or [])
            or any(l.get("state") != "up" for l in fsxn.get("lifs") or [])):
        return "warn"
    return "ok"


def _backend_name(backend):
    return backend.get("name") or backend.get("fsxId") or "backend"


_POST_LAUNCH_EVENT = re.compile(r"post-launch attach on (i-[0-9a-f]+): ")


def _post_launch_instance(event):
    """The instance of a "post-launch attach on i-...: <status>" event, or None for any other event."""
    m = _POST_LAUNCH_EVENT.match(str(event.get("text") or ""))
    return m[1] if m else None


def _merge_file_system(group):
    """One file system box from the [(backend, status)] that read the same FSx id: one backend per SVM, in
    configured order. Capacity and metrics belong to the file system, so they are taken once."""
    read = [s for _, s in group if not s.get("readFailed")]
    views = [s.get("fsxn") or {} for _, s in group]
    base = (read[0] if read else group[0][1]).get("fsxn") or {}
    fsxn = {k: v for k, v in base.items() if k != "svm"}
    fsxn["backend"] = _backend_name(group[0][0])
    fsxn["svms"] = [{"name": (s.get("fsxn") or {}).get("svm"), "backend": _backend_name(b),
                     "readFailed": bool(s.get("readFailed"))} for b, s in group]
    nodes = {}
    for view in views:
        for n in view.get("nodes") or []:
            seen = nodes.setdefault(n.get("name"), dict(n))
            if n.get("state") != "down":  # down only when every SVM's LIFs on it say so
                seen["state"] = n.get("state")
            seen["takeover"] = seen.get("takeover") or n.get("takeover")
    fsxn["nodes"] = [nodes[k] for k in sorted(nodes, key=str)]
    fsxn["lifs"] = [lif for view in views for lif in view.get("lifs") or []]
    # CloudWatch figures are the file system's, whether or not a backend could read its SVM: from the first that got
    # them, the read ones first. Without them `usedGiB` is the sum of one SVM's volumes, so the read SVMs are added up.
    unread = [s for _, s in group if s.get("readFailed")]
    measured = next((s["fsxn"] for s in read + unread if ((s.get("fsxn") or {}).get("metrics") or {}).get("ssdUsed")), None)
    if measured:
        fsxn["capacity"], fsxn["metrics"] = measured.get("capacity"), measured["metrics"]
    elif read and fsxn.get("capacity"):
        used = sum(((s.get("fsxn") or {}).get("capacity") or {}).get("usedGiB") or 0 for s in read)
        fsxn["capacity"] = {**fsxn["capacity"], "usedGiB": round(used, 1)}
    fsxn["health"] = fs_health(fsxn, not read)
    if read and len(read) < len(group) and fsxn["health"] == "ok":
        fsxn["health"] = "warn"
    return fsxn


def build_fleet(parts, now=None):
    """Merge per-backend statuses [(backend, status)] into one status with `fileSystems`, one per FSx id.

    A status may carry `readFailed` (its file system could not be read): a file system none of whose backends could be
    read is `unknown`.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    multi = len(parts) > 1
    hosts, volumes, events, errors, counts = [], [], [], [], {}
    groups = {}
    for i, (backend, status) in enumerate(parts):
        fs_id = (status.get("fsxn") or {}).get("id")
        groups.setdefault(fs_id or i, []).append((backend, status))  # without an id there is nothing to merge on
    file_systems = [_merge_file_system(group) for group in groups.values()]
    for backend, status in parts:
        name, fs_id = _backend_name(backend), (status.get("fsxn") or {}).get("id")
        for v in status.get("volumes") or []:
            volumes.append({**v, "fsId": fs_id})
        for h in status.get("hosts") or []:
            hosts.append({**h, "key": f"{name}/{h['hostname']}", "fsIds": [fs_id]})
        # #251: backends share the DRS jobs and their orchestrator's executions; show such an event once
        events.extend(e for e in status.get("events") or [] if e not in events)
    # #325: a run on one file system's production instance is "rejected, production untouched" there, while another file
    # system, which does not know that instance, reported it as a failed post-launch attach. Drop the second reading.
    sources = {i.get("instanceId") for h in hosts for i in h.get("instances") or [] if i.get("role") == "source"}
    events = [e for e in events if _post_launch_instance(e) not in sources]
    for backend, status in parts:
        name = _backend_name(backend)
        errors.extend(f"[{name}] {e}" if multi else e for e in status.get("errors") or [])
        for k, n in ((status.get("readiness") or {}).get("counts") or {}).items():
            counts[k] = counts.get(k, 0) + n
    first = parts[0][1] if parts else {}
    events.sort(key=lambda e: e["time"], reverse=True)
    return {"generatedAt": first.get("generatedAt") or now.isoformat(), "source": "live",
            "region": first.get("region"), "errors": errors, "fsxn": file_systems[0] if file_systems else None,
            "fileSystems": file_systems, "volumes": volumes, "hosts": hosts, "events": events[:25],
            "readiness": {"counts": counts}}


def collect(cli_factory, cfg, backends, now=None, readiness_for=None):
    """One status for several backends: one shared DRS read, then each backend read and built in parallel.

    `cli_factory(backend)` returns the cli for a backend; `readiness_for(backend)` its ReadinessFetcher.
    One backend failing becomes an unknown file system and an error, never a failed page.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    shared = fetch_shared(cli_factory(backends[0]), backend_cfg(cfg, backends[0]), now,
                          automation_docs=[backend_cfg(cfg, b).get("automationDoc") for b in backends])

    def one(backend):
        bcfg = backend_cfg(cfg, backend)
        try:
            raw = fetch_raw(cli_factory(backend), bcfg, now, readiness=readiness_for(backend)
                            if readiness_for else None, shared=shared)
            status = build_status(raw, bcfg, now)
            status["readFailed"] = raw.get("fileSystem") is None or raw.get("volumes") is None
        except Exception as e:  # noqa: BLE001 - one broken file system must not blank the page
            status = {"generatedAt": now.isoformat(), "region": cfg.get("region"), "errors": [f"read failed: {e}"],
                      "fsxn": {"id": backend.get("fsxId"), "svm": backend.get("svm")}, "volumes": [], "hosts": [],
                      "events": [], "readiness": {"counts": {}}, "readFailed": True}
        return backend, status

    with ThreadPoolExecutor(max_workers=min(len(backends), MAX_WORKERS)) as pool:
        parts = list(pool.map(one, backends))
    out = build_fleet(parts, now)
    out["errors"] = list(shared.get("errors") or []) + out["errors"]
    return out
