# Cost

The solution itself is open source (MIT); what you pay for is the AWS resources below. This page
lists the cost **drivers**; it does not give a price, because prices depend on Region, throughput and
storage choices and change. Use the [AWS pricing pages](https://aws.amazon.com/pricing/) and the
[AWS Pricing Calculator](https://calculator.aws/) for your own figures.

## Drivers

| Driver | What makes it cost | Applies to |
|---|---|---|
| FSx for NetApp ONTAP, Multi-AZ | SSD storage capacity, provisioned throughput capacity and IOPS, backups, capacity-pool tiering, snapshot space (hourly snapshots, drill consistency-group snapshots) | lab and production |
| AWS DRS | Per replicating source server per hour (billing model *not verified in the lab*; check current AWS pricing), and the staging area: a replication server instance, staging EBS volumes and snapshots in the DR AZ | lab and production |
| Drill and recovery instances | EC2 instance hours and EBS while a drill or recovery runs. Drills end when you terminate them; an unterminated drill keeps billing | lab and production |
| NAT gateway | Hourly charge plus per-GB data processing, for DR-AZ egress to AWS APIs | lab (one NAT in the DR AZ); production uses NAT or endpoints |
| VPC interface endpoints | Hourly charge per endpoint per AZ plus per-GB; an alternative to NAT | production option |
| Lambda, SSM, EventBridge, SNS, Secrets Manager, CloudWatch Logs | Small usage-based charges | lab and production |
| The Windows source instance | EC2 and EBS hours | lab only |

## Figures from the lab validation

From the validation of G-07 ([evidence](./validation/evidence.md#1-gaps)), at ap-southeast-1 list prices at the time:

- a NAT gateway is about **$43 per month** per gateway (the lab uses one, in the DR AZ);
- 7 interface endpoints across 2 AZs are about **$133 per month** (about $66 in one AZ);
- endpoint data costs $0.01/GB against $0.059/GB through NAT, so endpoints save money only above roughly
  1 TB per month through NAT. Their reasons are no internet egress and no NAT dependency, and they are often
  already provided centrally in a landing zone.

These are the only figures in this repository. They are lab-era list prices and will have changed.

## Keep the lab cheap

The Multi-AZ FSxN file system and the NAT gateway bill by the hour whether or not anything is running.
**When you finish, run `scripts/lab-down.sh --yes`.** It destroys the lab and deletes the EBS snapshots
DRS made for the lab source server. It only *lists* other leftover DRS-tagged volumes and snapshots, which keep
billing until you delete them; `--purge-orphan-snapshots` removes snapshots from earlier runs when the Region has
no DRS source servers or recovery instances, and `--purge-orphan-volumes` does the same for unattached volumes. Check the
[lab guide](./lab-guide.md#tear-it-down) for the details.
