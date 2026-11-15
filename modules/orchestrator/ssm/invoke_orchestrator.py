import json

import boto3
from botocore.config import Config


def handler(events, context):
    """Invoke the orchestrator Lambda synchronously; raise on any function error."""
    lam = boto3.client("lambda", config=Config(read_timeout=590, retries={"max_attempts": 0}))
    payload = {k: v for k, v in events.items() if k != "fn"}
    r = lam.invoke(FunctionName=events["fn"], Payload=json.dumps(payload))
    body = json.loads(r["Payload"].read() or "null")
    if r.get("FunctionError"):
        raise Exception("orchestrator %s failed: %s" % (payload.get("action"), json.dumps(body)[:2000]))
    print(json.dumps({k: v for k, v in (body or {}).items() if k != "planB64"})[:4000])
    return body or {}
