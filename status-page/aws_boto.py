"""boto3 adapter for the status collector, for running inside the status-page Lambda.

`BotoCli` is a drop-in for `collector.AwsCli`: `call(service, op, *args)` takes the same AWS-CLI-style
arguments and returns the same JSON shapes; `ontap_get(requests)` reads ONTAP directly (the Lambda is in
the VPC) instead of going through the orchestrator Lambda. Read-only: only the pairs in `_OPS` exist.

boto3, botocore and the ONTAP client are imported lazily, so tests and the local server need none of them.

Timeouts: every boto3 client gets connect 5 s / read 15 s / 3 standard attempts, and ONTAP is tried for at
most `ontap_connect_wait` s (20), each attempt capped at `ontap_timeout` s (10), so the ONTAP read finishes
in about 30 s at worst, well inside the Lambda's 60 s timeout.
"""

import datetime as dt
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

# flag -> (boto3 kwarg, kind); kind: str | json | list (one or more values) | bool | time
# (service, op) -> (boto3 method, paginated, flags)
_OPS = {
    ("ssm", "get-parameters-by-path"): ("get_parameters_by_path", True,
                                        {"--path": ("Path", "str"), "--recursive": ("Recursive", "bool")}),
    ("ssm", "describe-automation-executions"): ("describe_automation_executions", True,
                                                {"--filters": ("Filters", "json")}),
    ("ssm", "get-automation-execution"): ("get_automation_execution", False,
                                          {"--automation-execution-id": ("AutomationExecutionId", "str")}),
    ("drs", "describe-source-servers"): ("describe_source_servers", True, {}),
    ("drs", "describe-recovery-instances"): ("describe_recovery_instances", True, {}),
    ("drs", "describe-jobs"): ("describe_jobs", True, {"--filters": ("filters", "json")}),
    ("fsx", "describe-file-systems"): ("describe_file_systems", False,
                                       {"--file-system-ids": ("FileSystemIds", "list")}),
    ("cloudwatch", "get-metric-data"): ("get_metric_data", True, {
        "--metric-data-queries": ("MetricDataQueries", "json"), "--start-time": ("StartTime", "time"),
        "--end-time": ("EndTime", "time"), "--scan-by": ("ScanBy", "str")}),
    ("ec2", "describe-instances"): ("describe_instances", True, {"--filters": ("Filters", "json")}),
    ("ec2", "describe-volumes"): ("describe_volumes", True, {"--filters": ("Filters", "json")}),
    ("ec2", "describe-subnets"): ("describe_subnets", True, {"--subnet-ids": ("SubnetIds", "list")}),
    # readiness checks: per source server launch settings
    ("drs", "get-launch-configuration"): ("get_launch_configuration", False,
                                          {"--source-server-id": ("sourceServerID", "str")}),
    ("drs", "get-replication-configuration"): ("get_replication_configuration", False,
                                               {"--source-server-id": ("sourceServerID", "str")}),
    ("drs", "list-launch-actions"): ("list_launch_actions", True, {"--resource-id": ("resourceId", "str")}),
    ("ec2", "describe-launch-template-versions"): ("describe_launch_template_versions", False, {
        "--launch-template-id": ("LaunchTemplateId", "str"), "--versions": ("Versions", "list")}),
    # discovery of orchestrator deployments by tag
    ("resourcegroupstaggingapi", "get-resources"): ("get_resources", True, {
        "--tag-filters": ("TagFilters", "json"), "--resource-type-filters": ("ResourceTypeFilters", "list")}),
}


def _iso_default(value):
    """json.dumps default: boto3 returns datetimes where the CLI prints ISO-8601 strings."""
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return str(value)


def _parse_flags(service, op, flags, args):
    """['--path', 'x', '--recursive'] -> {'Path': 'x', 'Recursive': True} per the op's flag table."""
    kwargs, i = {}, 0
    while i < len(args):
        flag = args[i]
        if flag not in flags:
            raise RuntimeError(f"aws {service} {op}: unsupported argument {flag}")
        name, kind = flags[flag]
        i += 1
        if kind == "bool":
            kwargs[name] = True
            continue
        values = []
        while i < len(args) and not args[i].startswith("--"):
            values.append(args[i])
            i += 1
        if not values or (kind != "list" and len(values) > 1):
            raise RuntimeError(f"aws {service} {op}: bad value for {flag}")
        if kind == "list":
            kwargs[name] = values
        elif kind == "json":
            kwargs[name] = json.loads(values[0])
        elif kind == "time":
            kwargs[name] = dt.datetime.fromisoformat(values[0].replace("Z", "+00:00"))
        else:
            kwargs[name] = values[0]
    return kwargs


