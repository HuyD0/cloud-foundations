# Dedicated state and data. No container, SQL server, shared keys, DNS or scheduled jobs.
locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  roles    = toset(["shopping", "identity"])
  name     = "family-tables-${local.settings.environment}-${local.settings.location_short}"
  tags     = merge(local.settings.tags, { workload = "family-hub", env = local.settings.environment })
  account  = "sthub${substr(sha256("${local.settings.subscription_id}/${local.name}"), 0, 18)}"
}

variable "certificates" {
  description = "Public certificates only. Two separate service identities, with overlap during renewal."
  type        = map(object({ role = string, pem = string, expires = string }))
  validation {
    condition = (
      toset([for cert in var.certificates : cert.role]) == toset(["shopping", "identity"]) &&
      length(distinct([for c in var.certificates : trimspace(c.pem)])) == length(var.certificates) &&
      alltrue([for k, c in var.certificates : can(regex("^[a-z0-9-]+$", k)) &&
        can(regex("^-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\\r\\n]+-----END CERTIFICATE-----\\s*$", c.pem)) &&
      can(timeadd(c.expires, "0s"))])
    )
    error_message = "Provide distinct public certificates and expiry times for both roles."
  }
}

resource "azurerm_resource_group" "hub" {
  name     = "rg-${local.name}"
  location = local.settings.location
  tags     = local.tags
  lifecycle { prevent_destroy = true }
}

# ARM management resources do not need access to storage keys or household rows.
resource "azapi_resource" "account" {
  type      = "Microsoft.Storage/storageAccounts@2023-05-01"
  parent_id = azurerm_resource_group.hub.id
  name      = local.account
  location  = azurerm_resource_group.hub.location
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
  for_each  = local.roles
  type      = "Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01"
  parent_id = "${azapi_resource.account.id}/tableServices/default"
  name      = "hub${each.key}"
  body      = { properties = {} }
  lifecycle { prevent_destroy = true }
}

resource "azuread_application" "role" {
  for_each                = local.roles
  display_name            = "${local.name}-${each.key}"
  prevent_duplicate_names = true
  sign_in_audience        = "AzureADMyOrg"
  lifecycle { prevent_destroy = true }
}

resource "azuread_service_principal" "role" {
  for_each  = local.roles
  client_id = azuread_application.role[each.key].client_id
  lifecycle { prevent_destroy = true }
}

resource "azuread_application_certificate" "role" {
  for_each       = var.certificates
  application_id = azuread_application.role[each.value.role].id
  type           = "AsymmetricX509Cert"
  encoding       = "pem"
  value          = each.value.pem
  end_date       = replace(each.value.expires, "/[+]00:00$/", "Z")
}

resource "azurerm_role_definition" "rows" {
  name              = "${local.name}-rows"
  scope             = azurerm_resource_group.hub.id
  assignable_scopes = [azurerm_resource_group.hub.id]
  description       = "Manage individual Family Hub rows only. No table administration."
  permissions {
    actions = []
    data_actions = [for operation in ["read", "write", "delete", "add/action", "update/action"] :
      "Microsoft.Storage/storageAccounts/tableServices/tables/entities/${operation}"
    ]
  }
}

resource "azurerm_role_assignment" "table" {
  for_each           = local.roles
  scope              = azapi_resource.table[each.key].id
  role_definition_id = azurerm_role_definition.rows.role_definition_resource_id
  principal_id       = azuread_service_principal.role[each.key].object_id
  principal_type     = "ServicePrincipal"
}

output "client_settings" {
  sensitive = true
  value = merge({
    tenant  = local.settings.tenant_id
    account = local.account
  }, { for name, app in azuread_application.role : name => app.client_id })
}
