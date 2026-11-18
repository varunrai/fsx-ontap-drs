# Status page

A small, read-only status page for the drill-aware DRS and FSxN solution. It needs no build step and no
dependencies: a Python standard-library server plus a vanilla JavaScript, SVG and CSS page. It runs locally, or
optionally as a hosted Lambda with redacted data ([below](#hosted-status-page-optional-off-by-default)). The full
reference (data schema, data sources, alert rules, IAM, pending items) is in
[status-page/README.md](../status-page/README.md).

## What it shows

- **Hosts:** DR state (protected, drill, failed over, failback), health, MPIO path count, replication lag, alerts.
- **A live architecture diagram:** both AZs, the source, drill and recovery instances, the security-group state,
  the iSCSI paths per MPIO session (a down path is red), the FSxN HA pair, production volumes with their drill
  FlexClones and QoS, DRS replication, and a fenced source greyed out.
- **Data disks:** a tile per LUN with drive letter and NTFS usage, kept separate from the ONTAP written space shown
  per FSxN volume.
- **The post-launch pipeline** step by step, an **FSxN panel** (capacity, throughput, IOPS, latency, endpoints,
  clones with TTL) and an **event feed** of DRS jobs and post-launch runs from the last 24 hours.

## Run it

```bash
python3 status-page/server.py --demo     # simulated scenarios, no AWS needed: http://127.0.0.1:8787/?demo=1
python3 status-page/server.py            # live, using your AWS credentials
```

Demo mode serves simulated scenarios (steady state, drill, recovery, failback, incident). Add `&tour` to the URL to
cycle through them or `&scenario=...` to pick one.

Live mode reads its settings from the Terraform outputs in `--tf-dir` (default `examples/lab`; use
`--tf-dir examples/existing` for your own deployment), or from flags:

```bash
python3 status-page/server.py --no-terraform --region <region> --function <orchestrator-lambda> \
  --fsx-id <fs-id> --svm <svm> --automation-doc <attach-automation-doc>
```

`python3 status-page/server.py --help` lists the rest (`--port`, `--ttl`, `--dump`, `--param-prefix`, the
security-group options and `--redact`).

### Local and read-only

- The local server binds to `127.0.0.1` only. Do not expose it: the data describes your DR topology (addresses,
  IQNs, instance ids).
- It runs with **your** AWS credentials through the AWS CLI and changes nothing. It reads DRS, SSM, EC2, FSx and
  CloudWatch, and makes one batched invoke of the orchestrator with the `ontap_get` action (ONTAP GET requests only).
- `lambda:InvokeFunction` cannot be restricted to the `ontap_get` action, so anyone allowed to run the local server
  can invoke the orchestrator's other actions with their credentials. That suits the operators who run drills.
  The hosted page does not have this problem.

## Hosted status page (optional, off by default)

A shared, always-on copy: a read-only Lambda behind a Lambda Function URL, part of the orchestrator Terraform
module. Nothing is created unless you set `enable_status_page = true`.

> **WARNING: no authentication yet.** The Function URL uses `authorization_type = "NONE"`, so anyone with the link
> can read the redacted data. Treat the URL as a secret, do not post it in chat or tickets, and **do not enable the
> hosted page on a production account** until access tokens are in ([#60](https://github.com/varunrai/fsx-ontap-drs/issues/60), S-6). Redaction is the only protection.

### What it is

- A Lambda `<name_prefix>-status` (Python 3.12, in the VPC) that runs the same collector as the local server with
  its own role. It reads ONTAP directly with a **read-only** ONTAP user and does not invoke the orchestrator.
- It serves `/api/status` (redacted JSON) and the page. Only `index.html`, `app.js`, `demo.js` and `style.css` are
  served, every other path returns 404, and only `GET` and `HEAD` are accepted.
- Results are cached for 30 s (`status_cache_seconds`) in each warm execution environment, and reserved
  concurrency is capped (`status_page_concurrency`, default 5), which bounds the load and cost of an
  unauthenticated page.
- Any failure while collecting or redacting returns a generic 502, never partial or unredacted data.

### Turn it on

Module variables (`modules/orchestrator/variables.tf`):

| Variable | Default | Meaning |
|---|---|---|
| `enable_status_page` | `false` | Deploy the hosted page |
| `status_ontap_secret_arn` | `""` | Secret for a **read-only** ONTAP user; required when enabled |
| `status_ontap_host` | `""` | Management endpoint the status Lambda uses; empty means `fsxn_management_ip`. For an SVM-scoped user, the SVM management IP |
| `fsxn_file_system_id` | `""` | FSxN file system id (`fs-...`) for metrics and describe calls; required when enabled |
| `status_cache_seconds` | `30` | Cache lifetime, at least 1 |
| `status_page_concurrency` | `5` | Reserved concurrent executions, at least 1 |

`examples/lab` and `examples/existing` expose `enable_status_page`, `status_ontap_secret_arn` and
`status_ontap_host`. The lab passes its own file system id; `examples/existing` takes `fsx_file_system_id`, which
must be set. To change the cache or concurrency, pass `status_cache_seconds` or `status_page_concurrency` through
the module call.

```bash
terraform apply -var enable_status_page=true -var status_ontap_secret_arn=<read-only-secret-arn>
terraform output status_page_url        # null while the page is off
```

- The Lambda uses the orchestrator's subnets and security group, which already reach FSxN on 443. The subnets need
  a route to the AWS APIs. With VPC endpoints instead of NAT, it also needs endpoints for `fsx`, `monitoring`,
  `secretsmanager`, `drs`, `ssm` and `ec2`.
- Reserved concurrency comes out of the account's concurrency quota. If the account's limit is low and rejects the
  reservation, lower `status_page_concurrency` or raise the quota.
- If the secret is encrypted with a customer-managed KMS key, the status role needs `kms:Decrypt` on it. The module
  does not grant it.

### Create the read-only ONTAP user and secret

The module never creates secrets. Create the user and the secret yourself, and do not reuse the orchestrator's
admin credentials. Use the built-in cluster role `fsxadmin-readonly`: a custom ONTAP role cannot be created on FSx
for ONTAP (`fsxadmin` got HTTP 403), and the generic cluster role `readonly` could not be assigned either.

1. As `fsxadmin`, against the **cluster** management endpoint, create the user (HTTP 201):

   ```text
   POST /api/security/accounts
   {"name": "<user>",
    "applications": [{"application": "http", "authentication_methods": ["password"]}],
    "role": {"name": "fsxadmin-readonly"}, "password": "<password>"}
   ```

   A source instance cannot reach the management endpoint by default, so run this from a host or Lambda inside the
   VPC that the FSxN security group allows.

2. Leave `status_ontap_host` empty, so the Lambda uses `fsxn_management_ip`, the cluster endpoint this user needs.

3. Store the credentials in Secrets Manager as JSON with exactly these keys, and pass its ARN as
   `status_ontap_secret_arn`:

   ```json
   {"username": "<user>", "password": "<password>"}
   ```

Verified against the cluster endpoint: HTTP 200 for `/cluster` and the six reads the page makes (all filtered by
`svm.name`), and HTTP 403 for write attempts. The hosted Lambda returned no per-source errors and no identifiers.

Alternative: an SVM-scoped user with role `vsadmin-readonly` (add `"owner": {"name": "<svm>"}` to the body above).
It must connect to the SVM's own management endpoint (`aws fsx describe-storage-virtual-machines`,
`Endpoints.Management.IpAddresses`), set as `status_ontap_host`.

Not tested: behaviour during an FSxN failover, timing on large clusters, and other FSxN versions.

### What the role can do

The status role is read-only, and `scripts/tests/test_status_page_iam.sh` guards its action list: DRS describe
calls, `ssm:GetParametersByPath` (under the parameter prefix only), SSM Automation describe and get calls, EC2
describe calls for instances, volumes and subnets, `fsx:DescribeFileSystems`, `cloudwatch:GetMetricData`, and
`secretsmanager:GetSecretValue` on the status secret only. It also carries the AWS-managed
`AWSLambdaVPCAccessExecutionRole`. It has no `lambda:Invoke*`, so the hosted page cannot run any orchestrator action.

### What redaction masks

Every string in the status passes through the masking patterns below before it leaves the Lambda, including text in
alerts and events. The same input always gets the same mask, so the page still matches ids across fields.

- **Masked:** IP addresses (shown as `10.255.x.x`), iSCSI IQNs, EC2 instance, EBS volume, security group, subnet,
  FSx file system and DRS source server and job ids, FSx node names and `drl_` clone-name ids, AWS account ids and
  ARNs, and SSM automation execution ids.
- **Visible:** host names, DR states, health, replication lag, sizes, usage, throughput, IOPS and latency, volume
  names, and the text of alerts and events with the identifiers above masked.

Redaction is pattern-based and **not exhaustive**. Anything that does not match a pattern passes through, including:

- LUN serial numbers, the SVM name, LIF names, igroup and LUN names, consistency-group names and the clone
  volume host field
- the FSx file system `Name` tag, EC2 instance `Name` tags and drive labels
- availability zones and QoS policy names
- other AWS id types (`snap-`, `eni-`, `vpc-`, `ami-`), IPv6 addresses, and EC2-default host names that encode a
  private IP (`ip-10-...`)
- identifiers glued to an underscore or another prefix (`acct_<12 digits>`, `pre-i-<hex>`), and uppercase ids

If any of these is sensitive for the people who might get the link, do not enable the hosted page until access
tokens are in.

Other rules:
- Error entries are reduced to `<source>: unavailable` on the hosted page, because exception text can contain names
  that masking cannot recognise. The local server shows full errors.
- The masking key is derived from the read-only ONTAP secret. Rotating that secret changes every mask, which is
  harmless. The Lambda caches the secret per warm execution environment, so after a rotation ONTAP shows
  "unavailable" until the environment is recycled (redeploy, or wait for a cold start).

### Preview the redacted page locally

```bash
python3 status-page/server.py --redact
```

This applies the same masking to live output on your machine, so you can check what a viewer would see before you
enable the hosted page. The preview key is fixed and public, so masked IPv4 addresses can be reversed: do not share
preview output.

## Roadmap

Access tokens at two levels (team and viewer), a cookie hand-off and 401 responses for missing or invalid tokens
are tracked in [#60](https://github.com/varunrai/fsx-ontap-drs/issues/60) (S-6, see the [pending table](../status-page/README.md#pending)). Until they land, the hosted
page is acceptable only on a lab or test account.
