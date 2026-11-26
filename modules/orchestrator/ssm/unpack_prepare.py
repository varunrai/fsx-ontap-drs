import json


def handler(events, context):
    """Split Prepare's Lambda response into step outputs (#163).

    aws:invokeLambdaFunction returns the response as one string and cannot select fields from it. This step parses it
    and also builds Finalize's payload with json.dumps, so no Lambda value is pasted into JSON by text substitution.
    """
    try:
        body = json.loads(events["payload"])
    except (KeyError, TypeError, ValueError):
        raise Exception("Prepare returned no JSON: %s" % str(events.get("payload"))[:500])
    if not isinstance(body, dict) or not body.get("mode"):
        raise Exception("Prepare returned no mode: %s" % str(events.get("payload"))[:500])
    print(json.dumps({k: v for k, v in body.items() if k != "planB64"})[:4000])
    mode, hostname = str(body["mode"]), str(body.get("hostname") or "")
    finalize = {"action": "finalize", "instanceId": events["instanceId"], "mode": mode, "hostname": hostname,
                "status": "Success"}
    return {"mode": mode, "hostname": hostname, "planB64": str(body.get("planB64") or ""),
            "finalizePayload": json.dumps(finalize)}
