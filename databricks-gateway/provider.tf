# The workspace, catalog and schema come from databricks/, so a rebuild needs no edits here.
locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  backend  = jsondecode(file("${path.module}/../backend.json"))

  platform = data.terraform_remote_state.databricks.outputs
  schema   = "${local.platform.gateway_catalog}.${local.platform.gateway_schema}"
}

data "terraform_remote_state" "databricks" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "databricks.tfstate" })
}

# The Azure CLI by default. The gateway workflow sets TF_VAR_databricks_auth_type to github-oidc,
# because its identity exists only in Databricks.
provider "databricks" {
  host            = local.platform.workspace_host
  auth_type       = var.databricks_auth_type
  azure_tenant_id = var.databricks_auth_type == "azure-cli" ? local.settings.tenant_id : null
}
