terraform {
  required_version = ">= 1.17.0"

  required_providers {
    azapi      = { source = "azure/azapi", version = "~> 2.14" }
    azurerm    = { source = "hashicorp/azurerm", version = "~> 5.16" }
    databricks = { source = "databricks/databricks", version = "~> 1.149" }
    random     = { source = "hashicorp/random", version = "~> 3.9" }
  }

  backend "azurerm" {
    container_name = "tfstate"
    key            = "ai-gateway.tfstate"
  }
}

provider "azurerm" {
  features {}
  storage_use_azuread = true # the storage account allows no keys
  subscription_id     = var.subscription_id
  tenant_id           = var.tenant_id
}

provider "azapi" {
  subscription_id = var.subscription_id
  tenant_id       = var.tenant_id
}

# Both sign in with your Azure CLI login, or as the infrastructure workflow on GitHub. The workspace address comes from azure/.
provider "databricks" {
  host            = local.platform.workspace_host
  azure_tenant_id = var.tenant_id
  auth_type       = var.databricks_auth_type
}

provider "databricks" {
  alias           = "account"
  host            = "https://accounts.azuredatabricks.net"
  account_id      = var.databricks_account_id
  azure_tenant_id = var.tenant_id
  auth_type       = var.databricks_auth_type
}
