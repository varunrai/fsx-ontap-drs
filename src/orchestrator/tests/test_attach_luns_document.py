"""#163: the AttachLuns Automation calls the Lambda with aws:invokeLambdaFunction and unpacks Prepare's response."""
import importlib.util
import json
import os
import re
import sys
import unittest

SSM = os.path.join(os.path.dirname(__file__), "..", "..", "..", "modules", "orchestrator", "ssm")
TEMPLATE = open(os.path.join(SSM, "attach-luns.automation.yaml.tftpl")).read()

_spec = importlib.util.spec_from_file_location("unpack_prepare", os.path.join(SSM, "unpack_prepare.py"))
unpack = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(unpack)

# Values a Payload may take from substitution: parameters with allowedPattern/allowedValues, the execution ID,
# and Unpack's json.dumps output. A Lambda value pasted into JSON as text could break it or inject keys.
SAFE_VARS = {"InstanceId", "ModeOverride", "AllowFenceStop", "SnapshotSelection", "automation:EXECUTION_ID",
             "Unpack.FinalizePayload"}


def steps():
    """(name, block) for each step of mainSteps."""
    body = TEMPLATE.split("mainSteps:", 1)[1]
    parts = re.split(r"\n  - name: ", "\n" + body)
    return [(p.split("\n", 1)[0].strip(), p) for p in parts[1:]]


class TemplateTests(unittest.TestCase):
    def test_snapshot_selection_accepts_every_selection(self):
        """review #184: a per-run lastVerifiedGood re-test must not be rejected by SSM."""
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        from drs_fsxn import logic
        block = TEMPLATE.split("SnapshotSelection:", 1)[1].split("\n  ", 1)[0] + TEMPLATE.split("SnapshotSelection:", 1)[1]
        allowed = re.search(r"allowedValues: \[([^\]]*)\]", block).group(1)
        self.assertEqual({v.strip() for v in allowed.split(",")}, {"default", *logic.SELECTIONS})

    def test_guest_identity_runs_again_after_a_post_convert_restart(self):
        """#244: an OPTIMAL launch's post-convert restart can cut GuestIdentity off; the step then runs once more
        (the phase is re-runnable) and still fails closed."""
        identity = dict(steps())["GuestIdentity"]
        self.assertRegex(identity, r"\n    maxAttempts: 2\n")
        self.assertIn("onFailure: step:NotifyFailure", identity)
        for n, b in steps():
            if n != "GuestIdentity":
                self.assertNotIn("maxAttempts", b, n)

    def test_lambda_steps_use_invoke_lambda_function(self):
        lam = {n for n, b in steps() if "aws:invokeLambdaFunction" in b}
        self.assertEqual(lam, {"Prepare", "OpenNetwork", "VerifySessions", "Finalize", "NotifyFailure"})
        for n, b in steps():
            if "aws:executeScript" in b:
                self.assertNotIn("FunctionName", b, n)
                self.assertNotIn("boto3", b, n)
        self.assertNotIn("invoker", TEMPLATE)

    def test_every_lambda_step_fails_closed(self):
        for n, b in steps():
            if n in ("NotifyFailure", "FailExecution"):
                continue
            if "aws:invokeLambdaFunction" in b or n == "Unpack":
                self.assertIn("onFailure: step:NotifyFailure", b, n)
        notify = dict(steps())["NotifyFailure"]
        self.assertIn("onFailure: step:FailExecution", notify)
        self.assertIn("nextStep: FailExecution", notify)

    def test_prepare_sends_its_execution_id(self):  # #316: the Lambda checks who started the run
        prepare = dict(steps())["Prepare"]
        self.assertIn('"executionId": "{{ automation:EXECUTION_ID }}"', prepare)

    def test_payloads_are_json_with_only_safe_substitutions(self):
        payloads = re.findall(r"^      Payload: '(.*)'$", TEMPLATE, re.M)
        self.assertEqual(len(payloads), 5)
        for p in payloads:
            used = set(re.findall(r"\{\{ ([^}]+) \}\}", p))
            self.assertTrue(used <= SAFE_VARS, (p, used - SAFE_VARS))
            if p.strip() == "{{ Unpack.FinalizePayload }}":
                continue
            doc = json.loads(re.sub(r"\{\{ [^}]+ \}\}", "x", p))
            self.assertIn("action", doc)
            self.assertEqual(doc["instanceId"], "x")

    def test_only_unpack_reads_prepare(self):
        self.assertEqual(re.findall(r"\{\{ Prepare\.(\w+) \}\}", TEMPLATE), ["Payload"])
        self.assertIn("payload: '{{ Prepare.Payload }}'", dict(steps())["Unpack"])
        for out in ("Mode", "PlanB64"):
            self.assertIn("{{ Unpack.%s }}" % out, TEMPLATE)

    def test_prepare_payload_passes_every_option(self):
        prepare = json.loads(re.sub(r"\{\{ ([^}]+) \}\}", r"\1", re.search(r"Payload: '(.*)'", dict(steps())["Prepare"]).group(1)))
        self.assertEqual(prepare, {"action": "prepare", "instanceId": "InstanceId", "modeOverride": "ModeOverride",
                                   "allowFenceStop": "AllowFenceStop", "snapshotSelection": "SnapshotSelection",
                                   "executionId": "automation:EXECUTION_ID"})  # #316


class UnpackTests(unittest.TestCase):
    def test_splits_prepare_response(self):
        body = {"mode": "drill", "reason": "job", "hostname": "APP01", "planB64": "eyJ9", "notes": ["a"]}
        out = unpack.handler({"payload": json.dumps(body), "instanceId": "i-0bbbbbbbbbbbbbbbb"}, None)
        self.assertEqual((out["mode"], out["hostname"], out["planB64"]), ("drill", "APP01", "eyJ9"))
        self.assertEqual(json.loads(out["finalizePayload"]), {"action": "finalize", "instanceId": "i-0bbbbbbbbbbbbbbbb",
                                                              "mode": "drill", "hostname": "APP01", "status": "Success"})

    def test_noop_has_empty_plan_and_host(self):
        out = unpack.handler({"payload": json.dumps({"mode": "noop", "reason": "x", "hostname": "", "planB64": ""}),
                              "instanceId": "i-0bbbbbbbbbbbbbbbb"}, None)
        self.assertEqual((out["mode"], out["hostname"], out["planB64"]), ("noop", "", ""))

    def test_finalize_payload_is_valid_json_for_any_hostname(self):
        out = unpack.handler({"payload": json.dumps({"mode": "recovery", "hostname": 'A"B\\C', "planB64": "x"}),
                              "instanceId": "i-0bbbbbbbbbbbbbbbb"}, None)
        self.assertEqual(json.loads(out["finalizePayload"])["hostname"], 'A"B\\C')

    def test_fails_without_json_or_mode(self):
        for payload in ("", "not json", "null", json.dumps({"hostname": "A"}), json.dumps(["drill"])):
            with self.assertRaises(Exception):
                unpack.handler({"payload": payload, "instanceId": "i-0bbbbbbbbbbbbbbbb"}, None)


if __name__ == "__main__":
    unittest.main()
