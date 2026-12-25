# The Azure side of the platform: a Databricks workspace and the storage its data lives in.
# Everything is in one resource group and can be destroyed and rebuilt. Who may use it is set in bootstrap/, foundry/ and databricks/.

locals {
  settings = jsondecode(file("${path.module}/../settings.json"))

  # <type>-<workload>-<environment>-<region>-<instance>, as Microsoft recommends. The instance is
  # new for every build: Azure and Databricks hold on to deleted names for days, so reusing one
  # could block a rebuild.
  workload = "platform"
  name     = "${local.workload}-${local.settings.environment}-${local.settings.location}-${random_id.build.hex}"

  tags = merge(local.settings.tags, { workload = local.workload, env = local.settings.environment })
}

resource "random_id" "build" {
  byte_length = 3
}

resource "azurerm_resource_group" "platform" {
  name     = "rg-${local.name}"
  location = local.settings.location
  tags     = local.tags
}

# --- Storage for the Unity Catalog data ---

resource "azurerm_storage_account" "data" {
  name                            = "st${local.workload}${local.settings.environment}${local.settings.location_short}${random_id.build.hex}" # 24 characters at most
  resource_group_name             = azurerm_resource_group.platform.name
  location                        = azurerm_resource_group.platform.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  is_hns_enabled                  = true # Unity Catalog needs Data Lake Gen2
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
  shared_access_key_enabled       = false
  https_traffic_only_enabled      = true
  tags                            = local.tags
}

resource "azurerm_storage_container" "data" {
  name                  = "unity-catalog"
  storage_account_id    = azurerm_storage_account.data.id
  container_access_type = "private"
}

# The identity Databricks uses to reach that storage. No keys.
resource "azurerm_databricks_access_connector" "data" {
  name                = "dbac-${local.name}"
  resource_group_name = azurerm_resource_group.platform.name
  location            = azurerm_resource_group.platform.location
  tags                = local.tags

  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_role_assignment" "data" {
  scope                = azurerm_storage_account.data.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_databricks_access_connector.data.identity[0].principal_id
}

# Azure takes a while to honour a new role. databricks/ tests the storage as soon as it runs.
resource "time_sleep" "role" {
  create_duration = "90s"
  triggers        = { role = azurerm_role_assignment.data.id }
}

# --- The workspace ---
# A serverless workspace has no virtual network and no NAT gateway, so it costs nothing while
# idle. The azurerm provider cannot create one yet, hence azapi.

resource "azapi_resource" "workspace" {
  type      = "Microsoft.Databricks/workspaces@2026-01-01"
  name      = "dbw-${local.name}"
  parent_id = azurerm_resource_group.platform.id
  location  = azurerm_resource_group.platform.location
  tags      = local.tags

  body = {
    sku = { name = "Premium" }
    properties = {
      computeMode         = "Serverless"
      publicNetworkAccess = "Enabled"
    }
  }

  # Without this Azure keeps the workspace's own catalog and its data after a destroy.
  delete_query_parameters = { forceDeletion = ["true"] }

  response_export_values = {
    url = "properties.workspaceUrl"
    id  = "properties.workspaceId"
  }
}
