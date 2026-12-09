"""#125: one orchestrator Lambda, several backends (FSx for ONTAP file systems).

The Router sits above the single-backend Orchestrator, which stays as it was: one Orchestrator per backend, built on
first use (its ONTAP client, and so its secret, only then), with the configuration of that backend (Config.for_backend).
Each action goes to the backend of the host it concerns:

  prepare, open_network, verify_sessions, finalize   instance -> DRS recovery instance -> source hostname -> host record
  ensure_ladder, restore_luns, clear_anomaly         hostname -> host record
  register_source, inspect, backend(name)            the backend the caller names, else the default one
  teardown, sweep, ladder_check                      every backend in turn; one failing backend never stops the others
  early_trigger                                      the fallback backend (it reads no ONTAP and no host record)

A host record lives under its backend's SSM prefix and names its backend ("backend", absent = "default"). Routing fails
closed when no backend, an unknown one, or several claim the host, or when a record sits under another backend's
prefix. With one backend every action goes straight to its orchestrator: no lookup, no extra call.
"""

from . import logic
from .backends import DEFAULT
from .config import normalize_host
from .logic import NOOP, FailClosed, SafetyError
from .workflows import Orchestrator


class _MemoAws:
    """The AWS adapter with recovery_instance and source_server remembered for one invocation, so routing and the
    orchestrator it routes to do not ask DRS (and wait out its retries) twice."""

    def __init__(self, aws):
        self._aws, self._ri, self._src = aws, {}, {}

    def __getattr__(self, name):
        return getattr(self._aws, name)

    def recovery_instance(self, instance_id, *args, **kwargs):
        if instance_id not in self._ri:
            self._ri[instance_id] = self._aws.recovery_instance(instance_id, *args, **kwargs)
        return self._ri[instance_id]

    def source_server(self, source_server_id):
        if source_server_id not in self._src:
            self._src[source_server_id] = self._aws.source_server(source_server_id)
        return self._src[source_server_id]


