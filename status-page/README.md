# Status page — DRS × FSxN DR

A small, read-only **NOC-style status page** for the drill-aware DRS + FSxN iSCSI solution. It runs locally with your AWS credentials, or, optionally, as a hosted Lambda with redacted data (see [Hosting](#hosting); the hosted page has **no authentication yet**).

- **Hosts:** every protected host, with DR state (protected, drill, failed over, failback), health, MPIO path count, replication lag and alerts.
- **Live architecture diagram:** both AZs, the source/drill/recovery EC2 instances with their EBS boot disk, and the security-group state (isolated → drill-iscsi / prod).
  - Animated iSCSI paths per MPIO session go to the FSxN iSCSI LIFs; a down path is drawn red with a ✕.
  - The FSxN Multi-AZ HA pair is shown with takeover/LIF-migration state.
  - Production volumes and their drill **FlexClones** are linked to the snapshot they came from, with QoS shown.
  - DRS replication is drawn to the staging area, reversed during failback.
  - A fenced source is greyed out with "IQN rotated".
- **Data disks:** each instance card shows a tile per FSxN LUN (up to 22 in rows of 11), labelled with its drive letter and filled by NTFS usage (green < 75 %, amber < 90 %, red). Hover the strip for a pop-up table (drive, label, LUN, size, NTFS used, ONTAP used); click to pin it, Esc to close. Each FSxN volume is drawn as a tank filled to its ONTAP used/size, plus a LUN badge; hovering it lists every LUN with its drive letter, the host and role it is mapped to, written (ONTAP) and allocated (NTFS) space, and serial.
- **Two usage layers, kept separate:** host cards and drive tiles show **NTFS allocated** (guest view: what Windows thinks is used). The FSxN panel (tanks, LUN chips) shows **ONTAP written** (blocks actually written to the thin LUN, i.e. what the volume consumes). With thin LUNs they legitimately differ: e.g. a 30 GiB file pre-allocated with `fsutil file createnew` is 60 % NTFS but ~0 % ONTAP. Volume used also includes snapshot space (hourly snapshots, drill CG snapshots).
- **Post-launch pipeline:** Trigger+reboot → SSM online → Prepare (FlexClone / Fence + rotate IQN) → Set IQN → Open SG → iSCSI login → Verify sessions → Attach disks → Finalize, plus Fail-closed on failure.
- **FSxN panel:** SSD capacity, throughput vs. provisioned, IOPS and latency sparklines, iSCSI endpoints, every volume/clone with IOPS, latency and clone TTL.
- **Event feed:** DRS jobs and post-launch runs from the last 24 h.

No build step and no dependencies: vanilla JS + SVG + CSS animations, plus a Python stdlib server (the hosted Lambda uses boto3, which the Lambda runtime provides).

## Run

```bash
cd status-page
python3 server.py --demo        # simulated scenarios, no AWS needed → http://127.0.0.1:8787/?demo=1
python3 server.py               # live: reads ../examples/lab outputs (override with --tf-dir), uses your AWS credentials
```

Live mode without the lab Terraform state:

```bash
python3 server.py --no-terraform --region ap-southeast-1 --function <orchestrator-lambda> \
  --fsx-id fs-... --svm <svm> --automation-doc <attach-automation-doc> \
  [--param-prefix /drs-fsxn] [--isolated-sg sg-...] [--drill-sg sg-...] [--prod-sg sg-...]
python3 server.py ... --dump    # print one status JSON and exit (troubleshooting)
python3 server.py --redact      # live, with the hosted page's masking applied (local preview)
```

URL options: `?demo=1`, `&scenario=steady|drill|failover|failback|incident`, `&tour` (auto-cycle), `&host=APP01`.

Opening `web/index.html` directly (or from any static host) also works with `?demo=1`.

### Demo scenarios
| Scenario | Shows |
|---|---|
| ① Steady state | 3 protected hosts, 2 LIFs × 2 sessions = MPIO 4/4, continuous replication |
| ② Drill | APP01 drill launched live: isolated SG → FlexClones appear from the CG snapshot → SG opens → paths come up → clone LUNs attached. SQL01 shows a drill that has been running for 20 h, with its clone TTL |
| ③ Recovery | Source fenced (stopping → stopped), IQN rotated, recovery instance in AZ-B on the production LUNs |
| ④ Failback | Reverse replication AZ-B → AZ-A staging (initial sync → continuous), then a failback launch into AZ-A fences the AZ-B instance |
| ⑤ Incident | iSCSI LIF down (MPIO 2/4, latency spike) → HA takeover moves the LIF (paths restored). A drill clone past its TTL, a drill that failed closed at *Verify sessions* (re-isolated), and replication lag |

## Live data sources (all read-only)

| Data | Source |
|---|---|
| Host records | SSM `get-parameters-by-path <prefix>/host` |
| Source servers, replication, lag, direction | `drs describe-source-servers` |
| Drill / recovery instances | `drs describe-recovery-instances` |
| Events | `drs describe-jobs` (24 h), SSM Automation executions (24 h) |
| Instance state, AZ, IPs, SGs, EBS | `ec2 describe-instances`, `describe-volumes` |
| FSxN capacity, throughput, AZs | `fsx describe-file-systems`, `ec2 describe-subnets`, CloudWatch `AWS/FSx` (`Data*Bytes/Operations/OperationTime`, `StorageUsed`) |
| Drive letters, labels, NTFS size/free per LUN | Guest disk report in SSM `<prefix>/disks/<instance-id>` (see below) |
| ONTAP LUN size/used/serial | `/storage/luns` (in the same batched `ontap_get`) |
| Pipeline progress | `ssm describe-automation-executions` + `get-automation-execution` (step statuses) |
| ONTAP LIFs, iSCSI sessions, volumes/clones, LUNs, igroups, LUN maps | Local server: **one** orchestrator Lambda invocation, `ontap_get` with a `requests` batch (GET only). Hosted page: the same GET requests sent straight to ONTAP by the status Lambda, with a read-only ONTAP user (no orchestrator call) |

How the collector derives state:
- **MPIO paths:** ONTAP sessions are matched to an instance by initiator IP, then counted per target LIF (`connections[].interface.ip.address`). Expected = LIFs × `sessionsPerTarget` from the host record.
- **LUNs:** the instance's IQN → igroups that contain it → LUN maps → volumes. `drl_*` FlexClones carrying the drill marker comment count as clones; the owner and expiry come from that comment.
- **Drive letters:** only Windows knows the LUN → letter mapping. `Publish-FsxnDiskReport` (guest library) writes a compact JSON (`t`, and per disk `s` serial, `n`, `b` bytes, `p` partitions with `l` letter, `lb` label, `b`, `f` free) to `<prefix>/disks/<instance-id>`. The Windows disk serial equals the ONTAP LUN `serial_number`, which is the join key. It runs at the end of every post-launch attach, and every 30 min through the SSM association `drs-fsxn-disk-report` on instances tagged `drs-fsxn:host` (DRS copies the tag to drills and recoveries). It is best-effort and never fails an attach; drill teardown deletes the report. Without a report the tiles show `•`, and the fill falls back to ONTAP thin usage (shown hatched).
- **Network:** SG IDs from Terraform outputs (falling back to SG names containing `drill` / `prod` / `isolated`).
- **Host state:** `failback` if DRS replication direction is FAILBACK; `recovered` if the host record's production instance is a non-drill recovery instance; `drill` if a drill instance is running; otherwise `protected`, or `unprotected` if there is no source server.
- **Nodes:** derived from the iSCSI LIFs (ONTAP `/cluster/nodes` returns nothing on FSxN). Node `-01` is in the preferred subnet, `-02` in the standby subnet; a node is down when all its home LIFs are down, and in takeover when it hosts a partner's LIF.
- **Alerts:**
  - MPIO below expected, but only once that instance's pipeline has finished, since zero sessions mid-attach is expected
  - a failed post-launch run
  - replication lag above 300 s
  - a drill clone past its TTL

Credentials are resolved once (`aws configure export-credentials`) and passed to every `aws` subprocess, refreshed 5 min before expiry. Otherwise each process signs in separately, and with `aws login` / SSO the parallel token refreshes get throttled (`429 ... CreateOAuth2Token: Rate exceeded`). Throttled calls are retried with backoff.

The pipeline and post-launch alerts only consider DRS-launched (drill/recovery) instances. An attach Automation started for a source/production instance is rejected by prepare (fail closed, B-22) and appears as a warning event, without changing health.

A failing source does not blank the page: it appears in the red "Partial data" banner. Results are cached for 15 s (`--ttl`), and the page polls every 10 s.

### IAM for the operator running `server.py`
`drs:Describe*`, `ssm:GetParametersByPath` (host records and disk reports), `ec2:DescribeInstances`, `ec2:DescribeVolumes`, `ec2:DescribeSubnets`, `fsx:DescribeFileSystems`, `cloudwatch:GetMetricData`, `ssm:GetParametersByPath`, `ssm:DescribeAutomationExecutions`, `ssm:GetAutomationExecution`, `lambda:InvokeFunction` on the orchestrator.

> ⚠️ `lambda:InvokeFunction` cannot be limited to the `ontap_get` action. Anyone allowed to invoke the orchestrator can also run its other actions. That's fine for the operators who run drills. For a wider audience use the hosted page, whose role has no `lambda:Invoke*` (see [Hosting](#hosting) and S-1); the local server always invokes the orchestrator with the operator's credentials.

## Security
- The local server binds to **127.0.0.1 only**, and the page and API are read-only. Do not expose it: the JSON describes your DR topology (IPs, IQNs, instance IDs). The hosted page serves a redacted copy instead (see Hosting).
- All HTML output is escaped, and there are no third-party scripts or CDNs.

## Hosting
The default is local: it runs with your credentials and costs nothing. For a shared page there are two options:
- Static `web/` on any host in **demo mode only**, e.g. GitHub Pages for presentations.
- The optional **hosted page**: a read-only Lambda behind a Function URL, in the orchestrator Terraform module. It is **off by default**.

> ⚠️ **No authentication in this phase.** The Function URL is `authorization_type = "NONE"`: anyone with the link sees the (redacted) page. Treat the URL as a secret and do **not** enable the hosted page on a production account until the authentication phase (S-6) is done.

### Enable it
Module variables (`modules/orchestrator/variables.tf`):

| Variable | Default | Meaning |
|---|---|---|
| `enable_status_page` | `false` | Deploy the hosted page |
| `status_ontap_secret_arn` | `""` | Secret `{"username","password"}` of a **read-only** ONTAP user; required when enabled |
| `fsxn_file_system_id` | `""` | FSxN file system id; required when enabled (`examples/lab` passes its own, `examples/existing` uses `fsx_file_system_id`) |
| `status_cache_seconds` | `30` | Cache lifetime (at least 1) |
| `status_page_concurrency` | `5` | Reserved concurrent executions (at least 1) |

`examples/lab` and `examples/existing` expose `enable_status_page` and `status_ontap_secret_arn`; set the other two on the module call.

```bash
terraform apply -var enable_status_page=true -var status_ontap_secret_arn=<read-only-secret-arn>
terraform output status_page_url      # null while the page is off
```

How it behaves:
- The Lambda runs **in the VPC** (the orchestrator's subnets and security group) and reads ONTAP directly with the read-only user. If the VPC uses VPC endpoints instead of a NAT gateway, it also needs endpoints for `fsx`, `monitoring` (CloudWatch), `secretsmanager`, `drs`, `ssm` and `ec2`.
- Results are cached for 30 s per warm execution environment (so at most roughly `status_page_concurrency` collections per cache period, more after cold starts), and reserved concurrency is capped at 5. The reservation counts against the account's Lambda concurrency quota; a low-limit account may reject it, so lower `status_page_concurrency` or raise the quota.
- Only `index.html`, `app.js`, `demo.js` and `style.css` are served, plus `/api/status`. Other paths return 404, and only GET and HEAD are accepted. A failed collection or redaction returns a generic 502, never partial data.
- If the status secret uses a customer-managed KMS key, the role needs `kms:Decrypt` on it; the module does not grant it.

### Read-only ONTAP user and secret
The module never creates secrets, and the status secret must not be the orchestrator's admin secret. Use the built-in cluster-level role `fsxadmin-readonly`: a custom ONTAP role cannot be created on FSx for ONTAP (`fsxadmin` got HTTP 403), and the generic role `readonly` could not be assigned either. As `fsxadmin`, against the **cluster** management endpoint, call the ONTAP REST API (HTTP 201):

```text
POST /api/security/accounts
{"name": "<user>",
 "applications": [{"application": "http", "authentication_methods": ["password"]}],
 "role": {"name": "fsxadmin-readonly"}, "password": "<password>"}
```

Port 443 from the status Lambda's security group is already allowed. A source instance cannot reach the management endpoint by default, so create the user from a host or Lambda inside the VPC that the FSxN security group allows.

Leave `status_ontap_host` empty: the Lambda then uses `fsxn_management_ip`, the cluster endpoint, which this user connects to. Against it the user got HTTP 200 for `/cluster` and the six reads the page makes (`network/ip/interfaces`, `protocols/san/iscsi/sessions`, `storage/volumes` with metric fields, `protocols/san/igroups`, `storage/luns`, `protocols/san/lun-maps`, each filtered by `svm.name`), and HTTP 403 for writes (`POST /storage/volumes`, `POST /security/accounts`). Through the hosted Lambda the response had no per-source errors, the same structure as the local server, and no identifiers.

Alternative: an SVM-scoped user with role `vsadmin-readonly` (add `"owner": {"name": "<svm>"}` to the body). It must connect to the SVM's own management endpoint (`aws fsx describe-storage-virtual-machines`, `Endpoints.Management.IpAddresses`), set as `status_ontap_host`. It was verified earlier with the same reads.

Store `{"username": "<user>", "password": "<password>"}` in Secrets Manager and pass its ARN as `status_ontap_secret_arn`. Not tested: behaviour during an FSxN failover, timing on large clusters, and other FSxN versions.

### IAM of the status Lambda
Read-only, guarded by `scripts/tests/test_status_page_iam.sh`: `drs:DescribeSourceServers`, `drs:DescribeRecoveryInstances`, `drs:DescribeJobs`, `ssm:GetParametersByPath` (parameter prefix only), `ssm:DescribeAutomationExecutions`, `ssm:GetAutomationExecution`, `ec2:DescribeInstances`, `ec2:DescribeVolumes`, `ec2:DescribeSubnets`, `fsx:DescribeFileSystems`, `cloudwatch:GetMetricData`, and `secretsmanager:GetSecretValue` on the status secret only. The role also carries the AWS-managed `AWSLambdaVPCAccessExecutionRole` policy (VPC networking and CloudWatch Logs). There is no `lambda:Invoke*`, so the hosted page cannot run orchestrator actions.

### Redaction
`redact.py` runs every string in the status (alert and event text included) through its masking patterns before it leaves the Lambda. Redaction is **pattern-based and not exhaustive**: anything that does not match a pattern passes through.
- **Masked:** IPs (as `10.255.x.x`), IQNs, EC2 instance / EBS volume / security group / subnet / FSx file system / DRS source server and job ids, FSx node names, `drl_` clone-name ids, account ids, ARNs, and SSM automation execution ids. Masks are deterministic (HMAC), so the page still matches the same id across fields.
- **Visible:** host names, states, health, replication lag, sizes and usage, metrics, volume names and parent volume names.
- **Not masked (residual):** LUN serial numbers, the SVM name, LIF names, the FSx file system `Name` tag and EC2 instance `Name` tags, drive labels, igroup and LUN names, availability zones, QoS policy names, and other id types such as `snap-`, `eni-`, `vpc-` and `ami-`, IPv6 addresses, EC2-default host names that encode a private IP (`ip-10-...`), identifiers glued to an underscore or another prefix (for example `acct_<12 digits>` or `pre-i-<hex>`), uppercase ids, consistency-group names and the clone volume host field. If any of these is sensitive for your audience, do not enable the hosted page until the authentication phase (S-6).
- **Errors** are reduced to `<source>: unavailable` on the hosted page. The local server shows the full text.
- The masking key is derived from the read-only ONTAP secret. Rotating the secret changes the masks, which is harmless.
- The Lambda caches the ONTAP secret per warm execution environment, so after rotating it ONTAP shows "unavailable" (and masks change) until the environment is recycled: redeploy or wait for a cold start.
- Preview locally with `python3 server.py --redact` (same masking rules). It uses a fixed, public preview key, so its masked IPv4 addresses can be reversed: do not share preview output.

## Tests

```bash
python3 -m unittest discover -s tests      # collector: topology, MPIO, clones, fencing, alerts, partial data, batching, drive letters
```

## Schema (`GET /api/status`)

```text
{ generatedAt, source: "live"|"demo", region, errors[],
  fsxn: { id, name, svm, deployment, lifecycle, azs[2], nodes[{name, az, state, takeover}],
          lifs[{ip, name, homeNode, node, az, state, home}], capacity{totalGiB, usedGiB},
          throughputCapMBps, metrics{throughput[], iops[], latency[]} },
  volumes[{ name, kind: prod|clone, parent, sizeGiB, usedGiB, iops, latencyMs, throughputMBps,
            qos, owner, host, createdAt, expiresAt,
            luns[{lun, name, serial, sizeGiB, usedGiB, igroups[], letter, label, fsSizeGiB, fsUsedGiB}] }],
  hosts[{ hostname, iqn, state, health: ok|warn|crit, alerts[{level, text}], consistencyGroup,
          productionInstanceId, volumes[], driveLetters{label: letter},
          replication{ sourceServerId, state, lagSeconds, lastSnapshot, direction, stagingAz, replicatingInstanceId },
          instances[{ role: source|drill|recovery, instanceId, name, state, az, ips[], iqn,
                      network: isolated|drill|prod, production, fenced, ebs[{id, device, sizeGiB, type}],
                      paths[{lif, sessions, expected, state}], diskReportAt,
                      luns[{lun, volume, kind, igroup, serial, sizeGiB, usedGiB,
                            letter, label, diskNumber, fsSizeGiB, fsUsedGiB}],
                      workflow{executionId, status, started, steps[{name, status}]} }] }],
  events[{ time, level: info|warn|error, text }] }
```

## Pending
| # | Item |
|---|---|
| S-1 | ✅ Phase 1 done: a separate read-only status Lambda with a **read-only ONTAP role** (see Hosting). It has **no authentication** yet (S-6), and the read-only ONTAP user (cluster-level, `fsxadmin-readonly`) was verified on a lab FSxN; failover behaviour, large clusters and other FSxN versions are untested |
| S-2 | ✅ Live mode validated (2026-11-15). Confirmed: session `connections[].interface`, volume `metric`, `/storage/luns` serials (= Windows `SerialNumber`), FSx CloudWatch metrics. Fixed: expected sessions default to 2 (as the orchestrator), and host volumes come from LUN maps (the host record `volumes` is a label → letter map). Finding: `/cluster/nodes` returns no records on FSxN, so nodes are derived from the LIFs. Seen live: drill, failed drill (fail-closed), recovery after a partition with a fenced old source, path loss. Not yet seen live: failback |
| S-5 | Path state comes from ONTAP sessions: a dead path still shows for ~12 min until ONTAP drops the session (L-31/L-34) |
| S-4 | Disk reports are not scoped per instance in IAM (any guest with the role may overwrite any `/disks/*` report); display-only data, so accepted for the lab |
| S-3 | Optional: per-volume CloudWatch metrics, and DRS staging disk sizes |
| S-6 | Hosted page phase 2, authentication: access tokens at two levels (team and viewer), a cookie hand-off, and 401 responses for missing or invalid tokens. Until then the URL is the only secret |
