# Post-refactor lab re-validation (2026-11)

A live run of the refactored repository (module, `examples/lab`, `scripts/`) in one AWS region, from a
clean account state. It covers the path a user follows: `lab-up`, `onboard`, a drill, a real recovery and
`lab-down`. Ids are omitted on purpose.

**Result: the core DR path works. The repository is not tagged yet**, because the run found defects that
must be fixed first (see [Findings](#findings)).

## What was run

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

| ID | Severity | Finding | Needed before v0.1.0 |
|---|---|---|---|
| F-1 | Important | Preflight cannot read LUN mappings or volume layout from real ONTAP (`igroup_luns`, `consistency_group` return WARN "not determined"). The hermetic tests never exercised this path. | Yes |
| F-2 | Important | `onboard` does not set the `drs-fsxn:host` EC2 tag the fencing stop needs. The lab had the tag; a user's own server will not. | Yes |
| F-3 | Important | `lab-down` does not remove the "DRS default Replication Server" security group that DRS creates in the VPC, so the first run fails with `DependencyViolation`. Deleting that group by hand lets the rerun finish. | Yes |
| F-4 | Minor | After a failed destroy and a rerun, the leftover listing is skipped ("no region") because Terraform outputs are gone, so orphaned DRS snapshots are not reported. | No |
| F-5 | Minor | `lab-down` does not delete DRS snapshots (by design); five remained after the run. | No |
| F-6 | Gap | The status page was not exercised against a live lab (the lab was torn down first). | No, state it in the README |
| F-7 | Gap | The drill QoS cap was not confirmed in this run. | No, state it in the README |
| F-8 | Docs | A real recovery needs `allowFenceStop=true` set beforehand; make the failure message and guide step prominent. | No |

## Not covered by this run

Failback, a network partition with the old source still running, iSCSI path loss and FSxN HA failover were
validated before the refactor (see the other files in this folder) and were not repeated here.

## Next

Fix F-1 to F-3 on their own issues, then repeat a drill and a clean `lab-down` once and tag `v0.1.0`.
