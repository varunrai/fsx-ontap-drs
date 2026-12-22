# Onboarding an existing server

This guide adds drill-aware DR to a Windows EC2 server that already exists, using your existing Multi-AZ FSxN
file system, VPC and subnets. For a throw-away environment in a fresh account use the [lab guide](./lab-guide.md).

**What changes on the server:**
- The DRS agent is installed, replicating the boot disk only.
- The instance gets the EC2 tags `drs-fsxn:host` and `drs-fsxn:deployment=<name_prefix>`. The second enrols the
  server in this deployment's 30-minute `DiskReport` SSM association
  ([#317](https://github.com/varunrai/fsx-ontap-drs/issues/317)), which runs a PowerShell document as SYSTEM: it rewrites `C:\ProgramData\FsxnDr\FsxnDr.ps1`, reads
  the iSCSI disks and drive letters, and writes `<prefix>/disks/<instance-id>` with `ssm:PutParameter` (best
  effort). It does not log in, log out, mount or write to any disk.
- Only with `--boot-login`: a SYSTEM startup task `FsxnBootLogin` and `C:\ProgramData\FsxnDr\boot-login.json`
  are added and the saved iSCSI logins are removed; the live sessions stay up ([boot login](#boot-login)).
- Nothing else on the server changes: no disk is touched, and every file is under `C:\ProgramData\FsxnDr`.

**What changes elsewhere:**
- **ONTAP, on the host's volume** (unless `--no-ladder`): the snapshot policy is replaced by the shared
  `drsfsxn_ladder` policy and snapshot locking is turned on. Locking cannot be turned off again, and a locked
  snapshot, its volume and the file system cannot be deleted before the lock expires ([ladder](#ladder)). igroups,
  LUNs and LUN maps are not changed.
- **FSx:** the host's volumes get the tag `drs-fsxn:protect=true` (the AWS Backup selection).
- **DRS:** a source server with per-server replication settings, launch settings, a new default version of the EC2
  launch template and a post-launch action.
- **SSM Parameter Store:** the host record `<prefix>/host/<HOSTNAME>` and the progress record
  `<prefix>/onboarding/<HOSTNAME>`; later the hourly check's samples under `<prefix>/ladder/`.

<a id="operator-machine"></a>Everything runs from an operator machine with bash >= 4.4 (macOS ships 3.2), the AWS
CLI v2, `jq`, `uuidgen` (`configure-drs.sh`), Python 3 and Terraform >= 1.5, with AWS credentials for the target
account. The scripts reach the server through SSM Run Command. Use Linux, macOS with a newer bash, or WSL on Windows;
Git Bash is not supported (it has no `uuidgen`, and it rewrites `/drs-fsxn/...` arguments into Windows paths). The
shell scripts need LF line endings; the repository's `.gitattributes` checks them out that way on every OS.

## Check the prerequisites first

```bash
scripts/check-prereqs.sh --region <region> --mode existing --instance-id <instance-id> --fsx-id <fs-id> \
  --ontap-secret-arn <arn>
```

It prints `PASS` for what exists, `WARN` for what is recommended or could not be checked, and `FAIL` for what is
required and missing, then a summary. It checks:

- **The operator machine:** bash >= 4.4, AWS CLI v2, `jq`, Python 3, `uuidgen`, Terraform (>= 1.5, or >= 1.9 for the
  lab), LF line endings in every script, and that it is not Git Bash. For a missing tool it shows the exact install command (a
  package manager command, or the official AWS CLI and HashiCorp downloads, the Terraform one checked against its
  published SHA-256) and asks before running it; `--yes` answers for you, `--no-install` only reports. It then
  checks the machine again.
- **AWS access:** the Region and working credentials.
- **AWS permissions:** each group of actions the mode needs (running drills and onboarding; deploying the module;
  building the lab), simulated against your identity's IAM policies with `iam:SimulatePrincipalPolicy`. It reports the
  missing actions by name. The simulation covers identity policies and permission boundaries, not SCPs or
  resource-level conditions, and it needs `iam:SimulatePrincipalPolicy` (and `iam:GetRole` for SSO roles); without
  it the result is a `WARN` and you check by hand. `scripts/check-prereqs.sh --mode existing --list-actions`
  lists the actions, and `--print-policy` prints them as IAM policy JSON (Resource `*`: scope it down). The list is
  built from the AWS calls in `scripts/` and the resource types in `modules/`, so a Terraform provider upgrade can
  need more; `terraform plan` is the final test.
- **AWS DRS:** initialised in the Region, an account-level replication template, and the DRS service roles inside
  their instance profiles.
- **Your inputs:** `terraform.tfvars` exists and its `region` is the Region being checked, and with `--instance-id`, `--fsx-id` and `--ontap-secret-arn` that the
  server is a running Windows instance online in SSM, the file system is Multi-AZ, and the secret exists (its
  content is never read).

Run it again after each fix: in a terminal it waits for you to press Enter and evaluates everything again (`--once`
exits instead). Exit code 0 means nothing required is missing, 1 that something is, 2 a usage error. It does not
replace `preflight.sh`, which judges the server and ONTAP once the module is deployed.

## Before you onboard

Answer these with the customer first. Each answer decides something below; a **Stop** means this design does not
fit and you should not continue.

| # | Question | What the answer decides |
|---|---|---|
| 1 | Which workload runs on the server? | Crash consistency is all this gives ([G-18](validation/evidence.md#g-18)). If the workload needs application-consistent snapshots: **Stop**. Services that must restart after the LUNs attach are handled by the attach step ([G-06](validation/evidence.md#g-06)), so list them. |
| 2 | How many servers, LUNs per server, LUNs per volume, total size? | Several volumes under one host need an ONTAP consistency group, or `preflight` fails. Boot-disk size sets the initial sync time (about 13 MB/s on a t3.large, [L-26](validation/evidence.md#l-26)). |
| 3 | What are the RTO and RPO? | The first lab drills took about 28 minutes, mostly DRS conversion and Windows boot ([L-29](validation/evidence.md#l-29)), and a recovery runs the same steps. The early trigger and boot login shortened the post-launch part ([L-38](validation/evidence.md#l-38), [L-39](validation/evidence.md#l-39)); the DRS part depends on the recovery mode (FAST: about 12.5 minutes in one drill, see the [lab guide](lab-guide.md#operational-notes)). Each source reboot puts replication into rescan and degrades RPO ([L-30](validation/evidence.md#l-30)). If the RTO is shorter than that: **Stop**. |
| 4 | Is protection from a Region or FSxN-level failure, or from a corrupted or deleted LUN, in scope? | Multi-AZ covers AZ loss only ([G-20](validation/evidence.md#g-20)); cross-Region DR is out of scope by decision ([#180](https://github.com/varunrai/fsx-ontap-drs/issues/180)). If Region-level DR is required: **Stop**. A recovery attaches the production LUNs as they are; a corrupted or deleted LUN is restored in place from a locked snapshot by an operator ([restore-lun.sh](lab-guide.md#restore-a-lun-from-a-locked-snapshot)). For file-system loss, add the AWS Backup copy ([Backup copy](#backup-copy-aws-backup)) or keep your own backups. |
| 5 | How often are drills run, and do they need AD, DNS or application clients? | Drills are isolated and have no AD ([G-11](validation/evidence.md#g-11)). Smoke tests that need AD are not supported yet ([#82](https://github.com/varunrai/fsx-ontap-drs/issues/82)). |
| 6 | What production impact is acceptable during a drill? | Set `drill_qos_max_iops` and `drill_qos_max_mbps` (defaults 5000 IOPS and 50 MB/s, [G-08](validation/evidence.md#g-08)). In the lab the 50 MB/s cap held clone writes there for -13 % production IOPS. |
| 7 | Is IP preservation required on recovery? | The recovery instance runs in the DR AZ subnet, so its IP differs from the source (this repository does not preserve it); plan a DNS update step in the recovery runbook. |
| 8 | Is CHAP in use? How many sessions per target? Any WSFC or shared igroups? | WSFC or shared igroups: **Stop** (IQN rotation assumes one host per IQN). Two sessions per LIF are expected. CHAP for production initiators is not supported yet ([#22](https://github.com/varunrai/fsx-ontap-drs/issues/22)). |
| 9 | Which FSxN ONTAP version and snapshot policies? | Several volumes need a consistency-group snapshot ([G-09](validation/evidence.md#g-09)), and such a host gets no locked restore points ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)): put the LUNs in one volume to have them. Drills clone the newest locked ladder snapshot by default (`snapshotSelection`: `newestLocked`, `matchDrsPit`, `lastVerifiedGood` or `latest`, [architecture](./architecture.md#drill-prepare)). Note the existing snapshot policies: the [ladder](#ladder) replaces the volume's policy (one-volume hosts only). |
| 10 | Who triggers a recovery? Is stopping the source EC2 automatically acceptable? | Decide who may set `allowFenceStop=true`; a real recovery fails closed without it ([G-02](validation/evidence.md#g-02), [#81](https://github.com/varunrai/fsx-ontap-drs/issues/81)). |
| 11 | May SSM run PowerShell as SYSTEM on the host and write under `C:\ProgramData\FsxnDr`? | The DRS agent install and the disk report need it. If not, install the agent by hand and skip the disk report. |
| 12 | SSM and AWS APIs through NAT or VPC endpoints? May the Lambda run in the VPC? | NAT is the tested design; endpoints are an option ([#26](https://github.com/varunrai/fsx-ontap-drs/issues/26)). The Lambda subnets must route to the FSxN management endpoint ([G-07](validation/evidence.md#g-07)). |
| 13 | Do governance or tagging policies stop or retag instances? | Pass the tags your policy requires in the module's `tags` so its resources comply. A policy that stops an untagged source stalls replication ([L-20](validation/evidence.md#l-20)); see [#25](https://github.com/varunrai/fsx-ontap-drs/issues/25) for alarms. |

## Prerequisites

**The server**
- A Windows Server EC2 instance: C: on EBS, every data disk an iSCSI LUN on the FSxN file system.
- **SSM-managed:** SSM Agent running and an instance profile with the SSM core policy. If it is not,
  `preflight` warns and installing the DRS agent becomes a **manual step** (boot disk only; see
  `scripts/install-drs-agent.sh` for the installer call), because `onboard.sh` installs it over SSM.
- **The instance role also allows the DRS agent and the disk report.** The installer runs without access keys, so the
  agent registers with the instance role: attach the AWS managed policy
  `service-role/AWSElasticDisasterRecoveryEc2InstancePolicy`. For the drive letters on the status page, add the
  module output `disk_report_policy_json` as an inline policy (it allows `ssm:PutParameter` on `<prefix>/disks/*`
  only). `examples/lab` does both for its sources ([iam.tf](../examples/lab/iam.tf)).
- **MPIO claims iSCSI devices.** On the host: `Install-WindowsFeature Multipath-IO`, reboot, then
  `Enable-MSDSMAutomaticClaim -BusType iSCSI -Confirm:$false` (without `-Confirm:$false` the cmdlet prompts and
  fails in an SSM session even though the claim is applied).
- **The Microsoft iSCSI service is running:** `Set-Service MSiSCSI -StartupType Automatic; Start-Service MSiSCSI`.
  On a fresh server it is stopped, the host has no initiator IQN, and preflight cannot read it.
- **Two iSCSI sessions to every LIF, with portals bound to the host's own IP** (4 paths per disk on a two-LIF
  file system; preflight warns on fewer). Per LIF, run `New-IscsiTargetPortal -TargetPortalAddress <lif>
  -InitiatorPortalAddress <host-ip>` and two `Connect-IscsiTarget -NodeAddress <target> -TargetPortalAddress <lif>
  -InitiatorPortalAddress <host-ip> -IsMultipathEnabled $true -IsPersistent $true`. A portal created without
  `-InitiatorPortalAddress` (the iSCSI GUI default) is replaced on a recovered instance, but bind it correctly on
  the source.
- **The host IQN is mapped to its LUNs in an ONTAP igroup.** One host per IQN; shared igroups and WSFC are unsupported.
  No other igroup may map the same LUNs to another initiator: a recovery and a restore check every igroup that maps
  the host's LUNs and fail closed on one ([#278](https://github.com/varunrai/fsx-ontap-drs/issues/278)).
- **The tag `drs-fsxn:host=<HOSTNAME>`** (upper-case short computer name). `scripts/onboard.sh` sets it, writing
  only when it is missing or different, so the operator needs `ec2:DescribeTags` and `ec2:CreateTags` on the
  instance. For a server onboarded another way, set it by hand:
  `aws ec2 create-tags --resources <instance-id> --tags Key=drs-fsxn:host,Value=<HOSTNAME>`.
- **The tag `drs-fsxn:deployment=<name_prefix>`**, also set by `scripts/onboard.sh`. The `DiskReport` association
  targets it, so two deployments never run each other's. A server onboarded before this tag existed gets it when
  `onboard.sh` runs again (it changes nothing else on an onboarded server); until then its drive letters on the
  status page are not refreshed. By hand: `aws ec2 create-tags --resources <instance-id> --tags
  Key=drs-fsxn:deployment,Value=<name_prefix>`.
  The orchestrator may stop an instance only if it carries this tag; without it a real recovery with a running
  source fails closed ([safety-model](./safety-model.md#fail-closed-rules)).

**FSx for NetApp ONTAP**
- **Multi-AZ**, in the same Region as the DR target (`preflight` fails on anything else).
- An **ONTAP consistency group** if the host has several volumes (`preflight` fails without one).
- A Secrets Manager secret with the ONTAP credentials as JSON with the keys `username` and `password`. The
  module only reads it; it never creates one. If the secret is encrypted with a customer managed KMS key, list the
  key's ARN in `secret_kms_key_arns`: the module then grants `kms:Decrypt` on it, only through Secrets Manager
  ([#315](https://github.com/varunrai/fsx-ontap-drs/issues/315)). Without it the apply still succeeds and the first
  drill or recovery fails on the secret read. The password must stay current: the FSx admin password can be changed
  outside Terraform, and the orchestrator then gets HTTP 401 from ONTAP.
- **A route from the Lambda to the ONTAP management endpoint.** On Multi-AZ FSxN the management endpoint is a
  floating IP routed only through the file system's `RouteTableIds`, so the route tables of the subnets in
  `lambda_subnet_ids` **must be listed there**. Do not manage those route tables in Terraform with inline `route`
  blocks: Terraform then deletes the routes FSxN injected and the Lambda loses the endpoint ([G-07](validation/evidence.md#g-07), [L-3](validation/evidence.md#l-3)). Use
  separate `aws_route` resources for any routes you add.

**AWS DRS**
- DRS is initialised in the Region (`aws drs initialize-service`) and an account-level replication configuration
  template exists, with the staging subnet in the DR AZ. `examples/lab` can create it
  (`manage_drs_replication_template`); `examples/existing` does not.
- The DRS service roles exist inside their instance profiles (`install-drs-agent.sh` checks this).

The Lambda's own network and IAM are created by the module. Its subnets need a route to the FSxN management
endpoint and to the AWS APIs (NAT or VPC endpoints, see [cost.md](./cost.md)).

**The operator**
- Whoever starts drills and recoveries (in the console or with `drs-test.sh`) needs the module's operator policy,
  the output `drs_operator_policy_arn`. DRS launches the instance and sends the post-launch command with the caller's
  credentials, so the policy allows `iam:PassRole` of the recovery role to EC2 and `ssm:SendCommand` with the
  `PostLaunchTrigger` document ([G-26](validation/evidence.md#g-26)). Add it to the DRS console or launch
  permissions the operator already has. Without `iam:PassRole` every launch fails. Without `ssm:SendCommand` DRS does
  not send its post-launch command and shows no post-launch status for the job; the orchestrator's early trigger
  still attaches.
- The scripts call the AWS CLI with your credentials: `lambda:InvokeFunction` on the orchestrator, SSM Run Command
  and parameters under the deployment's prefix, DRS, EC2 (describe, tags, launch template versions, reboot for
  `--verify-reboot`) and FSx (describe, `fsx:TagResource` on the host's volumes). The narrower grants the
  scripts depend on are named where they are used: `ec2:CreateTags` ([below](#prerequisites)),
  `ssm:PutParameter` on `<prefix>/onboarding/*` ([step 3](#3-onboard)) and `ssm:GetParameter` on
  `<prefix>/backends` ([several file systems](#several-file-systems-on-one-orchestrator)).

## The four steps

### 1. Deploy the orchestrator module

```bash
cd examples/existing
cp terraform.tfvars.example terraform.tfvars    # git-ignored; edit it
terraform init && terraform apply
cd ../..
```

Set: `region`, `environment`, `vpc_id`, `lambda_subnet_ids`, `dr_subnet_id`, `recovery_security_group_ids`,
`fsxn_security_group_id`, `fsxn_management_ip`, `svm_name` and `ontap_secret_arn` (or `file_systems` instead of
the four file-system values, [below](#several-file-systems-on-one-orchestrator)). Optional: `name_prefix` (default
`drs-fsxn`), `fsx_file_system_id`, `ontap_verify_tls`, `create_recovery_iscsi_rules`, `drill_ttl_hours`
(default 72), `drill_qos_max_iops`, `drill_qos_max_mbps`, `alert_email`, `tags`, and the hosted status page's
`enable_status_page`, `status_ontap_secret_arn` and `status_ontap_host`.

`examples/existing` also passes the module's tuning inputs through, with the module's defaults
([#312](https://github.com/varunrai/fsx-ontap-drs/issues/312)): `lock_max_hours` (840), `verified_lock_hours`
(840), `verified_warn_hours` (48), `anomaly_growth_pct` (20), `enable_early_trigger` (true), `status_discovery_*`
and the status page's thresholds and cache. Set them in `terraform.tfvars`. In a dev or test account keep
`lock_max_hours` small: a locked snapshot blocks deleting its volume until it expires. Every input is listed in
[workflow.md](./workflow.md#module-inputs).

- `create_recovery_iscsi_rules` (default `true`): the module adds an FSxN security group ingress rule for TCP 3260
  from each group in `recovery_security_group_ids`, so a recovered instance can reach its LUNs. Set it to `false`
  if such rules already exist, or the apply fails on a duplicate rule.
- `ontap_verify_tls` (default `true`): FSxN presents a self-signed certificate by default, so verification fails
  until you install a CA-signed one on the SVM. Set `false` only knowingly ([SECURITY.md](../SECURITY.md)).
- `enable_lab_actions` (default `false`) enables the mutating lab-only Lambda actions `lab_setup` and
  `lab_cleanup`. It is a module input only; leave it off outside the lab.

The example's outputs use the lab's names, so the scripts read them when `TF_DIR=examples/existing`.

### 2. Preflight

```bash
export TF_DIR=examples/existing
scripts/preflight.sh <instance-id> --fsx-id <fs-id> [--cg <name>] [--svm <name>] [--iqn <iqn>] [--region <region>] \
  [--backend <name>]
```

Read-only. Each line is `PASS`, `WARN` or `FAIL`, and the exit code is 1 if anything failed. It checks:

- **Fails** when FSxN is not Multi-AZ (or its type cannot be read), MPIO is not claiming iSCSI, no LUNs are mapped
  to the host IQN, a supplied `--iqn` differs from the IQN the server reports
  ([#279](https://github.com/varunrai/fsx-ontap-drs/issues/279)), several volumes have no consistency group, an iSCSI LIF does not answer on TCP 3260 from the
  server, or DRS replication is `DISCONNECTED` or `STALLED`.
- **Warns** when the instance is not online in SSM, the host IQN is unknown or a supplied `--iqn` cannot be compared
  with the server's (no SSM), the host has fewer than two sessions
  per LIF, or replication is not yet `CONTINUOUS`.

Where the facts come from:
- Guest facts (MPIO, IQN, LIF reachability, sessions) come over SSM.
- ONTAP facts (LUN maps, consistency group, LIFs) come from the orchestrator Lambda's read-only `preflight_facts`
  action, so the module from step 1 must be deployed. Without `--svm` it scopes the queries to its own SVM.
  `--iqn` and `--cg` let you supply values instead of discovering them. The server's own IQN is still read over SSM,
  and a supplied `--iqn` that differs (ignoring case) fails the preflight: registering another server's IQN would let
  a recovery of this host fence that server. `onboard.sh` passes its own `--iqn` to preflight, so a wrong one stops
  the onboarding before anything changes.
- A fact that cannot be determined is a **warning**, not a failure, so a run with unknown optional facts still
  exits 0. Read the warnings: if no check passed at all, the summary says `this result is NOT a success`, but the
  exit code is still 0. If ONTAP is unreachable (for example during an FSxN failover), the reads can wait several
  minutes (up to 150 s per category) before the facts are reported unknown.

### 3. Onboard

```bash
export TF_DIR=examples/existing
scripts/onboard.sh --instance-id <instance-id> --hostname <HOSTNAME> --iqn <iqn> --fsx-id <fs-id> \
  [--backend <name>] [--cg <name>] [--settings '<json>'] [--region <region>] [--boot-login [--verify-reboot]] \
  [--ladder <schedule:count:hours,...> | --no-ladder] [--drill]
```

`--hostname` is the Windows computer name (1-15 letters, digits and hyphens). `scripts/onboard.sh --help` lists
the optional overrides. Each step reads the current state first, so a rerun with the same inputs changes nothing.
One exception: a host onboarded before the [ladder](#ladder) existed gets it on its next rerun (pass `--no-ladder`
to keep it off), and snapshot locking, once on, cannot be turned off for that volume. A rerun describes the host
as it is now: a `consistencyGroup` in the host record that the host's volumes are no longer in on ONTAP, with no
`--cg` (or `consistencyGroup` in `--settings`), is removed from the record, and the script says so
([#252](https://github.com/varunrai/fsx-ontap-drs/issues/252)). Operator settings such as `allowFenceStop` and
`volumes` (drive letters) stay until you pass new values. The steps:

1. **Preflight**, aborting on any `FAIL` before anything is changed.
2. **DRS agent**, boot disk only, installed over SSM, with the staging tag `drs-fsxn:deployment=<name_prefix>` (kept
   next to any tags you set) and per-server replication settings (staging in the DR
   subnet, private routing, no public IP, and automatic replication of new disks turned off so a LUN added later is
   not copied, [L-36](validation/evidence.md#l-36)). An existing source server for this instance is reused. It stops if that
   server replicates more than one disk.
3. **Host record** `<prefix>/host/<HOSTNAME>`, written through the Lambda's `register_source` action and validated
   against ONTAP. `--settings '{"allowFenceStop":true}'` adds host-record settings. Then the **locked snapshot
   ladder** ([#180](https://github.com/varunrai/fsx-ontap-drs/issues/180), see below) and the volume tag
   `drs-fsxn:protect=true`.
4. **Launch settings** (`scripts/configure-drs.sh`): the DRS launch configuration, the EC2 launch template (source
   instance type, DR subnet, isolated security group, recovery instance profile) and the post-launch action.

<a id="boot-login"></a>**Boot login (`--boot-login`, recommended).** A source's saved iSCSI logins are copied to every
DRS launch, and the post-launch trigger must remove them and reboot the copy while it is isolated before anything
else (about 1.5 to 2 minutes per drill or recovery, [L-17](validation/evidence.md#l-17)). With `--boot-login`, step 3 first runs the
`SourceBootLogin` document on the source: it registers a SYSTEM startup task (`FsxnBootLogin`) that logs in
without persistence, and only when the instance ID from the instance metadata equals the one in
`C:\ProgramData\FsxnDr\boot-login.json`; then it removes the saved logins. The live sessions stay up. The host record
gets `bootLogin: true`, so a recovered server and a drill instance log in the same way and point the task at their own
instance ID. They log back in after a reboot, such as the restart DRS's post-convert step makes a few minutes into every
OPTIMAL launch ([#166](https://github.com/varunrai/fsx-ontap-drs/issues/166)).
A copy has another instance ID, so it boots with no iSCSI login and the trigger has nothing to remove: in the lab the
identity step went from about 2 min 10 s to about 41 s ([L-38](validation/evidence.md#l-38)).
- `--verify-reboot` reboots the source once and checks that its iSCSI disks come back. Use it in a maintenance window.
- Services that need the LUN drives must start after the task: give them a dependency or a delayed start. In the lab
  the drives were online about 21 seconds after boot.
- To undo it, log in persistently again (`Connect-IscsiTarget ... -IsPersistent $true`), delete the task and
  the file, and set `bootLogin` to false with `scripts/drs-test.sh settings '{"bootLogin":false}'`.

<a id="ladder"></a>**Locked snapshot ladder (`--ladder`, on by default).** Step 3 calls the Lambda's `ensure_ladder`
action. It creates the snapshot policy `drsfsxn_ladder` (or lengthens it: it never lowers a count or a retention and
never drops a schedule), attaches it to the host's volume, turns snapshot locking on and reads both back, failing closed if they did not
take. It then takes one locked snapshot so
a drill works straight away. The default is `hourly:24:24,daily:7:168` (24 hourly snapshots kept 24 hours, 7 daily
kept 7 days); the schedules are ONTAP's own `5min`, `8hour`, `hourly`, `daily` and `weekly`.
- **A locked snapshot cannot be deleted before it expires, and neither can its volume or the file system.** Every
  retention must be within the module's `lock_max_hours` (default 840 hours); `ensure_ladder` refuses anything
  longer before it changes anything. Use small values in test environments; the lab uses `5min:12:1` with
  `lock_max_hours = 3`.
- **Size the volume for the locks.** A locked snapshot keeps every block that was overwritten after it for its whole
  retention, and nothing can free that space early. In the lab a 36 GiB in-place rewrite left 78 GB of snapshot
  space on a 150 GiB volume ([R-F4](validation/evidence.md#r-f4)). Allow for the data the workload rewrites within
  the longest retention, or turn on volume autosize.
- The volume's previous snapshot policy is replaced (it is reported in the output). Snapshots it already made stay.
- **The ladder is watched.** Onboarding stores what the host asked for as its `ladder` baseline. Every hour the
  Lambda checks that the shared policy still covers it, that the volume still uses the policy with locking on, and
  that new ladder snapshots keep coming. If someone shortens a retention, lowers a count, disables or detaches the
  policy, you get `DRS-FSxN LADDER DRIFT <host>` and the status page shows "Locked snapshots" as critical. Fix it by
  re-running this script with the same `--ladder`: it lengthens the policy again and never shortens a lock
  ([drift check](architecture.md#drift-check-202)). How the ladder works as a whole:
  [architecture](architecture.md#locked-restore-points-the-ladder).
- **One volume per host.** ONTAP cannot lock snapshots on a volume that belongs to a consistency group ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)). A locked ladder therefore needs all of the host's LUNs in one volume,
  outside any consistency group; a volume snapshot is consistent across the LUNs in it. `onboard.sh` refuses the
  ladder, before it changes anything, when the LUNs span volumes, when `--cg` is given, or when preflight finds the
  host's one volume in a consistency group; `ensure_ladder` refuses such a volume too. A host whose LUNs span volumes keeps consistency-group snapshots
  ([G-09](validation/evidence.md#g-09)), not locked: onboard it with
  `--no-ladder --cg <consistency group> --settings '{"snapshotSelection":"latest"}'`; `onboard.sh` checks the
  consistency group and `latest` before it changes anything, and names the group preflight found. Its independent
  copy is then the AWS Backup copy only, and the hourly anomaly check skips it (it watches locked restore points).
- **Hosts onboarded before #196 whose LUNs span volumes** keep a record without `latest`: their drills fail closed
  and the status page shows "Locked snapshots" as critical. Set `latest` with
  `scripts/drs-test.sh settings '{"snapshotSelection":"latest"}'`, or move the LUNs into one volume and onboard
  again with the ladder. Until then the daily sweep lists the host under missing restore points.
- The host's FSx volumes are tagged `drs-fsxn:protect=true` for the AWS Backup copy, with or without the ladder.
  Only volumes on the orchestrator's own SVM are tagged, so a volume of the same name in another SVM of the file
  system is left alone.
- `--no-ladder` skips the ladder; drills then need `snapshotSelection=latest` in the host record.
- **Anomaly threshold.** Every hour the Lambda compares each volume's snapshot space with an hour earlier. Growth of
  `anomaly_growth_pct` (default 20) percent of the volume per hour freezes the host's verified restore point and
  sends an alert. A workload that rewrites much of its volume in an hour (bulk loads, index rebuilds,
  defragmentation) can trip it: watch the first weeks and raise the value if needed (`anomaly_growth_pct` in `terraform.tfvars`). To clear an anomaly
  after checking the host:
  `aws lambda invoke --function-name <orchestrator> --cli-binary-format raw-in-base64-out --payload
  '{"action":"clear_anomaly","hostname":"APP01","confirmHostname":"APP01","reason":"bulk load, checked"}' out.json`.

`--drill` runs a first drill afterwards. Replication needs time to reach `CONTINUOUS` after the agent install
(about 55 minutes for 35 GiB in the lab); start the first drill only after that.

**Watch it on the status page.** `onboard.sh` writes a progress record to `<prefix>/onboarding/<HOSTNAME>` at each
step, when it finishes and when it fails (with the step and the error), including a summary of the preflight
result. The status page's **Onboarding & readiness** tab (`#readiness`) shows it live, then keeps checking the host
afterwards ([status-page.md](./status-page.md#onboarding-and-readiness)). The write is best effort: without
`ssm:PutParameter` on `<prefix>/onboarding/*` the script logs one line and carries on. Grant it to the operator to
get the live view.

**Known limitation:** the DRS source server is matched by EC2 instance id. If another live source server already
uses the same short hostname under a different instance id, `onboard.sh` stops with an "ambiguous hostname" error
rather than act on the wrong server. Rename the host or disconnect the other source server first.

### 4. Drill

```bash
export TF_DIR=examples/existing DRS_FSXN_HOST=<HOSTNAME> DRS_FSXN_SRC=<instance-id>
scripts/drs-test.sh drill
```

This starts a drill, waits for the launch and the post-launch action, and prints the drill instance id. Then:

- `scripts/drs-test.sh inspect <instance>` and `verify <instance>` show the iSCSI sessions, IQN, MPIO paths and disks.
- `scripts/drs-test.sh prod-check` confirms the source is still healthy. It writes a marker line to
  `D:\drs-marker.txt` on the source, so use it only if that is acceptable.
- `scripts/drs-test.sh terminate <instance>` ends the drill and waits for the clones to be removed. An instance from
  a real recovery, which may be serving production, needs `CONFIRM=yes`, and an id that is not a DRS recovery
  instance is refused ([#321](https://github.com/varunrai/fsx-ontap-drs/issues/321)).

A real recovery (`CONFIRM=yes scripts/drs-test.sh recovery`) modifies production igroups. Read the
[safety model](./safety-model.md) first, set `allowFenceStop` if the old source may still be running (also
possible at onboarding with `--settings '{"allowFenceStop":true}'`), and see the
[lab guide](./lab-guide.md#run-drills-and-recovery) for the recovery and [failback](./lab-guide.md#failback) procedure.

### Backup copy (AWS Backup)

The locked snapshots live on the file system they protect. For the loss of a volume or the file system, deploy
`modules/backup` next to the orchestrator: `enable_backup = true` in `examples/existing` (with `backup_*` inputs for
the settings below), or the module in your own root module. It backs up every FSx
volume tagged `drs-fsxn:protect=true` (onboarding sets the tag) to a vault, and optionally copies each recovery
point to a logically air-gapped vault and to a vault you name in another account or Region.

```hcl
module "backup" {
  source         = "../../modules/backup"
  name_prefix    = "drs-fsxn"
  retention_days = 35
  air_gapped     = true   # recovery points cannot be deleted before air_gapped_retention_days
}
```

- The defaults: a backup every 6 hours (`schedule`, AWS Backup cron in UTC) kept 7 days (`retention_days`);
  `air_gapped_retention_days` (at least 7), `copy_to_vault_arn` and `copy_retention_days` (35) for the copies. The
  module's outputs are `vault_name`, `vault_arn`, `air_gapped_vault_arn`, `plan_id`, `restore_role_arn` and
  `failed_jobs_rule_name`.
- Failed jobs alert: with `alert_failed_jobs = true` and `alert_topic_arn` (the orchestrator's `sns_topic_arn` in both
  examples), a backup
  job of the vault that ends `FAILED`, `ABORTED` or `EXPIRED`, and a copy job out of it that ends `FAILED`, are
  published to that topic. The orchestrator's topic lets EventBridge rules of the account publish.
- Never set `force_destroy` outside a test environment: a destroy would take the recovery points with it.
- An air-gapped vault cannot be deleted before its recovery points reach their minimum retention, and it bills
  until then.
- **The copy to an air-gapped vault needs the file system encrypted with a customer managed KMS key.** FSx for ONTAP
  is not fully managed by AWS Backup, and on the AWS managed key every copy job fails with "Cannot share backup …, it
  is not Customer KMS key Encrypted" (seen in the lab, 2026-12-15,
  [#205](https://github.com/varunrai/fsx-ontap-drs/issues/205)). A file system's key is chosen when it is created and
  cannot be changed. A copy to a vault in another account may need the same; that is not tested.
- Prove the copy restores: `scripts/backup-restore-test.sh --volume-id <fsvol-id> --vault <vault_name>
  --role-arn <restore_role_arn> --yes` restores the newest recovery point to a scratch volume, compares the LUNs and
  deletes it (only the scratch volume of that run, by its exact name). The script reads `--vault` and `--role-arn`
  from the Terraform outputs `backup_vault_name` and `backup_restore_role_arn` when they exist; both examples have
  them (`examples/existing` with `enable_backup`). In your own root module, pass them or add those outputs. Run it monthly: the status
  page warns after 30 days. With several file systems on one orchestrator
  it reads the LUNs and records the result through the volume's own file system (the registry entry with its FSx
  id). A real restore is in the [lab guide](lab-guide.md#restore-from-the-aws-backup-copy).

### Several file systems on one orchestrator

When the module serves several file systems (`file_systems`, [#125](https://github.com/varunrai/fsx-ontap-drs/issues/125)),
the scripts need to know which one a server is on. Name it with `--backend <name>` (`onboard.sh`, `preflight.sh`,
`backup-restore-test.sh`; `drs-test.sh --backend <name> <command>`) or `DRS_FSXN_BACKEND=<name>`. The scripts read
the backend registry, `<param_prefix>/backends` (the operator needs `ssm:GetParameter` on it; it holds the ONTAP
secret ARNs, never the secrets), for that file system's host-record prefix and FSx id.

- An `--fsx-id` you pass selects the file system with that id, so `--backend` can be left out then. The Terraform
  default `fsx_file_system_id` never selects one. One file system with several SVMs is several entries with the same
  FSx id: the id cannot choose, so the script stops, names the entries and asks for `--backend`
  ([#237](https://github.com/varunrai/fsx-ontap-drs/issues/237)).
- With several file systems and no name, the script stops before it changes anything and lists the names. It never
  falls back to `default` on its own.
- With one file system, or a deployment without `file_systems`, no name is needed or sent. The scripts still read
  `<param_prefix>/backends` to find that out (a missing parameter means one file system), so an operator whose IAM is
  scoped per parameter needs `ssm:GetParameter` on it in every deployment; an access error stops the script.
- `drs-test.sh inspect <instance>` and `terminate` never send a name, also when one is set: the Lambda finds the
  instance's file system itself.

What one orchestrator for several file systems does not do (yet):

- **Recovery security groups are one list for the whole deployment.** `recovery_security_group_ids` is applied to
  every recovered server, whatever its file system, and every file system's security group accepts iSCSI from each
  group in it ([#257](https://github.com/varunrai/fsx-ontap-drs/issues/257)). Serve file systems from one
  orchestrator only when their servers may get the same production groups on recovery.
- **The other module settings are one value too:** `drill_ttl_hours`, `lock_max_hours`, `verified_lock_hours`,
  `anomaly_growth_pct`, `drill_qos_max_iops` / `drill_qos_max_mbps`, `enable_early_trigger`, `alert_email` and
  `ontap_verify_tls` apply to every file system.
- **A server's LUNs are on one file system.** A workload that spreads its LUNs over two file systems is on hold
  ([#240](https://github.com/varunrai/fsx-ontap-drs/issues/240)). Several servers may share a file system, on one SVM
  or on two (two registry entries with the same FSx id).
- **One Lambda can read every file system's ONTAP secret.** That is a wider blast radius than one deployment per file
  system; the owner chose it ([#125](https://github.com/varunrai/fsx-ontap-drs/issues/125)). The role may read exactly
  the registry's secrets, no wildcard.

### Moving several deployments into one

This is for a deployment that runs one copy of `modules/orchestrator` per file system today: one `name_prefix`, one
Lambda, one set of SSM documents and one DRS post-launch action per file system. After the move one copy (the
**survivor**) serves every file system and the others (the **retired** copies) are gone. Host records, onboarding
progress and backup-test results stay where they are; nothing on ONTAP or on the servers changes.

**Check before you start:**

1. All copies are in one account, Region and VPC. The survivor's Lambda subnets must reach every file system's
   management IP (each file system lists their route tables in its `RouteTableIds`,
   [G-07](validation/evidence.md#g-07)), and its `dr_subnet_id` is where every recovered and drill instance will run.
2. The copies have the same `recovery_security_group_ids`, or every server may get the union of them on recovery
   (see the first limit above). If not, keep them apart until [#257](https://github.com/varunrai/fsx-ontap-drs/issues/257)
   is fixed.
3. The deployment-wide settings above are acceptable at the survivor's values for every file system.
4. Nothing is in flight: no DRS job is running (`aws drs describe-jobs`), no drill or recovery instance exists
   (`aws drs describe-recovery-instances`), and no `drl_*` drill clone is left on any file system
   (`drs-test.sh inspect` against each copy). The retired copy's teardown removes drill clones; once it is
   destroyed, nothing will.
5. Note each retired copy's `name_prefix` (its `param_prefix` output, `/<name_prefix>`), and which servers it
   protects (`<prefix>/host/*`).

**Steps.** Run them in one window. Between steps 2 and 4 a server on a retired copy cannot be launched usefully: its
launch template and post-launch action name resources step 2 deleted, so a DRS launch fails or gets no attach. If a
real recovery is needed in that window, finish step 4 for that server first.

1. **Write the survivor's `file_systems`.** Its own file system is `default` (no `param_prefix`; its records, rules
   and tags stay where they are). Each retired copy's file system gets an entry named after it, with
   `param_prefix = "/<retired name_prefix>"`, so the orchestrator finds its host records where they are:

   ```hcl
   file_systems = {
     default = { management_ip = "…", svm_name = "svm1", ontap_secret_arn = "…", security_group_id = "sg-…", file_system_id = "fs-…" }
     fs2     = { management_ip = "…", svm_name = "svm2", ontap_secret_arn = "…", security_group_id = "sg-…", file_system_id = "fs-…",
                 param_prefix = "/drs-fsxn-fs2" }   # the retired copy's name_prefix
   }
   ```

   A record that names no backend belongs to the only backend on its prefix, so no record is rewritten
   ([architecture](architecture.md#several-file-systems-backends-125)). Two entries for two SVMs of one file system
   share its security group: set `manage_security_group_rules = false` on all but one. Keep the retired copy's
   `status_ontap_secret_arn` on its entry if its hosted status page had one. Do not apply yet.
2. **Destroy each retired copy** (`terraform destroy` in its own root, or remove its module block and apply). It
   removes the retired Lambda, its SSM documents, its isolated, drill-iSCSI and Lambda security groups, and the
   iSCSI and ONTAP REST rules it added to its file system's security group. Destroying first matters: the survivor
   adds iSCSI rules from the same recovery groups, and AWS refuses a duplicate rule. It also keeps two Lambdas from
   acting on the same servers. Its CloudWatch log groups and SNS topic go with it; export what you want to keep.
   Its host records, ladder samples and disk reports are SSM parameters written by the Lambda and the servers, not
   by Terraform, so they stay.
3. **Apply the survivor.** `terraform plan` must show no change to the `default` file system's rules or tags, the
   registry parameter `/<name_prefix>/backends` created (or updated, if the survivor already used `file_systems`),
   and new rules on each added file system's security group.
4. **Point each moved server's DRS launch settings at the survivor.** The launch template and post-launch action
   still name the retired copy's isolated security group, instance profile and `PostLaunchTrigger` document, which
   step 2 deleted. `configure-drs.sh` rewrites them from the survivor's outputs (it changes only what differs):

   ```bash
   TF_DIR=<survivor root> DRS_FSXN_HOST=<HOST> DRS_FSXN_SRC=<instance-id> scripts/configure-drs.sh
   ```

   Do not re-run `onboard.sh` for this: it is not needed, and it adds `"backend"` to the host record, which a
   rollback then has to remove.
5. **Let each moved server write its disk report.** Attach the survivor's `disk_report_policy_json` output to the
   server's instance role (it allows `ssm:PutParameter` on `/<survivor name_prefix>/disks/*` only). The retired
   copy's policy allowed its own prefix, so without this the server's disks stay blank on the status page.
6. **Check each moved server** with `TF_DIR` set to the survivor's root (or `DRS_FSXN_FN` and `DRS_FSXN_PREFIX` set to
   its function and prefix): `scripts/preflight.sh <instance-id> --fsx-id <fs-…> --backend <name>` passes;
   `scripts/drs-test.sh --backend <name> inspect` shows the server's sessions; the status page lists each file system
   with its servers and disks (the disk report runs every 30 minutes). Then run one drill per file system
   (`DRS_FSXN_HOST=<HOST> DRS_FSXN_SRC=<instance-id> scripts/drs-test.sh drill`) and check that its teardown removed
   the clones.

**What changes after the move:**

- `ladder_check` keeps a non-`default` file system's samples under `<prefix>/ladder/<name>/` instead of
  `<prefix>/ladder/`. Its first run after the move only stores a sample, so snapshot-growth detection on the moved
  file systems resumes one hour later. The old samples under `<prefix>/ladder/<volume>` can be deleted.
- Disk reports are read from `/<survivor name_prefix>/disks/`. The survivor's `DiskReport` association covers the
  servers tagged `drs-fsxn:deployment=<survivor name_prefix>`: re-tag the moved ones (or run `onboard.sh` against the
  survivor); step 5 lets them write there. The retired copy's `<prefix>/disks/*`
  and its disk-report policy on the servers' roles can be deleted.
- Scripts and operators use the survivor's `TF_DIR`, `DRS_FSXN_FN` and `DRS_FSXN_PREFIX`, and name the file system
  with `--backend` or `DRS_FSXN_BACKEND`. Alerts for every file system go to the survivor's SNS topic.
- The hosted status page of a retired copy is gone; the survivor's page (`enable_status_page`) shows every file
  system.

**Rollback** (before you delete anything in "What changes"), in this order, for the same duplicate-rule reason as
step 2: remove the copy's entry from the survivor's `file_systems` and apply the survivor; re-apply the retired copy
as it was; run `configure-drs.sh` for its servers with the retired copy's `TF_DIR`; attach its disk-report policy
again if you removed it. If a server was registered again with `--backend` meanwhile, remove the `"backend"` key from
its host record first: a single-form copy refuses a record that names another backend.

## Environment overrides

The scripts read their targets from the Terraform outputs in `TF_DIR` (default `examples/lab`). To override
them, or to run without Terraform state:

| Variable | Purpose |
|---|---|
| `TF_DIR` | Directory whose Terraform outputs are read (`examples/existing` for your own server) |
| `REGION` | Region (otherwise a Terraform output `region`, then `AWS_REGION` / `AWS_DEFAULT_REGION`) |
| `DRS_FSXN_FN` | Orchestrator Lambda function name |
| `DRS_FSXN_PREFIX` | Deployment SSM parameter prefix (`/<name_prefix>`; the backend registry and disk reports live there) |
| `DRS_FSXN_BACKEND` | The file system's registry name when the orchestrator serves several ([above](#several-file-systems-on-one-orchestrator)) |
| `DRS_FSXN_HOST` | Host name, for `drs-test.sh`, `configure-drs.sh`, `install-drs-agent.sh` |
| `DRS_FSXN_SRC` | Source EC2 instance id, for the same scripts |

The names are namespaced on purpose: generic `HOST`, `SRC`, `FN` and `PREFIX` are **ignored**, so a stray `HOST`
exported by your shell can never select the server. `onboard.sh` sets the `DRS_FSXN_*` variables for the scripts it
calls, so you need them only for later `drs-test.sh` runs. `configure-drs.sh` also accepts `DR_SUBNET_ID`,
`ISOLATED_SG_ID`, `RECOVERY_INSTANCE_PROFILE`, `POST_LAUNCH_DOC`, `DRS_FSXN_SID`, `INSTANCE_TYPE` and
`LAUNCH_SUBNET_ID`.

## Rollback (un-onboard a server)

> **Not verified in the lab:** what DRS removes together with a source server, and what survives, is taken from
> the AWS DRS documentation and the design, not from a tested un-onboard run. Check each item after you reverse it.

There is no single un-onboard command. Reverse each piece you want gone. Onboarding leaves igroups, LUNs and LUN maps
as they were; on ONTAP it changes only the host volume's snapshot policy and locking (the ladder, below). Drill clones
are removed by the orchestrator when each drill instance terminates.

| Created by onboarding | How to reverse it |
|---|---|
| Locked snapshot ladder on the host's volume | Attach the volume's previous snapshot policy again (onboarding printed it) or `none`: `volume modify -vserver <svm> -volume <vol> -snapshot-policy <policy>`. **Snapshot locking stays on** for that volume, and the locked snapshots that exist stay until their locks expire; so does the volume, and the file system. Leave the shared `drsfsxn_ladder` policy while other hosts on the SVM use it. |
| Volume tag `drs-fsxn:protect=true` | `aws fsx untag-resource --resource-arn <volume ARN> --tag-keys drs-fsxn:protect`, or the AWS Backup plan keeps backing the volume up. |
| Boot login (`--boot-login` only) | See [boot login](#boot-login): log in persistently again, then delete the `FsxnBootLogin` task and `C:\ProgramData\FsxnDr\boot-login.json`. |
| DRS agent and source server | Terminate any drill or recovery instances (`aws drs terminate-recovery-instances --recovery-instance-ids <ids>`), then `aws drs disconnect-source-server --source-server-id <s-id>` and `aws drs delete-source-server --source-server-id <s-id>`. Uninstall the AWS Replication Agent from the server as the AWS DRS documentation describes. |
| Replication settings, launch settings and post-launch action | Removed with the source server. Delete the local file `scripts/.launch-action-id-<source-server-id>` that saved the action id (`lab-down.sh` does this for the lab sources). |
| EC2 launch template version (a new default version) | It stays after the source server is gone; delete it in EC2 if wanted. |
| Host record `<prefix>/host/<HOSTNAME>` | `aws ssm delete-parameter --name <prefix>/host/<HOSTNAME>` |
| Disk reports `<prefix>/disks/<instance-id>` | `aws ssm delete-parameters --names ...` for the names under `<prefix>/disks` |
| Progress record `<prefix>/onboarding/<HOSTNAME>` | `aws ssm delete-parameter --name <prefix>/onboarding/<HOSTNAME>` |
| Ladder-check samples `<prefix>/ladder/<volume>` (written hourly after onboarding) and backup-test results `<prefix>/backup/<volume>` | `aws ssm delete-parameter` for the host's volumes; a sample of a volume another host still uses is shared with it. |
| Files under `C:\ProgramData\FsxnDr` on the server | Delete the folder once the `drs-fsxn:host` tag is gone (otherwise the disk report writes it again). |
| Orchestrator module | `terraform -chdir=examples/existing destroy`. This also removes the TCP 3260 rules it created. Terminate drills first: destroying the module while a drill instance exists leaves its clones behind. |
| The `drs-fsxn:host` tag | Remove it from the instance. |
