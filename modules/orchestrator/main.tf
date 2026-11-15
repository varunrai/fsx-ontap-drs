# FSxN iSCSI orchestrator for AWS DRS: Lambda, SSM documents, EventBridge, SNS, IAM and the isolated,
# drill-iSCSI and Lambda security groups. The caller owns the provider (region, default_tags), the VPC,
# the FSxN file system, SVM and its security group, the ONTAP secret and the production security group.

locals {
  param_prefix = "/${var.name_prefix}"
  tags         = merge(var.tags, { environment = var.environment })
}
