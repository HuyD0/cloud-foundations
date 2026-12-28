terraform {
  required_version = ">= 1.17.0"

  required_providers {
    databricks = {
      source  = "databricks/databricks"
      version = "~> 1.146"
    }
  }

  # Its own container: the pipeline may write here and nowhere else.
  backend "azurerm" {
    container_name = "tfstate-pipeline"
    key            = "databricks-gateway.tfstate"
  }
}
