# Safety model

A DRS launch does not know whether it is a drill or a real recovery, and the replica of C: carries the
source server's iSCSI configuration. The design therefore assumes every launched instance is dangerous
until proven otherwise. The orchestrator fails closed: when a signal is missing or contradictory, it
isolates and stops rather than guessing.

IDs such as G-01, L-17 and T-19 refer to the lab evidence log in [validation/](./validation/README.md).

> **Do not modify or skip the reboot-while-isolated step of the post-launch trigger (L-17, L-18).**

## Layers

| Layer | Control | Protects against |
|---|---|---|
| Network | Every DRS-launched instance boots in an **isolated security group** (HTTPS only). The trigger removes inherited persistent iSCSI logins and **reboots while isolated** (L-17). iSCSI is opened only after the guest has its unique IQN. | The replica logging in to production at boot (G-01), a drill reaching AD or applications (G-11), one launch template serving both modes (G-25) |
| Identity | Unique IQN per instance: `...:drill-<id>` (drill igroup only) or `...:<host>-<id>` (recovery) | The same IQN on source and replica (G-03) |
| ONTAP fence | Recovery **rotates** the production igroup initiator (add the new IQN, force-remove the old one) | The old source returning after a partition (G-23), live sessions from the old source (G-02) |
| Decision | Mode comes from two DRS signals (`isDrill` and the job's `initiatedBy`), re-derived at every privileged step; fail closed | Wrong mode (G-05) |
| Gate / containment | `verify_sessions` after login (before any disk work) and a `finalize` re-check of sessions. Any unexpected IQN re-isolates the instance and fails the action. Every failure re-isolates drills. | Anything the layers above missed |
| Ownership | Only the Lambda can modify ONTAP or the host record. Destructive ONTAP operations only touch `drl_*` FlexClones that carry the marker comment. | Teardown touching production (G-14) |

Further controls from the same log: drill clones are capped by a QoS policy so a drill cannot starve
production (G-08), several volumes require an ONTAP consistency group and fail closed without one (G-09),
and the DRS agent replicates only the boot disk (G-04).

## Mode detection

1. `drs:DescribeRecoveryInstances` (recoveryInstanceID is the EC2 instance id) gives `isDrill`, `jobID`,
   `sourceServerID` and the point-in-time snapshot.
2. `drs:DescribeJobs` gives `initiatedBy` (`START_DRILL`, `START_RECOVERY`, `FAILBACK`, `DIAGNOSTIC`).
3. `ModeOverride` (break-glass) is used only when a signal is unavailable. A contradiction fails.

| Signals | Mode |
|---|---|
| `isDrill=true` and `START_DRILL` | drill |
| `isDrill=false` and `START_RECOVERY` or `FAILBACK` | recovery |
| `DIAGNOSTIC` | noop |
| anything else | **fail closed** |

## Fail-closed rules

- Unknown or contradictory mode: nothing is attached, the instance stays isolated, the action fails and
  DRS marks the launch action failed.
- Several volumes without an ONTAP consistency group: a drill does not start (G-09).
- Recovery with live sessions from a running old source: fails closed unless `allowFenceStop` is true, either
  in the host record or as the `AllowFenceStop` Automation parameter (an explicit value overrides the host
  record; `default` defers to it). When it is true, the old source is force-stopped before the IQN is rotated.
  IAM allows that stop only on instances tagged `drs-fsxn:host` (any value; by convention the upper-case
  short host name, for example `drs-fsxn:host=APP01`). `scripts/onboard.sh` sets this tag idempotently; set it by hand only for a
  server onboarded another way ([onboarding.md](./onboarding.md#prerequisites)). If the tag is missing and the old source is still running
  with sessions, the stop is denied (AccessDenied), Prepare fails closed with a "FAILED CLOSED" SNS notification, the Automation fails and DRS marks the
  action failed: production is unchanged and the recovery instance stays isolated, but that recovery does not
  complete. If the old source is already stopped or has no sessions, recovery proceeds without the stop and
  the IQN rotation still fences it. Sessions from an instance EC2 reports as stopped or terminated are stale
  and ignored (L-22). A code fix (onboarding sets the tag) is planned and this paragraph will be updated then.
- IAM limits what the Lambda role can do, but less than the fencing-stop tag condition suggests.
  `ec2:CreateTags` is limited to the tag keys `drs-fsxn:mode` and `drs-fsxn:host`, not to particular
  instances, so the role can still put `drs-fsxn:host` on any instance. `ec2:ModifyNetworkInterfaceAttribute`
  cannot be limited by tag (it is evaluated against the network interface) and stays on all resources. The tag
  that DRS applies to recovery instances was not verified, so a resource-tag condition is a follow-up for the
  next lab run. Until then the B-22 rule below is enforced by code, not by IAM.
- `verify_sessions` sees an IQN other than the assigned one: the instance is re-isolated and the action fails.
- A failure only ever isolates DRS recovery instances. Calls for a source or production instance are rejected
  (B-22). One deliberate exception: if the DRS lookup itself raises (throttling or an outage), the instance is
  treated as possibly ours and isolated, because isolation is the fail-safe direction. A production instance
  passed to AttachLuns during a DRS API outage can therefore be isolated.
- ONTAP GET requests wait up to 150 s for the management endpoint, which follows FSxN's active AZ (L-33).
  Write requests never retry.

## What each control rests on

The IDs link each control to the lab evidence: G-01/G-02/G-03/G-23 and tests T-03, T-05, T-19, T-20 for
isolation and fencing, G-05 and T-06 for mode detection, G-14 and T-15 for clean-up, and L-17/L-18 for the
incident that forced the reboot-while-isolated step. Defense in depth that is **not yet implemented** (CHAP
for production initiators, a least-privilege ONTAP role) is listed in [SECURITY.md](../SECURITY.md).
