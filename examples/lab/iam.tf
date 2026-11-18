data "aws_partition" "current" {}

locals {
  partition = data.aws_partition.current.partition
}

# --------------------------------------------- instance profiles
data "aws_iam_policy_document" "ec2_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

# Source server: SSM + DRS agent registration via instance profile.
resource "aws_iam_role" "source" {
  name               = "${var.name_prefix}-source"
  assume_role_policy = data.aws_iam_policy_document.ec2_trust.json
}

resource "aws_iam_role_policy_attachment" "source" {
  for_each = toset([
    "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore",
    "arn:${local.partition}:iam::aws:policy/service-role/AWSElasticDisasterRecoveryEc2InstancePolicy",
  ])
  role       = aws_iam_role.source.name
  policy_arn = each.value
}

# Every source runs the DiskReport association of every deployment (it targets every tagged host).
resource "aws_iam_role_policy" "source_disk_report" {
  for_each = local.file_systems
  name     = "fsxn-dr-disk-report-${each.key}"
  role     = aws_iam_role.source.id
  policy   = module.orchestrator[each.key].disk_report_policy_json
}

resource "aws_iam_instance_profile" "source" {
  name = "${var.name_prefix}-source"
  role = aws_iam_role.source.name
}
