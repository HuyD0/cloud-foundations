# foundry/, databricks/ and the apps' repos read these from this folder's state.

output "workspace" {
  description = "The Databricks workspace."
  value = {
    name        = azapi_resource.workspace.name
    host        = "https://${azapi_resource.workspace.output.url}"
    id          = azapi_resource.workspace.output.id
    resource_id = azapi_resource.workspace.id
  }
}

output "data_storage" {
  description = "Where Unity Catalog keeps its data, and the identity that may reach it."
  value = {
    url                 = "abfss://${azurerm_storage_container.data.name}@${azurerm_storage_account.data.name}.dfs.core.windows.net"
    access_connector_id = azurerm_databricks_access_connector.data.id
  }
  depends_on = [time_sleep.role]
}

output "resource_group_name" {
  value = azurerm_resource_group.platform.name
}
