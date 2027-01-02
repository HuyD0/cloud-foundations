# Where the gateway writes its MLflow traces: one experiment per app, stored in Unity Catalog
# tables. No model call goes through Databricks, so there is no endpoint, route or key here.

locals {
  trace_tables = { for pair in setproduct(var.traced_apps, ["annotations", "logs", "metrics", "spans"]) :
    "${pair[0]}/${pair[1]}" => "${databricks_schema.traces.id}.${replace(pair[0], "-", "_")}_otel_${pair[1]}"
  }
}

# --- The gateway in Databricks ---
# It signs in with its own Entra token. Databricks on Azure accepts that as it is, so there is
# no federation policy.

resource "databricks_service_principal" "gateway" {
  provider = databricks.account

  application_id           = local.foundation.identity_client_id
  external_id              = local.foundation.identity_object_id
  display_name             = local.foundation.identity_name
  force                    = true  # Databricks may have added it from Entra already
  disable_as_user_deletion = false # a destroy deletes it, instead of leaving it switched off
}

resource "databricks_account_iam_workspace_assignment_v2" "gateway" {
  provider = databricks.account

  parent       = "accounts/${var.databricks_account_id}/workspaces/${local.azure.workspace.id}"
  principal_id = databricks_service_principal.gateway.id
  entitlements = ["WORKSPACE_ACCESS"] # writing traces needs the workspace itself
}

# --- Experiments and their tables ---

resource "databricks_schema" "traces" {
  catalog_name  = local.platform.gateway_catalog
  name          = "ai_gateway_traces"
  comment       = "Traces from the personal AI gateway"
  owner         = local.admins.name
  force_destroy = true # a destroy drops the trace tables and the traces in them

  # Inheriting the catalog default can start paid jobs even when the gateway is idle.
  enable_predictive_optimization = "DISABLE"
}

resource "databricks_entity_tag_assignment" "traces" {
  entity_type = "schemas"
  entity_name = databricks_schema.traces.id
  tag_key     = "workload"
  tag_value   = local.workload
}

# Not under /Shared, which everyone in the workspace can change.
resource "databricks_directory" "traces" {
  path = "/ai-gateway-traces"
}

# Naming the trace location makes Databricks create the four 'otel' tables with the experiment.
# It is fixed for the experiment's life: changing it here replaces the experiment.
resource "databricks_mlflow_experiment" "traces" {
  for_each = var.traced_apps

  name = "${databricks_directory.traces.path}/${each.value}"

  trace_location {
    uc_trace_location {
      catalog      = databricks_schema.traces.catalog_name
      schema       = databricks_schema.traces.name
      table_prefix = replace(each.value, "-", "_")
    }
  }
}

# --- What the gateway may do ---

resource "databricks_permissions" "traces" {
  for_each = var.traced_apps

  experiment_id = databricks_mlflow_experiment.traces[each.value].id

  access_control {
    service_principal_name = databricks_service_principal.gateway.application_id
    permission_level       = "CAN_EDIT"
  }

  depends_on = [databricks_account_iam_workspace_assignment_v2.gateway]
}

resource "databricks_grant" "catalog" {
  catalog    = local.platform.gateway_catalog
  principal  = databricks_service_principal.gateway.application_id
  privileges = ["USE_CATALOG"]

  depends_on = [databricks_account_iam_workspace_assignment_v2.gateway]
}

resource "databricks_grant" "schema" {
  schema     = databricks_schema.traces.id
  principal  = databricks_service_principal.gateway.application_id
  privileges = ["USE_SCHEMA"]

  depends_on = [databricks_grant.catalog]
}

# Trace tables ignore ALL_PRIVILEGES and need these two by name.
resource "databricks_grant" "tables" {
  for_each = local.trace_tables

  table      = each.value
  principal  = databricks_service_principal.gateway.application_id
  privileges = ["SELECT", "MODIFY"]

  depends_on = [databricks_mlflow_experiment.traces, databricks_grant.schema]
}

resource "databricks_grant" "admins_tables" {
  for_each = local.trace_tables

  table      = each.value
  principal  = local.admins.name
  privileges = ["SELECT", "MODIFY"]

  depends_on = [databricks_mlflow_experiment.traces]
}

# This is the shared warehouse's whole list: anyone not named here loses access on the next apply.
# The warehouse itself belongs to databricks/. It is needed to read traces, not to write them.
resource "databricks_permissions" "warehouse" {
  sql_endpoint_id = local.platform.warehouse_id

  access_control {
    service_principal_name = databricks_service_principal.gateway.application_id
    permission_level       = "CAN_USE"
  }

  depends_on = [databricks_account_iam_workspace_assignment_v2.gateway]

  # The provider adds whoever applies as the owner, so two people would keep changing it back
  # and forth. To change this list: terraform apply -replace=databricks_permissions.warehouse
  lifecycle {
    ignore_changes       = [access_control]
    replace_triggered_by = [databricks_service_principal.gateway.id]
  }
}
