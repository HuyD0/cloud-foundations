# The workspace's catalog, schemas and SQL warehouse. Built after azure/ and foundry/, from the
# values they recorded. Who may use them is in access.tf.

locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  backend  = jsondecode(file("${path.module}/../backend.json"))

  azure    = data.terraform_remote_state.azure.outputs
  admins   = data.terraform_remote_state.bootstrap.outputs.admins_group
  pipeline = data.terraform_remote_state.bootstrap.outputs.databricks_pipeline_principal

  # Groups and compute use hyphens. Unity Catalog names use underscores, so that SQL needs no quotes.
  name    = "platform-${local.settings.environment}"
  catalog = replace(local.name, "-", "_")
  tags    = merge(local.settings.tags, { workload = "platform", env = local.settings.environment })
}

data "terraform_remote_state" "bootstrap" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "bootstrap.tfstate" })
}

data "terraform_remote_state" "azure" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "azure.tfstate" })
}

data "terraform_remote_state" "foundry" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "foundry.tfstate" })
}

# --- Catalog, on our own storage and visible only from this workspace ---

resource "databricks_storage_credential" "data" {
  name           = "${local.catalog}_storage"
  comment        = "Managed by Terraform (databricks/)"
  owner          = local.admins.name
  isolation_mode = "ISOLATION_MODE_ISOLATED"
  force_destroy  = true

  azure_managed_identity {
    access_connector_id = local.azure.data_storage.access_connector_id
  }

  depends_on = [databricks_mws_permission_assignment.admins]
}

resource "databricks_external_location" "data" {
  name            = "${local.catalog}_storage"
  comment         = "Managed by Terraform (databricks/)"
  owner           = local.admins.name
  url             = local.azure.data_storage.url
  credential_name = databricks_storage_credential.data.name
  isolation_mode  = "ISOLATION_MODE_ISOLATED"
  force_destroy   = true
}

# force_destroy: 'terraform destroy' deletes every table and file in it.
resource "databricks_catalog" "platform" {
  name    = local.catalog
  comment = "Managed by Terraform (databricks/). Rebuilt from empty; do not keep the only copy of anything here."
  owner   = local.admins.name
  # Databricks may hand the address back with a "/" added, so take it off before adding ours.
  storage_root   = "${trimsuffix(databricks_external_location.data.url, "/")}/${local.catalog}"
  isolation_mode = "ISOLATED"
  force_destroy  = true
}

resource "databricks_schema" "ai_gateway" {
  catalog_name  = databricks_catalog.platform.name
  name          = "ai_gateway"
  comment       = "AI gateway entries"
  owner         = local.admins.name
  force_destroy = true
}

# --- Tags, the same set as on Azure ---

resource "databricks_entity_tag_assignment" "catalog" {
  for_each = local.tags

  entity_type = "catalogs"
  entity_name = databricks_catalog.platform.name
  tag_key     = each.key
  tag_value   = each.value
}

resource "databricks_entity_tag_assignment" "schema" {
  for_each = { ai_gateway = databricks_schema.ai_gateway.id }

  entity_type = "schemas"
  entity_name = each.value
  tag_key     = "workload"
  tag_value   = "ai-gateway"

  depends_on = [databricks_entity_tag_assignment.catalog]
}

# --- SQL warehouse: the smallest size, and it stops after 5 idle minutes ---

resource "databricks_sql_endpoint" "shared" {
  name                      = "${local.name}-shared"
  cluster_size              = "2X-Small"
  min_num_clusters          = 1
  max_num_clusters          = 1
  auto_stop_mins            = 5
  warehouse_type            = "PRO"
  enable_serverless_compute = true

  tags {
    dynamic "custom_tags" {
      for_each = local.tags
      content {
        key   = custom_tags.key
        value = custom_tags.value
      }
    }
  }

  depends_on = [databricks_mws_permission_assignment.admins]
}
