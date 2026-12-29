# Optional one-time beta identity. This root stays out of the shared cloud stacks.
# The password is created separately and goes directly to the vault, never state.
terraform {
  required_version = ">= 1.17.0"
  required_providers {
    azuread = { source = "hashicorp/azuread", version = "~> 3.10" }
  }
}

variable "directory" {
  type        = string
  description = "The external directory that issued the original account IDs."
}

variable "hostname" {
  type = string
  validation {
    condition     = can(regex("^([a-z0-9]([a-z0-9-]*[a-z0-9])?\\.)+[a-z]{2,}$", var.hostname))
    error_message = "Use one lowercase DNS name without scheme, port, wildcard or path."
  }
}

provider "azuread" {
  tenant_id = var.directory
}

resource "azuread_application" "beta" {
  display_name     = "course-beta-login"
  sign_in_audience = "AzureADMyOrg"

  api {
    requested_access_token_version = 2
  }

  web {
    redirect_uris = ["https://${var.hostname}/oauth2/callback"]
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "azuread_service_principal" "beta" {
  client_id = azuread_application.beta.client_id
}

data "azuread_application_published_app_ids" "microsoft" {}
data "azuread_service_principal" "graph" {
  client_id = data.azuread_application_published_app_ids.microsoft.result["MicrosoftGraph"]
}

resource "azuread_service_principal_delegated_permission_grant" "login" {
  service_principal_object_id          = azuread_service_principal.beta.object_id
  resource_service_principal_object_id = data.azuread_service_principal.graph.object_id
  claim_values                         = ["openid", "profile", "email"]
}

output "registration" {
  value     = { client = azuread_application.beta.client_id, object = azuread_application.beta.object_id }
  sensitive = true
}
