output "created_directory_path" {
  description = "Full workspace path of the test folder managed by Terraform."
  value       = try(databricks_directory.tf_smoke_test[0].path, null)
}

output "workspace_url" {
  description = "URL of the Databricks workspace Terraform signed in to."
  value       = data.databricks_current_user.me.workspace_url
}
