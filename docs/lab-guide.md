# Lab guide

The lab builds the whole solution in a fresh AWS account so you can watch a drill and a recovery. It
uses the same Terraform module (`modules/orchestrator`) as a real deployment and onboards its Windows source
with the same `scripts/onboard.sh`. It is a lab: it uses a generated `fsxadmin` secret, a NAT gateway and an optional
open RDP CIDR, which must not be copied into production. It costs money while it runs (see
[cost.md](./cost.md)).

## What it creates

`examples/lab` creates a VPC with two Availability Zones, a Multi-AZ FSxN file system with an SVM and
volumes, a generated ONTAP admin secret, a NAT gateway in the DR AZ, a Windows Server source instance and its
role, and (optionally) the account-level DRS replication template. It calls the orchestrator module for the
Lambda, SSM documents, EventBridge rules, IAM, SNS and the isolated and drill-iSCSI security groups.
`scripts/lab-up.sh` then sets up MPIO, LUNs, an igroup and a consistency group, formats two lab disks, installs
the DRS agent (boot disk only), registers the host and configures the DRS launch settings and post-launch action.

## Prerequisites

- AWS credentials for the target account with rights to create the above (and DRS, SSM, Lambda, IAM).
- Terraform >= 1.5, the AWS CLI v2, `jq`, Python 3 and Bash on the machine you run it from.
- AWS Elastic Disaster Recovery **initialised in the Region** (`aws drs initialize-service`).
- An account-level DRS replication configuration template. Either create one yourself or set
  `manage_drs_replication_template = true` in `terraform.tfvars` (default `false`), which creates it. Set it
  only if DRS is initialised and no template exists yet.
- **VPC quota:** a fresh lab creates one VPC. Check the account's VPCs-per-Region quota first.

## Configure

```bash
cp examples/lab/terraform.tfvars.example examples/lab/terraform.tfvars
```

Edit `examples/lab/terraform.tfvars` (git-ignored):

- `region`: defaults to `ap-southeast-1`.
- `creator_tag`: required, the value of the mandatory creator tag.
- `extra_tags`: additional tags on all resources. Use this in accounts whose governance stops or deletes
  untagged instances, for example `extra_tags = { "owner-name" = "you" }`; the governance tags your account
  requires, not a fixed list.
- Optional: `alert_email`, `admin_cidr` (RDP; empty disables it and you use SSM Fleet Manager),
  `source_instance_type` (default `t3.large`), `source_root_volume_gb` (default 35),
  `manage_drs_replication_template`.

## Bring it up

```bash
scripts/lab-up.sh --dry-run          # print the stages, call nothing
scripts/lab-up.sh [--yes] [--region <region>]
```

`lab-up.sh` runs `terraform init`, `terraform apply` (asks for confirmation unless `--yes`),
`scripts/lab-bootstrap.sh` and `scripts/onboard.sh --cg cg_app01` for the lab source. It is resumable:
each stage reads the current state and changes nothing that is already right, so rerun it after any failure.

