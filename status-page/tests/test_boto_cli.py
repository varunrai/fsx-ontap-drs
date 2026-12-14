"""Unit tests for the boto3 adapter (stdlib unittest; no boto3, no AWS access).

Run: python3 -m unittest discover -s status-page/tests
"""

import datetime as dt
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import aws_boto  # noqa: E402


class FakePaginator:
    def __init__(self, client, op):
        self.client, self.op = client, op

    def paginate(self, **kwargs):
        self.client.calls.append((self.op, kwargs, "paginate"))
        return iter(self.client.pages[self.op])


class FakeClient:
    def __init__(self, pages=None, responses=None):
        self.pages, self.responses, self.calls = pages or {}, responses or {}, []

    def get_paginator(self, op):
        return FakePaginator(self, op)

    def __getattr__(self, op):
        if op.startswith("_"):
            raise AttributeError(op)

        def call(**kwargs):
            self.calls.append((op, kwargs, "call"))
            return self.responses[op]
        return call


class FakeSession:
    def __init__(self, **clients):
        self.clients, self.created = clients, []

    def client(self, name):
        self.created.append(name)
        return self.clients[name]


def cli_for(session, **kw):
    return aws_boto.BotoCli("ap-southeast-1", session=session, **kw)


class BotoCliTest(unittest.TestCase):
    def test_readiness_ops(self):
        drs = FakeClient(pages={"list_launch_actions": [{"items": [{"name": "a"}]}, {"items": [{"name": "b"}]}]},
                         responses={"get_launch_configuration": {"postLaunchEnabled": True},
                                    "get_replication_configuration": {"autoReplicateNewDisks": False}})
        ec2 = FakeClient(responses={"describe_launch_template_versions": {"LaunchTemplateVersions": [{"VersionNumber": 2}]}})
        cli = cli_for(FakeSession(drs=drs, ec2=ec2))
        self.assertEqual(cli.call("drs", "get-launch-configuration", "--source-server-id", "s-1"), {"postLaunchEnabled": True})
        self.assertEqual(cli.call("drs", "list-launch-actions", "--resource-id", "s-1")["items"], [{"name": "a"}, {"name": "b"}])
        cli.call("ec2", "describe-launch-template-versions", "--launch-template-id", "lt-1", "--versions", "$Default")
        self.assertEqual(drs.calls[0], ("get_launch_configuration", {"sourceServerID": "s-1"}, "call"))
        self.assertEqual(drs.calls[1], ("list_launch_actions", {"resourceId": "s-1"}, "paginate"))
        self.assertEqual(ec2.calls[0], ("describe_launch_template_versions",
                                        {"LaunchTemplateId": "lt-1", "Versions": ["$Default"]}, "call"))
        self.assertEqual(cli.call("drs", "get-replication-configuration", "--source-server-id", "s-1"), {"autoReplicateNewDisks": False})
        self.assertEqual(drs.calls[-1], ("get_replication_configuration", {"sourceServerID": "s-1"}, "call"))
        with self.assertRaises(RuntimeError):
            cli.call("drs", "get-launch-configuration", "--resource-id", "s-1")

    def test_tagging_get_resources(self):
        tag = FakeClient(pages={"get_resources": [{"ResourceTagMappingList": [{"ResourceARN": "a"}]},
                                                  {"ResourceTagMappingList": [{"ResourceARN": "b"}]}]})
        cli = cli_for(FakeSession(resourcegroupstaggingapi=tag))
        out = cli.call("resourcegroupstaggingapi", "get-resources", "--tag-filters", '[{"Key": "k"}]',
                       "--resource-type-filters", "lambda:function")
        self.assertEqual(len(out["ResourceTagMappingList"]), 2)
        self.assertEqual(tag.calls[0], ("get_resources", {"TagFilters": [{"Key": "k"}],
                                                          "ResourceTypeFilters": ["lambda:function"]}, "paginate"))
        with self.assertRaises(RuntimeError):
            cli.call("resourcegroupstaggingapi", "get-resources", "--tags-per-page", "5")

    def test_get_parameters_by_path_merges_pages(self):
        ssm = FakeClient(pages={"get_parameters_by_path": [
            {"Parameters": [{"Name": "/p/host/a"}], "ResponseMetadata": {"x": 1}},
            {"Parameters": [{"Name": "/p/host/b"}], "ResponseMetadata": {"x": 2}}]})
        out = cli_for(FakeSession(ssm=ssm)).call("ssm", "get-parameters-by-path", "--path", "/p/host", "--recursive")
        self.assertEqual([p["Name"] for p in out["Parameters"]], ["/p/host/a", "/p/host/b"])
        self.assertNotIn("ResponseMetadata", out)
        self.assertEqual(ssm.calls[0][1], {"Path": "/p/host", "Recursive": True})

    def test_describe_jobs_passes_filters_as_dict(self):
        drs = FakeClient(pages={"describe_jobs": [{"items": [{"jobID": "j1"}]}, {"items": [{"jobID": "j2"}]}]})
        out = cli_for(FakeSession(drs=drs)).call(
            "drs", "describe-jobs", "--filters", json.dumps({"fromDate": "2025-01-09T00:00:00Z"}))
        self.assertEqual([j["jobID"] for j in out["items"]], ["j1", "j2"])
        self.assertEqual(drs.calls[0][1], {"filters": {"fromDate": "2025-01-09T00:00:00Z"}})

    def test_drs_describe_without_args(self):
        drs = FakeClient(pages={"describe_source_servers": [{"items": [{"sourceServerID": "s-1"}]}],
                                "describe_recovery_instances": [{"items": [{"ec2InstanceID": "i-1"}]}]})
        cli = cli_for(FakeSession(drs=drs))
        self.assertEqual(cli.call("drs", "describe-source-servers")["items"][0]["sourceServerID"], "s-1")
        self.assertEqual(cli.call("drs", "describe-recovery-instances")["items"][0]["ec2InstanceID"], "i-1")
        self.assertEqual([c[1] for c in drs.calls], [{}, {}])

    def test_datetimes_serialised_to_iso_strings(self):
        when = dt.datetime(2025, 1, 10, 12, 0, tzinfo=dt.timezone.utc)
        ssm = FakeClient(responses={"get_automation_execution": {
            "AutomationExecution": {"AutomationExecutionId": "e1", "ExecutionStartTime": when}}})
        out = cli_for(FakeSession(ssm=ssm)).call("ssm", "get-automation-execution",
                                                 "--automation-execution-id", "e1")
        self.assertEqual(out["AutomationExecution"]["ExecutionStartTime"], when.isoformat())
        self.assertEqual(ssm.calls[0][1], {"AutomationExecutionId": "e1"})

    def test_describe_subnets_accepts_multiple_ids(self):
        ec2 = FakeClient(pages={"describe_subnets": [{"Subnets": [{"SubnetId": "subnet-1"}]},
                                                     {"Subnets": [{"SubnetId": "subnet-2"}]}]})
        out = cli_for(FakeSession(ec2=ec2)).call("ec2", "describe-subnets", "--subnet-ids", "subnet-1", "subnet-2")
        self.assertEqual(ec2.calls[0][1], {"SubnetIds": ["subnet-1", "subnet-2"]})
        self.assertEqual(len(out["Subnets"]), 2)

    def test_ec2_filters_and_instances_merge(self):
        ec2 = FakeClient(pages={"describe_instances": [{"Reservations": [{"Instances": [{"InstanceId": "i-1"}]}]},
                                                       {"Reservations": [{"Instances": [{"InstanceId": "i-2"}]}]}],
                                "describe_volumes": [{"Volumes": [{"VolumeId": "vol-1"}]}]})
        cli = cli_for(FakeSession(ec2=ec2))
        flt = json.dumps([{"Name": "instance-id", "Values": ["i-1", "i-2"]}])
        self.assertEqual(len(cli.call("ec2", "describe-instances", "--filters", flt)["Reservations"]), 2)
        cli.call("ec2", "describe-volumes", "--filters", flt)
        self.assertEqual(ec2.calls[0][1], {"Filters": [{"Name": "instance-id", "Values": ["i-1", "i-2"]}]})

    def test_fsx_describe_file_systems(self):
        fsx = FakeClient(responses={"describe_file_systems": {"FileSystems": [{"FileSystemId": "fs-1"}]}})
        out = cli_for(FakeSession(fsx=fsx)).call("fsx", "describe-file-systems", "--file-system-ids", "fs-1")
        self.assertEqual(out["FileSystems"][0]["FileSystemId"], "fs-1")
        self.assertEqual(fsx.calls[0][1], {"FileSystemIds": ["fs-1"]})

    def test_ssm_describe_automation_executions(self):
        ssm = FakeClient(pages={"describe_automation_executions": [
            {"AutomationExecutionMetadataList": [{"AutomationExecutionId": "e1"}]},
            {"AutomationExecutionMetadataList": [{"AutomationExecutionId": "e2"}]}]})
        flt = [{"Key": "DocumentNamePrefix", "Values": ["doc"]}]
        out = cli_for(FakeSession(ssm=ssm)).call("ssm", "describe-automation-executions", "--filters", json.dumps(flt))
        self.assertEqual(len(out["AutomationExecutionMetadataList"]), 2)
        self.assertEqual(ssm.calls[0][1], {"Filters": flt})

    def test_cloudwatch_get_metric_data(self):
        cw = FakeClient(pages={"get_metric_data": [
            {"MetricDataResults": [{"Id": "used", "Values": [1.0], "Timestamps": [dt.datetime(2025, 1, 1)]}]},
            {"MetricDataResults": [{"Id": "used", "Values": [2.0], "Timestamps": []}]}]})
        queries = [{"Id": "used", "ReturnData": True}]
        out = cli_for(FakeSession(cloudwatch=cw)).call(
            "cloudwatch", "get-metric-data", "--metric-data-queries", json.dumps(queries),
            "--start-time", "2025-01-10T10:00:00+00:00", "--end-time", "2025-01-10T12:00:00+00:00",
            "--scan-by", "TimestampAscending")
        self.assertEqual(out["MetricDataResults"], [{"Id": "used", "Values": [1.0, 2.0],
                                                     "Timestamps": ["2025-01-01T00:00:00"]}])
        kwargs = cw.calls[0][1]
        self.assertEqual(kwargs["MetricDataQueries"], queries)
        self.assertEqual(kwargs["StartTime"], dt.datetime(2025, 1, 10, 10, tzinfo=dt.timezone.utc))
        self.assertEqual(kwargs["EndTime"], dt.datetime(2025, 1, 10, 12, tzinfo=dt.timezone.utc))
        self.assertEqual(kwargs["ScanBy"], "TimestampAscending")

    def test_unsupported_op_raises(self):
        with self.assertRaisesRegex(RuntimeError, r"aws ssm delete-parameter: unsupported"):
            cli_for(FakeSession()).call("ssm", "delete-parameter", "--name", "x")

    def test_unknown_flag_raises(self):
        with self.assertRaisesRegex(RuntimeError, "ssm get-automation-execution"):
            cli_for(FakeSession(ssm=FakeClient())).call("ssm", "get-automation-execution", "--bogus", "x")

    def test_clients_created_once_per_service(self):
        ec2 = FakeClient(pages={"describe_subnets": [{"Subnets": []}]})
        sess = FakeSession(ec2=ec2)
        cli = cli_for(sess)
        cli.call("ec2", "describe-subnets", "--subnet-ids", "subnet-1")
        cli.call("ec2", "describe-subnets", "--subnet-ids", "subnet-1")
        self.assertEqual(sess.created, ["ec2"])


