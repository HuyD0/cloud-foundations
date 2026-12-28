terraform {
  required_version = ">= 1.17.0"

  required_providers {
    azapi   = { source = "azure/azapi", version = "~> 2.14" }
    azurerm = { source = "hashicorp/azurerm", version = "~> 5.16" }
    random  = { source = "hashicorp/random", version = "~> 3.9" }
    time    = { source = "hashicorp/time", version = "~> 0.14" }
  }

  backend "azurerm" {
    container_name = "tfstate"
    key            = "azure.tfstate"
  }
}

provider "azurerm" {
  features {}
  storage_use_azuread = true
  subscription_id     = local.settings.subscription_id
  tenant_id           = local.settings.tenant_id
}

provider "azapi" {
  subscription_id = local.settings.subscription_id
  tenant_id       = local.settings.tenant_id
}
