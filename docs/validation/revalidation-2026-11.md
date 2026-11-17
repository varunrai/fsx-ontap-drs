# Post-refactor lab re-validation (2026-11)

A live run of the refactored repository (module, `examples/lab`, `scripts/`) in one AWS region, from a
clean account state. It covers the path a user follows: `lab-up`, `onboard`, a drill, a real recovery and
`lab-down`. Ids are omitted on purpose.

**Result: the core DR path works, and the fixes for the defects the first run found were confirmed live in a
second run on the final code** (see [Run 2](#run-2-confirmation-on-the-final-code)). Open items are listed in
[Findings](#findings) and [Not covered](#not-covered-by-this-run).

## Run 1: first run after the refactor

| Step | Result | Evidence |
|---|---|---|
| `lab-up --yes` (46 resources, bootstrap, `onboard`) | Pass | exit 0; host registered; DRS source server created |
| DRS initial sync, boot disk only | Pass | `CONTINUOUS`, 100% replicated, no lag, all 11 initiation steps succeeded |
| `lab-up` rerun (idempotence) | Pass | `onboard` skipped every stage; real DRS field names confirmed |
| Preflight | Partial | passes MAZ, SSM, MPIO, IQN, LIF and agent checks; LUN-mapping and consistency-group checks returned WARN (F-1) |
| Drill | Pass | mode detected as drill; inherited iSCSI logins removed; reboot while isolated; IQN rotated; `VerifySessions` passed; both disks attached from FlexClones; production unaffected and still writable |
| Drill `terminate` | Pass | FlexClones and drill igroup removed |
| Real recovery, first attempt | Fail closed (expected) | old source still had live sessions and `allowFenceStop` was off, so nothing was attached or changed and the failure alert fired |
| Real recovery after `allowFenceStop=true` | Pass | old source stopped; IQN rotated; reboot while isolated; both disks attached; MPIO healthy; the original data and a later production write were present |
| `lab-down` first run | **Fail** | `terraform destroy` could not delete the VPC (F-3) |
| `lab-down` second and third runs (after removing the blocking security group) | Pass | exit 0, "everything was already gone" |

## Findings

| ID | Severity | Finding | Needed before v0.1.0 | Status |
|---|---|---|---|---|
| F-1 | Important | Preflight cannot read LUN mappings or volume layout from real ONTAP (`igroup_luns`, `consistency_group` return WARN "not determined"). The hermetic tests never exercised this path. | Yes | Fixed in #41; **confirmed live in run 2** (`igroup_luns` and `consistency_group` PASS) |
| F-2 | Important | `onboard` does not set the `drs-fsxn:host` EC2 tag the fencing stop needs. The lab had the tag; a user's own server will not. | Yes | Fixed in #41 and #42; the skip branch was confirmed live in run 2, the set-when-missing branch is covered by hermetic tests only |
| F-3 | Important | `lab-down` does not remove the "DRS default Replication Server" security group that DRS creates in the VPC, so the first run fails with `DependencyViolation`. Deleting that group by hand lets the rerun finish. | Yes | Fixed in #40; **confirmed live in run 2** (`lab-down` exited 0 on its first run) |
| F-4 | Minor | After a failed destroy and a rerun, the leftover listing is skipped ("no region") because Terraform outputs are gone, so orphaned DRS snapshots are not reported. | No | Fixed in #40; **confirmed live in run 2** (rerun with no outputs and `--region` works) |
| F-5 | Minor | `lab-down` does not delete DRS snapshots (by design); five remained after the run. | No | Fixed in #40; **confirmed live in run 2** (exact snapshots deleted; `--purge-orphan-snapshots` removed the rest) |
| F-6 | Gap | The status page was not exercised against a live lab (the lab was torn down first). | No, state it in the README | Closed: hosted page verified on a lab in [run 3](#run-3-hosted-status-page-on-a-lab-2026-11-17) (failover, large clusters and other FSxN versions still untested) |
| F-7 | Gap | The drill QoS cap was not confirmed in this run. | No, state it in the README | Open (not covered) |
| F-8 | Docs | A real recovery needs `allowFenceStop=true` set beforehand; make the failure message and guide step prominent. | No | Documented in #43; **confirmed live in run 2** (recovery succeeded first time with `allowFenceStop` set beforehand) |
| F-9 | Minor | After the real recovery and `lab-down`, one 35 GiB DRS-tagged EBS volume stayed in state `available` (created during the recovery). `lab-down` never deletes volumes. It was gone the next day: DRS removes it itself after a delay, so it is a delayed cleanup, not a permanent leak. | No | Not a defect; an optional purge is tracked in the lab-down issue |
| F-10 | Gap | The trigger guard, mode-override checks and igroup membership checks (final-review fixes I-1, I-2, I-5) passed on a real drill and a real recovery, but no live test has tried to make them refuse. | No | Open (hermetic tests only for the refusals) |
| F-11 | Residual | `ModifyNetworkInterfaceAttribute` stays unrestricted and `CreateTags` is limited by tag key only. Run 2 showed DRS tags its recovery instances with `AWSElasticDisasterRecoveryManaged` and `AWSElasticDisasterRecoverySourceServerID`, so a resource-tag condition is now possible. Run 5 found the primary ENI carries no tags, so only `CreateTags` could be scoped (done, #52 part a); `ModifyNetworkInterfaceAttribute` stays unrestricted. Igroup rotation was read-then-write, not a lock; it now re-checks before each add and rolls back its own add if a foreign initiator appears (#52 part b). ONTAP REST has no atomic compare-and-set, so a very small window remains and is caught by the post-rotation check. | No | Mitigated (#52) |

## Run 2: confirmation on the final code

Run after the fix wave (PRs 40 to 43) and the final-review fixes (PRs 47 to 49) were merged, in a fresh lab.

| Step | Result | Evidence |
|---|---|---|
| `lab-up --yes` | Pass | exit 0; preflight `igroup_luns` (2 LUNs) and `consistency_group` PASS; DRS agent installed and registered |
| DRS initial sync | Pass | `CONTINUOUS`, boot disk 100% replicated |
| `lab-up` rerun | Pass | 0 Terraform changes; all 8 preflight checks PASS; every `onboard` stage skipped |
| Drill | Pass | trigger guard admitted the real instance; inherited targets removed; reboot while isolated; `mode=drill`, drill IQN; both disks attached; production untouched |
| Drill `terminate` | Pass | no drill volumes or igroup left |
| Real recovery (`allowFenceStop` set first, with `drs-test.sh settings`) | Pass | succeeded on the first attempt; old source stopped; recovery instance on the production SG; the rotated IQN is the only initiator in the igroup, the old IQN is in none; both disks and the original data present |
| `lab-down` first run | Pass | exit 0; security groups removed after polling; `terraform destroy` removed 73 resources in one go; three of the five snapshots DRS reported were deleted, two were already rotated out by DRS |
| `lab-down --purge-orphan-snapshots` | Pass | region had no DRS servers or recovery instances; five orphan snapshots deleted; exit 0 with no Terraform outputs |
| Leftovers | One volume, removed by DRS later | one 35 GiB DRS volume was `available` right after teardown and gone the next day (F-9) |

## Run 3: hosted status page on a lab (2026-11-17)

Run on the code with the hosted status page merged (#59), in a fresh lab. Placeholders only; no ids.

| Step | Result | Evidence |
|---|---|---|
| `lab-up --yes` from an empty state | Pass | exit 0; 90 resources; DRS source onboarded |
| Enable the hosted status page | Pass | Terraform added exactly 8 resources, changed and destroyed none |
| Routes | Pass | `/` and the three static files 200; unknown path 404; path-traversal attempt 400; POST to the API 405; responses carry `no-store` and `nosniff` |
| Redaction | Pass | a scan of the response for the lab's real instance id, file-system id, both LIF IPs, security-group, subnet and VPC ids, IQNs, ARNs and the account id found none; masked IPs and FSx node names appear instead; `errors` empty |
| Structure against the local server | Pass | identical to `--dump --redact` output: 1 host, 2 volumes, 2 LUNs, 2 LIFs, 2 nodes, 6 events, 2 MPIO paths |
| Timing | Pass | first (cold) request about 5-7 s; cached requests about 0.04 s |
| Read-only ONTAP user | Finding, fixed | see below |

Findings:

- On FSx for ONTAP `fsxadmin` cannot create a cluster-level user (REST `POST /security/accounts` returned 403),
  so the generic cluster-level `readonly` role does not work (the built-in `fsxadmin-readonly` role does, see run 4). An SVM-scoped user with role
  `vsadmin-readonly`, connecting to the SVM management endpoint, works: account creation 201, the six reads
  the page makes and `/cluster` returned 200, two write attempts returned 403. Fixed in #59
  (`status_ontap_host`, docs corrected).
- The source instance cannot reach the ONTAP management endpoint by default (only the Lambda security group
  is allowed), so creating the user needed a temporary security-group rule, which was removed afterwards.
- One `handler init failed` log line appeared right after the secret changed during apply, then requests
  succeeded. Probably IAM propagation; not confirmed.

Not tested: behaviour during an FSxN failover, the per-attempt ONTAP timeout (10 s) on large clusters, other
FSxN versions, and rendering in a browser.

## Run 4: ONTAP roles on FSx for ONTAP (2026-11-17)

Run on a lab to find which ONTAP roles can replace `fsxadmin`. Placeholders only; no ids.

| Step | Result | Evidence |
|---|---|---|
| A. Custom ONTAP role | Finding | `fsxadmin` cannot create one: REST `POST /api/security/roles` (SVM-owned, with privileges) returned 403; a cluster-level user with the generic role `readonly` also returned 403 |
| B. Orchestrator as an SVM-scoped `vsadmin` user | Finding | user created by `fsxadmin` (`POST /api/security/accounts`, owner = the SVM, 201); on the SVM endpoint it read volumes, igroups, LUNs, LUN maps, iSCSI sessions, interfaces and `/cluster/jobs` (200) and could not create accounts (403). A real drill failed closed at the first QoS step: `GET /storage/qos/policies` returned 403 in `ensure_qos_policy`; the instance was contained and notified, teardown left no drill volumes or igroups |
| C. Status page as a cluster-level `fsxadmin-readonly` user | Pass | created by `fsxadmin` (`POST /api/security/accounts`, role `fsxadmin-readonly`, 201); on the cluster endpoint 200 for `/cluster` and the six page reads (filtered by `svm.name`), 403 for `POST /storage/volumes` and `POST /security/accounts` |
| D. Hosted status Lambda with that user | Pass | `status_ontap_host` left empty (falls back to `fsxn_management_ip`); no per-source errors, same structure, no identifiers in the response |

Conclusions:

- The status page uses `fsxadmin-readonly` on the cluster endpoint, with no separate endpoint. The SVM-scoped
  `vsadmin-readonly` user remains a working alternative.
- The orchestrator stays on `fsxadmin`: the built-in SVM roles are refused on QoS policies. Not tested: moving
  QoS policy creation into the admin-run onboarding step so the orchestrator only assigns an existing policy;
  whether `vsadmin` could then do the rest of the drill flow is unknown.
- The FSx admin password can be changed outside Terraform. The lab or orchestrator secret must then hold the
  current password, or the orchestrator gets 401.

## Not covered by this run

Failback, a network partition with the old source still running, iSCSI path loss and FSxN HA failover were
validated before the refactor (see the other files in this folder) and were not repeated here. The drill QoS
cap (F-7) was not confirmed. The hosted status page was verified in run 3, except the items listed there as
not tested. Run 4 covered which ONTAP roles work.

## Next

Tag `v0.1.0` with the open items above stated plainly in the release notes. Follow-ups: F-11 (resource-tag conditions), a live check of the
drill QoS cap, status page access tokens (#60), and the untested path to a narrower orchestrator role (QoS policy creation in onboarding).
