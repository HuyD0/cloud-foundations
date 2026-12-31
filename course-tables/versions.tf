terraform {
  required_version = ">= 1.17.0"
  required_providers {
    azapi   = { source = "azure/azapi", version = "~> 2.14" }
    azuread = { source = "hashicorp/azuread", version = "~> 3.10" }
    azurerm = { source = "hashicorp/azurerm", version = "~> 5.16" }
  }
  backend "azurerm" {
    container_name = "tfstate"
    key            = "course-alpha-tables.tfstate"
  }
}

provider "azuread" {
  tenant_id = local.settings.tenant_id
}
provider "azapi" {
  tenant_id                  = local.settings.tenant_id
  subscription_id            = local.settings.subscription_id
  skip_provider_registration = true
}
provider "azurerm" {
  features {}
  tenant_id                       = local.settings.tenant_id
  subscription_id                 = local.settings.subscription_id
  resource_provider_registrations = "none"
}
