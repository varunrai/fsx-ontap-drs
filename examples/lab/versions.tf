terraform {
  required_version = ">= 1.9.0" # cross-variable validation (additional_status_ontap)

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    # extra_tags: account governance tags (e.g. owner-email/owner-name). They must be managed here:
    # tags added by an external auto-tagger are removed by the next apply, after which the
    # governance job stops untagged instances (lab finding L-20).
    tags = merge(var.extra_tags, {
      creator     = var.creator_tag
      environment = var.environment
      project     = "drs-fsxn-iscsi-dr"
    })
  }
}
