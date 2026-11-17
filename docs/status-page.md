# Status page

A small, read-only status page for the drill-aware DRS and FSxN solution. It runs locally, or optionally as a
hosted Lambda with redacted data (see [Hosted status page](#hosted-status-page-optional-off-by-default)). It needs no
build step and no dependencies: a Python standard-library server plus a vanilla JavaScript, SVG and CSS page.
The full reference (schema, data sources, alert rules, IAM, pending items) is in
[status-page/README.md](../status-page/README.md).

## What it shows

- **Hosts**: DR state (protected, drill, failed over, failback), health, MPIO path count, replication lag, alerts.
- **A live architecture diagram**: both Availability Zones, the source, drill and recovery instances with
  their EBS boot disks, the security-group state (isolated, drill-iSCSI, production), the iSCSI paths per
  MPIO session (a down path is drawn red), the FSxN HA pair, production volumes and their drill FlexClones
  with QoS, DRS replication to the staging area, and a fenced source greyed out.
- **Data disks**: a tile per LUN with drive letter and NTFS usage, kept separate from the ONTAP written
  space shown for each FSxN volume.
- **The post-launch pipeline** step by step, the **FSxN panel** (capacity, throughput, IOPS and latency,
  iSCSI endpoints, clones with TTL) and an **event feed** of DRS jobs and post-launch runs from the last 24 hours.

## Demo mode and live mode

```bash
python3 status-page/server.py --demo     # simulated scenarios, no AWS needed; http://127.0.0.1:8787/?demo=1
python3 status-page/server.py            # live, using your AWS credentials
```

Demo mode serves simulated scenarios (steady state, drill, recovery, failback, incident) and works for
anyone without a lab. Add `&tour` to the URL to cycle them, `&scenario=...` to pick one.

Live mode reads its settings from the Terraform outputs of the directory given by `--tf-dir`, or from flags
with `--no-terraform`:

```bash
python3 status-page/server.py --no-terraform --region <region> --function <orchestrator-lambda> \
  --fsx-id <fs-id> --svm <svm> --automation-doc <attach-automation-doc>
```

Run `python3 status-page/server.py --help` for all options (`--port`, `--ttl`, `--dump`, `--param-prefix`,
security-group options). The default `--tf-dir` is `examples/lab`; pass `--tf-dir examples/existing` for
an existing-environment deployment, or use `--no-terraform`.

## Local and read-only

- The local server binds to `127.0.0.1` only and serves a read-only page and API. Do not expose it: the data
  describes your DR topology (addresses, IQNs, instance ids). The hosted option below serves a redacted copy.
- It runs with **your** AWS credentials and calls the AWS CLI. It makes no changes.
- Read-only calls it makes: `drs describe-source-servers`, `drs describe-recovery-instances`,
  `drs describe-jobs`; `ssm get-parameters-by-path` (host records, disk reports) and SSM Automation
  describe/get calls; `ec2 describe-instances`, `describe-volumes`, `describe-subnets`;
  `fsx describe-file-systems`; CloudWatch `get-metric-data` for FSx metrics; and one batched
  `lambda invoke` of the orchestrator with the `ontap_get` action (ONTAP GET requests only).
- `lambda:InvokeFunction` cannot be restricted to the `ontap_get` action, so anyone allowed to run the
  local server can invoke the orchestrator's other actions with their credentials. That suits the operators
  who run drills. The hosted page does not have this problem (see below).

## Hosted status page (optional, off by default)

A shared, always-on copy of the page: a read-only Lambda behind a Lambda Function URL. It is part of the
orchestrator Terraform module and is **off by default**. Nothing is created unless you set
`enable_status_page = true`.

> **WARNING: no authentication in this phase.** The Function URL uses `authorization_type = "NONE"`. Anyone
> who has the link can open the page and read the redacted data. Treat the URL as a secret, do not post it
> in chat or tickets, and **do not enable the hosted page on a production account** until the
> authentication phase (S-6) is done. Redaction (below) is the only protection.

### What it is

- A Lambda (`<name_prefix>-status`, Python 3.12) that runs the same collector as the local server, using
  boto3 and its own role, and reads ONTAP directly with a **read-only** ONTAP user. It does not invoke the
  orchestrator.
- It serves `/api/status` (redacted JSON) and the page itself. Only `index.html`, `app.js`, `demo.js` and
  `style.css` are served; every other path returns 404, and only `GET` and `HEAD` are accepted.
- Results are cached for 30 s (`status_cache_seconds`), so at most roughly
  `status_page_concurrency` collections run per cache period (the cache is in-process, one per warm Lambda
  execution environment, so there can be more after cold starts). Reserved concurrency is capped at 5 (`status_page_concurrency`), which bounds the load and cost of
  an unauthenticated page.
- Any failure while collecting or redacting returns a generic 502, never partial or unredacted data.

### Turn it on

Variables of the orchestrator module (`modules/orchestrator/variables.tf`):

| Variable | Default | Meaning |
|---|---|---|
| `enable_status_page` | `false` | Deploy the hosted page |
| `status_ontap_secret_arn` | `""` | Secrets Manager secret for a **read-only** ONTAP user; required when enabled |
| `status_ontap_host` | `""` | Management endpoint the status Lambda uses; for an SVM-scoped user, the SVM management IP. Empty means `fsxn_management_ip` |
| `fsxn_file_system_id` | `""` | FSxN file system id (`fs-...`) for metrics and describe calls; required when enabled |
| `status_cache_seconds` | `30` | Cache lifetime, at least 1 |
| `status_page_concurrency` | `5` | Reserved concurrent executions, at least 1 |

`examples/lab` and `examples/existing` expose `enable_status_page`, `status_ontap_secret_arn` and `status_ontap_host` as variables.
The lab example passes its own file system id; `examples/existing` uses its `fsx_file_system_id` variable, which
must be set. To change the cache or concurrency from an example, pass `status_cache_seconds` or
`status_page_concurrency` through the module call.

```bash
terraform apply -var enable_status_page=true -var status_ontap_secret_arn=<read-only-secret-arn>
terraform output status_page_url        # null while the page is off
```

Notes:

- The Lambda runs **in the VPC**, in the orchestrator's subnets and security group (the group that already reaches
  FSxN on 443). Those subnets need a route to the AWS APIs. If the VPC uses VPC endpoints instead of a NAT
  gateway, the status Lambda also needs endpoints for `fsx`, `monitoring` (CloudWatch), `secretsmanager`, `drs`,
  `ssm` and `ec2`.
- Reserved concurrency is taken from the account's concurrency quota. An account with a low limit can reject
  the reservation; lower `status_page_concurrency` or raise the quota.
- If the status secret is encrypted with a customer-managed KMS key, the status role needs `kms:Decrypt` on
  that key. The module does not grant it.

### Create the read-only ONTAP user and secret

The module never creates secrets. Create the user and the secret yourself, and do not reuse the orchestrator's
admin credentials.

Use the built-in cluster-level role `fsxadmin-readonly`. A custom ONTAP role cannot be created on FSx for
ONTAP (`fsxadmin` got HTTP 403), and the generic cluster role `readonly` could not be assigned either.

1. As `fsxadmin`, against the **cluster** management endpoint, create the user with the ONTAP REST API
   (HTTP 201):

   ```text
   POST /api/security/accounts
   {"name": "<user>",
    "applications": [{"application": "http", "authentication_methods": ["password"]}],
    "role": {"name": "fsxadmin-readonly"}, "password": "<password>"}
   ```

   Port 443 to FSxN is already allowed for the status Lambda's security group. A source instance cannot reach
   the management endpoint by default, so run this from a host (or Lambda) inside the VPC that the FSxN
   security group allows.

2. Leave `status_ontap_host` empty. The Lambda then uses `fsxn_management_ip`, the cluster endpoint, which
   this user connects to.

3. Store its credentials in Secrets Manager as JSON with exactly these keys, and pass the secret ARN as
   `status_ontap_secret_arn`:

   ```json
   {"username": "<user>", "password": "<password>"}
   ```

Verified results for this user against the cluster endpoint: HTTP 200 for `/cluster` and the six reads the page
makes (`network/ip/interfaces`, `protocols/san/iscsi/sessions`, `storage/volumes` with metric fields,
`protocols/san/igroups`, `storage/luns`, `protocols/san/lun-maps`, each filtered by `svm.name`); HTTP 403 for
write attempts (`POST /storage/volumes`, `POST /security/accounts`). Through the hosted Lambda the response had
no per-source errors, the same structure as the local server, and no identifiers.

Alternative: an SVM-scoped user with role `vsadmin-readonly` (add `"owner": {"name": "<svm>"}` to the body above).
It must connect to the SVM's own management endpoint (`aws fsx describe-storage-virtual-machines`,
`Endpoints.Management.IpAddresses`), set as `status_ontap_host`. It was verified earlier with the same reads.

