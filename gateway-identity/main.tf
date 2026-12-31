locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  # The role is available in this resource group. Only the assignment grants access.
  spending_group = replace(var.spending_table_id, "/(?i)/providers/.*$/", "")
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
  # Entra returns UTC as Z. Preserve the exact instant for older +00:00 inputs.
  end_date = replace(each.value.expires, "/[+]00:00$/", "Z")
}

resource "azurerm_role_definition" "rows" {
  name              = "${var.name}-spending-records"
  scope             = local.spending_group
  assignable_scopes = [local.spending_group]
  description       = "Read and save device and spending records. No delete or table administration."

  permissions {
    actions = []
    data_actions = [
      "Microsoft.Storage/storageAccounts/tableServices/tables/entities/read",
      "Microsoft.Storage/storageAccounts/tableServices/tables/entities/add/action",
      "Microsoft.Storage/storageAccounts/tableServices/tables/entities/update/action",
      "Microsoft.Storage/storageAccounts/tableServices/tables/entities/write",
    ]
  }
}

resource "azurerm_role_assignment" "spend" {
  scope              = var.spending_table_id
  role_definition_id = azurerm_role_definition.rows.role_definition_resource_id
  principal_id       = azuread_service_principal.gateway.object_id
  principal_type     = "ServicePrincipal"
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
