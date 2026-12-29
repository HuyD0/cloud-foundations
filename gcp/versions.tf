terraform {
  required_version = ">= 1.17.0"

  required_providers {
    azuread = { source = "hashicorp/azuread", version = "~> 3.10" }
    google  = { source = "hashicorp/google", version = "~> 8.12" }
    random  = { source = "hashicorp/random", version = "~> 3.9" }
    time    = { source = "hashicorp/time", version = "~> 0.14" }
  }

  # State lives in the same Azure storage account as the other folders, so it outlives the
  # Google project it describes. See README.md.
  backend "azurerm" {
    container_name = "tfstate"
    key            = "gcp.tfstate"
  }
}

# Signs in with 'gcloud auth application-default login'. No keys. There is no default project:
# this folder creates the project, so every resource names it.
provider "google" {
  region         = var.region
  default_labels = local.labels
}

# The Budgets API needs a project to bill its quota to when a person is signed in.
provider "google" {
  alias = "billing"

  billing_project       = local.project_id
  user_project_override = true
}

# Signs in with your Azure CLI login ('az login').
provider "azuread" {
  tenant_id = local.settings.tenant_id
}
