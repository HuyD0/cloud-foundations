terraform {
  required_version = ">= 1.17.0"

  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 5.16" }
    random  = { source = "hashicorp/random", version = "~> 3.9" }
  }

  backend "azurerm" {
    container_name = "tfstate"
    key            = "foundry.tfstate"
  }
}

provider "azurerm" {
  features {
    # Azure keeps a deleted Foundry account, and the quota its models used, unless it is purged.
    cognitive_account {
      purge_soft_delete_on_destroy = true
    }
  }
  storage_use_azuread = true
  subscription_id     = local.settings.subscription_id
  tenant_id           = local.settings.tenant_id
}
