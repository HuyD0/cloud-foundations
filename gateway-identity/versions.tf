# Independent state. Never part of stack.sh up/down or the container release.
terraform {
  required_version = ">= 1.17.0"
  required_providers {
    azuread = { source = "hashicorp/azuread", version = "~> 3.10" }
    azurerm = { source = "hashicorp/azurerm", version = "~> 5.16" }
  }
  backend "azurerm" {
    container_name = "tfstate"
    key            = "gateway-identity.tfstate"
  }
}

provider "azuread" {
  tenant_id = local.settings.tenant_id
}
provider "azurerm" {
  features {}
  resource_provider_registrations = "none"
  tenant_id                       = local.settings.tenant_id
  subscription_id                 = local.settings.subscription_id
}
