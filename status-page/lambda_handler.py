"""AWS Lambda entry point for the hosted status page (Function URL, payload format v2).

The Function URL is UNAUTHENTICATED, so redaction is the only protection: everything served from
/api/status has been through redact.redact with a secret key, and any failure on that path fails
closed (502, generic body, never partial or unredacted data).

Environment (lambda_handler):
  STATUS_CONFIG           JSON: region, fsxId, svm, paramPrefix, automationDoc, securityGroups; optional
                          discover (default true) and discoveryPrefix (default drs-fsxn) for other file systems
  STATUS_ONTAP_SECRET_ARN ONTAP credentials secret (also the source of the redaction key)
  ONTAP_HOST, ONTAP_VERIFY_TLS  read by aws_boto.BotoCli
  REDACTION_KEY           optional override of the derived redaction key (utf-8)
  STATUS_CACHE_SECONDS    cache lifetime, default 30
  STATUS_WEB_DIR          optional static files dir, default ./web next to this file
"""

import base64
import hashlib
import json
import logging
import os
import threading
import time

import backends as backends_mod
import collector
import redact as redact_mod
from aws_boto import BotoCli

log = logging.getLogger("status-page")
log.setLevel(logging.INFO)  # the Lambda runtime's root logger defaults to WARNING, which would hide the access lines
_LOG_ENTRY_MAX = 300

HERE = os.path.dirname(os.path.abspath(__file__))

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}
_STATIC_NAMES = ("index.html", "app.js", "demo.js", "summary.js", "drives.js", "topology.js", "diagram.js", "panel.js", "style.css")
_TEXT_PREFIXES = ("text/", "application/json", "image/svg")
_BASE_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_ERROR_BODY = json.dumps({"error": "status collection failed"})


def _response(code, body="", content_type="application/json", extra=None, base64_body=False):
    headers = dict(_BASE_HEADERS, **{"Content-Type": content_type}, **(extra or {}))
    return {"statusCode": code, "headers": headers, "body": body, "isBase64Encoded": base64_body}


def _json_response(code, obj):
    return _response(code, json.dumps(obj))


def _static_allowlist(web_dir):
    """{request path: (file path, content type)} for the allow-listed names that exist in web_dir right now."""
    allowed = {}
    for name in _STATIC_NAMES:
        full = os.path.join(web_dir, name)
        if os.path.isfile(full) and not os.path.islink(full):
            allowed["/" + name] = (full, _CONTENT_TYPES[os.path.splitext(name)[1]])
    if "/index.html" in allowed:
        allowed["/"] = allowed["/index.html"]
    return allowed


def _scrub_errors(status):
    """Hosted path only: errors[] entries are "<source>: <exception text>"; keep just "<source>: unavailable".

    Exception text can carry role names, paths and ONTAP strings that redaction cannot scrub.
    """
    if isinstance(status, dict) and "errors" in status:
        cleaned = []
        for entry in status.get("errors") or []:
            source, sep, _ = str(entry).partition(": ")
            cleaned.append(f"{source}: unavailable" if sep else "unavailable")
        status = dict(status, errors=cleaned)
    return status


def _suspicious(path):
    return (not path.startswith("/") or "%" in path or ".." in path or "\\" in path
            or "//" in path or any(ord(c) < 32 or ord(c) == 127 for c in path))


def make_handler(produce, key, web_dir, ttl=30, clock=time.time, redact_fn=redact_mod.redact):
    """Build `handler(event, context)`. `produce()` returns the unredacted status dict.

    The cache holds only redacted output, and redaction runs inside the cache, so a failing
    redaction can never leak data and is reported like a collection failure.
    """
    if not isinstance(key, bytes) or not key:
        raise ValueError("redaction key must be non-empty bytes")

    def produce_redacted():
        status = produce()
        if isinstance(status, dict):
            # full per-source detail goes to CloudWatch Logs (in-account); the open URL only gets "unavailable"
            for entry in status.get("errors") or []:
                log.warning("source failed: %s", str(entry)[:_LOG_ENTRY_MAX])
        return json.dumps(redact_fn(_scrub_errors(status), key))

    cache = collector.TtlCache(produce_redacted, ttl, clock=clock)

    def handle(event, context):
        http = (event.get("requestContext") or {}).get("http") or {}
        method = str(http.get("method") or "").upper()
        path = event.get("rawPath")
        if not isinstance(path, str):
            path = http.get("path") if isinstance(http.get("path"), str) else ""
        resp = _route(method, path)
        # method, status and route class only: never the body, the query string or the raw path
        log.info("%s %s -> %d", method[:8], "api" if path == "/api/status" else "other", resp["statusCode"])
        return resp

    def _route(method, path):
        if method not in ("GET", "HEAD"):
            return _response(405, json.dumps({"error": "method not allowed"}), extra={"Allow": "GET, HEAD"})
        head = method == "HEAD"
        if _suspicious(path):
            return _json_response(404, {"error": "not found"})
        if path == "/api/status":
            try:
                body = cache.get()
            except Exception as exc:  # noqa: BLE001 - fail closed, no detail to the client
                log.error("status collection failed: %s", type(exc).__name__)
                return _response(502, _ERROR_BODY)
            return _response(200, "" if head else body)
        entry = _static_allowlist(web_dir).get(path)
        if entry is None:
            return _json_response(404, {"error": "not found"})
        full, ctype = entry
        try:
            with open(full, "rb") as f:
                data = f.read()
        except OSError:
            return _json_response(404, {"error": "not found"})
        if head:
            return _response(200, "", ctype)
        if ctype.startswith(_TEXT_PREFIXES):
            return _response(200, data.decode("utf-8"), ctype)
        return _response(200, base64.b64encode(data).decode("ascii"), ctype, base64_body=True)

    return handle


