# Offline: every provider is mocked.
mock_provider "azurerm" {
  mock_resource "azurerm_resource_group" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg" }
  }
  mock_resource "azurerm_storage_account" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/data" }
  }
  mock_resource "azurerm_databricks_access_connector" {
    defaults = {
      id       = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Databricks/accessConnectors/c"
      identity = { principal_id = "00000000-0000-0000-0000-000000000002" }
    }
  }
}
mock_provider "azapi" {
  mock_resource "azapi_resource" {
    defaults = {
      id     = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Databricks/workspaces/w"
      output = { url = "adb-1.1.azuredatabricks.net", id = "1" }
    }
  }
}
mock_provider "random" {
  mock_resource "random_id" {
    defaults = { hex = "a1b2c3" }
  }
}
mock_provider "time" {}

run "rebuildable" {
  assert {
    condition     = one(azapi_resource.workspace.delete_query_parameters["forceDeletion"]) == "true"
    error_message = "Destroying the workspace must also remove its own catalog."
  }
  assert {
    condition     = azapi_resource.workspace.body.properties.computeMode == "Serverless"
    error_message = "The workspace must be serverless, so it costs nothing while idle."
  }
  assert {
    condition     = alltrue([for n in [azapi_resource.workspace.name, azurerm_databricks_access_connector.data.name, azurerm_storage_account.data.name, azurerm_resource_group.platform.name] : endswith(n, "a1b2c3")])
    error_message = "Names must change with every build."
  }
  assert {
    condition     = output.workspace.host == "https://adb-1.1.azuredatabricks.net" && output.data_storage.url == "abfss://unity-catalog@stplatformdeveus2a1b2c3.dfs.core.windows.net"
    error_message = "databricks/ relies on these two addresses."
  }
}

run "storage_is_private" {
  assert {
    condition     = !azurerm_storage_account.data.shared_access_key_enabled && !azurerm_storage_account.data.allow_nested_items_to_be_public
    error_message = "Data storage must allow no keys and no public access."
  }
}

run "names_and_tags" {
  assert {
    condition     = azapi_resource.workspace.name == "dbw-platform-dev-eastus2-a1b2c3" && azurerm_resource_group.platform.name == "rg-platform-dev-eastus2-a1b2c3"
    error_message = "Names must be type, workload, environment, region, instance."
  }
  assert {
    condition = alltrue([
      for tags in [azurerm_resource_group.platform.tags, azurerm_storage_account.data.tags, azurerm_databricks_access_connector.data.tags, azapi_resource.workspace.tags] :
      toset(keys(tags)) == toset(["workload", "env", "owner", "cost_center", "managed_by", "repo"])
    ])
    error_message = "Everything must carry the full set of tags."
  }
}
