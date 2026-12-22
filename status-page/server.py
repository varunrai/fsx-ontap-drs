#!/usr/bin/env python3
"""Local, read-only status server for the DRS x FSxN DR solution.

  python3 server.py --demo                 # simulated data, no AWS access needed
  python3 server.py                        # live: config from ../examples/lab outputs, your AWS credentials
  python3 server.py --function X --fsx-id fs-... --svm svm1 --region ap-southeast-1 ...

Serves ./web and GET /api/status on 127.0.0.1 only (never expose it: the JSON describes
your DR topology). Live results are cached for --ttl seconds.
"""

import argparse
import json
import os
import subprocess
import sys
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import backends as backends_mod
import collector
import redact as redact_mod

LOCAL_REDACT_KEY = b"local-preview"  # fixed key: --redact is only a local preview of the hosted masking

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")


def terraform_outputs(tf_dir):
    try:
        res = subprocess.run(["terraform", f"-chdir={tf_dir}", "output", "-json"],
                             capture_output=True, text=True, timeout=60)
        if res.returncode == 0:
            return {k: v.get("value") for k, v in json.loads(res.stdout or "{}").items()}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return {}


def verified_warn_hours(hours, lock_max_hours):
    """The verified-lock warning window, never wider than half the longest lock (as in the drill sweep, #222).

    The Lambda status page gets the clipped value from Terraform; here only lock_max_hours is known (an output).
    """
    try:
        cap = float(lock_max_hours)
    except (TypeError, ValueError):
        return hours
    return min(hours, cap / 2) if cap > 0 else hours


def resolve_region(args, tf):
    """The Region to read: --region, the Terraform output, AWS_REGION, then AWS_DEFAULT_REGION (the order the
    scripts use). There is no built-in default: a page that read a Region nobody chose would show another
    deployment's state, or nothing, without saying why. None when none is set."""
    return (args.region or tf.get("region") or os.environ.get("AWS_REGION")
            or os.environ.get("AWS_DEFAULT_REGION") or None)


def build_config(args):
    tf = {} if args.no_terraform else terraform_outputs(args.tf_dir)
    cfg = {
        "region": resolve_region(args, tf),
        "function": args.function or tf.get("orchestrator_function"),
        "fsxId": args.fsx_id or tf.get("fsx_file_system_id"),
        "svm": args.svm or tf.get("svm_name"),
        "paramPrefix": (args.param_prefix or tf.get("param_prefix") or "/drs-fsxn").rstrip("/"),
        "automationDoc": args.automation_doc or tf.get("automation_document") or "",
        "securityGroups": {
            "isolated": [x for x in [args.isolated_sg or tf.get("isolated_security_group_id")] if x],
            "drill": [x for x in [args.drill_sg or tf.get("drill_security_group_id")] if x],
            "prod": [x for x in [args.prod_sg or tf.get("prod_security_group_id")] if x],
        },
        # readiness checks: expected launch settings and thresholds
        "drSubnetId": args.dr_subnet or tf.get("dr_subnet_id"),
        "recoveryProfile": args.recovery_profile or tf.get("recovery_instance_profile"),
        "postLaunchDoc": args.post_launch_doc or tf.get("post_launch_document"),
        "drillMaxAgeDays": args.drill_max_age_days,
        "progressStaleHours": args.progress_stale_hours,
        "ladderStaleHours": args.ladder_stale_hours,
        "verifiedWarnHours": verified_warn_hours(args.verified_warn_hours, tf.get("lock_max_hours")),
        "backupTestMaxAgeDays": args.backup_test_max_age_days,
        "readinessTtl": args.readiness_ttl,
    }
    explicit = [parse_backend(x) for x in args.backend or []]
    if args.backends_file:
        with open(args.backends_file) as fh:
            explicit += [normalise_backend(b) for b in json.load(fh)]
    if not explicit:
        explicit = registry_backends(tf, cfg)
    if explicit:
        cfg["backends"] = explicit
        missing = [f"backend {b.get('name') or '?'}: {k}" for b in explicit
                   for k in ("name", "function", "fsxId", "svm", "paramPrefix", "automationDoc") if not b.get(k)]
        first = explicit[0]  # the first backend also fills the single-backend keys
        for k in ("function", "fsxId", "svm", "paramPrefix", "automationDoc"):
            cfg[k] = first.get(k) or cfg.get(k)
    else:
        missing = [k for k in ("function", "fsxId", "svm", "automationDoc") if not cfg[k]]
    if not cfg["region"]:
        missing.insert(0, "region")
    cfg["discover"] = bool(args.discover)
    cfg["discoveryPrefix"] = args.discovery_prefix
    return cfg, missing