# ------------------------------------------------------------------ Lambda entry
_HANDLER = None
_LOCK = threading.Lock()


def _build_from_env():
    raw = json.loads(os.environ["STATUS_CONFIG"])
    cfg = {
        "region": raw["region"],
        "fsxId": raw["fsxId"],
        "backendName": raw.get("backendName"),  # the primary backend's name (the deployment's name_prefix)
        "svm": raw["svm"],
        "paramPrefix": str(raw["paramPrefix"]).rstrip("/"),
        "automationDoc": raw.get("automationDoc") or "",
        "securityGroups": raw.get("securityGroups") or {},
        "drSubnetId": raw.get("drSubnetId"),
        "recoveryProfile": raw.get("recoveryProfile"),
        "postLaunchDoc": raw.get("postLaunchDoc"),
        # #125: every file system of an orchestrator's registry, rendered by the module; wins over discovery
        "backends": raw.get("backends") or [],
        "drillMaxAgeDays": float(raw.get("drillMaxAgeDays", 30)),
        "progressStaleHours": float(raw.get("progressStaleHours", 2)),
        # (#180) restore point checks
        "ladderStaleHours": float(raw.get("ladderStaleHours", 2)),
        "verifiedWarnHours": float(raw.get("verifiedWarnHours", 48)),
        "backupTestMaxAgeDays": float(raw.get("backupTestMaxAgeDays", 30)),
        # #324: free text (onboard.sh errors, DRS failure reasons, backup test reasons) is not served
        "hideFreeText": True,
    }
    cli = BotoCli(cfg["region"])
    rttl = float(raw.get("readinessTtl", 300))
    discovery = (backends_mod.DiscoveryCache(cli, raw.get("discoveryPrefix") or "drs-fsxn", rttl)
                 if raw.get("discover", True) else None)
    clis, fetchers = {}, {}

    def cli_for(backend):
        name = backend["name"]
        if name not in clis:
            clis[name] = cli if backend.get("primary") else cli.for_backend(backend.get("ontapHost"),
                                                                            backend.get("secretArn"))
        return clis[name]

    def readiness_for(backend):
        name = backend["name"]
        if name not in fetchers:
            fetchers[name] = collector.ReadinessFetcher(cli_for(backend), ttl=rttl)
        return fetchers[name]

    override = os.environ.get("REDACTION_KEY")
    key = override.encode("utf-8") if override else hashlib.sha256(cli.secret_bytes()).digest()

    def produce():
        discovered, errors = discovery.get() if discovery else ([], [])
        errors = list(errors)  # the cache keeps its own list
        usable = []
        for b in discovered:  # hosted reads ONTAP itself: it needs the endpoint and the read-only secret
            if b.get("ontapHost") and b.get("secretArn"):
                usable.append(b)
            else:
                errors.append(f"discovery: {b['name']} lacks the ontap-host or status-secret-arn tag, skipped")
        backends = backends_mod.resolve_backends(cfg, usable)
        backends[0] = dict(backends[0], primary=True)
        status = collector.collect(cli_for, cfg, backends, readiness_for=readiness_for)
        status["errors"] = errors + status["errors"]
        return status

    ttl = float(os.environ.get("STATUS_CACHE_SECONDS", "30"))
    web_dir = os.environ.get("STATUS_WEB_DIR") or os.path.join(HERE, "web")
    return make_handler(produce, key, web_dir, ttl=ttl)


def lambda_handler(event, context):
    global _HANDLER
    with _LOCK:
        if _HANDLER is None:
            try:
                _HANDLER = _build_from_env()
            except Exception as exc:  # noqa: BLE001 - not cached, so the next request retries
                log.error("handler init failed: %s", type(exc).__name__)
                return _response(502, _ERROR_BODY)
        handler = _HANDLER
    return handler(event, context)