class Router:
    def __init__(self, cfg, backends, aws, make_ontap, make_orchestrator=Orchestrator):
        if not backends:
            raise ValueError("no backends")
        self.cfg, self.backends = cfg, dict(backends)
        self.multi = len(self.backends) > 1
        self.aws = _MemoAws(aws) if self.multi else aws
        self._make_ontap, self._make_orchestrator = make_ontap, make_orchestrator
        self._orchestrators = {}
        # Non-DRS instances and early_trigger: "default" when there is one, else the first name.
        self.fallback = DEFAULT if DEFAULT in self.backends else sorted(self.backends)[0]

    # ------------------------------------------------------------------ choosing a backend
    def _get(self, name):
        if name not in self._orchestrators:
            b = self.backends[name]
            self._orchestrators[name] = self._make_orchestrator(self.cfg.for_backend(b), self._make_ontap(b), self.aws)
        return self._orchestrators[name]

    def backend(self, name=None):
        """The orchestrator of the backend the caller named; without a name the only one, else "default"."""
        if name:
            if name not in self.backends:
                raise ValueError(f"unknown backend {name!r} (registry: {sorted(self.backends)})")
            return self._get(name)
        if not self.multi:
            return self._get(next(iter(self.backends)))
        if DEFAULT in self.backends:
            return self._get(DEFAULT)
        raise ValueError(f"several backends {sorted(self.backends)}: name one with \"backend\"")

    def _owner(self, hostname):
        """The backend that holds the host's record, or None when no backend has one. Fails closed on doubt."""
        host = normalize_host(hostname)
        found = []
        for prefix in sorted({b.param_prefix for b in self.backends.values()}):
            record = self.aws.get_json_param(f"{prefix}/host/{host}")
            if record:
                found.append((prefix, record))
        owners = []
        for prefix, record in found:
            name = logic.record_backend(record)
            if name not in self.backends:
                raise FailClosed(f"host {host}: its record under {prefix} names backend {name!r}, which is not in "
                                 f"the registry {sorted(self.backends)}")
            if self.backends[name].param_prefix != prefix:
                raise FailClosed(f"host {host}: its record under {prefix} names backend {name!r}, whose records "
                                 f"live under {self.backends[name].param_prefix}")
            owners.append(name)
        if len(owners) > 1:
            raise FailClosed(f"host {host} is registered on several backends {owners}")
        return owners[0] if owners else None

    def for_host(self, hostname):
        if not self.multi:
            return self.backend()
        name = self._owner(hostname)
        if name is None:
            raise FailClosed(f"host {normalize_host(hostname)} is not registered on any backend")
        return self._get(name)

    def for_instance(self, instance_id, mode_override="auto"):
        """The backend of the host a DRS launch recovers. An instance that is not a DRS launch, or one DRS marks as
        nothing to do (NOOP), goes to the fallback backend, which answers (NOOP or FailClosed) exactly as a single
        backend would."""
        if not self.multi:
            return self.backend()
        ri = self.aws.recovery_instance(instance_id)
        source = self.aws.source_server(ri["sourceServerID"]) if ri else None
        hints = ((source or {}).get("sourceProperties") or {}).get("identificationHints") or {}
        if not ri or not hints.get("hostname"):
            return self._get(self.fallback)  # NOOP, or fails closed there exactly as before
        try:
            return self.for_host(hints["hostname"])
        except FailClosed:
            if self._is_noop(ri, mode_override):
                return self._get(self.fallback)  # a DIAGNOSTIC launch: NOOP, whatever the host record says
            raise

    def _is_noop(self, ri, mode_override):
        """True when DRS marks the launch as nothing to do (the orchestrator's own decision, logic.decide_mode)."""
        job = self.aws.job(ri.get("jobID"))
        try:
            return logic.decide_mode(ri.get("isDrill"), (job or {}).get("initiatedBy"), mode_override)[0] == NOOP
        except FailClosed:
            return False

    # ------------------------------------------------------------------ one backend per action
    def prepare(self, instance_id, mode_override="auto", allow_fence_stop=None, snapshot_selection=None):
        return self.for_instance(instance_id, mode_override).prepare(
            instance_id, mode_override=mode_override, allow_fence_stop=allow_fence_stop,
            snapshot_selection=snapshot_selection)

    def open_network(self, instance_id, mode_override="auto"):
        return self.for_instance(instance_id, mode_override).open_network(instance_id, mode_override)

    def verify_sessions(self, instance_id, mode_override="auto"):
        return self.for_instance(instance_id, mode_override).verify_sessions(instance_id, mode_override)

    def finalize(self, instance_id, mode, hostname, status="Success", detail=""):
        return self.for_instance(instance_id).finalize(instance_id, mode, hostname, status, detail)

    def early_trigger(self, instance_id):
        return self._get(self.fallback).early_trigger(instance_id)

    def register_source(self, hostname, instance_id, iqn=None, settings=None, backend=None):
        target = self.backend(backend)
        if self.multi:
            owner = self._owner(hostname)
            if owner and owner != target.cfg.backend:
                raise ValueError(f"host {normalize_host(hostname)} is registered on backend {owner!r}, not on "
                                 f"{target.cfg.backend!r}")
        return target.register_source(hostname, instance_id, iqn, settings)

    def inspect(self, instance_id=None, backend=None):
        if instance_id and not backend and self.multi:
            return self.for_instance(instance_id).inspect(instance_id)
        return self.backend(backend).inspect(instance_id)

    def ensure_ladder(self, hostname, schedules, first_snapshot=True):
        return self.for_host(hostname).ensure_ladder(hostname, schedules, first_snapshot)

    def restore_luns(self, hostname, snapshot=None, confirm_hostname="", dry_run=False):
        return self.for_host(hostname).restore_luns(hostname, snapshot, confirm_hostname, dry_run)

    def clear_anomaly(self, hostname, confirm_hostname, reason):
        return self.for_host(hostname).clear_anomaly(hostname, confirm_hostname, reason)

    # ------------------------------------------------------------------ every backend
    def _each(self, call):
        """call(orchestrator) on every backend; ({name: result}, {name: exception}). One failure never stops the
        others (failure isolation)."""
        results, errors = {}, {}
        for name in sorted(self.backends):
            try:
                results[name] = call(self._get(name))
            except Exception as e:  # noqa: BLE001 - reported per backend by the caller
                errors[name] = e
                results[name] = {"error": f"{type(e).__name__}: {e}"}
        return results, errors

    def teardown(self, instance_id):
        """Every backend tears down what this instance's drill made there (nothing where it made nothing). A failure
        is raised after all backends ran, so the event is retried; a SafetyError or FailClosed keeps its type."""
        if not self.multi:
            return self.backend().teardown(instance_id)
        results, errors = self._each(lambda o: o.teardown(instance_id))
        if errors:
            summary = "; ".join(f"backend {n!r}: {type(e).__name__}: {e}" for n, e in sorted(errors.items()))
            safety = [e for e in errors.values() if isinstance(e, (SafetyError, FailClosed))]
            cls = type(safety[0]) if safety else RuntimeError
            raise cls(f"teardown {instance_id} failed on {summary}")
        return {"instanceId": instance_id, "backends": results}

    def sweep(self):
        return self._each_report("sweep")

    def ladder_check(self):
        return self._each_report("ladder_check")

    def _each_report(self, action):
        if not self.multi:
            return getattr(self.backend(), action)()
        results, errors = self._each(lambda o: getattr(o, action)())
        for name, e in sorted(errors.items()):
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN {action} failed on backend {name}",
                            f"{type(e).__name__}: {e}")
        return {"backends": results}
