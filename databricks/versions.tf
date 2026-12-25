terraform {
  required_version = ">= 1.9.0"

  required_providers {
    databricks = { source = "databricks/databricks", version = "~> 1.146" }
  }

  backend "azurerm" {
    container_name = "tfstate"
    key            = "databricks.tfstate"
  }
}

# Both sign in with the Azure CLI: yours, or in GitHub Actions the one the deploy workflow signs in.
# It must be the CLI. Databricks checks a pipeline's Azure rights before it accepts a managed
# identity, and only this way does the provider send the token that proves them. The workspace address comes from azure/, so
# nothing here needs editing after a rebuild.
provider "databricks" {
  host            = local.azure.workspace.host
  azure_tenant_id = local.settings.tenant_id
  auth_type       = "azure-cli"
}

provider "databricks" {
  alias           = "account"
  host            = "https://accounts.azuredatabricks.net"
  account_id      = local.settings.databricks_account_id
  azure_tenant_id = local.settings.tenant_id
  auth_type       = "azure-cli"
}
