# Local runs sign in with your Azure CLI login ('az login'); your Entra account has
# access to the workspace. CI overrides auth_type to github-oidc (TF_VAR_databricks_auth_type).
provider "databricks" {
  host      = var.databricks_host
  auth_type = var.databricks_auth_type
}
