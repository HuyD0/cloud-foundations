terraform {
  required_version = ">= 1.17.0"

  required_providers {
    azapi   = { source = "azure/azapi", version = "~> 2.14" }
    azurerm = { source = "hashicorp/azurerm", version = "~> 5.16" }
    dns     = { source = "hashicorp/dns", version = "~> 3.4" }
  }

  # The same private container as the apps, with a separate key. Only run from the Mac.
  backend "azurerm" {
    container_name = "tfstate-apps"
    key            = "app-domains.tfstate"
  }
}

provider "azurerm" {
  features {}
  subscription_id                 = local.settings.subscription_id
  tenant_id                       = local.settings.tenant_id
  resource_provider_registrations = "none"
}

provider "azapi" {
  subscription_id            = local.settings.subscription_id
  tenant_id                  = local.settings.tenant_id
  skip_provider_registration = true
}