Not tested: behaviour during an FSxN failover, timing on large clusters, and other FSxN versions.

### What the role can do

The status role is read-only, and a test (`scripts/tests/test_status_page_iam.sh`) guards the action list:
`drs:DescribeSourceServers`, `drs:DescribeRecoveryInstances`, `drs:DescribeJobs`; `ssm:GetParametersByPath`
(under the parameter prefix only), `ssm:DescribeAutomationExecutions`, `ssm:GetAutomationExecution`;
`ec2:DescribeInstances`, `ec2:DescribeVolumes`, `ec2:DescribeSubnets`; `fsx:DescribeFileSystems`;
`cloudwatch:GetMetricData`; and `secretsmanager:GetSecretValue` on the status secret only. The role also carries
the AWS-managed `AWSLambdaVPCAccessExecutionRole` policy (VPC networking and CloudWatch Logs) besides this inline
policy. It has no `lambda:Invoke*`, so the hosted page cannot run any orchestrator action. For the hosted page
that is S-1 phase 1 done; phase 2 is S-6 (see the
[pending table](../status-page/README.md#pending)). The local server still invokes the orchestrator with the operator's own credentials.

### What redaction masks

Every string in the status is run through the masking patterns below before it leaves the Lambda, including text
inside alerts and events. Only what matches a pattern is masked.

Masked (the same input always gets the same mask, so the page still matches ids across fields):

- IP addresses (shown as `10.255.x.x`) and iSCSI IQNs
- EC2 instance, EBS volume, security group, subnet, FSx file system and DRS source server and job ids
- FSx node names (they embed the file system id) and `drl_` clone-name ids
- AWS account ids and ARNs
- SSM automation execution ids

Visible: host names, DR states, health, replication lag, sizes, usage, throughput, IOPS and latency
metrics, volume names, parent volume names, and the text of alerts and events with the identifiers above masked.

Redaction is pattern-based and **not exhaustive**: it only masks strings that match the patterns above, and
anything else passes through unchanged. Values the collector emits that are **not** masked include:

- LUN serial numbers, the SVM name, LIF names, and igroup and LUN names
- the FSx file system `Name` tag and EC2 instance `Name` tags
- drive labels
- availability zones and QoS policy names
- other AWS id types, such as `snap-`, `eni-`, `vpc-` and `ami-`
- IPv6 addresses, and EC2-default host names that encode a private IP (`ip-10-...`)
- identifiers glued to an underscore or another prefix (for example `acct_<12 digits>` or `pre-i-<hex>`), and
  uppercase ids
- consistency-group names and the clone volume host field

If any of these is sensitive for the people who might get the link, do **not** enable the hosted page until the
authentication phase (S-6).

Other rules:

- Error entries are reduced to the source name (`<source>: unavailable`) on the hosted page, because exception
  text can contain names that masking cannot recognise. The local server still shows full errors.
- The masking key is derived from the read-only ONTAP secret. Rotating that secret changes every mask, which is
  harmless.
- The Lambda caches the ONTAP secret per warm execution environment, so after rotating it ONTAP shows
  "unavailable" (and masks change) until the environment is recycled: redeploy or wait for a cold start.

### Preview the redacted page locally

```bash
python3 status-page/server.py --redact
```

`--redact` applies the same masking to live output on your machine, with a fixed local key, so you can check
what a viewer of the hosted page would see before enabling it. The preview key is fixed and public, so its masked
IPv4 addresses can be reversed: do not share preview output.

## Roadmap

Phase 2 (S-6) adds authentication to the hosted page: access tokens at two levels (team and viewer), a cookie
hand-off, and 401 responses for missing or invalid tokens. Until it lands, the hosted page is acceptable only
on a lab or test account.