class FakeOntap:
    def __init__(self, fail=None):
        self.fail, self.gets = fail, []

    def get(self, path, **params):
        self.gets.append((path, params))
        if self.fail:
            raise self.fail
        return {"records": [{"path": path, **params}]}


class OntapGetTest(unittest.TestCase):
    def test_ontap_get_returns_one_result_per_request(self):
        fake, built = FakeOntap(), []
        cli = cli_for(FakeSession(), ontap_factory=lambda: built.append(1) or fake)
        reqs = [{"path": "/storage/volumes", "params": {"svm.name": "svm1"}},
                {"path": "/storage/luns", "params": {"max_records": 1000}}]
        out = cli.ontap_get(reqs)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["records"][0]["path"], "/storage/volumes")
        self.assertIn(("/storage/luns", {"max_records": 1000}), fake.gets)
        self.assertEqual(len(built), 2)  # one client per worker

    def test_many_reads_run_in_parallel_and_keep_their_order(self):  # #328
        built = []
        cli = cli_for(FakeSession(), ontap_factory=lambda: built.append(FakeOntap()) or built[-1])
        reqs = [{"path": f"/storage/volumes/{i}/snapshots", "params": {}} for i in range(7)]
        out = cli.ontap_get(reqs)
        self.assertEqual([o["records"][0]["path"] for o in out], [r["path"] for r in reqs])
        self.assertEqual(len(built), cli.ONTAP_CONCURRENCY)
        self.assertEqual(sorted(len(c.gets) for c in built), [1, 2, 2, 2])
        cli = cli_for(FakeSession(), ontap_factory=lambda: FakeOntap(fail=ValueError("HTTP 500")))
        with self.assertRaisesRegex(ValueError, "HTTP 500"):
            cli.ontap_get(reqs)

    def test_ontap_unreachable_surfaces_error(self):
        class OntapError(Exception):
            pass
        cli = cli_for(FakeSession(), ontap_factory=lambda: FakeOntap(fail=OntapError("unreachable")))
        with self.assertRaisesRegex(OntapError, "unreachable"):
            cli.ontap_get([{"path": "/x", "params": {}}])

    def test_default_factory_uses_secret_and_env(self):
        sm = FakeClient(responses={"get_secret_value": {"SecretString": json.dumps(
            {"username": "fsxadmin", "password": "pw-fake"})}})
        seen = {}

        class StubClient:
            def __init__(self, host, username, password, verify_tls=False, timeout=30, connect_wait=150):
                seen.update(host=host, username=username, password=password, verify_tls=verify_tls,
                            timeout=timeout, connect_wait=connect_wait)

        fake_mod = mock.Mock(OntapClient=StubClient)
        env = {"STATUS_ONTAP_SECRET_ARN": "arn:fake:secret", "ONTAP_HOST": "ontap.example.invalid",
               "ONTAP_VERIFY_TLS": "false"}
        with mock.patch.dict(os.environ, env), mock.patch.dict(sys.modules, {"ontap": fake_mod}):
            cli = cli_for(FakeSession(secretsmanager=sm), ontap_connect_wait=7, ontap_timeout=4)
            self.assertIsInstance(cli._default_ontap_factory(), StubClient)
            cli.secret_bytes()
        self.assertEqual(seen, {"host": "ontap.example.invalid", "username": "fsxadmin", "password": "pw-fake",
                                "verify_tls": False, "timeout": 4, "connect_wait": 7})
        self.assertEqual(len(sm.calls), 1)  # factory and secret_bytes share one fetch
        self.assertEqual(sm.calls[0][1], {"SecretId": "arn:fake:secret"})


    def test_default_factory_bounds_ontap_wait_below_lambda_timeout(self):
        sm = FakeClient(responses={"get_secret_value": {"SecretString": json.dumps(
            {"username": "u", "password": "p"})}})
        seen = {}

        class StubClient:
            def __init__(self, host, username, password, **kw):
                seen.update(kw)

        env = {"STATUS_ONTAP_SECRET_ARN": "arn:fake:secret", "ONTAP_HOST": "ontap.example.invalid"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.dict(sys.modules, {"ontap": mock.Mock(OntapClient=StubClient)}):
            cli_for(FakeSession(secretsmanager=sm))._default_ontap_factory()
        self.assertEqual((seen["timeout"], seen["connect_wait"]), (10, 20))
        # worst case: last attempt starts just before connect_wait runs out
        self.assertLess(seen["connect_wait"] + seen["timeout"], 60)

    def test_ontap_failure_leaves_other_sources_intact_in_fetch_raw(self):
        import collector

        class Down(Exception):
            pass

        def empty(op, key):
            return FakeClient(pages={op: [{key: []}]})
        session = FakeSession(
            ssm=FakeClient(pages={"get_parameters_by_path": [{"Parameters": []}],
                                  "describe_automation_executions": [{"AutomationExecutionMetadataList": []}]}),
            drs=FakeClient(pages={"describe_source_servers": [{"items": [{"sourceServerID": "s-fake"}]}],
                                  "describe_recovery_instances": [{"items": []}],
                                  "describe_jobs": [{"items": []}],
                                  "list_launch_actions": [{"items": []}]},
                           responses={"get_launch_configuration": {"postLaunchEnabled": True},
                                      "get_replication_configuration": {"autoReplicateNewDisks": False}}),
            fsx=FakeClient(responses={"describe_file_systems": {"FileSystems": [{"FileSystemId": "fs-fake"}]}}),
            cloudwatch=empty("get_metric_data", "MetricDataResults"),
            ec2=FakeClient(pages={"describe_instances": [{"Reservations": []}],
                                  "describe_volumes": [{"Volumes": []}],
                                  "describe_subnets": [{"Subnets": []}]}))
        cli = cli_for(session, ontap_factory=lambda: FakeOntap(fail=Down("timed out")))
        cfg = {"region": "ap-southeast-1", "fsxId": "fs-fake", "svm": "svm1", "paramPrefix": "/p",
               "automationDoc": "doc", "securityGroups": {}}
        raw = collector.fetch_raw(cli, cfg, dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc))
        self.assertEqual(len(raw["errors"]), 1)
        self.assertTrue(raw["errors"][0].startswith("ontap: "))
        self.assertIn("timed out", raw["errors"][0])
        self.assertEqual(raw["sourceServers"][0]["sourceServerID"], "s-fake")
        self.assertEqual(raw["fileSystem"]["FileSystemId"], "fs-fake")


