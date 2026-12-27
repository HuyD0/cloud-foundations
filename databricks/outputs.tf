# databricks-gateway/, ai-gateway/, stack.sh and the apps' repos read these.

output "workspace_host" {
  value = local.azure.workspace.host
}

output "warehouse_id" {
  value = databricks_sql_endpoint.shared.id
}

output "gateway_catalog" {
  value = databricks_catalog.platform.name
}

output "gateway_schema" {
  value = databricks_schema.ai_gateway.name

  # The pipeline must have its rights before anything uses the schema.
  depends_on = [databricks_grant.catalog, databricks_grant.ai_gateway, databricks_grant.ai_gateway_admins, databricks_group_member.pipeline]
}

output "foundry" {
  description = "How the gateway reaches Microsoft Foundry, and the models deployed there."
  value = {
    base_url   = data.terraform_remote_state.foundry.outputs.gateway.base_url
    models     = data.terraform_remote_state.foundry.outputs.gateway.models
    credential = databricks_credential.foundry.name
  }
  depends_on = [databricks_grant.foundry]
}
