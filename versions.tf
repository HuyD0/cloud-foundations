terraform {
  required_version = ">= 1.7.0"

  required_providers {
    databricks = {
      source  = "databricks/databricks"
      version = "~> 1.146"
    }
  }

  # State lives in Azure Blob (storage account sttfstatehuydo, container tfstate).
  # Backend settings are passed at init time by CI and locally; see README.md.
  backend "azurerm" {}
}
