# Who administers the platform: one group in Entra, which Azure roles and Databricks both follow.
# It is made here, not in azure/, because Databricks can take up to 40 minutes to notice a new
# member. This way the foundations pipeline is a known member long before it needs to be.

data "azuread_user" "admin" {
  for_each = var.admins

  user_principal_name = each.value
}

resource "azuread_group" "admins" {
  display_name            = "sg-platform-${local.settings.environment}-admins"
  description             = "Administer the platform ${local.settings.environment} environment. Managed by Terraform (bootstrap/)."
  security_enabled        = true
  owners                  = [data.azurerm_client_config.me.object_id]
  prevent_duplicate_names = true
}

resource "azuread_group_member" "me" {
  group_object_id  = azuread_group.admins.object_id
  member_object_id = data.azurerm_client_config.me.object_id
}

resource "azuread_group_member" "foundations" {
  group_object_id  = azuread_group.admins.object_id
  member_object_id = azuread_service_principal.github["foundations"].object_id
}

resource "azuread_group_member" "admin" {
  for_each = data.azuread_user.admin

  group_object_id  = azuread_group.admins.object_id
  member_object_id = each.value.object_id
}

# The same group in Databricks. external_id is what ties the two together.
resource "databricks_group" "admins" {
  provider = databricks.account

  display_name = azuread_group.admins.display_name
  external_id  = azuread_group.admins.object_id
  force        = true # Databricks may have added it from Entra already

  depends_on = [azuread_group_member.me, azuread_group_member.foundations, azuread_group_member.admin]
}
