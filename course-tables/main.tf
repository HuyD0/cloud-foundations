# Alpha only. Separate name, identity and Terraform state from Beta and the public site.
locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  tables   = toset(["docs", "events", "lessons", "board", "summaries"])
  name     = "course-alpha-tables-${local.settings.environment}-${local.settings.location_short}"
  tags     = merge(local.settings.tags, { workload = "course-progress", env = "alpha" })
  account  = "stca${substr(sha256("${local.settings.subscription_id}/${local.name}"), 0, 20)}"
}

variable "certificates" {
  description = "Public certificates only. Keep overlapping certificates during renewal."
  type        = map(object({ pem = string, expires = string }))
  validation {
    condition = length(var.certificates) > 0 && length(distinct([for c in var.certificates : trimspace(c.pem)])) == length(var.certificates) && alltrue([
      for k, c in var.certificates : can(regex("^[a-z0-9-]+$", k)) &&
      can(regex("^-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\\r\\n]+-----END CERTIFICATE-----\\s*$", c.pem)) &&
      can(timeadd(c.expires, "0s"))
    ])
    error_message = "Use distinct public PEM certificates with expiry dates."
  }
}

resource "azurerm_resource_group" "alpha" {
  name     = "rg-${local.name}"
  location = local.settings.location
  tags     = local.tags
  lifecycle { prevent_destroy = true }
}

# ARM management resources do not need access to storage keys or household rows.
resource "azapi_resource" "account" {
  type      = "Microsoft.Storage/storageAccounts@2023-05-01"
  parent_id = azurerm_resource_group.alpha.id
  name      = local.account
  location  = azurerm_resource_group.alpha.location
  tags      = local.tags
  body = {
    kind = "StorageV2"
    sku  = { name = "Standard_LRS" }
    properties = {
      allowSharedKeyAccess         = false
      allowBlobPublicAccess        = false
      allowCrossTenantReplication  = false
      supportsHttpsTrafficOnly     = true
      minimumTlsVersion            = "TLS1_2"
      defaultToOAuthAuthentication = true
    }
  }
  lifecycle { prevent_destroy = true }
}

resource "azapi_resource" "table" {
  for_each  = local.tables
  type      = "Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01"
  parent_id = "${azapi_resource.account.id}/tableServices/default"
  name      = "drill${each.key}"
  body      = { properties = {} }
  lifecycle { prevent_destroy = true }
}

resource "azuread_application" "alpha" {
  display_name            = local.name
  prevent_duplicate_names = true
  sign_in_audience        = "AzureADMyOrg"
  lifecycle { prevent_destroy = true }
}

resource "azuread_service_principal" "alpha" {
  client_id = azuread_application.alpha.client_id
  lifecycle { prevent_destroy = true }
}

resource "azuread_application_certificate" "role" {
  for_each       = var.certificates
  application_id = azuread_application.alpha.id
  type           = "AsymmetricX509Cert"
  encoding       = "pem"
  value          = each.value.pem
  end_date       = replace(each.value.expires, "/[+]00:00$/", "Z")
}

resource "azurerm_role_definition" "rows" {
  name              = "${local.name}-rows"
  scope             = azurerm_resource_group.alpha.id
  assignable_scopes = [azurerm_resource_group.alpha.id]
  description       = "Manage individual course Alpha rows only. No table administration."
  permissions {
    actions = []
    data_actions = [for operation in ["read", "write", "delete", "add/action", "update/action"] :
      "Microsoft.Storage/storageAccounts/tableServices/tables/entities/${operation}"
    ]
  }
}

resource "azurerm_role_assignment" "table" {
  for_each           = local.tables
  scope              = azapi_resource.table[each.key].id
  role_definition_id = azurerm_role_definition.rows.role_definition_resource_id
  principal_id       = azuread_service_principal.alpha.object_id
  principal_type     = "ServicePrincipal"
}

output "client_settings" {
  sensitive = true
  value = {
    tenant  = local.settings.tenant_id
    account = local.account
    client  = azuread_application.alpha.client_id
  }
}
