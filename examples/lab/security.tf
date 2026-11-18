# Security groups.
# Every DRS-launched instance (drill or recovery) boots in the ISOLATED SG: HTTPS only, no iSCSI.
# The orchestrator opens iSCSI only after the guest switched to its unique IQN (G-01, G-25):
#   drill    -> isolated + drill-iscsi
#   recovery -> production SG
# The isolated/drill SGs and the FSxN iSCSI/management rules for them live in modules/orchestrator.

# One per file system: each orchestrator deployment adds its own ingress rules to its file system's SG, and two
# deployments must not add the same rule to one SG.
resource "aws_security_group" "fsxn" {
  for_each    = local.file_systems
  name        = "${each.value.prefix}-fsxn"
  description = "FSxN endpoints"
  vpc_id      = aws_vpc.lab.id
  tags        = { Name = "${each.value.prefix}-fsxn" }
}

resource "aws_vpc_security_group_egress_rule" "fsxn_all" {
  for_each          = local.file_systems
  security_group_id = aws_security_group.fsxn[each.key].id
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
