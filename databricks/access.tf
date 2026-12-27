# Who can do what. Permissions go to groups. The admins group comes from bootstrap/, and Entra ID
# decides who is in it. Programs get their own access where they are built: the personal AI gateway
# in ai-gateway/, and Daily Drill through its own bundle.

# The gateway pipeline signs in to Databricks directly from GitHub, so its group is not in Entra.
resource "databricks_group" "deployers" {
  provider = databricks.account

  display_name = "${local.name}-deployers"
}

resource "databricks_mws_permission_assignment" "admins" {
  provider = databricks.account

  workspace_id = local.azure.workspace.id
  principal_id = local.admins.databricks_id
  permissions  = ["ADMIN"]
}

# Entitlements are named so that Databricks does not add others by itself.
resource "databricks_account_iam_workspace_assignment_v2" "deployers" {
  provider = databricks.account

  parent       = "accounts/${local.settings.databricks_account_id}/workspaces/${local.azure.workspace.id}"
  principal_id = databricks_group.deployers.id
  entitlements = ["WORKSPACE_ACCESS"]
}

resource "databricks_grant" "catalog" {
  catalog    = databricks_catalog.platform.name
  principal  = databricks_group.deployers.display_name
  privileges = ["USE_CATALOG"]
}

resource "databricks_grant" "ai_gateway" {
  schema     = databricks_schema.ai_gateway.id
  principal  = databricks_group.deployers.display_name
  privileges = ["USE_SCHEMA", "CREATE_SERVICE", "EXECUTE", "MANAGE", "APPLY_TAG"]
}

# Owning the schema is not enough to make a model service from a provider service that someone else made.
resource "databricks_grant" "ai_gateway_admins" {
  schema     = databricks_schema.ai_gateway.id
  principal  = local.admins.name
  privileges = ["EXECUTE", "APPLY_TAG"]
}

resource "databricks_group_member" "pipeline" {
  provider = databricks.account

  group_id  = databricks_group.deployers.id
  member_id = local.pipeline.id
}

# --- The gateway's way into Microsoft Foundry ---
# Databricks gets short-lived tokens for the managed identity foundry/ made. Only pipelines may
# use this credential; apps reach the models through the gateway and never touch it.

resource "databricks_credential" "foundry" {
  name           = "${local.catalog}_foundry"
  comment        = "AI gateway to Microsoft Foundry. Managed by Terraform (databricks/)"
  purpose        = "SERVICE"
  owner          = local.admins.name
  isolation_mode = "ISOLATION_MODE_ISOLATED"
  force_destroy  = true

  azure_managed_identity {
    access_connector_id = data.terraform_remote_state.foundry.outputs.gateway.access_connector_id
  }

  depends_on = [databricks_mws_permission_assignment.admins]
}

resource "databricks_grant" "foundry" {
  credential = databricks_credential.foundry.name
  principal  = databricks_group.deployers.display_name
  privileges = ["ACCESS"]
}
