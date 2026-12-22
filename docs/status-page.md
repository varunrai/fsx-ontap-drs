# Status page

A small, read-only status page for the drill-aware DRS and FSxN solution. It needs no build step and no
dependencies: a Python standard-library server plus a vanilla JavaScript, SVG and CSS page. It runs locally, or
optionally as a hosted Lambda with redacted data ([below](#hosted-status-page-optional-off-by-default)). The full
reference (data schema, data sources, alert rules, IAM, pending items) is in
[status-page/README.md](../status-page/README.md).

## What it shows

- **Notification bell** in the header: a badge with the number of active alerts, coloured by the worst severity. It
  replaces the problem chips that used to sit under the tabs. The panel lists **Needs attention** (worst first) and
  **Setting up** (hosts still onboarding or in their initial sync). The same problem on several hosts folds into one
  group that expands to the hosts. Clicking an alert jumps to the DR status or Onboarding tab, selects the host and
  scrolls to the panel that shows the problem. What is new is tracked per browser: unseen alerts carry a dot, and
  **Mark all seen** clears them. The tab labels get a dot when an alert points at them, and the page title shows the
  count, for example `(3) DRS × FSxN · DR Status`; the favicon takes the badge colour. A time is shown only where the
  source data has one: a replication lag alert shows when it began, approximate (to the minute) and marked with `~`;
  drill clones past TTL show when the TTL expired; a failed post-launch run shows the **workflow's start time** (not
  when it failed). MPIO and most readiness warnings have no time. An alert without a time that appears while the page
  is open gets an "appeared hh:mm (while you were watching)" note; alerts that carry a time (replication lag, drill
  clones, post-launch) show that time instead. Alerts that clear while the page is open are listed under "Cleared
  while you were watching", the last 5 only, until you reload. These notes are per visit: there is
  **no shared alert history yet** (a stored, shared history is [#133](https://github.com/varunrai/fsx-ontap-drs/issues/133)).
  Runs in flight show on each host card and in the post-launch pipeline, because several drills can run at once.
- **Hosts:** DR state (protected, drill, failed over, failback), health, MPIO path count, replication lag, alerts.
- **A live architecture diagram:** both AZs, the source, drill and recovery instances, the security-group state,
  the iSCSI paths per MPIO session (source blue, drill pink, recovery orange, each with its own line pattern; a down
  path is red), the FSxN HA pair, production volumes with their drill
  FlexClones and QoS, DRS replication, and a fenced source greyed out.
- **SVM lanes:** each file system box holds one lane per SVM, drawn across the two nodes, with that SVM's iSCSI
  endpoint on each node and its volumes. The selected host's SVM is first and open; every other SVM is a one-line lane
  that opens on click (or Enter). A lane names its problems: an endpoint down or away from home, clones past their TTL,
  hosts that need attention (counted when there are several; hovering the lane names them), or an SVM that could not be
  read. A volume cloned more than once is one stacked tank with
  a ×N badge; hovering it lists every clone with its drill, host, age, TTL, ONTAP used and QoS.
- **Tiering:** each file system has a Storage tiers card. The SSD tier is a bar against its provisioned size with the 85%
  critical line marked (amber from 70%, the same lines as the file system health). The capacity pool has no provisioned
  size, so it is a number, its share of the data and a two-hour trend that grows as data cools out of the SSD tier; it
  raises no alert, and nothing is drawn when CloudWatch reports no pool figure. Hovering either row gives exact
  figures. With several file systems, a total sits above the list (SSD used of provisioned, the pool, and a chip for the
  file systems over 85% that selects them), and each group header and the filter's hover text name SSD and pool. Per
  volume, a popup beside the volume's tank shows how much is on SSD and how much is in the capacity pool, with its tiering policy
  (SSD only, Snapshots → pool, Auto → pool, All → pool), and a thin SSD | pool bar appears under a volume's line in the side panel once part
  of it has tiered out. The volume figures come from ONTAP's volume space footprints, read through the same read-only
  batch as everything else. In the diagram, each volume tank shows the part of the volume that has cooled into the
  capacity pool as a pale layer sinking to the bottom, and each file system box has a tier base under it: the SSD tier
  as a bar with the 85% line ticked, and the capacity pool drawn open-ended (it has no size). The base is shape only;
  hover it for the figures.
- **Data disks:** a tile per LUN with drive letter and NTFS usage, kept separate from the ONTAP written space shown
  per FSxN volume. Hovering or clicking an instance opens its drive panel beside the card: a tile map grouped by FSxN
  volume for many drives (a compact table for six or fewer), the drives over 75% (amber) or 90% (red) listed worst
  first, a Windows | Storage switch for what the fill measures (space the guest has allocated, or blocks ONTAP has
  written), and how old the guest report is (amber after an hour: it refreshes every 30 minutes). On a drill or
  recovery instance, a drive that did not come back shows as a dashed gap and the count reads "20 of 22 drives".
- **The post-launch pipeline** step by step, an **FSxN panel** (SSD capacity, the capacity pool with the share of data
  that has tiered out, throughput, IOPS, latency, the iSCSI endpoints as an SVM by node table, and one line per volume
  with its used bar, its number of clones and "past TTL"; clicking a line opens the volume in the panel below) and an
  **event feed** of DRS jobs and post-launch runs from the last 24 hours.
- **Volumes and drills** (under the diagram), for the selected host or for every host on its file system:
  - A timeline of when each drill cloned each volume and when that clone's TTL ends. A clone past its TTL is drawn red
    up to now and says "past TTL, still there".
  - A table per host: production beside each drill's clones, volume by volume and LUN by LUN. A volume added after a
    drill reads "not cloned". Up to three drills have a column; with more, the two newest and every past-TTL one do.
    A long LUN list is a strip of drive tiles until expanded.
  - Selecting a drill marks it in the timeline and the table (Esc clears it). Volumes and clones that no listed host
    claims are under **Other volumes**.
- **Several file systems:** one orchestrator serving several file systems, or one deployment per file system, shown together and grouped ([below](#several-file-systems)).
- **Onboarding & readiness** (second tab, `#readiness`): live `onboard.sh` progress and a standing check that every
  onboarded host is still set up the way onboarding left it ([below](#onboarding-and-readiness)).

## Several file systems

A **backend** is one FSx for ONTAP file system the page reads: either a file system of one orchestrator's backend
registry (`file_systems`, [#125](https://github.com/varunrai/fsx-ontap-drs/issues/125); the lab works this way), or a
separate orchestrator deployment with its own `name_prefix`, parameter prefix, Lambda and SSM document. The page shows
all of them at once:

- **File-system filter** (top of the Protected hosts panel, DR status tab): a heat strip with one cell per file system
  (colour = health, fill = capacity used, hatched = no data; hover for name, % and hosts) and a checklist worst first
  (health, fill bar, host count). Up to 4 file systems the list is shown inline; with more it opens from a
  **Choose** button as a popover over the page (Esc or a click outside closes it), so the panel keeps its height with 10 or
  15 file systems. The popover scrolls and has a search box from 7 file systems. Select one or several file systems
  by clicking a cell or a row; **All** and **Clear** show every file system, **Problems** selects the ones that are not
  `ok` or are at least 85 % full. No selection means all. The selection is kept in `?fs=a,b`. With one file system
  there is no filter and the page looks as it always did.
- **Host list:** one collapsible group per file system (shared ones with several hosts first, then dedicated ones).
  A host is listed under the file system whose deployment holds its record. A host whose volumes are on two file
  systems would show under the second one as a ghost row ("spans 2 FS"); today no deployment produces that (see the
  limit below), the demo scenario ⑦ shows it.
- **Diagram:** one FSxN box per file system the selected host uses, with that host's volumes; the other hosts'
  volumes on the same file system are summarised as a count, not drawn.
- **Several SVMs on one file system** (one deployment per SVM, or one registry entry per SVM) are one box with one lane
  per SVM; its capacity and metrics are counted once, and their hosts share one host group.
- **Storage panel:** one panel per file system, open for the selected host's file systems and collapsed to a one-line
  summary (capacity, IOPS, latency, volumes, warning) for the others.
- **Readiness tab:** the matrix is grouped by file system. Hosts are addressed by `<backend>/<hostname>`, so two
  deployments that both have an `APP01` do not clash (`?host=` accepts that key or a plain hostname).
- **A failing file system** (unreachable ONTAP, a failed read) goes `unknown` and its hosts' storage checks go
  `unknown`; the others render normally and `errors` names the backend.

### How backends are defined

1. **Tag discovery (default hosted, `--discover` locally).** Each orchestrator Lambda carries the tags
   `drs-fsxn:backend` (the `name_prefix`), `drs-fsxn:fsx-id`, `drs-fsxn:svm`, `drs-fsxn:param-prefix`,
   `drs-fsxn:automation-doc`, `drs-fsxn:ontap-host`, the launch setup its hosts are checked against (`drs-fsxn:isolated-sg`,
   `drs-fsxn:recovery-profile`, `drs-fsxn:post-launch-doc`, `drs-fsxn:dr-subnet`) and, when `status_ontap_secret_arn` is set,
   `drs-fsxn:status-secret-arn`. The readiness checks use each deployment's own launch setup; a deployment without those
   tags (deployed before they existed) is checked against the page's own config and shows false drift until it is re-applied. The module adds them, nothing to do. The page lists functions with the
   `drs-fsxn:backend` tag whose name starts with `status_discovery_name_prefix` (default `drs-fsxn`) in its own
   account and region, using the Resource Groups Tagging API (`tag:GetResources`, which returns tag metadata only
   and cannot be scoped to a resource). Results are cached for the readiness TTL. A function missing a required
   tag is skipped and reported in `errors`. Deployments whose `name_prefix` does not start with the discovery
   prefix are not discovered.
2. **Explicit list.** Local: `--backend name=a,function=F,fsx-id=fs-...,svm=S,prefix=/p,doc=D` (repeat per file
   system) or `--backends-file backends.json` (a JSON list with `name`, `function`, `fsxId`, `svm`, `paramPrefix`,
   `automationDoc`). An explicit list wins over discovery. Hosted: the single-backend keys of `STATUS_CONFIG` are
   the primary backend; `discover: false` turns discovery off.
3. **One orchestrator, several file systems ([#125](https://github.com/varunrai/fsx-ontap-drs/issues/125)).** When the
   module gets `file_systems`, it renders `STATUS_CONFIG.backends`: every file system of the registry, `default`
   first, each with its own `paramPrefix`, `ontapHost` (`status_ontap_host`, default `management_ip`) and read-only
   `secretArn` (`status_ontap_secret_arn`, required on every file system with the status page). It also sets
   `discover: false`. Disk reports of all of them are read from `diskPrefix`, the deployment's own prefix, because
   the guest knows only that one. The first file system is the primary (the Lambda's `ONTAP_HOST` and
   `STATUS_ONTAP_SECRET_ARN`). The page never reads the backend registry: it names the admin secrets.
   The **local** server gets the same list from the Terraform output `backends` (the lab has it; no flag needed):
   one backend per file system, all on the one orchestrator function, and each ONTAP read (`ontap_get`) carries the
   file system's registry name as `backend`. In an explicit list that name is `registry=<name>` (`--backend`) or
   `registryName` (`--backends-file`); a backend without one sends none.

The existing single-backend flags and config keys keep working and are read as one backend.

### Hosted page: what the other file systems need

The hosted Lambda reads ONTAP itself (it does not invoke an orchestrator), so each discovered backend needs:

- its `drs-fsxn:ontap-host` and `drs-fsxn:status-secret-arn` tags (set `status_ontap_host` and
  `status_ontap_secret_arn` on that deployment); a backend without them is skipped and listed in `errors`;
- the ARN of that read-only secret in `status_discovery_secret_arns` on the status page's deployment. A tag value is
  not trusted to grant secret access, so the operator lists them. The role's `secretsmanager:GetSecretValue` is the
  own secret plus that list, nothing else;
- network reach: the other file system's security group must allow 443 from the status Lambda's security group.
  Not managed by this module. (The file systems of one deployment's `file_systems` already allow it: the status
  Lambda shares the orchestrator's security group.)

The status role also gets `tag:GetResources` and `ssm:GetParametersByPath` under `/<status_discovery_name_prefix>*`.
It still has no `lambda:Invoke*`. Risk accepted: anyone who can create a Lambda named `<prefix>*` with the tags gets
its parameters read by the page; the page only reads.

### Limits

- A host lives on one file system today (its record, igroup and consistency group belong to one deployment), so the
  "spans 2 FS" case renders but has no data source until the orchestrator can attach LUNs from two file systems.
- Cost: N file systems cost N times the per-deployment reads (one CloudWatch call, one ONTAP bundle, one
  launch-settings sweep each), all cached and run in parallel. The DRS reads, and the executions of each automation
  document, are shared: read once per refresh. An execution SSM cannot return (throttling) is left out and named in
  `errors`; the others still show. If it ever matters, the fallback is to poll only the open panels.
- Validated live with one orchestrator and three file systems (two file systems, one with a second SVM) in lab
  run 10, hosted and local, also with one file system unreachable ([M-A5](validation/evidence.md#m-a5),
  [M-A6](validation/evidence.md#m-a6), [M-D11](validation/evidence.md#m-d11)). The readiness fix commands name the
  file system (`--backend <registry name>`) for `onboard.sh`, `drs-test.sh settings` and `backup-restore-test.sh`
  ([#245](https://github.com/varunrai/fsx-ontap-drs/issues/245)). The file systems of one orchestrator share its
  automation document; the page reads its executions once per refresh, not once per file system
  ([#251](https://github.com/varunrai/fsx-ontap-drs/issues/251)).

## Onboarding and readiness

The **Onboarding & readiness** tab answers two questions: how far along is the onboarding of a server, and is every
onboarded server still ready for a drill or a recovery. It is read-only like the rest of the page; the fix for
anything it flags is one of the operator scripts, and the page shows that command.

- **Needs attention:** every warning or failed check across the hosts, worst first, each with the command that fixes
  it. The matrix below it is collapsed while everything passes.
- **Fleet matrix:** one row per host, one column per check. Hosts that need attention sort first. A host appears as
  soon as `onboard.sh` starts on it, before it has a host record or a DRS source server.
- **Host detail** (click a row): a stepper (Preflight, DRS agent, Replication, Tag + record, Launch settings,
  Post-launch, First drill), the `onboard.sh` progress line, and every check with its reason and, when it is not
  passing, the command that fixes it (with a Copy button).
- **On the DR status tab:** each host gets a readiness badge, and every `crit` check (and a last drill older than the
  limit) becomes a host alert, so drift shows up in the host's health.

**Progress record.** `onboard.sh` writes `<prefix>/onboarding/<HOST>` in SSM at each of its four steps and when it
finishes or fails, with a summary of the preflight result. Writes are best effort and never change what the script
does. A record still `running` with no update for 2 hours is stale: the step it stopped at shows a warning
("onboard.sh stopped reporting at step N"), later steps stay `pending`, and the host is `warn`, not drift.

| Check | Pass | Warn | Crit |
|---|---|---|---|
| Preflight | the last `onboard.sh` preflight passed | it passed with warnings | it failed |
| DRS agent | exactly one replicated disk (the boot disk) and `autoReplicateNewDisks` off | no replicated disk reported yet, or `autoReplicateNewDisks` on (a LUN added later would be copied; the fix is `aws drs update-replication-configuration --no-auto-replicate-new-disks`, [L-36](validation/evidence.md#l-36)) | no source server, or more than one disk (the LUNs would replicate, [G-04](validation/evidence.md#g-04)) |
| Replication | `CONTINUOUS` | lag over 300 s, or a paused or unknown state | `STALLED` or `DISCONNECTED` |
| Fencing tag | `drs-fsxn:host` on the production instance matches the host | | missing or different: a recovery cannot stop the old source as a fence |
| Host record | exists and names the right instance | | missing or naming another instance |
| Launch template | default version has only the isolated SG, the DR subnet, the recovery profile and IMDSv2 | | anything else: a drill could boot with network access |
| Launch configuration | post-launch actions on, started, no private-IP copy | IP copy, not started, or right-sizing not `NONE` | post-launch actions off |
| Post-launch action | `FSxN attach LUNs` is active, not optional and runs the `PostLaunchTrigger` document | | missing, inactive, optional or another document: the LUNs never attach and the [L-17](validation/evidence.md#l-17) guard never runs |
| Last drill | the newest drill succeeded within 30 days (also when DRS reports its post-launch action failed but the host record's `lastDrill` names that drill's attach as passed: the restart after DRS's post-launch conversion can end DRS's run of the trigger, which only waits for the attach) | drill overdue (older than the limit) | the newest drill failed |
| Locked snapshots | every volume of the host has a locked snapshot newer than 2 hours | the newest one is older (the ladder has stopped) | a volume has no snapshot with a running lock: nothing to restore a damaged LUN from; or the LUNs span volumes and the record is not on `latest` (#196); or the hourly check recorded ladder drift (`ladderDrift`, #202), shown with its problems and the `onboard.sh --ladder` fix |
| Verified restore point | `lastVerifiedGood` stays locked for more than 48 hours | its lock runs out within 48 hours: drill again | its lock ran out, or the lock time cannot be read |
| Backup restore test | every volume's last `backup-restore-test.sh` passed within 30 days | failed, older than 30 days, unreadable, or a volume never tested | |
| Anomaly | no anomaly on the host record | | an anomaly is set: `newestLocked` and `matchDrsPit` drills pick a snapshot from before it; for a restore, name one yourself ([lab guide](./lab-guide.md#restore-a-lun-from-a-locked-snapshot)) |

- **A running drill shows as in progress.** From the moment `drs-test.sh drill` starts the DRS job, the "Last drill"
  check is `running` with the phase (DRS converting the disk, launching the instance, running the post-launch
  action), the minutes elapsed and, for the first 28 minutes, what is typically left; the host shows `drilling`. On
  the DR status tab the host header shows "drill job running" until the drill instance appears (the first ~15 minutes
  are DRS converting the disk, with no instance to draw yet). A job that stays `started` for more than 6 hours is not
  treated as active.
- **A drill is not over when DRS closes the job.** DRS marks the drill job `COMPLETED` as soon as the instance is
  launched; the post-launch action (attaching the LUNs) runs afterwards, once DRS has found the SSM agent on the new
  instance, and its run has no status until then. That wait is shown as in progress ("waiting for DRS to find the SSM
  agent", "DRS is starting the post-launch action", "running the post-launch action"), never as a failure. A drill is
  only reported as failed when DRS says so, and the page then shows the reason: the action's `failureReason`, "launch
  failed", or, when DRS gave none, where to look (the AttachLuns automation execution, the guest log group and the SNS
  alert). If DRS has not started the action 30 minutes after the launch, the check is `crit` ("drill stalled"). A
  drill whose action is still running 6 hours after it started is no longer shown as in progress: it is `crit`
  ("never finished"), never a success ([#289](https://github.com/varunrai/fsx-ontap-drs/issues/289)).
- **Never drilled is `untested`, not a warning.** A host whose configuration is all correct but that has never been
  drilled has not proven it can recover, but nothing is wrong either. The "Last drill" check shows `untested`
  (blue, with the command for the first drill), the host shows `not drilled`, no alert is raised and the host stays
  healthy on the DR status tab. It turns `ready` after the first successful drill. A drill that is merely old is a
  warning ("drill overdue"). DRS job history is read for the drill limit plus a day, so a drill older than that
  cannot be told apart from none and also shows as `untested`.
- **Syncing is progress, not a warning.** While DRS is starting replication, transferring data, working through the
  backlog, creating a snapshot or rescanning, the Replication check is `running` (pulsing cyan) with the phase, the
  percentage and the DRS estimate ("transferring data, 52%, about 22 min left"), and the host shows `syncing 52%`
  instead of `warn`. The percentage is `min(replicated, total - backlog) / total`: DRS can report all bytes
  replicated while a backlog is still waiting. "Last drill" is `pending` until replication is continuous. A stalled
  or disconnected sync is still `crit`.
- **Restore points ([#180](https://github.com/varunrai/fsx-ontap-drs/issues/180)).** The page reads the snapshots of
  every production volume that holds a LUN (with their lock times, one extra GET-only call) and the
  `<prefix>/backup/<volume>` records `backup-restore-test.sh` writes. A host on `snapshotSelection=latest` has no locked restore points, so "Locked snapshots" and "Verified restore
  point" are `n/a`. A host whose LUNs span volumes but whose record is not on `latest` (onboarded before
  [#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)) shows "Locked snapshots" as critical, with the
  `drs-test.sh settings` command that sets `latest` as the fix. No drill has verified a
  restore point yet: `untested`, like "Last drill". No backup restore test recorded: `n/a`, because the backup
  module is optional.
- A check that could not be read shows `unknown` (counted as a warning) and the source appears in the partial-data
  banner. A failed ONTAP, DRS, EC2 or host-record read also gives each host a warning that names it, and a DR state
  that depends on DRS shows `unknown` rather than `unprotected` or `protected`
  ([#286](https://github.com/varunrai/fsx-ontap-drs/issues/286)).
- During onboarding, checks for steps that have not run yet are `pending`, not failures.
- While a host is failed over or failing back, replication, the launch settings and the last drill describe the old
  direction, so they show `n/a`. So does the verified restore point: no drill can renew it until failback. During a failback the production subnet is accepted in the launch template.
- Limits: 30 days for the last drill and 2 hours for a stale run. The launch settings are re-read at most every
  5 minutes. Locally: `--drill-max-age-days`, `--progress-stale-hours`, `--readiness-ttl`. Hosted: the module
  variables `status_drill_max_age_days`, `status_progress_stale_hours`, `status_readiness_ttl_seconds`.
  Restore points: 2 hours for the newest locked snapshot, 48 hours for the verified lock, 30 days for the backup
  restore test. Locally: `--ladder-stale-hours`, `--verified-warn-hours`, `--backup-test-max-age-days`. Hosted:
  `status_ladder_stale_hours`, `verified_warn_hours` (shared with the drill sweep's alert),
  `status_backup_test_max_age_days`.
- Drift is visible only while someone has the page open. Alerting when nobody is looking is tracked in
  [#96](https://github.com/varunrai/fsx-ontap-drs/issues/96).

## Run it

```bash
python3 status-page/server.py --demo     # simulated scenarios, no AWS needed: http://127.0.0.1:8787/?demo=1
python3 status-page/server.py            # live, using your AWS credentials
```

Demo mode serves simulated scenarios (steady state, drill, recovery, failback, incident, onboarding, several file systems). Add `&tour` to the URL to
cycle through them or `&scenario=...` to pick one.

Live mode reads its settings from the Terraform outputs in `--tf-dir` (default `examples/lab`; use
`--tf-dir examples/existing` for your own deployment), or from flags. The Region is `--region`, the Terraform output
`region`, `AWS_REGION` or `AWS_DEFAULT_REGION`; there is no default, and live mode stops when none is set.

```bash
python3 status-page/server.py --no-terraform --region <region> --function <orchestrator-lambda> \
  --fsx-id <fs-id> --svm <svm> --automation-doc <attach-automation-doc>
```

`python3 status-page/server.py --help` lists the rest (`--port`, `--ttl`, `--dump`, `--param-prefix`, the
security-group options, the readiness limits, `--backend`, `--backends-file`, `--discover` and `--redact`).

### Local and read-only

- The local server binds to `127.0.0.1` only. Do not expose it: the data describes your DR topology (addresses,
  IQNs, instance ids). It answers only requests addressed to `127.0.0.1:<port>` or `localhost:<port>` (403 for any
  other `Host`), so a web page cannot read it through DNS rebinding
  ([#323](https://github.com/varunrai/fsx-ontap-drs/issues/323)).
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
- It serves `/api/status` (redacted JSON) and the page. Only `index.html`, `app.js`, `demo.js`, `summary.js`, `drives.js`, `topology.js`, `diagram.js`, `panel.js` and `style.css`
  are served, every other path returns 404, and only `GET` and `HEAD` are accepted.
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
| `status_drill_max_age_days` | `30` | Readiness: last drill older than this is a warning |
| `status_progress_stale_hours` | `2` | Readiness: a running `onboard.sh` record without an update for this long is stale |
| `status_readiness_ttl_seconds` | `300` | Readiness: how long the per-host launch settings are cached |
| `status_ladder_stale_hours` | `2` | Readiness: a volume whose newest locked snapshot is older than this is a warning |
| `status_backup_test_max_age_days` | `30` | Readiness: a backup restore test older than this is a warning |
| `status_discovery_name_prefix` | `drs-fsxn` | Discovery: other deployments whose Lambda name starts with this ([above](#how-backends-are-defined)) |
| `status_discovery_secret_arns` | `[]` | Discovery: the read-only ONTAP secrets of the other deployments the page may read |
| `verified_warn_hours` | `48` | Readiness: the verified restore point's lock ends within this (shared with the sweep's alert) |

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
- If the secret is encrypted with a customer-managed KMS key, list the key in the module input
  `secret_kms_key_arns`: the status role then gets `kms:Decrypt` on it through Secrets Manager.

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
calls, `ssm:GetParametersByPath` (under the parameter prefix and `/<status_discovery_name_prefix>*`), SSM Automation describe and get calls, EC2
describe calls for instances, volumes and subnets, the readiness reads `drs:GetLaunchConfiguration`,
`drs:GetReplicationConfiguration`, `drs:ListLaunchActions` and `ec2:DescribeLaunchTemplateVersions`, `fsx:DescribeFileSystems`, `cloudwatch:GetMetricData`,
`tag:GetResources` (discovery of other deployments) and `secretsmanager:GetSecretValue` on the status secret (with
`file_systems`: each file system's status secret) plus
`status_discovery_secret_arns` only. It also carries the AWS-managed
`AWSLambdaVPCAccessExecutionRole`. It has no `lambda:Invoke*`, so the hosted page cannot run any orchestrator action.

### What redaction masks

Every string in the status passes through the masking patterns below before it leaves the Lambda, including text in
alerts and events. The same input always gets the same mask, so the page still matches ids across fields.

- **Masked:** IP addresses (shown as `10.255.x.x`), iSCSI IQNs, EC2 instance, EBS volume and snapshot, security group,
  subnet, VPC, network interface, AMI, FSx file system, FSx volume and SVM, launch template and DRS source server and
  job ids, FSx node names and `drl_` clone-name ids, AWS account ids and
  ARNs, and SSM automation execution ids.
- **Visible:** host names, DR states, health, replication lag, sizes, usage, throughput, IOPS and latency, volume
  names, and the text of alerts and events with the identifiers above masked.

Redaction is pattern-based and **not exhaustive**. Anything that does not match a pattern passes through, including:

- LUN serial numbers, the SVM name, LIF names, igroup and LUN names, consistency-group names and the clone
  volume host field
- the FSx file system `Name` tag, EC2 instance `Name` tags and drive labels
- availability zones and QoS policy names
- other AWS id types, IPv6 addresses, and EC2-default host names that encode a private IP (`ip-10-...`)
- identifiers glued to an underscore or another prefix (`acct_<12 digits>`, `pre-i-<hex>`), and uppercase ids

If any of these is sensitive for the people who might get the link, do not enable the hosted page until access
tokens are in.

Other rules:
- Error entries are reduced to `<source>: unavailable` on the hosted page, because exception text can contain names
  that masking cannot recognise. The local server shows full errors.
- Other free text is not served either ([#324](https://github.com/varunrai/fsx-ontap-drs/issues/324)): an
  `onboard.sh` error message (it can quote a Lambda or ONTAP error), DRS's `failureReason` for a failed post-launch
  action, and a backup restore test's `reason`. The hosted page says where to look instead; the local server shows
  them.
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
