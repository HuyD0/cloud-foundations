# One optional, isolated recovery vault for alpha. No passwords in Terraform state.
terraform {
  required_version = ">= 1.17.0"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 5.16" }
  }
}
variable "subscription" { type = string }
variable "vault" { type = string }
variable "location" { type = string }

provider "azurerm" {
  features {}
  subscription_id                 = var.subscription
  resource_provider_registrations = "none"
}
data "azurerm_client_config" "owner" {}

resource "azurerm_resource_group" "alpha" {
  name     = "rg-course-alpha"
  location = var.location
  tags     = { stage = "alpha", managed_by = "terraform" }
  lifecycle {
    prevent_destroy = true
  }
}

resource "azurerm_key_vault" "alpha" {
  name                       = var.vault
  location                   = azurerm_resource_group.alpha.location
  resource_group_name        = azurerm_resource_group.alpha.name
  tenant_id                  = data.azurerm_client_config.owner.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  purge_protection_enabled   = true
  soft_delete_retention_days = 14
  tags                       = azurerm_resource_group.alpha.tags
  lifecycle {
    prevent_destroy = true
  }
}

resource "azurerm_role_assignment" "secrets" {
  scope                = azurerm_key_vault.alpha.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = data.azurerm_client_config.owner.object_id
  principal_type       = "User"
  lifecycle {
    prevent_destroy = true
  }
}
