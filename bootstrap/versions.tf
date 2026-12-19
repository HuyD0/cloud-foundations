terraform {
  required_version = ">= 1.7.0"

  required_providers {
    azurerm    = { source = "hashicorp/azurerm", version = "~> 4.0" }
    azuread    = { source = "hashicorp/azuread", version = "~> 3.0" }
    databricks = { source = "databricks/databricks", version = "~> 1.146" }
  }

  # Stored in the same state account as the main config, under its own key.
  # First run (creating the account itself) used local state; this migrates it.
  backend "azurerm" {}
}
