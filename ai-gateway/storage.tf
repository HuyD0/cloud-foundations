# Where the gateway counts what each caller has spent. Reached with the identity only: no keys.

resource "random_id" "storage" {
  byte_length = 3
}

resource "azurerm_storage_account" "spend" {
  name                            = "staigateway${local.settings.environment}${local.settings.location_short}${random_id.storage.hex}" # 24 characters at most
  resource_group_name             = local.foundation.resource_group_name
  location                        = local.settings.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
  shared_access_key_enabled       = false
  https_traffic_only_enabled      = true
  tags                            = local.tags
}

# Terraform creates the tables with your own Azure sign-in, not a key. Owner or Contributor on the
# subscription is enough for that.
resource "azurerm_storage_table" "spend" {
  for_each = var.spend_tables

  name               = each.value
  storage_account_id = azurerm_storage_account.spend.id
}

# The gateway may read and write these tables and nothing else in the account.
resource "azurerm_role_assignment" "gateway" {
  for_each = var.spend_tables

  scope                = "${azurerm_storage_account.spend.id}/tableServices/default/tables/${azurerm_storage_table.spend[each.value].name}"
  role_definition_name = "Storage Table Data Contributor"
  principal_id         = local.foundation.identity_object_id
  principal_type       = "ServicePrincipal"
}