class BotoConfigTest(unittest.TestCase):
    def test_own_session_clients_get_timeouts_and_retries(self):
        created = []

        class Cfg:
            def __init__(self, **kw):
                self.kw = kw

        class Sess:
            def __init__(self, region_name=None):
                self.region = region_name

            def client(self, name, **kw):
                created.append((name, kw))
                return FakeClient()

        boto3 = mock.Mock()
        boto3.session.Session = Sess
        botocore_config = mock.Mock(Config=Cfg)
        mods = {"boto3": boto3, "botocore": mock.Mock(config=botocore_config), "botocore.config": botocore_config}
        with mock.patch.dict(sys.modules, mods):
            aws_boto.BotoCli("ap-southeast-1")._client("ssm")
        (name, kw), = created
        self.assertEqual(name, "ssm")
        self.assertEqual(kw["config"].kw, {"connect_timeout": 5, "read_timeout": 15,
                                           "retries": {"max_attempts": 3, "mode": "standard"}})

    def test_injected_session_gets_no_config(self):
        class Sess:
            def client(self, name, **kw):
                self.kw = kw
                return FakeClient()
        sess = Sess()
        cli_for(sess)._client("ssm")
        self.assertEqual(sess.kw, {})


class SecretBytesTest(unittest.TestCase):
    def test_secret_bytes_cached(self):
        sm = FakeClient(responses={"get_secret_value": {"SecretString": "{\"username\": \"u\", \"password\": \"p\"}"}})
        with mock.patch.dict(os.environ, {"STATUS_ONTAP_SECRET_ARN": "arn:fake:secret"}):
            cli = cli_for(FakeSession(secretsmanager=sm))
            first, second = cli.secret_bytes(), cli.secret_bytes()
        self.assertEqual(first, b"{\"username\": \"u\", \"password\": \"p\"}")
        self.assertEqual(first, second)
        self.assertEqual(len(sm.calls), 1)


class ForBackendTest(unittest.TestCase):
    def test_child_shares_clients_and_has_own_ontap_host_and_secret(self):
        ssm = FakeClient(responses={"get_automation_execution": {"x": 1}})
        sm = FakeClient(responses={"get_secret_value": {"SecretString": "{}"}})
        session = FakeSession(ssm=ssm, secretsmanager=sm)
        hosts = []
        parent = aws_boto.BotoCli("r", session=session, ontap_factory_for=lambda h: hosts.append(h) or FakeOntap())
        child = parent.for_backend("10.0.0.9", "arn:fake-b")
        child.call("ssm", "get-automation-execution", "--automation-execution-id", "e")
        parent.call("ssm", "get-automation-execution", "--automation-execution-id", "e")
        self.assertEqual(session.created, ["ssm"])  # one client, shared
        self.assertEqual(child.secret_bytes(), b"{}")
        self.assertEqual(sm.calls[0][1], {"SecretId": "arn:fake-b"})
        self.assertEqual(child.secret_arn, "arn:fake-b")
        child._ontap_factory()
        self.assertEqual(hosts, ["10.0.0.9"])


if __name__ == "__main__":
    unittest.main()
