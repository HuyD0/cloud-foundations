terraform {
  required_version = ">= 1.17.0"

  required_providers {
    databricks = { source = "databricks/databricks", version = "~> 1.146" }
  }

  backend "azurerm" {
    container_name = "tfstate"
    key            = "databricks.tfstate"
  }
}

# Both sign in with your Azure CLI login, or as the infrastructure workflow on GitHub. The workspace address comes from azure/, so nothing here
# needs editing after a rebuild.
provider "databricks" {
  host            = local.azure.workspace.host
  azure_tenant_id = local.settings.tenant_id
  auth_type       = var.databricks_auth_type
}

provider "databricks" {
  alias           = "account"
  host            = "https://accounts.azuredatabricks.net"
  account_id      = local.settings.databricks_account_id
  azure_tenant_id = local.settings.tenant_id
  auth_type       = var.databricks_auth_type
}
