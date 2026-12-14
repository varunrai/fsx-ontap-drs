"""Thin boto3 adapter. Workflows depend on this interface so tests can inject a fake (tests/fakes.py)."""

import json
import time

from .logic import FailClosed

SNS_SUBJECT_MAX = 100  # SNS refuses a longer subject


class AwsAdapter:
    def __init__(self, session=None, sleep=time.sleep):
        if session is None:
            import boto3  # imported lazily so unit tests do not need boto3

            session = boto3.session.Session()
        self._sleep = sleep
        self.drs = session.client("drs")
        self.ec2 = session.client("ec2")
        self.ssm = session.client("ssm")
        self.sns = session.client("sns")
        self.secrets = session.client("secretsmanager")

    # ------------------------------------------------------------------ DRS
    def recovery_instance(self, instance_id, attempts=4, delay=15):
        """The DRS recovery instance record, or None when DRS does not know the instance.

        Post-launch actions can start just before DRS has registered the instance, so a miss is retried briefly.
        """
        for attempt in range(attempts):
            items = self.drs.describe_recovery_instances(
                filters={"recoveryInstanceIDs": [instance_id]}
            ).get("items", [])
            if items:
                return items[0]
            if attempt < attempts - 1:  # no point waiting after the last look
                self._sleep(delay)
        return None

    def job(self, job_id):
        """The DRS job record, or None (also for an empty job id)."""
        if not job_id:
            return None
        items = self.drs.describe_jobs(filters={"jobIDs": [job_id]}).get("items", [])
        return items[0] if items else None

    def source_server(self, source_server_id):
        """The DRS source server record, or None."""
        items = self.drs.describe_source_servers(
            filters={"sourceServerIDs": [source_server_id]}
        ).get("items", [])
        return items[0] if items else None

    # ------------------------------------------------------------------ EC2
    def instance(self, instance_id):
        """The EC2 instance description, or None when EC2 does not know the instance id."""
        try:
            response = self.ec2.describe_instances(InstanceIds=[instance_id])
        except Exception as e:  # botocore ClientError, duck-typed so botocore is not needed to import this module
            code = ((getattr(e, "response", None) or {}).get("Error") or {}).get("Code", "")
            if "InvalidInstanceID" in code:
                return None
            raise
        for reservation in response.get("Reservations", []):
            for instance in reservation.get("Instances", []):
                return instance  # one id asked for, so the first instance is the one
        return None

    def instance_state(self, instance_id):
        """The EC2 state name ("running", "stopped", ...), or "not-found"."""
        instance = self.instance(instance_id)
        return instance["State"]["Name"] if instance else "not-found"

    def instance_private_ips(self, instance_id):
        """Every private IP address on every network interface of the instance ([] when it is not found)."""
        instance = self.instance(instance_id) or {}
        ips = []
        for interface in instance.get("NetworkInterfaces", []):
            ips += [address["PrivateIpAddress"] for address in interface.get("PrivateIpAddresses", [])]
        return ips

    def stop_instance(self, instance_id, force=True):
        self.ec2.stop_instances(InstanceIds=[instance_id], Force=force)

    def set_security_groups(self, instance_id, group_ids, all_interfaces=False):
        """Replace the security groups of the instance's primary network interface (device index 0), or with
        all_interfaces of every one: containment closes them all, since the session checks count the IPs of all of
        them (#276); opening the network stays on the primary one."""
        instance = self.instance(instance_id)
        if not instance:
            raise FailClosed(f"cannot set security groups: {instance_id} not found")
        interfaces = instance.get("NetworkInterfaces", [])
        if all_interfaces:
            targets = [interface["NetworkInterfaceId"] for interface in interfaces
                       if interface.get("NetworkInterfaceId")]
            if not targets:
                raise FailClosed(f"cannot set security groups: {instance_id} has no network interface")
        else:
            primary = next((interface["NetworkInterfaceId"] for interface in interfaces
                            if interface.get("Attachment", {}).get("DeviceIndex") == 0), None)
            if not primary:
                raise FailClosed(f"cannot set security groups: {instance_id} has no primary network interface")
            targets = [primary]
        for interface in targets:
            self.ec2.modify_network_interface_attribute(NetworkInterfaceId=interface, Groups=list(group_ids))

    def tag_instance(self, instance_id, tags):
        self.ec2.create_tags(
            Resources=[instance_id], Tags=[{"Key": k, "Value": str(v)} for k, v in tags.items()]
        )

    # ------------------------------------------------------------------ SSM
    def get_json_param(self, name):
        """The parameter's value parsed as JSON, or None when the parameter does not exist."""
        try:
            value = self.ssm.get_parameter(Name=name)["Parameter"]["Value"]
        except self.ssm.exceptions.ParameterNotFound:
            return None
        return json.loads(value)

    def put_param(self, name, value):
        # Intelligent-Tiering: host records can exceed the 4 KB Standard limit.
        self.ssm.put_parameter(Name=name, Value=value, Type="String", Overwrite=True, Tier="Intelligent-Tiering")

    def list_params(self, path):
        """{name: value} of every parameter directly under path (one level), all pages."""
        params, token = {}, None
        while True:
            kwargs = {"Path": path, "Recursive": False, **({"NextToken": token} if token else {})}
            page = self.ssm.get_parameters_by_path(**kwargs)
            params.update({p["Name"]: p["Value"] for p in page.get("Parameters", [])})
            token = page.get("NextToken")
            if not token:
                return params

    def automation_started_by(self, execution_id):
        """#316: the ARN of the identity that started the Automation execution (its ExecutedBy)."""
        response = self.ssm.get_automation_execution(AutomationExecutionId=execution_id)
        return (response.get("AutomationExecution") or {}).get("ExecutedBy") or ""

    def start_automation(self, document, parameters, client_token=None):
        """Start an SSM Automation; returns its execution id. With client_token (a UUID) SSM starts it at most once:
        a repeat with the same token and parameters returns the first execution's id."""
        kwargs = {"DocumentName": document, "Parameters": parameters}
        if client_token:
            kwargs["ClientToken"] = client_token
        response = self.ssm.start_automation_execution(**kwargs)
        return response["AutomationExecutionId"]

    def delete_param(self, name):
        """Delete the parameter; False when it did not exist."""
        try:
            self.ssm.delete_parameter(Name=name)
            return True
        except self.ssm.exceptions.ParameterNotFound:
            return False

    # ------------------------------------------------------------ secrets/sns
    def secret_json(self, arn):
        return json.loads(self.secrets.get_secret_value(SecretId=arn)["SecretString"])

    def notify(self, topic_arn, subject, message):
        """Publish to SNS (nothing without a topic). The subject is cut to SNS_SUBJECT_MAX characters."""
        if topic_arn:
            self.sns.publish(TopicArn=topic_arn, Subject=subject[:SNS_SUBJECT_MAX], Message=message)
