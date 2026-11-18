# Cost

The solution is open source (MIT); you pay for the AWS resources below. This page lists the cost **drivers**,
not prices, because prices depend on Region, throughput and storage choices and change. Use the
[AWS pricing pages](https://aws.amazon.com/pricing/) and the [AWS Pricing Calculator](https://calculator.aws/).

| Driver | What makes it cost | Applies to |
|---|---|---|
| FSx for NetApp ONTAP, Multi-AZ | SSD storage, provisioned throughput and IOPS, backups, capacity-pool tiering, snapshot space (hourly snapshots, drill consistency-group snapshots) | lab and production |
| AWS DRS | Per replicating source server per hour (billing model *not verified in the lab*; check current pricing), plus the staging area: a replication server instance, staging EBS volumes and snapshots in the DR AZ | lab and production |
| Drill and recovery instances | EC2 and EBS hours while a drill or recovery runs. An unterminated drill keeps billing | lab and production |
| NAT gateway | Hourly charge plus per-GB processing for DR-AZ egress to AWS APIs | lab (one NAT in the DR AZ); production uses NAT or endpoints |
| VPC interface endpoints | Hourly charge per endpoint per AZ plus per-GB; an alternative to NAT ([#26](https://github.com/varunrai/fsx-ontap-drs/issues/26)) | production option |
| Lambda, SSM, EventBridge, SNS, Secrets Manager, CloudWatch Logs | Small usage-based charges | lab and production |
| The Windows source instance | EC2 and EBS hours | lab only |

**NAT or endpoints.** At ap-southeast-1 list prices in the lab era, one NAT gateway was about $43 a month and
7 interface endpoints across 2 AZs about $133 a month. Endpoint data is cheaper per GB, but at small scale
endpoints cost more than NAT. Choose them for no internet egress and no NAT dependency (they are often already
provided centrally in a landing zone), not to save money. These figures are old; check current prices.

## Keep the lab cheap

The Multi-AZ FSxN file system and the NAT gateway bill by the hour whether or not anything is running. **When you
finish, run `scripts/lab-down.sh --yes`.** It destroys the lab and deletes the EBS snapshots DRS made for the lab
source. Other DRS-tagged volumes and snapshots are only listed and keep billing until you delete them; see
[Tear it down](./lab-guide.md#tear-it-down) for the purge flags.
