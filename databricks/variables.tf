variable "databricks_auth_type" {
  description = "How to sign in to Databricks: azure-cli, or github-oidc-azure in the infrastructure workflow."
  type        = string
  default     = "azure-cli"
}
