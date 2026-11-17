# Onboarding an existing server

This guide adds drill-aware DR to a Windows EC2 server that already exists, using your existing Multi-AZ
FSxN file system, VPC and subnets. Two things change on the server: the DRS agent is installed (boot disk only), and
the instance gets the EC2 tag `drs-fsxn:host`. That tag enrols the server in the 30-minute `DiskReport` SSM
association, which runs a PowerShell document on it as SYSTEM: it rewrites `C:\ProgramData\FsxnDr\FsxnDr.ps1`,
reads the iSCSI disks and drive letters, and tries to write `<prefix>/disks/<instance-id>` with `ssm:PutParameter`
(best effort). It does not touch iSCSI sessions or disk contents, but it is not free of changes on the server
(the library and log files under `C:\ProgramData\FsxnDr`).
For a throw-away environment in a fresh account use the [lab guide](./lab-guide.md) instead.

Everything is run from an operator machine with bash >= 4.4 (macOS ships 3.2: install a newer one), the AWS CLI,
`jq`, Python 3 and Terraform (>= 1.5) installed and AWS credentials for the target account. The scripts reach the server through SSM Run Command.

## Before you onboard

Answer these with the customer first. Each answer decides something below; a **Stop** means this design does not
fit and you should not continue.

| # | Question | What the answer decides |
|---|---|---|
| 1 | Which workload runs on the server? | Crash consistency is all this gives (G-18). If the workload needs application-consistent snapshots: **Stop**. Services that must restart after the LUNs attach are handled by the attach step (G-06), so list them. |
| 2 | How many servers, LUNs per server, LUNs per volume, total size? | Several volumes under one host need an ONTAP consistency group, or `preflight` fails. Boot-disk size sets the initial sync time (about 13 MB/s on a t3.large, L-26). |
| 3 | What are the RTO and RPO? | A drill takes about 28 minutes, mostly DRS conversion and Windows boot (L-29). Each source reboot puts replication into rescan and degrades RPO (L-30). If the RTO is shorter than that: **Stop**. |
| 4 | Is protection from a Region or FSxN-level failure in scope? | Multi-AZ covers AZ loss only (G-20). If yes: **Stop**. |
| 5 | How often are drills run, and do they need AD, DNS or application clients? | Drills are isolated and have no AD (G-11). Smoke tests that need AD are not supported yet (#82). |
| 6 | What production impact is acceptable during a drill? | Set `drill_qos_max_iops` and `drill_qos_max_mbps` in the module (G-08). The lab cap held clone writes at 50 MB/s for -13 % production IOPS. |
| 7 | Is IP preservation required on recovery? | The recovery instance runs in the DR AZ subnet, so its IP differs from the source (this repository does not preserve it); plan a DNS update step in the recovery runbook. |
| 8 | Is CHAP in use? How many sessions per target? Any WSFC or shared igroups? | WSFC or shared igroups: **Stop** (IQN rotation assumes one host per IQN). Two sessions per LIF are expected. CHAP for production initiators is not supported yet (#22). |
| 9 | Which FSxN ONTAP version and snapshot policies? | Several volumes need a consistency-group snapshot (G-09). `snapshotSelection=matchDrsPit` works only on single-volume hosts and is untested live (#80). |
| 10 | Who triggers a recovery? Is stopping the source EC2 automatically acceptable? | Decide who may set `allowFenceStop=true`; a real recovery fails closed without it (G-02, #81). |
| 11 | May SSM run PowerShell as SYSTEM on the host and write under `C:\ProgramData\FsxnDr`? | The DRS agent install and the disk report need it. If not, install the agent by hand and skip the disk report. |
| 12 | SSM and AWS APIs through NAT or VPC endpoints? May the Lambda run in the VPC? | NAT is the tested design; endpoints are an option (#26). The Lambda subnets must route to the FSxN management endpoint (G-07). |
| 13 | Do governance or tagging policies stop or retag instances? | Pass the required tags with `extra_tags`. A policy that stops an untagged source stalls replication (L-20); see #25 for alarms. |

## Prerequisites

**The server**
- An EC2 Windows Server instance. C: is on EBS; every data disk is an iSCSI LUN on the FSxN file system.
- **SSM-managed**: SSM Agent running and an instance profile that includes the SSM core policy. If the server
  is not SSM-managed, `preflight` reports it as a warning, and installing the DRS agent becomes a **manual
  step** (replicate the boot disk only, `--devices` set to the boot disk; see `scripts/install-drs-agent.sh`
  for the exact installer call). `onboard.sh` installs the agent over SSM and cannot do it for such a server.
- **MPIO claims iSCSI devices** (Multipath-IO installed, iSCSI bus type claimed by the Microsoft DSM). On the
  host: `Install-WindowsFeature Multipath-IO`, reboot, then `Enable-MSDSMAutomaticClaim -BusType iSCSI -Confirm:$false`
  (without `-Confirm:$false` the cmdlet prompts and fails in an SSM session even though the claim is applied).
- **The Microsoft iSCSI service is running** (`Set-Service MSiSCSI -StartupType Automatic; Start-Service MSiSCSI`).
  On a fresh server it is stopped, the host has no initiator IQN, and preflight cannot read it.
- **Two iSCSI sessions to every LIF, with portals bound to the host's own IP.** The design (and the status page) expects
  2 sessions per LIF, so 4 paths per disk on a two-LIF file system; preflight warns on fewer. Log in with
  `New-IscsiTargetPortal -TargetPortalAddress <lif> -InitiatorPortalAddress <host-ip>` and two
  `Connect-IscsiTarget -NodeAddress <target> -TargetPortalAddress <lif> -InitiatorPortalAddress <host-ip>
  -IsMultipathEnabled $true -IsPersistent $true` calls per LIF. A portal created without `-InitiatorPortalAddress`
  (the Windows iSCSI GUI default) is replaced on a recovered instance, but bind it correctly on the source.
- The host IQN is mapped to its LUNs in an ONTAP igroup. One host per IQN; shared igroups and WSFC are unsupported.
- The instance carries the tag `drs-fsxn:host=<HOSTNAME>` (upper case short computer name). `scripts/onboard.sh`
  sets it for you (idempotent: it reads the current value and only writes when it is missing or different), so
  the operator running `onboard` needs `ec2:DescribeTags` and `ec2:CreateTags` on the instance. The orchestrator's
  IAM role may stop an instance only if it carries this tag key (any value), and the disk-report association
  targets it. Only for a server onboarded another way (without `onboard.sh`), set it by hand:
  ```bash
  aws ec2 create-tags --resources i-0123456789abcdef0 --tags Key=drs-fsxn:host,Value=<HOSTNAME>
  ```
  Without the tag, in a real recovery with `allowFenceStop=true` where the old source is still running with
  iSCSI sessions, the stop is denied, Prepare fails and DRS marks the post-launch action failed; production is
  unchanged and the recovery instance stays isolated (fail closed), but the recovery does not complete. See
  [safety-model.md](./safety-model.md#fail-closed-rules).

**FSx for NetApp ONTAP**
- **Multi-AZ** deployment (`preflight` fails on anything else), in the same Region as the DR target.
- Several volumes under one host need an **ONTAP consistency group**; `preflight` fails without one.
- A Secrets Manager secret holding ONTAP credentials as JSON with the keys `username` and `password`. The
  module only reads it; it never creates one.
- **Routing to the ONTAP management endpoint.** On Multi-AZ FSxN the management endpoint is a floating IP
  that is routed only through the file system's `RouteTableIds`. The route tables of the subnets you pass as
  `lambda_subnet_ids` **must be listed in the FSxN file system's route table IDs**, or the Lambda cannot reach
  ONTAP. Do not manage those route tables in Terraform with inline `route` blocks: Terraform then deletes the
  routes FSxN injected and the Lambda loses the management endpoint (G-07, L-3 in [the evidence](./validation/evidence.md#4-lab-findings)). Use separate
  `aws_route` resources for any routes you add.

**AWS DRS**
- DRS is initialised in the Region (`aws drs initialize-service`) and an account-level replication
  configuration template exists. `examples/lab` can create it (`manage_drs_replication_template`);
  `examples/existing` does not, so create it yourself, with the staging subnet in the DR Availability Zone.
- The DRS service roles exist inside their instance profiles (`install-drs-agent.sh` checks this).

**Network and IAM for the Lambda** are created by the module; the Lambda subnets need a route to the FSxN
management endpoint and to the AWS APIs (NAT or VPC endpoints, see [cost.md](./cost.md)).

## The four steps

### 1. Deploy the orchestrator module

```bash
cd examples/existing
cp terraform.tfvars.example terraform.tfvars    # edit: VPC, subnets, FSxN SG and management IP, SVM, secret ARN
terraform init
terraform apply
cd ../..
```

`terraform.tfvars` is git-ignored. Variables you will set: `region`, `environment`, `vpc_id`,
`lambda_subnet_ids`, `dr_subnet_id`, `recovery_security_group_ids`, `fsxn_security_group_id`,
`fsxn_management_ip`, `svm_name`, `ontap_secret_arn`, and optionally `fsx_file_system_id`,
`ontap_verify_tls` (default `true`), `drill_ttl_hours`, `drill_qos_max_iops`, `drill_qos_max_mbps`,
`alert_email`. The module input `enable_lab_actions` (default `false`) enables the mutating lab-only Lambda
actions `lab_setup` and `lab_cleanup`; leave it `false` outside the lab (`examples/existing` does).

**`create_recovery_iscsi_rules`** (default `true`): the module adds an FSxN security group ingress rule for
TCP 3260 from each group in `recovery_security_group_ids`, so a recovered instance can reach its LUNs.
Set it to `false` if those rules already exist, otherwise the apply fails on a duplicate rule.

`ontap_verify_tls` defaults to `true`. FSxN presents a self-signed certificate by default, so verification
fails until you install a CA-signed certificate on the SVM; set `false` only knowingly (tracked in
[SECURITY.md](../SECURITY.md)).

The example's outputs use the same names as the lab, so the scripts read them when `TF_DIR=examples/existing`.

### 2. Preflight

```bash
export TF_DIR=examples/existing
scripts/preflight.sh <instance-id> --fsx-id <fs-id> [--cg <name>] [--iqn <iqn>] [--region <region>]
```

Read-only. It checks: FSxN is Multi-AZ; the instance is online in SSM; MPIO claims iSCSI; the host IQN is
known; the IQN has LUNs mapped; several volumes have a consistency group; the iSCSI LIFs answer on TCP 3260
from the server; the DRS replication state. Each line is `PASS`, `WARN` or `FAIL`; the exit code is 1 if
anything failed.

- The guest facts (MPIO, IQN, hostname, LIF reachability) come over SSM.
- The ONTAP-side facts (LUN maps, consistency group, iSCSI LIFs) come from one call to the orchestrator
  Lambda's read-only `preflight_facts` action (GET requests only, through the existing ONTAP credential; no
  extra IAM), so the module from step 1 must be deployed. The Lambda reads and shapes the facts; each group
  is read independently, so one failed read leaves only that fact unknown. Without the Lambda, or if the call
  fails, those facts are unknown. Without `--svm` (and without a Terraform `svm_name` output) the Lambda
  scopes the queries to its own configured SVM. If ONTAP is unreachable (for example during an FSxN
  failover) the preflight can wait several minutes for the reads (the client retries connection errors for
  up to 150 s per category) before reporting the facts as unknown.
- A fact that cannot be determined is a **warning**, not a failure, so a run where the optional facts are
  unknown still exits 0. Read the warnings. The Multi-AZ check is stricter: if the deployment type cannot be
  read, it fails.
- The summary ends with `N check(s) unverified (WARN)`. If no check passed at all it also prints `no check
  could be verified: this result is NOT a success`; the exit code is still 0 unless a check failed (the
  existing contract for warnings), so do not treat exit 0 alone as a green light.
- The LUNs are found the way the orchestrator does: the igroups containing the host IQN, then the LUN maps of
  those igroups (volume names come from the `/vol/<volume>/...` path). When an ONTAP call fails, one line with
  the reason goes to stderr and that fact stays unknown. Addresses of iSCSI LIFs are validated as IPv4 before
  they are used in the guest test; invalid ones are dropped with a warning.
- `--iqn` and `--cg` let you supply values instead of discovering them.

### 3. Onboard

```bash
export TF_DIR=examples/existing
scripts/onboard.sh --instance-id <instance-id> --hostname <HOSTNAME> --iqn <iqn> --fsx-id <fs-id> \
  [--cg <name>] [--settings '<json>'] [--region <region>] [--drill]
```

`--hostname` is the Windows computer name (1-15 letters, digits and hyphens). Run `scripts/onboard.sh --help`
for the optional overrides (`--dr-subnet-id`, `--isolated-sg-id`, `--instance-profile`, `--post-launch-doc`,
`--function-name`, `--param-prefix`). It performs, in order, each step reading the current state first so a
rerun with the same inputs changes nothing:

1. **Preflight** (as above), aborting on any `FAIL` before anything is changed. The host record is
   re-validated against ONTAP when it is registered in step 3.
2. **DRS agent**, boot disk only, installed over SSM, and per-server replication settings (staging subnet in
   the DR subnet, private routing, no public IP). If a source server already exists for this instance it
   is reused. It stops if that server replicates more than one disk.
3. **Host record** `<prefix>/host/<HOSTNAME>` in SSM Parameter Store, written through the Lambda's
   `register_source` action (validated against ONTAP). `--settings '{"allowFenceStop":true}'` adds
   host-record settings.
4. **Launch settings**: DRS launch configuration, the EC2 launch template (source instance type, DR subnet,
   isolated security group, recovery instance profile) and the post-launch action
   (`scripts/configure-drs.sh`).

`--drill` runs `scripts/drs-test.sh drill` afterwards (see step 4). Replication needs time to reach
`CONTINUOUS` after the agent install (about 55 minutes for 35 GiB in the lab, depending on the server's CPU);
start the first drill only after that.

**Known limitation: the DRS source server is matched by EC2 instance id.** If another live source server
already uses the same short hostname under a different instance id, `onboard.sh` stops with an "ambiguous
hostname" error rather than risk acting on the wrong server. Rename the host or disconnect the other source
server first. The other scripts look servers up by hostname, so the clash must be removed, not worked around.

### 4. Drill

```bash
export TF_DIR=examples/existing DRS_FSXN_HOST=<HOSTNAME> DRS_FSXN_SRC=<instance-id>
scripts/drs-test.sh drill
```

Starts a DRS drill and waits for the launch and the post-launch action; it prints the drill instance id.
Then `scripts/drs-test.sh inspect <instance>` and `scripts/drs-test.sh verify <instance>` show the iSCSI
sessions, IQN, MPIO paths and disks, `scripts/drs-test.sh prod-check` confirms the source is still healthy,
and `scripts/drs-test.sh terminate <instance>` ends the drill and waits for the clones to be removed.
`prod-check` writes a marker line to `D:\drs-marker.txt` on the source, so use it only if that is acceptable.

> **Before a real recovery:** if the old source may still be running, set `allowFenceStop` to true first
> (`scripts/drs-test.sh settings '{"allowFenceStop":true}'`, or `onboard.sh --settings '{"allowFenceStop":true}'`). Otherwise the recovery fails closed at the prepare step and raises an alert. That is safe (production is
> untouched) but surprising, and the recovery does not complete. See [safety-model.md](./safety-model.md).

Recovery and failback use the same driver (`CONFIRM=yes scripts/drs-test.sh recovery`). A real recovery
modifies production igroups; read [safety-model.md](./safety-model.md) and the procedures in
[the lab guide's operational notes](./lab-guide.md#operational-notes) first. Failback additionally needs the boot-disk-only agent
reinstalled on the recovery instance (`scripts/install-drs-agent.sh <instance>`, G-31) and
`LAUNCH_SUBNET_ID=<prod subnet> scripts/configure-drs.sh`, as described in
[architecture.md](./architecture.md) §5.2.

## Environment overrides

The scripts read their targets from Terraform outputs in `TF_DIR` (default `examples/lab`). To override
without Terraform state, these variables exist in `scripts/common.sh` and the scripts:

| Variable | Purpose |
|---|---|
| `TF_DIR` | Directory whose Terraform outputs are read (`examples/existing` for your own server) |
| `REGION` | Region (otherwise a Terraform output `region`, then `AWS_REGION` / `AWS_DEFAULT_REGION`) |
| `DRS_FSXN_FN` | Orchestrator Lambda function name |
| `DRS_FSXN_PREFIX` | SSM parameter prefix |
| `DRS_FSXN_HOST` | Host name, used by `drs-test.sh`, `configure-drs.sh`, `install-drs-agent.sh` |
| `DRS_FSXN_SRC` | Source EC2 instance id, used by `drs-test.sh`, `configure-drs.sh`, `install-drs-agent.sh` |

The names are namespaced on purpose. Generic `HOST`, `SRC`, `FN` and `PREFIX` variables are **deliberately
ignored**, so a stray `HOST` exported by your shell or container can never select the server. `onboard.sh`
sets the `DRS_FSXN_*` variables for the scripts it calls, so you only need them for later `drs-test.sh` runs.
`configure-drs.sh` also accepts `DR_SUBNET_ID`, `ISOLATED_SG_ID`, `RECOVERY_INSTANCE_PROFILE`,
`POST_LAUNCH_DOC`, `DRS_FSXN_SID`, `INSTANCE_TYPE` and `LAUNCH_SUBNET_ID`.

## Rollback (un-onboard a server)

> **Not verified in the lab:** the rollback behaviour below (what DRS removes together with a source server, and
> what survives) is taken from the AWS DRS documentation and the design, not from a tested un-onboard run.
> Check each item after you reverse it.

There is no single un-onboard command. `onboard.sh` creates the pieces below; reverse each one you want
gone. Nothing in onboarding changes ONTAP (igroups, LUNs and volumes are untouched; drill clones are removed
by the orchestrator when each drill instance terminates).

| Created by onboarding | How to reverse it |
|---|---|
| DRS agent and source server | Terminate any drill or recovery instances (`aws drs terminate-recovery-instances --recovery-instance-ids <ids>`), then `aws drs disconnect-source-server --source-server-id <s-id>` and `aws drs delete-source-server --source-server-id <s-id>`. Uninstall the AWS Replication Agent from the server by following the AWS DRS documentation. |
| Replication and launch settings on that source server | Removed with the source server. |
| Post-launch action | Removed with the source server. The action id was also saved in `scripts/.launch-action-id-<source-server-id>` (git-ignored); delete that local file. |
| EC2 launch template version (a new default version) | The version stays after the source server is gone; delete it in EC2 if wanted. |
| Host record `<prefix>/host/<HOSTNAME>` | `aws ssm delete-parameter --name <prefix>/host/<HOSTNAME>` |
| Disk reports `<prefix>/disks/<instance-id>` | `aws ssm delete-parameters --names ...` for the names under `<prefix>/disks` |
| Orchestrator module (Lambda, SSM documents, security groups, IAM, SNS, EventBridge rules) | `terraform -chdir=examples/existing destroy`. This also removes the TCP 3260 rules it created when `create_recovery_iscsi_rules=true`. |
| The `drs-fsxn:host` tag (set by `onboard`) | Remove it from the instance. |

Destroying the module while a drill instance still exists leaves its clones behind: terminate drills first.
