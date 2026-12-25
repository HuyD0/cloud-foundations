output "hostname" {
  description = "The gateway's public address, without https://. It changes when the app is rebuilt."
  value       = azurerm_container_app.gateway.ingress[0].fqdn
}

output "app_name" {
  value = azurerm_container_app.gateway.name
}

output "environment_name" {
  value = azapi_resource.environment.name
}

output "resource_group_name" {
  value = local.foundation.resource_group_name
}

output "storage_account_name" {
  value = azurerm_storage_account.spend.name

  # The gateway cannot use the tables before it has its role on them.
  depends_on = [azurerm_role_assignment.gateway]
}

output "experiment_ids" {
  description = "Each traced app's experiment."
  value       = { for app, experiment in databricks_mlflow_experiment.traces : app => experiment.id }
}

output "warehouse_id" {
  description = "The SQL warehouse used to read traces."
  value       = local.platform.warehouse_id
}