Durations seen in the lab: Multi-AZ FSxN creation about 45 minutes; MPIO setup about 20 minutes; the initial
DRS sync about 55 minutes for a 35 GiB boot disk (about 13 MB/s, bound by the source's CPU). Wait until DRS
replication is `CONTINUOUS` before the first drill.

## Run drills and recovery

The test driver is `scripts/drs-test.sh`:

| Command | What it does |
|---|---|
| `scripts/drs-test.sh drill` | Start a DRS drill and wait for launch and the post-launch action (about 28 minutes: DRS conversion about 15, boot about 5, trigger and reboot about 5, attach about 2.5) |
| `scripts/drs-test.sh inspect [instance]` | iSCSI sessions on the SVM and drill resources |
| `scripts/drs-test.sh verify <instance>` | Guest view: IQN, sessions, MPIO paths, disks, marker files, guest log |
| `scripts/drs-test.sh prod-check` | The source is still healthy: sessions, write and read a marker |
| `scripts/drs-test.sh terminate <instance>` | Terminate the recovery instance and wait for teardown (about 40 seconds) |
| `CONFIRM=yes scripts/drs-test.sh recovery` | Start a **real** recovery (modifies the production igroup) |
| `scripts/drs-test.sh settings '{"allowFenceStop":true}'` | Update host-record settings |

> **Before a real recovery:** if the old source may still be running, set `allowFenceStop` to true first
> (`scripts/drs-test.sh settings '{"allowFenceStop":true}'`). Otherwise the recovery fails closed at the prepare step and raises an alert. That is safe (production is
> untouched) but surprising, and the recovery does not complete. See [safety-model.md](./safety-model.md).

The tests that were run, and their results, are in [validation/evidence.md](./validation/evidence.md#2-tests).
Watch it with the [status page](./status-page.md).

## Tear it down

```bash
scripts/lab-down.sh --dry-run        # print the plan and resolved names, call nothing
scripts/lab-down.sh --yes            # destructive; without --yes it prints the plan and exits 2
```

`CONFIRM=yes` is accepted instead of `--yes`. In order, it: terminates the DRS recovery instances of the lab
source, disconnects and deletes its DRS source server, runs the Lambda `lab_cleanup` (a consistency group would
block FSx volume deletion), deletes the SSM parameters under `<prefix>/host` and `<prefix>/disks`, deletes the
DRS default replication and conversion security groups in the lab VPC (polling while replication network
interfaces drain), runs `terraform destroy` (on failure it re-runs the security-group step and retries once),
deletes the EBS snapshots DRS made for the lab source server, and lists leftovers. Every step tolerates
"not found", so it can be rerun.

Things to know:

- The lab source server's snapshot ids are collected **before** the server is deleted (DRS cannot name them
  afterwards) and exactly those are deleted after `terraform destroy`.
- It **lists but never deletes** DRS-tagged EBS volumes by default, and lists any snapshots still present (tag
  `AWSElasticDisasterRecoveryManaged`). The list covers every such resource in the Region, not only the lab's.
  DRS usually removes an unattached volume itself after a delay (F-9).
- `--purge-orphan-volumes` deletes DRS-tagged EBS volumes in state `available` (not attached), under the same
  guard as the snapshot purge: no DRS source servers, no recovery instances, a known Region, and the flag.
- **Extra hosts.** `lab-down` removes the DRS source server of the lab instance only. For every other server you
  onboarded (see [onboarding.md](./onboarding.md)) pass `--extra-host <instance-id>[:<consistency-group>]` (repeatable):
  it terminates that host's recovery instances, deletes its source server and its snapshots, and cleans its
  consistency group. Only the instances you name are touched. FSx volumes you created outside Terraform
  must be deleted by hand first, or `terraform destroy` stops at the SVM.
- `--purge-orphan-snapshots` also deletes self-owned snapshots with that tag left by earlier runs. It does so
  only when the Region has no DRS source servers and no recovery instances; otherwise it deletes nothing and
  says why. It needs a Region (`--region`, `REGION` or `AWS_REGION`) and is never done without the flag.
- Without Terraform outputs and without a Region the AWS steps are skipped; pass `--region <region>` to run them.
- After a failback, a **reversed AZ-B recovery instance** may remain; terminate it manually in EC2.
- If a security-group delete still reports "retry later" after polling (`LAB_DOWN_POLLS` x `LAB_DOWN_SLEEP`), rerun
  `scripts/lab-down.sh --yes` in a few minutes.
- Check that billing resources (FSxN, NAT gateway, instances) are really gone afterwards.

## Operational notes

Lessons from the validation runs that matter when you run drills or a recovery.

- **A drill takes about 28 minutes** (L-29): DRS conversion about 15, Windows boot about 5, the trigger with its
  reboot about 5, the attach Automation about 2.5.
- **One recovery instance per source server** (L-21). Starting a real recovery ends a running drill; its clones
  are torn down automatically.
- **Decide `allowFenceStop` before a real recovery.** A partitioned but running source keeps its ONTAP sessions
  for about 12 minutes (L-34); until then the recovery fails closed. Afterwards it rotates the IQN without
  stopping the source, so stop the old source yourself (the status page warns).
- **Failback:** after `reverse-replication`, reinstall the agent on the recovery instance with only the boot disk
  (`scripts/install-drs-agent.sh <recovery-instance>`) and check that one disk replicates before launching (L-23).
- **Source reboots** put DRS replication into a rescan of about 8 minutes for 35 GiB (L-30); schedule patching
  outside drill windows.
- **If ONTAP was unreachable** because FSxN had not yet failed over (L-33), re-run the post-launch action once it has.
- **Change FSxN settings through Terraform variables.** A targeted apply can revert a manual change (L-35).

### Fault injection that worked

| Fault | Method |
|---|---|
| Path loss to a LIF in the same subnet | A static ARP entry with a bogus MAC on the guest (`New-NetNeighbor ... -State Permanent`); blackhole routes and Windows Firewall do not break established iSCSI connections |
| Path loss to a LIF in another subnet | Deny entries for the LIF IP in the subnet NACL |
| Whole-AZ network loss | A deny-all NACL on the AZ's private subnet (does not trigger an FSxN failover) |
| FSxN HA failover | Change the throughput capacity (node-by-node failover and failback, about 20 minutes) |
| Multi-volume consistency | A write-through writer alternating `D:\seq.txt` and `E:\seq.txt` in a scheduled task |
