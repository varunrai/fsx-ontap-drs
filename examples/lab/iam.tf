data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  account_id   = data.aws_caller_identity.current.account_id
  partition    = data.aws_partition.current.partition
  param_prefix = "/${var.name_prefix}"
  param_arn    = "arn:${local.partition}:ssm:${var.region}:${local.account_id}:parameter${local.param_prefix}"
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

resource "aws_iam_role_policy" "source_disk_report" {
  name   = "fsxn-dr-disk-report"
  role   = aws_iam_role.source.id
  policy = data.aws_iam_policy_document.disk_report.json
}

resource "aws_iam_instance_profile" "source" {
  name = "${var.name_prefix}-source"
  role = aws_iam_role.source.name
}
