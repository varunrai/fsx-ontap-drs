# Security groups.
# Every DRS-launched instance (drill or recovery) boots in the ISOLATED SG: HTTPS only, no iSCSI.
# The orchestrator opens iSCSI only after the guest switched to its unique IQN (G-01, G-25):
#   drill    -> isolated + drill-iscsi
#   recovery -> production SG (var.recovery_security_group_ids)
#
# The FSxN SG itself is owned by the caller (var.fsxn_security_group_id). This module adds its ingress
# rules: iSCSI from drill-iscsi and from each recovery (production) SG, ONTAP REST from the Lambda SG.
# The isolated SG never gets iSCSI.
#
# #125: with file_systems, every file system's SG gets these rules. The first file system ("default" first) keeps
# the single form's addresses (key "drill", recovery indexes 0..n-1, the unkeyed resources), so moving a deployment
# to file_systems = { default = {...} } changes no rule.

resource "aws_vpc_security_group_ingress_rule" "fsxn_iscsi" {
  for_each                     = merge({ drill = local.first_backend.security_group_id }, { for k, b in local.other_rule_backends : "drill-${k}" => b.security_group_id })
  security_group_id            = each.value
  referenced_security_group_id = aws_security_group.drill_iscsi.id
  ip_protocol                  = "tcp"
  from_port                    = 3260
  to_port                      = 3260
  description                  = "iSCSI from drill"
  tags                         = local.tags
}

# Recovered instances get the production SG(s) and need iSCSI to FSxN. count, not for_each: the SG IDs
# may be unknown until apply. #125: this is the first file system's; the others are fsxn_iscsi_recovery_others.
resource "aws_vpc_security_group_ingress_rule" "fsxn_iscsi_recovery" {
  count                        = var.create_recovery_iscsi_rules ? length(var.recovery_security_group_ids) : 0
  security_group_id            = local.first_backend.security_group_id
  referenced_security_group_id = var.recovery_security_group_ids[count.index]
  ip_protocol                  = "tcp"
  from_port                    = 3260
  to_port                      = 3260
  description                  = "iSCSI from recovery"
  tags                         = local.tags
}

# #125: keyed "<file system>/<recovery SG index>", so adding a file system never moves another one's rules.
resource "aws_vpc_security_group_ingress_rule" "fsxn_iscsi_recovery_others" {
  for_each = var.create_recovery_iscsi_rules ? {
    for p in setproduct(keys(local.other_rule_backends), range(length(var.recovery_security_group_ids))) : "${p[0]}/${p[1]}" => p
  } : {}
  security_group_id            = local.other_rule_backends[each.value[0]].security_group_id
  referenced_security_group_id = var.recovery_security_group_ids[each.value[1]]
  ip_protocol                  = "tcp"
  from_port                    = 3260
  to_port                      = 3260
  description                  = "iSCSI from recovery"
  tags                         = local.tags
}

resource "aws_vpc_security_group_ingress_rule" "fsxn_mgmt_lambda" {
  security_group_id            = local.first_backend.security_group_id
  referenced_security_group_id = aws_security_group.lambda.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
  description                  = "ONTAP REST from orchestrator Lambda"
  tags                         = local.tags
}

resource "aws_vpc_security_group_ingress_rule" "fsxn_mgmt_lambda_others" {
  for_each                     = local.other_rule_backends
  security_group_id            = each.value.security_group_id
  referenced_security_group_id = aws_security_group.lambda.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
  description                  = "ONTAP REST from orchestrator Lambda"
  tags                         = local.tags
}

resource "aws_security_group" "isolated" {
  name        = "${var.name_prefix}-dr-isolated"
  description = "DRS launch default: HTTPS only (SSM, AWS APIs). No iSCSI, AD or app access."
  vpc_id      = var.vpc_id
  tags        = merge(local.tags, { Name = "${var.name_prefix}-dr-isolated" })
}

resource "aws_vpc_security_group_egress_rule" "isolated_https" {
  security_group_id = aws_security_group.isolated.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  description       = "SSM, DRS and AWS APIs"
  tags              = local.tags
}

resource "aws_security_group" "drill_iscsi" {
  name        = "${var.name_prefix}-drill-iscsi"
  description = "Added by the orchestrator to drill instances after the IQN change: iSCSI to FSxN only"
  vpc_id      = var.vpc_id
  tags        = merge(local.tags, { Name = "${var.name_prefix}-drill-iscsi" })
}

resource "aws_vpc_security_group_egress_rule" "drill_iscsi" {
  security_group_id            = aws_security_group.drill_iscsi.id
  referenced_security_group_id = local.first_backend.security_group_id
  ip_protocol                  = "tcp"
  from_port                    = 3260
  to_port                      = 3260
  description                  = "iSCSI to FSxN"
  tags                         = local.tags
}

resource "aws_vpc_security_group_egress_rule" "drill_iscsi_others" {
  for_each                     = local.other_rule_backends
  security_group_id            = aws_security_group.drill_iscsi.id
  referenced_security_group_id = each.value.security_group_id
  ip_protocol                  = "tcp"
  from_port                    = 3260
  to_port                      = 3260
  description                  = "iSCSI to FSxN"
  tags                         = local.tags
}

resource "aws_security_group" "lambda" {
  name        = "${var.name_prefix}-orchestrator"
  description = "Orchestrator Lambda"
  vpc_id      = var.vpc_id
  tags        = merge(local.tags, { Name = "${var.name_prefix}-orchestrator" })
}

resource "aws_vpc_security_group_egress_rule" "lambda_https" {
  security_group_id = aws_security_group.lambda.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  description       = "ONTAP REST and AWS APIs"
  tags              = local.tags
}
