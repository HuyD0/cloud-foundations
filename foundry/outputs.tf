output "gateway" {
  description = "What the Databricks AI gateway needs to call the models."
  value = {
    base_url            = "https://${azurerm_cognitive_account.foundry.custom_subdomain_name}.openai.azure.com"
    access_connector_id = azurerm_databricks_access_connector.gateway.id
    models              = keys(azurerm_cognitive_deployment.model)
  }
  depends_on = [azurerm_role_assignment.gateway]
}
