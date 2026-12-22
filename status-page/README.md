# Status page — DRS × FSxN DR

A small, read-only **NOC-style status page** for the drill-aware DRS + FSxN iSCSI solution. It runs locally with your AWS credentials, or, optionally, as a hosted Lambda with redacted data (see [Hosting](#hosting); the hosted page has **no authentication yet**).

- **Notification bell:** a header badge (count, worst severity) opens a panel with **Needs attention** and **Setting up** sections; the same problem on several hosts is grouped, and a click jumps to the DR status or Onboarding tab with the host selected. "New" is tracked per browser (**Mark all seen**), tabs get a dot, and the page title and favicon show the count and colour. Times appear only where the source has one (replication lag is approximate, to the minute, shown with `~`; a failed post-launch run shows the workflow's start time; MPIO and most readiness warnings have none), plus a per-visit "appeared while you were watching" note for alerts without a time and the last 5 alerts cleared during the visit. There is no shared alert history yet ([#133](https://github.com/varunrai/fsx-ontap-drs/issues/133)).
- **Hosts:** every protected host, with DR state (protected, drill, failed over, failback), health, MPIO path count, replication lag and alerts.
- **Live architecture diagram:** both AZs, the source/drill/recovery EC2 instances with their EBS boot disk, and the security-group state (isolated → drill-iscsi / prod).
  - Animated iSCSI paths per MPIO session go to the FSxN iSCSI LIFs; a down path is drawn red with a ✕.
  - The FSxN Multi-AZ HA pair is shown with takeover/LIF-migration state.
  - Production volumes and their drill **FlexClones** are linked to the snapshot they came from, with QoS shown.
  - DRS replication is drawn to the staging area, reversed during failback.
  - A fenced source is greyed out with "IQN rotated".
  - Each file system box holds one lane per SVM across the two nodes, with that SVM's iSCSI endpoints and volumes; clones of the same volume are one stacked tank with a ×N badge.
- **Data disks:** each instance card shows a tile per FSxN LUN (up to 22 in rows of 11), labelled with its drive letter and filled by NTFS usage (green < 75 %, amber < 90 %, red). Hover the strip for a pop-up table (drive, label, LUN, size, NTFS used, ONTAP used); click to pin it, Esc to close. Hovering or clicking an instance also opens its **drive panel**: a tile map grouped by FSxN volume (a compact table for six or fewer drives), the drives over 75 % (amber) or 90 % (red) listed worst first, a Windows | Storage switch for what the fill measures (space the guest has allocated, or blocks ONTAP has written), and the age of the guest report (amber after an hour). On a drill or recovery instance a drive that did not come back shows as a dashed gap, for example "20 of 22 drives". Each FSxN volume is drawn as a tank filled to its ONTAP used/size, plus a LUN badge; hovering it lists every LUN with its drive letter, the host and role it is mapped to, written (ONTAP) and allocated (NTFS) space, and serial.
- **Two usage layers, kept separate:** host cards and drive tiles show **NTFS allocated** (guest view: what Windows thinks is used). The diagram's tanks and the volume tables show **ONTAP written** (blocks actually written to the thin LUN, i.e. what the volume consumes). With thin LUNs they legitimately differ: e.g. a 30 GiB file pre-allocated with `fsutil file createnew` is 60 % NTFS but ~0 % ONTAP. Volume used also includes snapshot space (the locked ladder snapshots, drill snapshots, `pre_restore_*`).
- **Post-launch pipeline:** Trigger+reboot → SSM online → Prepare (FlexClone / Fence + rotate IQN) → Set IQN → Open SG → iSCSI login → Verify sessions → Attach disks → Finalize, plus Fail-closed on failure.
- **FSxN panel:** SSD capacity, throughput vs. provisioned, IOPS and latency sparklines, the iSCSI endpoints as an SVM by node table, and one line per volume (used bar, number of clones, "past TTL"); clicking a line opens it below.
- **Volumes and drills:** a timeline of when each drill cloned and when its TTL ends, then a table per host with production beside each drill's clones, volume by volume and LUN by LUN, for the selected host or every host on its file system.
- **Event feed:** DRS jobs and post-launch runs from the last 24 h.

No build step and no dependencies: vanilla JS + SVG + CSS animations, plus a Python stdlib server (the hosted Lambda uses boto3, which the Lambda runtime provides).

## Run

```bash
cd status-page
python3 server.py --demo        # simulated scenarios, no AWS needed → http://127.0.0.1:8787/?demo=1
python3 server.py               # live: reads ../examples/lab outputs (override with --tf-dir), uses your AWS credentials
```

The Region comes from `--region`, the Terraform output `region`, `AWS_REGION` or `AWS_DEFAULT_REGION`, in that order.
There is no default: with none of them set, live mode stops and says so.

Live mode without the lab Terraform state:

```bash
python3 server.py --no-terraform --region <region> --function <orchestrator-lambda> \
  --fsx-id fs-... --svm <svm> --automation-doc <attach-automation-doc> \
  [--param-prefix /drs-fsxn] [--isolated-sg sg-...] [--drill-sg sg-...] [--prod-sg sg-...] \
  [--dr-subnet subnet-...] [--recovery-profile <profile>] [--post-launch-doc <post-launch-doc>]
python3 server.py ... --drill-max-age-days 30 --progress-stale-hours 2 --readiness-ttl 300   # readiness limits (defaults shown)
python3 server.py ... --ladder-stale-hours 2 --verified-warn-hours 48 --backup-test-max-age-days 30   # restore-point limits
python3 server.py --discover    # also show other deployments found by their drs-fsxn:backend tag
python3 server.py --backend name=fs2,function=F,fsx-id=fs-...,svm=S,prefix=/p,doc=D   # another deployment (repeatable; or --backends-file)
python3 server.py ... --dump    # print one status JSON and exit (troubleshooting)
python3 server.py --redact      # live, with the hosted page's masking applied (local preview)
```

URL options: `?demo=1`, `&scenario=steady|drill|failover|failback|incident|onboarding|fleet|fleetmany|svms|svmsdown`, `&fs=<file system id>[,<id>...]` (file-system filter), `&tour` (auto-cycle),
`&host=APP01`, and `#readiness` to open the Onboarding & readiness tab.

Opening `web/index.html` directly (or from any static host) also works with `?demo=1`.

### Demo scenarios
| Scenario | Shows |
|---|---|
| ① Steady state | 3 protected hosts, 2 LIFs × 2 sessions = MPIO 4/4, continuous replication |
| ② Drill | APP01 drill launched live: isolated SG → FlexClones appear from the CG snapshot → SG opens → paths come up → clone LUNs attached. SQL01 shows a drill that has been running for 20 h, with its clone TTL |
| ③ Recovery | Source fenced (stopping → stopped), IQN rotated, recovery instance in AZ-B on the production LUNs |
| ④ Failback | Reverse replication AZ-B → AZ-A staging (initial sync → continuous), then a failback launch into AZ-A fences the AZ-B instance |
| ⑤ Incident | Node 02 down: its iSCSI LIF (an IP in the AZ-B subnet) is unreachable and stays on its home node, so MPIO runs at 2/4 with a latency spike until the node returns. A drill clone past its TTL, a drill that failed closed at *Verify sessions* (re-isolated), and replication lag |
| ⑥ Onboarding and drift | Readiness tab: SQL02 is onboarded live (`onboard.sh` steps 1-4, then the initial sync with its progress bar and ETA), FILE01 has drifted (launch template with a non-isolated SG, drill overdue at 41 days) with the fix commands; SQL02 ends as `untested` (never drilled), APP01 and SQL01 are ready |
| ⑦ Several file systems | Three file systems: one shared (APP01, SQL01), one nearly full (FILE01, drifting), one with a host still syncing (WEB01). SQL01 keeps its tempdb on the second file system, so it shows a second FSxN box, a second storage panel and a ghost row ("spans 2 FS") |
| ⑧ Many file systems | The fleet of ⑦ plus eleven file systems without hosts (one unreachable, one critical, one at 92 %): the file-system filter: heat strip, multi-select list, Problems quick filter and search |
| ⑨ Two SVMs on one file system | `svm_dr` (APP01, FILE01) and `svm_sql` (SQL01), each with its own iSCSI LIF on both nodes and its own orchestrator deployment. APP01 has two drills, one past its clone TTL; SQL01's drill is older than one of its volumes; `svm_sql` also has a volume called `app01_data` that no host owns |
| ⑩ Two SVMs, node/AZ down | The same with node 02 down: each SVM's LIF on it is unreachable and every host runs on its node 01 LIF |

## Live data sources (all read-only)

| Data | Source |
|---|---|
| Host records | SSM `get-parameters-by-path <prefix>/host` |
| Source servers, replication, lag, direction | `drs describe-source-servers` |
| Drill / recovery instances | `drs describe-recovery-instances` |
| Events | `drs describe-jobs` (read for 31 days for the last-drill check; the feed shows 24 h), SSM Automation executions (24 h) |
| Onboarding progress | SSM `get-parameters-by-path <prefix>/onboarding` (written by `onboard.sh`) |
| Launch settings (readiness) | per source server: `drs get-launch-configuration`, `drs get-replication-configuration`, `drs list-launch-actions`, `ec2 describe-launch-template-versions --versions $Default`; cached 300 s (`--readiness-ttl`) |
| Instance state, AZ, IPs, SGs, EBS | `ec2 describe-instances`, `describe-volumes` |
| FSxN capacity, throughput, AZs | `fsx describe-file-systems`, `ec2 describe-subnets`, CloudWatch `AWS/FSx` (`Data*Bytes/Operations/OperationTime`, `StorageUsed`) |
| Drive letters, labels, NTFS size/free per LUN | Guest disk report in SSM `<prefix>/disks/<instance-id>` (see below) |
| ONTAP LUN size/used/serial | `/storage/luns` (in the same batched `ontap_get`) |
| Pipeline progress | `ssm describe-automation-executions` + `get-automation-execution` (step statuses) |
| Restore points (readiness) | ONTAP snapshots of each production volume with their lock times (`/storage/volumes/{uuid}/snapshots`, GET only), and SSM `get-parameters-by-path <prefix>/backup` (written by `backup-restore-test.sh`) |
| Other deployments (`--discover`, hosted default) | `resourcegroupstaggingapi get-resources` for Lambda functions with the `drs-fsxn:backend` tag |
| ONTAP LIFs, iSCSI sessions, volumes/clones, LUNs, igroups, LUN maps | Local server: **one** orchestrator Lambda invocation, `ontap_get` with a `requests` batch (GET only). Hosted page: the same GET requests sent straight to ONTAP by the status Lambda, with a read-only ONTAP user (no orchestrator call) |

How the collector derives state:
- **MPIO paths:** ONTAP sessions are matched to an instance by initiator IP, then counted per target LIF (`connections[].interface.ip.address`). Expected = LIFs × `sessionsPerTarget` from the host record.
- **LUNs:** the instance's IQN → igroups that contain it → LUN maps → volumes. `drl_*` FlexClones carrying the drill marker comment count as clones; the owner and expiry come from that comment.
- **Drive letters:** only Windows knows the LUN → letter mapping. `Publish-FsxnDiskReport` (guest library) writes a compact JSON (`t`, and per disk `s` serial, `n`, `b` bytes, `p` partitions with `l` letter, `lb` label, `b`, `f` free) to `<prefix>/disks/<instance-id>`. The Windows disk serial equals the ONTAP LUN `serial_number`, which is the join key. It runs at the end of every post-launch attach, and every 30 min through the SSM association `drs-fsxn-disk-report` on instances tagged `drs-fsxn:host` (DRS copies the tag to drills and recoveries). It is best-effort and never fails an attach; drill teardown deletes the report. Without a report the tiles show `•`, and the fill falls back to ONTAP thin usage (shown hatched).
- **Network:** SG IDs from Terraform outputs (falling back to SG names containing `drill` / `prod` / `isolated`).
- **Readiness:** `readiness.py` (pure functions) turns the host record, source server, production instance, launch settings, drill jobs, the `onboard.sh` progress record, the volumes' snapshots and the backup-test records into thirteen checks (nine for onboarding and launch, four for restore points) and a readiness state; crit checks and an old last drill become host alerts. A host that only has a progress record is listed too. Rules and severities: [docs/status-page.md](../docs/status-page.md#onboarding-and-readiness).
- **Host state:** `failback` if DRS replication direction is FAILBACK; `recovered` if the host record's production instance is a non-drill recovery instance; `drill` if a drill instance is running; otherwise `protected`, or `unprotected` if there is no source server. `unknown` when the DRS source servers or recovery instances could not be read ([#286](https://github.com/varunrai/fsx-ontap-drs/issues/286)).
- **Nodes:** derived from the iSCSI LIFs (ONTAP `/cluster/nodes` returns nothing on FSxN). Node `-01` is in the preferred subnet, `-02` in the standby subnet; a node is down when all its home LIFs are down. A LIF IP belongs to its node's AZ subnet: on a real FSx failover (throughput change) the LIF went down on its home node and came back with it, and never moved to the partner.
- **Alerts:**
  - MPIO below expected, but only once that instance's pipeline has finished, since zero sessions mid-attach is expected
  - a failed post-launch run
  - replication lag above 300 s
  - a drill clone past its TTL
  - every `crit` readiness check, and a last drill older than the limit

Credentials are resolved once (`aws configure export-credentials`) and passed to every `aws` subprocess, refreshed 5 min before expiry. Otherwise each process signs in separately, and with `aws login` / SSO the parallel token refreshes get throttled (`429 ... CreateOAuth2Token: Rate exceeded`). Throttled calls are retried with backoff.

The pipeline and post-launch alerts only consider DRS-launched (drill/recovery) instances. An attach Automation started for a source/production instance is rejected by prepare (fail closed, [B-22](../docs/validation/evidence.md#b-22)) and appears as a warning event, without changing health.

A failing source does not blank the page: it appears in the red "Partial data" banner. It never makes a host look healthy either (#286): a failed ONTAP, DRS, EC2 or host-record read gives every host a warn alert (`kind: unread`) naming it, the checks that depend on it read `unknown`, and the state sentence no longer says nothing needs attention. Results are cached for 15 s (`--ttl`), and the page polls every 10 s.

### IAM for the operator running `server.py`
`drs:Describe*`, `drs:GetLaunchConfiguration`, `drs:GetReplicationConfiguration`, `drs:ListLaunchActions`, `ssm:GetParametersByPath` (host records, disk reports, onboarding progress and backup-test results), `ec2:DescribeInstances`, `ec2:DescribeVolumes`, `ec2:DescribeSubnets`, `ec2:DescribeLaunchTemplateVersions`, `fsx:DescribeFileSystems`, `cloudwatch:GetMetricData`, `ssm:DescribeAutomationExecutions`, `ssm:GetAutomationExecution`, `lambda:InvokeFunction` on the orchestrator, and `tag:GetResources` with `--discover`.

> ⚠️ `lambda:InvokeFunction` cannot be limited to the `ontap_get` action. Anyone allowed to invoke the orchestrator can also run its other actions. That's fine for the operators who run drills. For a wider audience use the hosted page, whose role has no `lambda:Invoke*` (see [Hosting](#hosting) and S-1); the local server always invokes the orchestrator with the operator's credentials.

## Security
- The local server binds to **127.0.0.1 only**, and the page and API are read-only. A request whose `Host` is not `127.0.0.1:<port>` or `localhost:<port>` gets 403 (#323: DNS rebinding). Do not expose it: the JSON describes your DR topology (IPs, IQNs, instance IDs). The hosted page serves a redacted copy instead.
- All HTML output is escaped, and there are no third-party scripts or CDNs.

## Hosting
The default is local: it runs with your credentials and costs nothing. For a shared page there are two options:
- Static `web/` on any host in **demo mode only**, e.g. GitHub Pages for presentations.
- The optional **hosted page**: a read-only Lambda behind a Function URL, in the orchestrator Terraform module. It is **off by default** and has **no authentication yet** ([#60](https://github.com/varunrai/fsx-ontap-drs/issues/60), S-6). Enabling it, the read-only ONTAP user, its IAM role and what redaction masks are in [docs/status-page.md](../docs/status-page.md#hosted-status-page-optional-off-by-default).

## Tests

```bash
python3 -m unittest discover -s tests      # collector: topology, MPIO, clones, fencing, alerts, partial data, batching, drive letters, readiness checks
```

## Schema (`GET /api/status`)

`fsxn` is an alias of the first entry of `fileSystems`. `fileSystems` has one entry per FSx file system: backends that
read the same FSx id (one per SVM) are merged into it, its SVMs are listed in `svms`, and capacity and metrics are
counted once. Every LIF, volume and host names its `svm`; volumes and hosts also name their file system (`fsId`,
`fsIds`), and hosts have a `key`. Several file systems, backend discovery and the hosted requirements are described in
[../docs/status-page.md](../docs/status-page.md#several-file-systems).

One orchestrator that serves several file systems (#125: the lab, or `file_systems` in the module) needs no flags: the
local server reads the Terraform output `backends` and shows each file system, sending its registry name as `backend`
with every ONTAP read. A `--backend` entry takes the same name as `registry=<name>`.

```text
{ generatedAt, source: "live"|"demo", region, errors[],
  fileSystems[ fsxn + { backend, health: ok|warn|crit|unknown,     // one per FSx file system
                        svms[{name, backend, readFailed}] } ],      // one per orchestrator deployment reading it
  fsxn: { id, name, deployment, lifecycle, azs[2], nodes[{name, az, state, takeover}],
          lifs[{ip, name, svm, homeNode, node, az, state, home}], capacity{totalGiB, usedGiB, poolUsedGiB|null},  // SSD tier provisioned and used; capacity pool used (no provisioned size)
          throughputCapMBps, metrics{throughput[], iops[], latency[], ssdUsed[], poolUsed[]} },  // ssdUsed / poolUsed: two hours of each tier in GiB
  volumes[{ fsId, svm, name, kind: prod|clone, parent, sizeGiB, usedGiB, tier{ssdGiB, poolGiB, policy}|null, iops, latencyMs, throughputMBps,
            qos, owner, host, createdAt, expiresAt,
            luns[{lun, name, serial, sizeGiB, usedGiB, igroups[], letter, label, fsSizeGiB, fsUsedGiB}] }],
  readiness{ counts{ ready|warn|drift|onboarding|syncing|drilling|untested|failed|failed-over: n } },
  hosts[{ key: "<backend>/<hostname>", fsIds[], svm, hostname, iqn, state, health: ok|warn|crit, alerts[{level, text, kind, ref, since?, target{view, focus}}], consistencyGroup,
          productionInstanceId, volumes[], driveLetters{label: letter},
          replication{ sourceServerId, state, lagSeconds, lastSnapshot, direction, stagingAz, replicatingInstanceId },
          instances[{ role: source|drill|recovery, instanceId, name, state, az, ips[], iqn,
                      network: isolated|drill|prod, production, fenced, ebs[{id, device, sizeGiB, type}],
                      paths[{lif, sessions, expected, state}], diskReportAt,
                      luns[{lun, volume, kind, igroup, serial, sizeGiB, usedGiB,
                            letter, label, diskNumber, fsSizeGiB, fsUsedGiB}],
                      workflow{executionId, status, started, steps[{name, status}]} }],
          drillJob{ jobId, status, launchStatus, phase, startedAt, elapsedMinutes } | null,
          readiness{ state: ready|warn|drift|onboarding|syncing|drilling|untested|failed|failed-over,
                     checks[{ id: preflight|agent|replication|tag|record|launchTemplate|launchConfig|postLaunch|lastDrill
                                  |ladder|verified|backup|anomaly,
                              label, status: pass|warn|crit|running|pending|untested|na|unknown, text, fix,
                              progress{ pct|null, etaMinutes|null, phase, elapsedMinutes? } (replication while syncing, last drill while a drill runs) }],
                     progress{ status: running|done|failed, step, stepName, startedAt, updatedAt, error, stale } } }],
  events[{ time, level: info|warn|error, text }] }
```

## Pending
| # | Item |
|---|---|
| S-1 | ✅ Phase 1 done: a separate read-only status Lambda with a **read-only ONTAP role** (see Hosting). It has **no authentication** yet (S-6), and the read-only ONTAP user (cluster-level, `fsxadmin-readonly`) was verified on a lab FSxN; failover behaviour, large clusters and other FSxN versions are untested |
| S-2 | ✅ Live mode validated (2026-11-15). Confirmed: session `connections[].interface`, volume `metric`, `/storage/luns` serials (= Windows `SerialNumber`), FSx CloudWatch metrics. Fixed: expected sessions default to 2 (as the orchestrator), and host volumes come from LUN maps (the host record `volumes` is a label → letter map). Finding: `/cluster/nodes` returns no records on FSxN, so nodes are derived from the LIFs. Seen live: drill, failed drill (fail-closed), recovery after a partition with a fenced old source, path loss. Not yet seen live: failback |
| S-3 | Optional: per-volume CloudWatch metrics, and DRS staging disk sizes |
| S-4 | Disk reports are not scoped per instance in IAM (any guest with the role may overwrite any `/disks/*` report); display-only data, so accepted for the lab |
| S-5 | Path state comes from ONTAP sessions: a dead path still shows for ~12 min until ONTAP drops the session ([L-31](../docs/validation/evidence.md#l-31)/[L-34](../docs/validation/evidence.md#l-34)) |
| S-6 | Hosted page phase 2, authentication: access tokens at two levels (team and viewer), a cookie hand-off, and 401 responses for missing or invalid tokens. Until then the URL is the only secret ([#60](https://github.com/varunrai/fsx-ontap-drs/issues/60)) |
