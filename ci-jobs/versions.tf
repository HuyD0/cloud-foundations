terraform {
  required_version = ">= 1.17.0"

  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 5.16" }
  }

  backend "azurerm" {
    container_name = "tfstate-apps"
    key            = "ci-jobs.tfstate"
  }
}

provider "azurerm" {
  features {}
  subscription_id = local.settings.subscription_id
  tenant_id       = local.settings.tenant_id
}
