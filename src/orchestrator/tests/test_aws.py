import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from drs_fsxn.aws import AwsAdapter  # noqa: E402
from drs_fsxn.logic import FailClosed  # noqa: E402

IID = "i-0bbbbbbbbbbbbbbbb"


class FakeDrs:
    def __init__(self, items=()):
        self.items, self.calls = list(items), 0

    def describe_recovery_instances(self, filters):
        self.calls += 1
        return {"items": self.items}


class FakeEc2:
    def __init__(self, instance):
        self.instance, self.modified = instance, []

    def describe_instances(self, InstanceIds):
        return {"Reservations": [{"Instances": [self.instance]}] if self.instance else []}

    def modify_network_interface_attribute(self, **kwargs):
        self.modified.append(kwargs)


class FakeSession:
    def __init__(self, drs=None, ec2=None):
        self.clients = {"drs": drs or FakeDrs(), "ec2": ec2 or FakeEc2(None)}

    def client(self, name):
        return self.clients.get(name)


def adapter(drs=None, ec2=None):
    sleeps = []
    return AwsAdapter(FakeSession(drs, ec2), sleep=sleeps.append), sleeps


class FakeSsm:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get_parameters_by_path(self, **kwargs):
        self.calls.append(kwargs)
        return self.pages[kwargs.get("NextToken", 0)]


class ListParamsTests(unittest.TestCase):
    def test_reads_every_page_under_the_path(self):
        ssm = FakeSsm({0: {"Parameters": [{"Name": "/p/host/A", "Value": "1"}], "NextToken": 1},
                       1: {"Parameters": [{"Name": "/p/host/B", "Value": "2"}]}})
        aws, _ = adapter()
        aws.ssm = ssm
        self.assertEqual(aws.list_params("/p/host"), {"/p/host/A": "1", "/p/host/B": "2"})
        self.assertEqual(ssm.calls[0]["Path"], "/p/host")
        self.assertFalse(ssm.calls[0]["Recursive"])


class AutomationStarterTests(unittest.TestCase):  # #316
    def test_reads_executed_by(self):
        class Ssm:
            def get_automation_execution(self, AutomationExecutionId):
                return {"AutomationExecution": {"AutomationExecutionId": AutomationExecutionId,
                                                "ExecutedBy": "arn:aws:sts::123456789012:assumed-role/r/i-0123456789abcdef0"}}
        aws, _ = adapter()
        aws.ssm = Ssm()
        self.assertEqual(aws.automation_started_by("e-1"), "arn:aws:sts::123456789012:assumed-role/r/i-0123456789abcdef0")

    def test_start_passes_the_client_token_only_when_given(self):
        calls = []

        class Ssm:
            def start_automation_execution(self, **kwargs):
                calls.append(kwargs)
                return {"AutomationExecutionId": "e-1"}
        aws, _ = adapter()
        aws.ssm = Ssm()
        token = "6f1c2a40-1111-5222-8333-123456789abc"
        self.assertEqual(aws.start_automation("doc", {"InstanceId": ["i-0123456789abcdef0"]}, client_token=token), "e-1")
        aws.start_automation("doc", {"InstanceId": ["i-0123456789abcdef0"]})
        self.assertEqual(calls[0]["ClientToken"], token)
        self.assertNotIn("ClientToken", calls[1])


class RecoveryInstanceTests(unittest.TestCase):
    def test_not_found_waits_between_attempts_but_not_after_the_last(self):
        drs = FakeDrs()
        aws, sleeps = adapter(drs)
        self.assertIsNone(aws.recovery_instance(IID, attempts=4, delay=15))
        self.assertEqual(drs.calls, 4)
        self.assertEqual(sleeps, [15, 15, 15])

    def test_found_at_once_does_not_sleep(self):
        aws, sleeps = adapter(FakeDrs([{"recoveryInstanceID": IID}]))
        self.assertEqual(aws.recovery_instance(IID)["recoveryInstanceID"], IID)
        self.assertEqual(sleeps, [])


class SetSecurityGroupsTests(unittest.TestCase):
    def test_sets_groups_on_the_primary_interface(self):
        ec2 = FakeEc2({"NetworkInterfaces": [
            {"NetworkInterfaceId": "eni-1", "Attachment": {"DeviceIndex": 1}},
            {"NetworkInterfaceId": "eni-0", "Attachment": {"DeviceIndex": 0}}]})
        adapter(ec2=ec2)[0].set_security_groups(IID, ["sg-a"])
        self.assertEqual(ec2.modified, [{"NetworkInterfaceId": "eni-0", "Groups": ["sg-a"]}])

    def test_containment_closes_every_network_interface(self):  # #276
        ec2 = FakeEc2({"NetworkInterfaces": [
            {"NetworkInterfaceId": "eni-1", "Attachment": {"DeviceIndex": 1}},
            {"NetworkInterfaceId": "eni-0", "Attachment": {"DeviceIndex": 0}}]})
        adapter(ec2=ec2)[0].set_security_groups(IID, ["sg-iso"], all_interfaces=True)
        self.assertEqual(ec2.modified, [{"NetworkInterfaceId": "eni-1", "Groups": ["sg-iso"]},
                                        {"NetworkInterfaceId": "eni-0", "Groups": ["sg-iso"]}])
        with self.assertRaisesRegex(FailClosed, "no network interface"):
            adapter(ec2=FakeEc2({"NetworkInterfaces": []}))[0].set_security_groups(IID, ["sg-iso"], all_interfaces=True)

    def test_missing_instance_fails_closed_with_a_reason(self):
        with self.assertRaisesRegex(FailClosed, "not found"):
            adapter(ec2=FakeEc2(None))[0].set_security_groups(IID, ["sg-a"])

    def test_no_primary_interface_fails_closed_with_a_reason(self):
        ec2 = FakeEc2({"NetworkInterfaces": [{"NetworkInterfaceId": "eni-1", "Attachment": {"DeviceIndex": 1}}]})
        with self.assertRaisesRegex(FailClosed, "no primary network interface"):
            adapter(ec2=ec2)[0].set_security_groups(IID, ["sg-a"])
        self.assertEqual(ec2.modified, [])


if __name__ == "__main__":
    unittest.main()
