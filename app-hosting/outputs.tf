output "environment_id" {
  description = "What an app's own Terraform needs to run here."
  value       = azurerm_container_app_environment.apps.id
}
