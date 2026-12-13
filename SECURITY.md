# Security policy

## Reporting a vulnerability

Please report vulnerabilities **privately** using GitHub's private vulnerability reporting for this
repository: open the repository's **Security** tab and choose **Report a vulnerability** (a security
advisory). Do not open a public issue or pull request for a vulnerability, and do not include real account
ids, credentials or hostnames in any report. We will acknowledge the report and agree a fix and disclosure
timeline with you in the advisory.

## Scope

In scope: the orchestration in this repository (the Lambda, the SSM documents and guest library, the
scripts) and the AWS IAM and network design that the Terraform module creates. Out of scope: AWS services
themselves (DRS, FSxN, SSM), ONTAP, and a customer's own account configuration.

## Security-relevant design points

- **Isolation at launch.** Every DRS-launched instance boots in an isolated security group that allows only
  HTTPS egress. iSCSI is opened only after the instance has its own unique IQN, and the trigger removes the
  inherited iSCSI logins and reboots the instance while isolated. A source onboarded with `--boot-login` keeps no
  saved logins, so its copies skip that reboot and rely on the startup task's instance-ID check instead
  ([docs/safety-model.md](docs/safety-model.md)).
- **Fencing by IQN rotation.** A recovery rotates the production igroup initiator, so a returning old
  source sees no LUNs. Mode detection fails closed.
- **Ownership.** Only the orchestrator Lambda modifies ONTAP or the host record. Its changes to production objects
  are the recovery's IQN rotation, the locked snapshot ladder on a host's volume and the operator-started LUN
  restore; teardown and the sweep delete only drill FlexClones and snapshots that carry the marker comment.
- **Locked restore points.** ONTAP snapshot locks on the production volumes, which nobody (not the orchestrator,
  not an ONTAP administrator) can delete or shorten before they expire; every lock the code sets is capped by
  `lock_max_hours`. An hourly check alerts on a weakened ladder and on a ransomware-like rewrite
  ([docs/architecture.md](docs/architecture.md#locked-restore-points-the-ladder)).
- **Least-privilege roles.** Separate IAM roles for the Lambda, the SSM Automation and the recovery
  instance profile; the Lambda's secret access is limited to exactly the ONTAP secret ARNs it is given (one, or
  one per file system with `file_systems`), never a wildcard.
- **ONTAP credentials** are held in AWS Secrets Manager and read only by the orchestrator Lambda (and, for its
  separate read-only user, the hosted status page). The module takes the secret ARNs as inputs and never creates a
  secret.
- **TLS verification** of the ONTAP REST endpoint defaults to `true` in the module (`ontap_verify_tls`). The
  lab example turns it off knowingly, for the self-signed certificate.
- **Lab-only Lambda actions**: `lab_setup`, `lab_cleanup` and `lab_release_ladder` mutate ONTAP (map LUNs, delete
  consistency groups, detach the locked snapshot ladder) and are refused unless the module input
  `enable_lab_actions` is `true` (Lambda environment variable
  `ENABLE_LAB_ACTIONS`). It defaults to `false`; only `examples/lab` sets it. Leave it `false` everywhere else.
- **Post-launch trigger guard**: the `PostLaunchTrigger` SSM document refuses (exit 1, no changes) unless the
  instance is in the module's isolated security group, read from instance metadata. It passed on real DRS drills
  and recoveries; no live test has tried to make it refuse ([F-10](docs/validation/evidence.md#f-10)).
- **Instance metadata**: `scripts/configure-drs.sh` sets IMDSv2 (`HttpTokens: required`) in the DR launch template.
- **The local status page** binds to `127.0.0.1` only, is read-only, and refuses requests whose `Host` is not
  `127.0.0.1:<port>` or `localhost:<port>` (DNS rebinding). The optional hosted page (off by default)
  has **no authentication yet**: anyone with its URL can read the redacted data, so enable it only on a lab or test
  account ([docs/status-page.md](docs/status-page.md#hosted-status-page-optional-off-by-default)).

## Known hardening items still open

These are not implemented yet and are tracked as GitHub issues, many labelled [`security`](https://github.com/varunrai/fsx-ontap-drs/issues?q=is%3Aissue+label%3Asecurity):

- CHAP for production iSCSI initiators, so ONTAP rejects a login that uses a production IQN without the secret ([#22](https://github.com/varunrai/fsx-ontap-drs/issues/22)).
- A narrower ONTAP role for the orchestrator ([#83](https://github.com/varunrai/fsx-ontap-drs/issues/83)). Custom roles cannot be created on FSx for ONTAP and the built-in
  `vsadmin` is refused on QoS policies, so it stays on `fsxadmin` (the status page uses `fsxadmin-readonly`).
- TLS verification against a CA-signed ONTAP certificate, instead of disabling verification for the default
  self-signed one ([#24](https://github.com/varunrai/fsx-ontap-drs/issues/24)).
- CloudWatch alarms and runbooks for failed or stuck launches and drills ([#25](https://github.com/varunrai/fsx-ontap-drs/issues/25)).
- An option to use VPC endpoints instead of a NAT gateway ([#26](https://github.com/varunrai/fsx-ontap-drs/issues/26)).

Other follow-ups (an S3 drill report, [#27](https://github.com/varunrai/fsx-ontap-drs/issues/27); status page access tokens, [#60](https://github.com/varunrai/fsx-ontap-drs/issues/60)) are tracked as enhancements. The status page's
`lambda:InvokeFunction` permission cannot be limited to its read-only action; see
[docs/status-page.md](docs/status-page.md).
