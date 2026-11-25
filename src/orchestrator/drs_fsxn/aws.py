"""Thin boto3 adapter. Workflows depend on this interface so tests can inject a fake."""

import json
import time


class AwsAdapter:
    def __init__(self, session=None):
        import boto3  # imported lazily so unit tests do not need boto3

        s = session or boto3.session.Session()
        self.drs = s.client("drs")
        self.ec2 = s.client("ec2")
        self.ssm = s.client("ssm")
        self.sns = s.client("sns")
        self.secrets = s.client("secretsmanager")

    # ------------------------------------------------------------------ DRS
    def recovery_instance(self, instance_id, attempts=4, delay=15):
        """Post-launch actions start after DRS registered the instance; retry briefly for eventual consistency."""
        for _ in range(attempts):
            items = self.drs.describe_recovery_instances(
                filters={"recoveryInstanceIDs": [instance_id]}
            ).get("items", [])
            if items:
                return items[0]
            time.sleep(delay)
        return None

    def job(self, job_id):
        if not job_id:
            return None
        items = self.drs.describe_jobs(filters={"jobIDs": [job_id]}).get("items", [])
        return items[0] if items else None

    def source_server(self, source_server_id):
        items = self.drs.describe_source_servers(
            filters={"sourceServerIDs": [source_server_id]}
        ).get("items", [])
        return items[0] if items else None

    # ------------------------------------------------------------------ EC2
    def instance(self, instance_id):
        from botocore.exceptions import ClientError

        try:
            r = self.ec2.describe_instances(InstanceIds=[instance_id])
        except ClientError as e:
            if "InvalidInstanceID" in e.response["Error"]["Code"]:
                return None
            raise
        for res in r.get("Reservations", []):
            for inst in res.get("Instances", []):
                return inst
        return None

    def instance_state(self, instance_id):
        inst = self.instance(instance_id)
        return inst["State"]["Name"] if inst else "not-found"

    def instance_private_ips(self, instance_id):
        inst = self.instance(instance_id) or {}
        ips = []
        for eni in inst.get("NetworkInterfaces", []):
            ips += [p["PrivateIpAddress"] for p in eni.get("PrivateIpAddresses", [])]
        return ips

    def stop_instance(self, instance_id, force=True):
        self.ec2.stop_instances(InstanceIds=[instance_id], Force=force)

    def set_security_groups(self, instance_id, group_ids):
        inst = self.instance(instance_id)
        eni = next(n["NetworkInterfaceId"] for n in inst["NetworkInterfaces"]
                   if n.get("Attachment", {}).get("DeviceIndex") == 0)
        self.ec2.modify_network_interface_attribute(NetworkInterfaceId=eni, Groups=list(group_ids))

    def tag_instance(self, instance_id, tags):
        self.ec2.create_tags(
            Resources=[instance_id], Tags=[{"Key": k, "Value": str(v)} for k, v in tags.items()]
        )

    # ------------------------------------------------------------------ SSM
    def get_json_param(self, name):
        try:
            v = self.ssm.get_parameter(Name=name)["Parameter"]["Value"]
        except self.ssm.exceptions.ParameterNotFound:
            return None
        return json.loads(v)

    def put_param(self, name, value):
        # Intelligent-Tiering: host records can exceed the 4 KB Standard limit.
        self.ssm.put_parameter(Name=name, Value=value, Type="String", Overwrite=True, Tier="Intelligent-Tiering")

    def start_automation(self, document, parameters):
        return self.ssm.start_automation_execution(DocumentName=document, Parameters=parameters)["AutomationExecutionId"]

    def delete_param(self, name):
        try:
            self.ssm.delete_parameter(Name=name)
            return True
        except self.ssm.exceptions.ParameterNotFound:
            return False

    # ------------------------------------------------------------ secrets/sns
    def secret_json(self, arn):
        return json.loads(self.secrets.get_secret_value(SecretId=arn)["SecretString"])

    def notify(self, topic_arn, subject, message):
        if topic_arn:
            self.sns.publish(TopicArn=topic_arn, Subject=subject[:100], Message=message)
