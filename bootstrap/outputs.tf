output "databricks_pipeline_principal" {
  description = "The gateway pipeline's Databricks service principal. databricks/ gives it workspace access."
  value = {
    id             = databricks_service_principal.gateway.id
    application_id = databricks_service_principal.gateway.application_id
  }
}

output "admins_group" {
  description = "The group that administers the platform, in Entra and in Databricks."
  value = {
    name          = databricks_group.admins.display_name
    object_id     = azuread_group.admins.object_id
    databricks_id = databricks_group.admins.id
  }
}

output "code_pipeline_object_id" {
  description = "Who the ai-gateway workflow is in Azure. ai-gateway/ lets it change the container app."
  value       = azuread_service_principal.github["ai-gateway"].object_id
}
