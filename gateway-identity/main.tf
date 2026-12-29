locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
}

variable "name" {
  type = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{3,62}$", var.name))
    error_message = "Use a unique application name."
  }
}

# Only public certificates. Each renewal has a new key in this map.
variable "certificates" {
  type = map(object({ pem = string, expires = string }))
  validation {
    condition = length(var.certificates) > 0 && alltrue([for key, c in var.certificates :
      can(regex("^[a-z0-9-]+$", key)) && can(timeadd(c.expires, "0s")) &&
      can(regex("^-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\\r\\n]+-----END CERTIFICATE-----\\s*$", c.pem))
    ])
    error_message = "Provide public X.509 certificates and their actual expiry times."
  }
}

variable "spending_table_id" {
  type = string
  validation {
    condition     = can(regex("(?i)^/subscriptions/${local.settings.subscription_id}/resourceGroups/[^/]+/providers/Microsoft.Storage/storageAccounts/[a-z0-9]+/tableServices/default/tables/[a-z0-9]+$", var.spending_table_id))
    error_message = "Only a single spending table in this subscription is allowed."
  }
}

resource "azuread_application" "gateway" {
  display_name            = var.name
  prevent_duplicate_names = true
  sign_in_audience        = "AzureADMyOrg"
  lifecycle { prevent_destroy = true }
}

resource "azuread_service_principal" "gateway" {
  client_id = azuread_application.gateway.client_id
  lifecycle { prevent_destroy = true }
}

resource "azuread_application_certificate" "gateway" {
  for_each       = var.certificates
  application_id = azuread_application.gateway.id
  type           = "AsymmetricX509Cert"
  encoding       = "pem"
  value          = each.value.pem
  end_date       = each.value.expires
}

resource "azurerm_role_assignment" "spend" {
  scope                = var.spending_table_id
  role_definition_name = "Storage Table Data Contributor"
  principal_id         = azuread_service_principal.gateway.object_id
  principal_type       = "ServicePrincipal"
}

output "client_id" {
  value = azuread_application.gateway.client_id
}
output "object_id" {
  value = azuread_service_principal.gateway.object_id
}

output "certificate_names" {
  value = keys(azuread_application_certificate.gateway)
}
