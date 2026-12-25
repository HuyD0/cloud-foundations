terraform {
  required_version = ">= 1.9.0"

  required_providers {
    azuread = { source = "hashicorp/azuread", version = "~> 3.10" }
    azurerm = { source = "hashicorp/azurerm", version = "~> 5.16" }
  }

  backend "azurerm" {
    container_name = "tfstate"
    key            = "ai-gateway-foundation.tfstate"
  }
}

provider "azurerm" {
  features {}
  subscription_id = var.subscription_id
  tenant_id       = var.tenant_id
}

provider "azuread" {
  tenant_id = var.tenant_id
}