def registry_backends(tf, cfg):
    """#125: one backend per entry of the Terraform output `backends` (one orchestrator, several file systems),
    "default" first; [] when it has fewer than two entries (the single-backend keys already describe it).
    Every entry shares the orchestrator's function, automation document, launch settings and disk-report prefix."""
    reg = tf.get("backends")
    if not isinstance(reg, dict) or len(reg) < 2:
        return []
    names = sorted(reg, key=lambda n: (n != "default", n))
    out = []
    for name in names:
        b = reg[name] or {}
        entry = {"name": name, "registryName": name, "function": cfg["function"], "fsxId": b.get("file_system_id"),
                 "svm": b.get("svm_name"), "paramPrefix": (b.get("param_prefix") or "").rstrip("/"),
                 "diskPrefix": cfg["paramPrefix"], "automationDoc": cfg["automationDoc"],
                 "isolatedSg": (cfg["securityGroups"]["isolated"] or [None])[0], "recoveryProfile": cfg.get("recoveryProfile"),
                 "postLaunchDoc": cfg.get("postLaunchDoc"), "drSubnetId": cfg.get("drSubnetId")}
        out.append({k: v for k, v in entry.items() if v})
    return out


_BACKEND_FLAG_KEYS = {"name": "name", "function": "function", "fsx-id": "fsxId", "svm": "svm",
                      "prefix": "paramPrefix", "doc": "automationDoc", "isolated-sg": "isolatedSg",
                      "recovery-profile": "recoveryProfile", "post-launch-doc": "postLaunchDoc", "dr-subnet": "drSubnetId",
                      "registry": "registryName"}


def parse_backend(text):
    """`name=a,function=f,fsx-id=fs-..,svm=s,prefix=/p,doc=d` -> backend dict."""
    out = {}
    for part in text.split(","):
        key, _, value = part.partition("=")
        if key.strip() in _BACKEND_FLAG_KEYS:
            out[_BACKEND_FLAG_KEYS[key.strip()]] = value.strip()
    if "paramPrefix" in out:
        out["paramPrefix"] = out["paramPrefix"].rstrip("/")
    return out


def normalise_backend(b):
    out = {k: b[k] for k in backends_mod.BACKEND_KEYS if b.get(k)}
    if out.get("paramPrefix"):
        out["paramPrefix"] = out["paramPrefix"].rstrip("/")
    return out


class Cache:
    def __init__(self, cfg, ttl, redact_key=None):
        self.cfg, self.ttl, self.redact_key = cfg, ttl, redact_key
        self.cli = collector.AwsCli(cfg["region"], function=cfg["function"])
        self.readiness = collector.ReadinessFetcher(self.cli, ttl=cfg.get("readinessTtl", 300))
        self.discovery = (backends_mod.DiscoveryCache(self.cli, cfg.get("discoveryPrefix") or "drs-fsxn",
                                                      cfg.get("readinessTtl", 300))
                          if cfg.get("discover") and not cfg.get("backends") else None)
        self._clis, self._readiness = {}, {}
        self._cache = collector.TtlCache(self._produce, ttl)

    def _cli_for(self, backend):
        name = backend.get("name")
        if name not in self._clis:
            if backend.get("registryName"):  # #125: one orchestrator, several file systems: name the file system
                self._clis[name] = collector.FunctionCli(self.cli, backend["function"], registry=backend["registryName"])
            elif backend.get("function") == self.cfg.get("function"):
                self._clis[name] = self.cli
            else:
                self._clis[name] = collector.FunctionCli(self.cli, backend["function"])
        return self._clis[name]

    def _readiness_for(self, backend):
        name = backend.get("name")
        if name not in self._readiness:
            self._readiness[name] = collector.ReadinessFetcher(self._cli_for(backend),
                                                               ttl=self.cfg.get("readinessTtl", 300))
        return self._readiness[name]

    def _produce(self):
        discovered, errors = self.discovery.get() if self.discovery else ([], [])
        backends = backends_mod.resolve_backends(self.cfg, discovered)
        status = collector.collect(self._cli_for, self.cfg, backends, readiness_for=self._readiness_for)
        status["errors"] = errors + status["errors"]
        return status

    def get(self):
        status = self._cache.get()  # cached unredacted; masked per response
        return redact_mod.redact(status, self.redact_key) if self.redact_key else status


