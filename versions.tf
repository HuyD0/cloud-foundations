terraform {
  required_version = ">= 1.5.0"

  required_providers {
    databricks = {
      source  = "databricks/databricks"
      version = "~> 1.59"
    }
  }

  # State lives in Azure Blob (storage account sttfstatehuydo, container tfstate).
  # Backend settings are passed at init time by CI and locally; see README.md.
  backend "azurerm" {}
}