def _merge_pages(pages):
    """Paginated responses -> one response: list keys are concatenated; MetricDataResults by Id."""
    merged = {}
    for page in pages:
        for key, value in page.items():
            if key == "ResponseMetadata":
                continue
            if key == "MetricDataResults":
                by_id = {r["Id"]: r for r in merged.setdefault(key, [])}
                for res in value:
                    cur = by_id.get(res["Id"])
                    if cur is None:
                        cur = by_id[res["Id"]] = {**res, "Values": [], "Timestamps": []}
                        merged[key].append(cur)
                    cur["Values"] += res.get("Values", [])
                    cur["Timestamps"] += res.get("Timestamps", [])
            elif isinstance(value, list):
                merged.setdefault(key, []).extend(value)
            else:
                merged.setdefault(key, value)
    return merged


class BotoCli:
    def __init__(self, region, session=None, ontap_factory=None, ontap_connect_wait=20, ontap_timeout=10,
                 ontap_host=None, secret_arn=None, ontap_factory_for=None):
        self.region = region
        self.ontap_host, self.secret_arn = ontap_host, secret_arn  # None: ONTAP_HOST / STATUS_ONTAP_SECRET_ARN env
        self._ontap_factory_for = ontap_factory_for  # host -> client, for tests of the other backends
        self._parent = None
        self.ontap_connect_wait = ontap_connect_wait
        self.ontap_timeout = ontap_timeout
        self._session, self._clients = session, {}
        self._config = None  # botocore Config, only built together with our own boto3 session
        self._ontap_factory = ontap_factory or self._default_ontap_factory
        self._lock = threading.RLock()
        self._secret = None

    # ------------------------------------------------------------------ AWS
    def for_backend(self, ontap_host, secret_arn):
        """Another file system's view: shares this one's AWS session and clients, own ONTAP host and secret."""
        child = BotoCli(self.region, ontap_connect_wait=self.ontap_connect_wait, ontap_timeout=self.ontap_timeout,
                        ontap_host=ontap_host, secret_arn=secret_arn,
                        ontap_factory=(lambda: self._ontap_factory_for(ontap_host)) if self._ontap_factory_for
                        else None)
        child._parent = self
        return child

    def _client(self, service):
        if self._parent is not None:
            return self._parent._client(service)
        with self._lock:  # called from the collector's worker threads; client creation is not thread-safe
            if self._session is None:
                import boto3  # lazy: tests and the local server do not need boto3
                from botocore.config import Config  # lazy, like boto3
                self._config = Config(connect_timeout=5, read_timeout=15,
                                      retries={"max_attempts": 3, "mode": "standard"})
                self._session = boto3.session.Session(region_name=self.region)
            if service not in self._clients:
                if self._config is None:  # injected session (tests): no botocore needed
                    self._clients[service] = self._session.client(service)
                else:
                    self._clients[service] = self._session.client(service, config=self._config)
            return self._clients[service]

    def call(self, service, op, *args):
        spec = _OPS.get((service, op))
        if spec is None:
            raise RuntimeError(f"aws {service} {op}: unsupported")
        method, paginated, flags = spec
        kwargs = _parse_flags(service, op, flags, args)
        client = self._client(service)
        if paginated:
            resp = _merge_pages(client.get_paginator(method).paginate(**kwargs))
        else:
            resp = getattr(client, method)(**kwargs)
        return json.loads(json.dumps(resp, default=_iso_default))

    # --------------------------------------------------------------- secret
    def secret_bytes(self):
        """Raw SecretString of the ONTAP secret (env STATUS_ONTAP_SECRET_ARN), fetched once and cached."""
        with self._lock:
            if self._secret is None:
                arn = self.secret_arn or os.environ["STATUS_ONTAP_SECRET_ARN"]
                client = self._client("secretsmanager")
                self._secret = client.get_secret_value(SecretId=arn)["SecretString"].encode("utf-8")
            return self._secret

    # ---------------------------------------------------------------- ONTAP
    def _default_ontap_factory(self):
        from ontap import OntapClient  # in the Lambda zip the orchestrator's ontap.py sits at the root
        creds = json.loads(self.secret_bytes())
        return OntapClient(self.ontap_host or os.environ["ONTAP_HOST"], creds["username"], creds["password"],
                           verify_tls=os.environ.get("ONTAP_VERIFY_TLS", "false").lower() in ("1", "true", "yes"),
                           timeout=self.ontap_timeout, connect_wait=self.ontap_connect_wait)

    ONTAP_CONCURRENCY = 4  # #328: parallel ONTAP reads; each worker has its own client (one kept-alive connection)

    def ontap_get(self, requests):
        """GET-only ONTAP reads: [{"path", "params"}] -> [response, ...] in request order (an ONTAP error
        propagates). Up to ONTAP_CONCURRENCY workers, each with its own client, take every n-th request."""
        requests = list(requests)
        workers = min(self.ONTAP_CONCURRENCY, len(requests))
        if workers <= 1:
            client = self._ontap_factory()
            return [client.get(r["path"], **(r.get("params") or {})) for r in requests]
        out = [None] * len(requests)

        def work(first):
            client = self._ontap_factory()
            for i in range(first, len(requests), workers):
                out[i] = client.get(requests[i]["path"], **(requests[i].get("params") or {}))

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for future in [pool.submit(work, first) for first in range(workers)]:
                future.result()  # re-raises a worker's ONTAP error
        return out
