# Cost

The solution is open source (MIT); you pay for the AWS resources below. This page lists the cost **drivers**,
not prices, because prices depend on Region, throughput and storage choices and change. Use the
[AWS pricing pages](https://aws.amazon.com/pricing/) and the [AWS Pricing Calculator](https://calculator.aws/).

| Driver | What makes it cost | Applies to |
|---|---|---|
| FSx for NetApp ONTAP, Multi-AZ | SSD storage, provisioned throughput and IOPS, backups, capacity-pool tiering, snapshot space (drill snapshots and clones' written data) | lab and production |
| Locked snapshots (the ladder) | Snapshot space on the protected volumes. A locked snapshot keeps every block overwritten after it until the lock expires, and nothing can free it early: size the volume for the longest retention ([R-F4](validation/evidence.md#r-f4)) | lab and production |
| AWS Backup (`modules/backup`, optional) | Backup storage in the vault for `retention_days`; with `air_gapped`, a second copy that bills for at least `air_gapped_retention_days` and cannot be deleted sooner; a cross-account or cross-Region copy adds its storage and transfer; each `backup-restore-test.sh` run creates a scratch volume for the length of the restore | lab (`enable_backup`) and production |
| AWS DRS | Per replicating source server per hour (billing model *not verified in the lab*; check current pricing), plus the staging area: a replication server instance, staging EBS volumes and snapshots in the DR AZ | lab and production |
| DRS staging disks | The lab sets the default large staging disk type to GP3 (`scripts/common.sh`, `examples/lab/source.tf`); the account template default is AUTO. With AUTO, DRS made magnetic volumes for disks under 125 GiB and gp3 for a 200 GiB disk, not st1 (one lab run). Set the type deliberately | lab and production |
| DRS launch volumes | A DRS drill created gp3 launch volumes with the maximum provisioned IOPS and throughput (up to 80,000 IOPS and 2,000 MiB/s) and no initialization rate. That costs more than the disk size suggests, and the first read of a restored volume ran at 17 to 21 MiB/s | lab and production |
| Drill and recovery instances | EC2 and EBS hours while a drill or recovery runs. An unterminated drill keeps billing | lab and production |
| NAT gateway | Hourly charge plus per-GB processing for DR-AZ egress to AWS APIs | lab (one NAT in the DR AZ); production uses NAT or endpoints |
| VPC interface endpoints | Hourly charge per endpoint per AZ plus per-GB; an alternative to NAT ([#26](https://github.com/varunrai/fsx-ontap-drs/issues/26)) | production option |
| Lambda, SSM, EventBridge, SNS, Secrets Manager, CloudWatch Logs | Small usage-based charges. With `enable_early_trigger` (default on) every EC2 `running` event in the Region invokes the orchestrator once, which returns at once for anything that is not an isolated DRS launch; the hourly `ladder_check` and the daily `sweep` add a few invocations | lab and production |
| Hosted status page (optional) | A Lambda invocation per uncached request (cached 30 s), its reserved concurrency, and the reads it makes (CloudWatch `GetMetricData`, AWS APIs) | lab or test accounts |
| The Windows source instance | EC2 and EBS hours | lab only |

**NAT or endpoints.** At ap-southeast-1 list prices in the lab era, one NAT gateway was about $43 a month and
7 interface endpoints across 2 AZs about $133 a month. Endpoint data is cheaper per GB, but at small scale
endpoints cost more than NAT. Choose them for no internet egress and no NAT dependency (they are often already
provided centrally in a landing zone), not to save money. These figures are old; check current prices.

## Keep the lab cheap

The Multi-AZ FSxN file system and the NAT gateway bill by the hour whether or not anything is running. **When you
finish, run `scripts/lab-down.sh --yes`.** It destroys the lab and deletes the EBS snapshots DRS made for the lab
source. Other DRS-tagged volumes and snapshots are only listed and keep billing until you delete them; see
[Tear it down](./lab-guide.md#tear-it-down) for the purge flags. A running snapshot lock keeps the file system (and
its bill) alive until it expires, which is why the lab caps locks at `lock_max_hours = 3`. An air-gapped backup vault
(`backup_air_gapped = true`) outlives the lab by at least 7 days.