def make_handler(cache):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=WEB, **kw)

        def log_message(self, fmt, *a):
            if "/api/" in str(a[0] if a else ""):  # send_error logs with an int first
                sys.stderr.write("%s - %s\n" % (self.log_date_time_string(), fmt % a))

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def handle(self):
            # #328: a reset can also arrive while the request is read (seen on Windows); _json only guards the write
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
                sys.stderr.write("%s - client went away before the response\n" % self.log_date_time_string())

        def _host_ok(self):
            """#323: answer only requests addressed to this server by name. A DNS-rebinding page points its own name
            at 127.0.0.1 and reads the full, unredacted topology unless the Host header is checked."""
            port = self.server.server_address[1]
            host = (self.headers.get("Host") or "").strip().lower()
            if host in (f"127.0.0.1:{port}", f"localhost:{port}"):
                return True
            self.send_error(403, "Forbidden: use http://127.0.0.1:%d/" % port)
            return False

        def do_HEAD(self):
            if self._host_ok():
                super().do_HEAD()

        def do_GET(self):
            if not self._host_ok():
                return
            if self.path.split("?")[0] != "/api/status":
                return super().do_GET()
            if cache is None:
                return self._json(404, {"error": "demo mode: no live API"})
            try:
                code, body = 200, cache.get()
            except Exception as e:  # noqa: BLE001 - a collection failure is a 500, never a write error
                code, body = 500, {"error": str(e)}
            return self._json(code, body)

        def _json(self, code, body):
            data = json.dumps(body).encode()
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                # The browser dropped the request (reload, navigation, an overlapping poll) while a slow collection
                # ran (#103). Nothing to send it; one line instead of a traceback, and no second write.
                self.close_connection = True
                sys.stderr.write("%s - /api/status: client went away before the response\n" % self.log_date_time_string())

    return Handler


def make_parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--demo", action="store_true", help="serve the page with simulated data only")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--ttl", type=int, default=15, help="live cache seconds (default 15)")
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--tf-dir", default=os.path.join(HERE, "..", "examples", "lab"),
                   help="Terraform dir to read outputs from (default: ../examples/lab, relative to this file)")
    p.add_argument("--no-terraform", action="store_true", help="do not read terraform outputs")
    p.add_argument("--region")
    p.add_argument("--function", help="orchestrator Lambda name")
    p.add_argument("--fsx-id")
    p.add_argument("--svm")
    p.add_argument("--param-prefix")
    p.add_argument("--automation-doc")
    p.add_argument("--isolated-sg")
    p.add_argument("--drill-sg")
    p.add_argument("--prod-sg")
    p.add_argument("--dr-subnet", help="expected launch template subnet (default: Terraform output dr_subnet_id)")
    p.add_argument("--recovery-profile", help="expected instance profile (default: recovery_instance_profile)")
    p.add_argument("--post-launch-doc", help="expected post-launch document (default: post_launch_document)")
    p.add_argument("--drill-max-age-days", type=float, default=30, help="readiness: last drill limit (default 30)")
    p.add_argument("--ladder-stale-hours", type=float, default=2,
                   help="readiness: newest locked snapshot older than this warns (default 2)")
    p.add_argument("--verified-warn-hours", type=float, default=48,
                   help="readiness: verified restore point lock running out within this warns (default 48; "
                        "at most half of the Terraform output lock_max_hours, as in the drill sweep)")
    p.add_argument("--backup-test-max-age-days", type=float, default=30,
                   help="readiness: AWS Backup restore test older than this warns (default 30)")
    p.add_argument("--progress-stale-hours", type=float, default=2,
                   help="readiness: a running onboard.sh record older than this is stale (default 2)")
    p.add_argument("--readiness-ttl", type=int, default=300, help="launch settings cache seconds (default 300)")
    p.add_argument("--backend", action="append",
                   help="another file system's orchestrator deployment: "
                        "name=N,function=F,fsx-id=fs-..,svm=S,prefix=/P,doc=D[,registry=R] (repeatable; "
                        "registry: its name in that orchestrator's backend registry, #125)")
    p.add_argument("--backends-file", help="JSON list of backends (keys: name, function, fsxId, svm, paramPrefix, "
                                           "automationDoc)")
    p.add_argument("--discover", action="store_true",
                   help="also list orchestrator deployments by their drs-fsxn:backend tag (read-only)")
    p.add_argument("--discovery-prefix", default="drs-fsxn", help="only functions named <prefix>* are discovered")
    p.add_argument("--redact", action="store_true",
                   help="mask ids/IPs/IQNs/ARNs in live output (preview of the hosted page; fixed local key)")
    p.add_argument("--dump", action="store_true", help="print one live status JSON and exit")
    return p


def main():
    args = make_parser().parse_args()

    cache = None
    if not args.demo:
        cfg, missing = build_config(args)
        if missing:
            hint = ("; there is no default Region: pass --region <region> or set AWS_REGION"
                    if "region" in missing else "")
            sys.exit(f"missing live config {missing}: deploy ../examples/lab, pass flags, or use --demo{hint}")
        cache = Cache(cfg, args.ttl, LOCAL_REDACT_KEY if args.redact else None)
        if args.dump:
            print(json.dumps(cache.get(), indent=2))
            return

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(cache))
    url = f"http://127.0.0.1:{args.port}/" + ("?demo=1" if args.demo else "")
    print(f"DRS x FSxN status page: {url}  ({'demo' if args.demo else 'live, region ' + cache.cfg['region']})")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
