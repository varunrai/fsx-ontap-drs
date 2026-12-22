# Lab guide

The lab builds the whole solution in a fresh AWS account so you can watch a drill and a recovery. It uses the
same Terraform module (`modules/orchestrator`) as a real deployment and onboards its Windows source with the same
`scripts/onboard.sh`. It is a lab: it uses a generated `fsxadmin` secret, a NAT gateway and an optional open RDP
CIDR, which must not be copied into production. It costs money while it runs ([cost.md](./cost.md)); run
`scripts/lab-down.sh --yes` when you are done.

## What it creates

- `examples/lab`: a VPC with two AZs, a Multi-AZ FSxN file system with an SVM and volumes (optionally more,
  see `additional_file_systems`), a generated ONTAP admin secret, a NAT gateway in the DR AZ, a Windows Server source instance with its role, and optionally the
  account-level DRS replication template. It calls the orchestrator module for everything else (Lambda, SSM
  documents, EventBridge rules, IAM, SNS, security groups), and `modules/backup` when `enable_backup = true`.
- `scripts/lab-up.sh` then sets up MPIO, two LUNs in one volume and an igroup, formats two lab disks, installs
  the DRS agent (boot disk only), registers the host and configures the DRS launch settings and post-launch action.

## Prerequisites

- AWS credentials with rights to create the above (and DRS, SSM, Lambda, IAM).
- Terraform >= 1.9 (the lab checks one variable against another), AWS CLI v2, `jq`, `uuidgen`, Python 3 and
  bash >= 4.4 on the machine you run it from: Linux, macOS with a newer bash, or WSL, with the scripts checked out
  with LF line endings ([operator machine](./onboarding.md#operator-machine)).
- AWS Elastic Disaster Recovery **initialised in the Region** (`aws drs initialize-service`).
- An account-level DRS replication configuration template. Create one yourself, or set
  `manage_drs_replication_template = true` (default `false`) if DRS is initialised and no template exists yet.
- Room in the VPCs-per-Region quota: the lab creates one VPC.

Check all of this, and install what is missing on your machine, with `scripts/check-prereqs.sh --region us-east-1 --mode lab`
(what it checks: [onboarding](./onboarding.md#check-the-prerequisites-first)). It also simulates the IAM actions the
lab needs against your identity; `--print-policy` prints them as policy JSON for an administrator.

## Configure

```bash
cp examples/lab/terraform.tfvars.example examples/lab/terraform.tfvars    # git-ignored
```

- `creator_tag` (required): the value of the mandatory creator tag.
- `region` (required): the AWS Region for the lab. There is no default: `terraform apply` stops (or asks) until it
  is set, and every script then reads it from the Terraform output `region`. The example file uses
  `ap-southeast-1`, the Region of the validation runs; change it to yours.
- `extra_tags`: the governance tags your account requires on all resources. Use it where governance stops or
  deletes untagged instances, for example `extra_tags = { "owner-name" = "you" }`.
- `additional_source_hostnames`: more Windows source servers next to `source_hostname` (default `APP01`), for
  example `["APP02"]`. Each gets its own instance, volume `<host>_data` holding both LUNs, igroup `ig_<host>` (hyphens
  become underscores in these names) and no consistency group: the locked ladder needs one volume outside any
  consistency group ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)).
- `additional_file_systems`: more **FSx for ONTAP file systems**, each with its own sources, as
  `{ <name> = [hostnames] }`. The default (empty) is one file system with one source. For example
  `additional_source_hostnames = ["APP02"]` and `additional_file_systems = { secondary = ["APP03"] }`: APP01 and APP02
  share the first file system, APP03 has its own. Add more entries for more file systems. Each file system gets its
  own SVM, ONTAP secret and security group, named `<name_prefix>-<name>`, so adding a file system never renames or
  replaces another ([#313](https://github.com/varunrai/fsx-ontap-drs/issues/313)). A lab deployed before that named
  them by position (`<name_prefix>2`, ...): set `additional_file_system_prefixes = { <name> = "<old prefix>" }` to
  keep those names, or the next apply replaces those file systems. **One orchestrator serves them all** with a backend registry
  ([#125](https://github.com/varunrai/fsx-ontap-drs/issues/125), [architecture](./architecture.md#several-file-systems-backends-125)).
  The primary file system is registered as `default` (host records under `/<name_prefix>`, `/drs-fsxn` by default),
  every other one under its own name (`/<name_prefix>-<name>`, for example `/drs-fsxn-secondary`); the names
  `primary` and `default` are reserved. The Terraform output `host_backends` gives each source its file system's
  registry name and the lab scripts use it: `lab-bootstrap.sh`, `lab-up.sh` (it onboards with `--backend <name>`) and
  `lab-down.sh` act on each host's own file system, and `drs-test.sh` for another host:
  `DRS_FSXN_HOST=APP03 scripts/drs-test.sh drill`. The output `backends` lists the registry. With the hosted status
  page, give each extra file system a read-only ONTAP user in `additional_status_ontap`
  (`{ secondary = { secret_arn = "…", host = "" } }`). Each file system adds its FSxN cost; they are created in
  parallel. Keep the names once chosen: renaming one recreates it and moves its host records.
- `additional_svms`: more **SVMs on the primary file system**, each with its own sources, as `{ <name> = [hostnames] }`
  ([#238](https://github.com/varunrai/fsx-ontap-drs/issues/238)). For example `additional_svms = { test = ["APP05"] }`
  adds SVM `svm_test` on the primary file system with source APP05 and its volume there. Each SVM is its own entry
  in the backend registry under its name (`/<name_prefix>-<name>`), so the orchestrator keeps its hosts apart from
  the primary SVM's exactly as it does for another file system. It shares the file system, its ONTAP admin secret and
  its security group; the security group rules stay with `default` (`manage_security_group_rules = false` on the SVM's
  entry). Names may not repeat `primary`, `default` or an `additional_file_systems` name. Both entries have the same
  FSx id, so `--fsx-id` alone cannot choose between them: the scripts stop and ask for `--backend`. With the hosted
  status page, the SVM needs a read-only ONTAP user in `additional_status_ontap` too.
- Optional: `alert_email`, `admin_cidr` (RDP; empty disables it and you use SSM Fleet Manager),
  `source_instance_type` (default `t3.large`), `source_root_volume_gb` (default 35),
  `manage_drs_replication_template`, `fsxn_throughput_mbps`, `fsxn_storage_gb`.
- `lock_max_hours` (default 3): the longest snapshot lock; it bounds how long `lab-down.sh` may have to wait. Keep it
  small.
- `enable_backup` and `backup_air_gapped` (both default `false`): the AWS Backup copy
  ([below](#restore-from-the-aws-backup-copy)).
- `enable_status_page`, `status_ontap_secret_arn`, `status_ontap_host` and `additional_status_ontap`: the hosted
  status page ([status-page.md](./status-page.md#hosted-status-page-optional-off-by-default)).
- `examples/lab/variables.tf` lists the rest with their defaults.

## Bring it up

```bash
scripts/lab-up.sh --dry-run          # print the stages, call nothing
scripts/lab-up.sh [--yes] [--onboard-all] [--boot-login] [--region <region>]
```

`lab-up.sh` runs `terraform init`, `terraform apply` (asks for confirmation unless `--yes`),
`scripts/lab-bootstrap.sh --host <HOST>` for every source in parallel, and `scripts/onboard.sh` for the
primary source. Additional sources are prepared (MPIO, LUNs, iSCSI, lab disks) but not onboarded: `lab-up.sh` prints
their `onboard.sh` command so you can run it and watch the onboarding on the status page. `--onboard-all` onboards
every source, and `--boot-login` onboards with the startup-task login and a reboot check ([onboarding](./onboarding.md#boot-login)). It is resumable: each stage reads the current
state and changes nothing that is already right, so rerun it after any failure.

Times seen in the lab: Multi-AZ FSxN creation about 45 minutes, MPIO setup about 20 minutes, and the initial DRS
sync about 55 minutes for a 35 GiB boot disk (about 13 MB/s, bound by the source's CPU). Wait until DRS
replication is `CONTINUOUS` before the first drill.

To watch the onboarding stage and then the host's readiness, open the [status page](./status-page.md) on the
**Onboarding & readiness** tab (`#readiness`).

## Run drills and recovery

The test driver is `scripts/drs-test.sh`:

| Command | What it does |
|---|---|
| `scripts/drs-test.sh drill` | Start a DRS drill and wait for the launch and the post-launch action. About 28 minutes in the first lab runs ([L-29](validation/evidence.md#l-29)): DRS conversion about 15, boot about 5, trigger and reboot about 5, attach about 2.5. That was before the early trigger and boot login, which cut the trigger and reboot part ([L-38](validation/evidence.md#l-38), [L-39](validation/evidence.md#l-39)); DRS's recovery mode sets the rest (FAST took 12.5 minutes in one run; see [Operational notes](#operational-notes)) |
| `scripts/drs-test.sh inspect [instance]` | iSCSI sessions on the SVM and drill resources |
| `scripts/drs-test.sh verify <instance>` | Guest view: IQN, sessions, MPIO paths, disks, marker files, guest log |
| `scripts/drs-test.sh prod-check` | The source is still healthy: sessions, write and read a marker |
| `scripts/drs-test.sh terminate <instance>` | Terminate the drill instance and wait for teardown (about 40 seconds). An instance from a real recovery needs `CONFIRM=yes` |
| `CONFIRM=yes scripts/drs-test.sh recovery` | Start a **real** recovery (modifies the production igroup) |
| `scripts/drs-test.sh settings '{"allowFenceStop":true}'` | Update host-record settings |
| `scripts/drs-test.sh --backend <name> <command>` | The file system of a host when the lab has several (`inspect`, `settings`; see `host_backends`) |

Another lab source: `DRS_FSXN_HOST=APP02 scripts/drs-test.sh drill`. The script finds the instance in the Terraform
output `sources`.

> **Before a real recovery,** if the old source may still be running, set `allowFenceStop` to true
> (`scripts/drs-test.sh settings '{"allowFenceStop":true}'`). Otherwise the recovery fails closed at the prepare
> step and raises an alert. That is safe, but the recovery does not complete. See
> [safety-model.md](./safety-model.md#fail-closed-rules).

Watch it with the [status page](./status-page.md). The tests that were run, and their results, are in
[validation/evidence.md](./validation/evidence.md#2-tests).

### Failback

Do not start a drill of a recovered host before failback: DRS keeps one launched instance per source server and
terminates the recovery instance, which runs production, when it launches the drill (lab run 12). `drs-test.sh drill`
refuses, and `drs-test.sh recovery` asks for `CONFIRM_REPLACE=yes` before a second recovery replaces the first.

LUNs never move, so failback is a recovery in the other direction:

1. Reverse the replication: `aws drs reverse-replication --recovery-instance-id <AZ-B instance>`.
2. **Reinstall the agent on the AZ-B instance with the boot disk only** (`scripts/install-drs-agent.sh <instance>`)
   and check that exactly one disk replicates. Otherwise the iSCSI LUNs are replicated too ([L-23](validation/evidence.md#l-23), [G-31](validation/evidence.md#g-31)).
3. Wait until the server shows `FAILBACK_READY_FOR_LAUNCH` (`aws drs describe-recovery-instances`; about 15 minutes
   for a 35 GiB boot disk in lab run 13), point the launch settings at the production subnet
   (`LAUNCH_SUBNET_ID=<prod subnet> scripts/configure-drs.sh`) and start a recovery:
   `CONFIRM=yes CONFIRM_REPLACE=yes scripts/drs-test.sh recovery`. `CONFIRM_REPLACE` is needed because the AZ-B instance
   is itself a real recovery, and `drs-test.sh` refuses a second one without it.
4. The post-launch action fences the AZ-B instance and rotates the IQN again. If that instance still has iSCSI sessions the fence is a stop, so `allowFenceStop` must be true.
   In lab run 13 the AZ-B instance was left stopped (DRS did not terminate it), the new instance came up in the production
   subnet and security group, and a marker file written on D: in AZ-B was there.

`lab-down.sh` finds the source server by the lab instance, which after a failback is no longer the instance DRS lists. It
then takes the one live server with the host's name whose instance is tagged `drs-fsxn:host=<host>`. It also terminates
that instance (DRS launched it at the failback and no longer treats it as a recovery instance), so the lab VPC can be
deleted. Its data volume stays; `--purge-orphan-volumes` removes it, or step g lists it.

## Adding a LUN to a protected host

"Boot disk only" is chosen when the agent is installed, and DRS adopts any disk attached later unless
`autoReplicateNewDisks` is off ([L-36](validation/evidence.md#l-36)). `onboard.sh` turns it off per source server; the lab
template (`manage_drs_replication_template = true`) is created with it off, but an account template you created yourself may
still have it on. Before you add a LUN to a host that is already onboarded, check:

```bash
aws drs get-replication-configuration --source-server-id <id> --query autoReplicateNewDisks   # must print false
scripts/onboard.sh ...        # rerun it (or: aws drs update-replication-configuration --source-server-id <id> --no-auto-replicate-new-disks)
```

After mounting the new LUN, confirm DRS still replicates one disk: the status page **Onboarding & readiness** tab shows the DRS
agent check as `pass` (it warns while the setting is on, and is `crit` if extra disks already replicate). If a disk was adopted,
`scripts/install-drs-agent.sh <instance> <host>` reinstalls the agent boot-disk-only and restores one disk. The DRS staging volumes
and snapshots made for the adopted disks can stay behind: look for them before you leave the lab up.

## Restore a LUN from a locked snapshot

For a LUN that is corrupted or encrypted (ransomware, a bad change). Nothing here runs automatically.

```bash
aws ec2 stop-instances --instance-ids <host instance>              # the Lambda refuses a running host
scripts/restore-lun.sh --hostname APP01 --dry-run                  # plan: snapshot (default lastVerifiedGood, see below) and LUNs
scripts/restore-lun.sh --hostname APP01 --snapshot <name> --yes    # restore; omit --snapshot for lastVerifiedGood
aws ec2 start-instances --instance-ids <host instance>
```

- Pick the snapshot: `lastVerifiedGood` is the newest one a drill proved bootable. A newer locked snapshot may hold
  less data loss but has not been tested; drill it first with `snapshotSelection` (or the Automation parameter
  `SnapshotSelection`) if there is time. The ONTAP CLI lists the locked snapshots:
  `volume snapshot show -vserver <svm> -volume <vol> -fields snaplock-expiry-time`.
- **After an anomaly alert** the restore uses only a snapshot taken before the host record's `anomaly.since`. Without
  `--snapshot` it picks the newest verified point older than `since` (the plan names it), and it refuses a named
  snapshot that is not older, or fails when no verified point is older. Then name an older locked snapshot
  (`volume snapshot show -vserver <svm> -volume <vol> -fields create-time`). Pass `--allow-after-anomaly` only when you
  have checked that a newer snapshot does not hold the damage, for example after a false alarm you have not yet
  cleared with `clear_anomaly`.
- The Lambda takes the LUNs offline, keeps the state before the restore as the unlocked snapshot `pre_restore_<epoch>`
  (checked on every volume before anything is overwritten), restores, and brings each LUN online. Delete the
  `pre_restore_*` snapshot once you no longer need the damaged data for analysis.
- If the restore fails part way, the error names the kept snapshot and the LUNs not yet restored stay offline, so
  nothing uses a half-restored set. Fix the cause and rerun (a new `pre_restore_*` is taken), or bring them online
  with `lun modify -vserver <svm> -path <path> -state online` after checking them.
- The plan lists only the LUNs mapped to the host now: compare it with the host's disks before `--yes`.
- Several volumes: the snapshot must have been taken by the host's consistency group, so every LUN comes back from
  the same point in time. Such hosts have no locked ladder ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)), so this is a consistency-group snapshot such as a
  `pre_restore_*` (drill snapshots are deleted with the drill).
- A LUN that was **deleted** is no longer mapped, so `restore-lun.sh` does not see it. Restore it from the ONTAP CLI
  with the host stopped, then map it back with its old LUN id (in the host's disk report or an earlier `lun mapping
  show`):

  ```
  volume snapshot restore-file -vserver <svm> -volume <vol> -snapshot <snapshot> -path /<lun>
  lun mapping create -vserver <svm> -path /vol/<vol>/<lun> -igroup <host igroup> -lun-id <id>
  lun modify -vserver <svm> -path /vol/<vol>/<lun> -state online     # only if it shows offline
  ```

  The restored file is a new LUN to ONTAP, so it gets a **new serial number**, and Windows sees a new disk: the SAN
  policy brings it up **Offline (reason `Policy`) and read-only**, and the drive letter returns only after
  ([M-C5](validation/evidence.md#m-c5), [#250](https://github.com/varunrai/fsx-ontap-drs/issues/250)):

  ```powershell
  Set-Disk -Number <n> -IsOffline $false
  Set-Disk -Number <n> -IsReadOnly $false
  ```

  Drills and recovery read each LUN's serial from ONTAP at launch, so they find the new disk unchanged. The
  status page shows the new serial after the next disk report (30 minutes, or run the `<name_prefix>-DiskReport`
  document on the host). Setting the old serial back before mapping (`lun modify -serial <old>` with the LUN
  offline) would avoid the new disk, but it has not been tried in the lab.
- A **volume** with a locked snapshot cannot be deleted at all until the lock runs out, which is what protects the
  restore points themselves.

## Restore from the AWS Backup copy

The locked snapshots live on the file system they protect. If the volume or the file system is lost, the copy in
AWS Backup is what is left. The lab makes it only with `enable_backup = true`: a vault with one-day retention that
Terraform can delete, plus a logically air-gapped vault with `backup_air_gapped = true`, which `lab-down.sh` leaves to
expire (see [Tear it down](#tear-it-down)). The plan backs up every FSx volume tagged `drs-fsxn:protect=true`.
The air-gapped vault stays for at least 7 days after `lab-down.sh`, so a new lab with `backup_air_gapped = true` and the
same `name_prefix` fails until then (the vault name is taken): use another `name_prefix`. Its copy jobs **fail in this
lab**: an air-gapped copy needs the file system on a customer managed KMS key, and the lab uses the AWS managed key
([#205](https://github.com/varunrai/fsx-ontap-drs/issues/205)).

**Prove the copy restores** (production is not touched):

```bash
scripts/backup-restore-test.sh --volume-id fsvol-<id> --yes
```

It restores the newest completed recovery point of the volume to a new volume `drsfsxn_rt_<epoch>` on the same SVM,
checks that it has the same LUNs with the same sizes, deletes it, and records the result in SSM
`<prefix>/backup/<volume name>` for the status page. A restore takes 10 to 60 minutes. Exit 0 is pass, 1 is fail (the
reason is printed and recorded), 2 is a usage error.
If a run is interrupted, the scratch volume stays: delete it with
`aws fsx delete-volume --volume-id <id> --ontap-configuration SkipFinalBackup=true`. `lab-down.sh` also deletes every
`drsfsxn_rt_*` volume on the lab file systems before `terraform destroy`, because one left behind blocks the SVM delete.

**Restore for real** (the volume is gone, or every snapshot on it is damaged). The same steps, without the delete:

1. Stop the host.
2. Pick the recovery point: `aws backup list-recovery-points-by-resource --resource-arn <volume ARN>`, or the vault
   in the console.
3. Restore it to a new volume on the same SVM: `aws backup get-recovery-point-restore-metadata` gives the metadata;
   set a new volume `Name` and junction path in it, then run `aws backup start-restore-job --resource-type FSx` with
   the `backup_restore_role_arn` output as the IAM role.
4. Map each restored LUN to the host's igroup with the LUN id it had before (from the host's disk report or an
   earlier `lun mapping show`), so Windows finds the same disks:

   ```
   lun mapping create -vserver <svm> -path /vol/<restored vol>/<lun> -igroup <host igroup> -lun-id <id>
   ```
5. Start the host and check its disks. If the host has a consistency group, recreate it with the new volume. Then
   rerun `onboard.sh` for the host: the host record takes its volumes from the mapped LUNs, and the ladder goes onto
   the new volume.

## Tear it down

```bash
scripts/lab-down.sh --dry-run        # print the plan and resolved names, call nothing
scripts/lab-down.sh --yes            # destructive; without --yes it prints the plan and exits 2
scripts/lab-down.sh --yes --wait-locks   # wait for running snapshot locks (at most lock_max_hours), then tear down
```

**Snapshot locks first.** A locked snapshot cannot be deleted before its lock runs out, and neither can its volume
or the file system. The lab keeps every lock short (`lock_max_hours = 3` in `examples/lab`), and `lab-down.sh`
reads the locks on every lab volume before it deletes anything. A lock still running stops it with exit 3 and
nothing changed, naming the time to rerun; `--wait-locks` waits instead. Because the ladder (onboarded with
`--ladder 5min:12:1` in the lab) takes a new locked snapshot every 5 minutes, `lab-down.sh` first detaches it with the
lab-only Lambda action `lab_release_ladder`, then waits out the locks that exist (at most 1 hour with the lab ladder). A
drill that passes during the wait extends its restore point's lock to that moment plus `lock_max_hours`; lab-down
waits that out too, because it measures the cap from each check, not from its start
([#268](https://github.com/varunrai/fsx-ontap-drs/issues/268)). If the check itself cannot run (the
Lambda answers with an error, or a lock time cannot be read) it also stops, unless you pass `--ignore-lock-check`;
the ladder is still detached then. When the Lambda no longer exists (a destroy that already removed it), the check
is skipped and the ladder may still be attached: if `terraform destroy` then fails on an FSx volume, detach the
ladder from the ONTAP CLI (`volume modify -vserver <svm> -volume <vol> -snapshot-policy none`, and policy `none` on
any consistency group), wait out the last lock (at most `lock_max_hours`) and rerun.

`CONFIRM=yes` works instead of `--yes`. It tears down every lab source (Terraform output `sources`). In order, it
waits for DRS jobs still running on those sources (a drill still launching has no recovery instance yet; at most
`LAB_DOWN_JOB_POLLS` polls, 40 min by default, then it names the job and leaves that server alone,
[#126](https://github.com/varunrai/fsx-ontap-drs/issues/126)), then
terminates the DRS recovery instances of the lab sources, disconnects and deletes their DRS source servers, tears
down drills still in the SVMs, runs the Lambda `lab_cleanup` (a consistency group would block FSx volume deletion,
and so would a deleted drill clone still in the recovery queue, so it purges `drl_*` and `drsfsxn_rt_*` entries,
[#210](https://github.com/varunrai/fsx-ontap-drs/issues/210)), deletes leftover `drsfsxn_rt_*` scratch volumes,
deletes the SSM parameters under each lab prefix (`host`, `disks`, `onboarding`, `ladder`, `backup`), deletes the
DRS default replication and conversion security groups in the lab VPC (polling while replication network
interfaces drain), runs `terraform destroy` (on failure it repeats the security-group step and retries once),
deletes the EBS snapshots DRS made for the lab sources, and lists leftovers. Every step tolerates "not found", so it
can be rerun. The steps one by one, with their letters: [workflow.md](./workflow.md#tear-it-down-lab-downsh---yes-the-order-matters).

- The lab source's snapshot ids are collected **before** its server is deleted (DRS cannot name them afterwards),
  and exactly those are deleted.
- Onboarding tags each source server's DRS staging area `drs-fsxn:deployment=<name_prefix>`, and DRS copies the tag
  onto its replication server, staging volumes and snapshots. Without any flag, `lab-down.sh` deletes the tagged
  snapshots whose source server no longer exists and the tagged volumes that are not attached, so an interrupted
  teardown leaves nothing to identify by hand ([#112](https://github.com/varunrai/fsx-ontap-drs/issues/112)). Recovery
  and drill instances do not get this tag.
- Other DRS-tagged EBS volumes and snapshots that remain are **listed, never deleted**, unless you pass a purge flag.
  The list covers the whole Region, not only the lab. DRS usually removes an unattached volume itself after a
  delay ([F-9](validation/evidence.md#f-9)).
- `--purge-orphan-snapshots` and `--purge-orphan-volumes` also delete such snapshots and unattached (`available`)
  volumes left by earlier runs. Each does so only when the Region has no DRS source servers and no recovery
  instances, and needs a Region (`--region`, `REGION` or `AWS_REGION`).
- `--extra-host <instance-id>[:<consistency-group>]` (repeatable) also tears down another onboarded server: its
  recovery instances, source server, snapshots and consistency group. Only the instances you name are touched.
  FSx volumes you created outside Terraform must be deleted by hand first, or `terraform destroy` stops at the SVM.
  `lab-down.sh` also does not know EBS volumes or a second DRS source made by hand next to the lab: list them before
  the teardown.
  Drill clones (`drl_*`) are the exception: `lab-down.sh` tears down each drill whose instance is gone through the
  orchestrator and waits for its clones, and does not run `terraform destroy` while one is still there.
  FSx keeps listing a clone deleted through ONTAP for 20 minutes or more, so after `LAB_DOWN_STALE_AFTER` polls
  (default 3) lab-down asks ONTAP, through the orchestrator, for each clone still listed; one ONTAP no longer has
  is deleted through FSx ([#253](https://github.com/varunrai/fsx-ontap-drs/issues/253)). A clone of a running drill,
  one held by a snapshot lock, or one ONTAP cannot be asked about is never deleted that way.
- An AWS Backup job running on a lab volume (the backup plan's window) cannot be stopped, and it can make
  `terraform destroy` fail on that volume. lab-down waits for such jobs before destroy, at most
  `LAB_DOWN_BACKUP_POLLS` x `LAB_DOWN_SLEEP` (default 180 x 10 s, 30 minutes), then names any still running and goes
  on ([#253](https://github.com/varunrai/fsx-ontap-drs/issues/253)).
- Without Terraform outputs and without a Region the AWS steps are skipped; pass `--region`.
- After a failback, a **reversed AZ-B recovery instance** may remain; terminate it in EC2.
- If a security-group delete still reports "retry later" after polling (`LAB_DOWN_POLLS` x `LAB_DOWN_SLEEP`),
  rerun `scripts/lab-down.sh --yes` in a few minutes.
- With `backup_air_gapped = true` the air-gapped vault stays, named in the output, until its recovery points reach
  their minimum retention ([above](#restore-from-the-aws-backup-copy)).
- Check afterwards that the billing resources (FSxN, NAT gateway, instances) are gone.

Waits and polls can be tuned with environment variables:

| Variable | Default | Used for |
|---|---|---|
| `LAB_DOWN_POLLS`, `LAB_DOWN_SLEEP` | 30, 10 | Polls and seconds between them: drill clones, scratch volumes, security groups, source-server deletes |
| `LAB_DOWN_STALE_AFTER` | 3 | Polls before a clone FSx still lists is checked on ONTAP ([#253](https://github.com/varunrai/fsx-ontap-drs/issues/253)) |
| `LAB_DOWN_BACKUP_POLLS` | 180 | Polls (x `LAB_DOWN_SLEEP`) for running AWS Backup jobs before destroy |
| `LAB_DOWN_LOCK_SLEEP` | `LAB_DOWN_SLEEP`, else 60 | Seconds between lock checks with `--wait-locks` |
| `LAB_DOWN_LOCK_MARGIN` | 300 | Seconds a lock counts as running past its expiry |

## Operational notes

Lessons from the validation runs that matter when you run drills or a recovery.

- **One recovery instance per source server** ([L-21](validation/evidence.md#l-21)). Starting a real recovery ends a running drill; its clones
  are torn down automatically.
- **Decide `allowFenceStop` before a real recovery.** A partitioned but running source keeps its ONTAP sessions
  for about 12 minutes ([L-34](validation/evidence.md#l-34)), so until then the recovery fails closed. Afterwards it rotates the IQN without
  stopping the source, so stop the old source yourself (the status page warns).
- **Source reboots** put DRS replication into a rescan of about 8 minutes for 35 GiB ([L-30](validation/evidence.md#l-30)). Schedule patching
  outside drill windows.
- **If ONTAP was unreachable** because FSxN had not yet failed over ([L-33](validation/evidence.md#l-33)), re-run the post-launch action once it has.
- **DRS recovery mode FAST is faster and works with the post-launch action** (one lab run on 2026-11-20, single runs).
  `aws drs update-launch-configuration --source-server-id <id> --recovery-mode FAST` skips the DRS conversion step: a
  drill took 12 min 29 s from job start to LUNs attached, against 29 min 46 s with the default OPTIMAL. The
  post-launch action and the isolated reboot still ran. A real recovery with the old server running also worked, in
  18 min 19 s, which includes about 3 min waiting for a fresh snapshot and about 4 min to fence and stop the old
  server. A real recovery or a failback launch waited about 3 minutes for a snapshot every time; drills did not.
- **The recovery instance needs the recovery instance profile** for reverse replication
  (`AWSElasticDisasterRecoveryRecoveryInstancePolicy`). With the source profile, `reverse-replication` failed for 15
  minutes with "Recovery instance has not finished initializing".
- **Keep unrelated LUNs off the host's initiator, and size test volumes for snapshots.** The default hourly snapshot
  policy keeps deleted data on a test volume and can fill it.
- **Change FSxN settings through Terraform variables.** A targeted apply can revert a manual change ([L-35](validation/evidence.md#l-35)).

### Fault injection that worked

| Fault | Method |
|---|---|
| Path loss to a LIF in the same subnet | A static ARP entry with a bogus MAC on the guest (`New-NetNeighbor ... -State Permanent`); blackhole routes and Windows Firewall do not break established iSCSI connections |
| Path loss to a LIF in another subnet | Deny entries for the LIF IP in the subnet NACL |
| Whole-AZ network loss | A deny-all NACL on the AZ's private subnet (does not trigger an FSxN failover) |
| FSxN HA failover | Change the throughput capacity (node-by-node failover and failback, about 20 minutes) |
| Multi-volume consistency | A write-through writer alternating `D:\seq.txt` and `E:\seq.txt` in a scheduled task |
