# Status page

A small, local, read-only status page for the drill-aware DRS and FSxN solution. It needs no build step and
no dependencies: a Python standard-library server plus a vanilla JavaScript, SVG and CSS page.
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
security-group options). Note: the server's built-in default for `--tf-dir` is a path from the previous
repository layout; pass `--tf-dir examples/lab` (or `examples/existing`) explicitly, or use `--no-terraform`.

## Local and read-only

- The server binds to `127.0.0.1` only and serves a read-only page and API. Do not expose it: the data
  describes your DR topology (addresses, IQNs, instance ids).
- It runs with **your** AWS credentials and calls the AWS CLI. It makes no changes.
- Read-only calls it makes: `drs describe-source-servers`, `drs describe-recovery-instances`,
  `drs describe-jobs`; `ssm get-parameters-by-path` (host records, disk reports) and SSM Automation
  describe/get calls; `ec2 describe-instances`, `describe-volumes`, `describe-subnets`;
  `fsx describe-file-systems`; CloudWatch `get-metric-data` for FSx metrics; and one batched
  `lambda invoke` of the orchestrator with the `ontap_get` action (ONTAP GET requests only).
- `lambda:InvokeFunction` cannot be restricted to the `ontap_get` action, so anyone allowed to run the
  page can invoke the orchestrator's other actions with their credentials. That suits the operators who run
  drills; the reference page describes a safer design for wider use.

## Roadmap

A hosted, authenticated version (a read-only status Lambda with a read-only ONTAP role behind an authenticated
endpoint) is **not part of v0.1.0**. Until then, the page is local, or served in demo mode only from a static host.
