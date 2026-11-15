# Security groups.
# Every DRS-launched instance (drill or recovery) boots in the ISOLATED SG: HTTPS only, no iSCSI.
# The orchestrator opens iSCSI only after the guest switched to its unique IQN (G-01, G-25):
#   drill    -> isolated + drill-iscsi
#   recovery -> production SG

resource "aws_security_group" "fsxn" {
  name        = "${var.name_prefix}-fsxn"
  description = "FSxN endpoints"
  vpc_id      = aws_vpc.lab.id
  tags        = { Name = "${var.name_prefix}-fsxn" }
}

resource "aws_vpc_security_group_ingress_rule" "fsxn_iscsi" {
  for_each                     = { app = aws_security_group.app.id, drill = aws_security_group.drill_iscsi.id }
  security_group_id            = aws_security_group.fsxn.id
  referenced_security_group_id = each.value
  ip_protocol                  = "tcp"
  from_port                    = 3260
  to_port                      = 3260
  description                  = "iSCSI from ${each.key}"
}

resource "aws_vpc_security_group_ingress_rule" "fsxn_mgmt_lambda" {
  security_group_id            = aws_security_group.fsxn.id
  referenced_security_group_id = aws_security_group.lambda.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
  description                  = "ONTAP REST from orchestrator Lambda"
}

resource "aws_vpc_security_group_egress_rule" "fsxn_all" {
  security_group_id = aws_security_group.fsxn.id
  cidr_ipv4         = var.vpc_cidr
  ip_protocol       = "-1"
  description       = "Responses within VPC"
}

resource "aws_security_group" "app" {
  name        = "${var.name_prefix}-app-prod"
  description = "Production application servers"
  vpc_id      = aws_vpc.lab.id
  tags        = { Name = "${var.name_prefix}-app-prod" }
}

resource "aws_vpc_security_group_egress_rule" "app_all" {
  security_group_id = aws_security_group.app.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
  description       = "All egress"
}

resource "aws_vpc_security_group_ingress_rule" "app_rdp" {
  count             = var.admin_cidr == "" ? 0 : 1
  security_group_id = aws_security_group.app.id
  cidr_ipv4         = var.admin_cidr
  ip_protocol       = "tcp"
  from_port         = 3389
  to_port           = 3389
  description       = "RDP from admin"
}

resource "aws_security_group" "isolated" {
  name        = "${var.name_prefix}-dr-isolated"
  description = "DRS launch default: HTTPS only (SSM, AWS APIs). No iSCSI, AD or app access."
  vpc_id      = aws_vpc.lab.id
  tags        = { Name = "${var.name_prefix}-dr-isolated" }
}

resource "aws_vpc_security_group_egress_rule" "isolated_https" {
  security_group_id = aws_security_group.isolated.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  description       = "SSM, DRS and AWS APIs"
}

resource "aws_security_group" "drill_iscsi" {
  name        = "${var.name_prefix}-drill-iscsi"
  description = "Added by the orchestrator to drill instances after the IQN change: iSCSI to FSxN only"
  vpc_id      = aws_vpc.lab.id
  tags        = { Name = "${var.name_prefix}-drill-iscsi" }
}

resource "aws_vpc_security_group_egress_rule" "drill_iscsi" {
  security_group_id            = aws_security_group.drill_iscsi.id
  referenced_security_group_id = aws_security_group.fsxn.id
  ip_protocol                  = "tcp"
  from_port                    = 3260
  to_port                      = 3260
  description                  = "iSCSI to FSxN"
}

resource "aws_security_group" "lambda" {
  name        = "${var.name_prefix}-orchestrator"
  description = "Orchestrator Lambda"
  vpc_id      = aws_vpc.lab.id
  tags        = { Name = "${var.name_prefix}-orchestrator" }
}

resource "aws_vpc_security_group_egress_rule" "lambda_https" {
  security_group_id = aws_security_group.lambda.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  description       = "ONTAP REST and AWS APIs"
}
