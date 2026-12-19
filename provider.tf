# Local runs sign in with the Databricks CLI profile named by var.databricks_profile
# (create it with 'databricks auth login', see README.md step 3).
# CI sets TF_VAR_databricks_profile="" so the provider uses the environment instead:
#   DATABRICKS_AUTH_TYPE=github-oidc, DATABRICKS_HOST, DATABRICKS_CLIENT_ID
provider "databricks" {
  profile = var.databricks_profile == "" ? null : var.databricks_profile
}
