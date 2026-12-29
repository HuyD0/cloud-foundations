# Optional adoption of a locally managed, existing tunnel. DNS is deliberately outside this root.
terraform {
  required_version = ">= 1.17.0"
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.30"
    }
  }
}

variable "account_id" {
  type = string
  validation {
    condition     = can(regex("^[0-9a-f]{32}$", var.account_id))
    error_message = "Use the account ID from the local credentials, not a zone ID."
  }
}

variable "tunnel_id" {
  type = string
  validation {
    condition     = can(regex("^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", var.tunnel_id))
    error_message = "Use the existing tunnel UUID."
  }
}

variable "name" {
  type = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,61}[a-z0-9]$", var.name))
    error_message = "Use the existing short tunnel name."
  }
}

import {
  to = cloudflare_zero_trust_tunnel_cloudflared.existing
  id = "${var.account_id}/${var.tunnel_id}"
}

resource "cloudflare_zero_trust_tunnel_cloudflared" "existing" {
  account_id = var.account_id
  name       = var.name
  config_src = "local"

  lifecycle {
    prevent_destroy = true
    ignore_changes  = [tunnel_secret]
    postcondition {
      condition     = self.id == var.tunnel_id
      error_message = "The state belongs to a different tunnel. Inspect it before continuing."
    }
  }
}
