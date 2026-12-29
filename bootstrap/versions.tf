terraform {
  required_version = ">= 1.17.0"

  required_providers {
    azurerm    = { source = "hashicorp/azurerm", version = "~> 5.16" }
    azuread    = { source = "hashicorp/azuread", version = "~> 3.10" }
    databricks = { source = "databricks/databricks", version = "~> 1.146" }
    github     = { source = "integrations/github", version = "~> 6.13" }
  }

  # Kept in the storage account this folder creates. 'stack.sh bootstrap' handles the very
  # first run, when that account does not exist yet.
  backend "azurerm" {
    container_name = "tfstate"
    key            = "bootstrap.tfstate"
  }
}

provider "azurerm" {
  features {}
  storage_use_azuread = true
  subscription_id     = local.settings.subscription_id
  tenant_id           = local.settings.tenant_id
}

provider "azuread" {
  tenant_id = local.settings.tenant_id
}

# Signs in with your Azure CLI login. You must be a Databricks account admin.
provider "databricks" {
  alias           = "account"
  host            = "https://accounts.azuredatabricks.net"
  account_id      = local.settings.databricks_account_id
  azure_tenant_id = local.settings.tenant_id
  auth_type       = "azure-cli"
}
