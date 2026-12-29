mock_provider "azuread" {}
mock_provider "azurerm" {}
variables {
  name = "example-writer"
  certificates = {
    first = { pem = "-----BEGIN CERTIFICATE-----\nYQ==\n-----END CERTIFICATE-----", expires = "2032-01-01T00:00:00+00:00" }
    next  = { pem = "-----BEGIN CERTIFICATE-----\nYg==\n-----END CERTIFICATE-----", expires = "2033-01-01T00:00:00Z" }
  }
  spending_table_id = "/subscriptions/${jsondecode(file("../settings.json")).subscription_id}/resourceGroups/example/providers/Microsoft.Storage/storageAccounts/example/tableServices/default/tables/counters"
}
run "renewal_adds_a_second_public_key" {
  command = plan
  assert {
    condition     = length(azuread_application_certificate.gateway) == 2 && azurerm_role_assignment.spend.scope == var.spending_table_id && azuread_application.gateway.sign_in_audience == "AzureADMyOrg"
    error_message = "Keep both keys, one tenant and one table."
  }
}
run "preserve_expiry_for_existing_and_new_certificates" {
  command = plan
  assert {
    condition = (
      azuread_application_certificate.gateway["first"].end_date == "2032-01-01T00:00:00Z" &&
      azuread_application_certificate.gateway["next"].end_date == "2033-01-01T00:00:00Z"
    )
    error_message = "Both UTC spellings must use Entra's format without changing the expiry."
  }
}

run "no_account_grant" {
  command = plan
  variables { spending_table_id = "/subscriptions/example" }
  expect_failures = [var.spending_table_id]
}

run "only_record_operations_on_one_table" {
  command = plan

  assert {
    condition = (
      azurerm_role_definition.rows.scope == "/subscriptions/${jsondecode(file("../settings.json")).subscription_id}/resourceGroups/example" &&
      toset(azurerm_role_definition.rows.assignable_scopes) == toset([azurerm_role_definition.rows.scope]) &&
      azurerm_role_assignment.spend.scope == var.spending_table_id &&
      azurerm_role_assignment.spend.principal_type == "ServicePrincipal"
    )
    error_message = "Keep the definition in the table's group and assign it only on the table."
  }

  assert {
    condition = (
      length(azurerm_role_definition.rows.permissions) == 1 &&
      length(one(azurerm_role_definition.rows.permissions).actions) == 0 &&
      toset(one(azurerm_role_definition.rows.permissions).data_actions) == toset([
        "Microsoft.Storage/storageAccounts/tableServices/tables/entities/read",
        "Microsoft.Storage/storageAccounts/tableServices/tables/entities/add/action",
        "Microsoft.Storage/storageAccounts/tableServices/tables/entities/update/action",
        "Microsoft.Storage/storageAccounts/tableServices/tables/entities/write",
      ])
    )
    error_message = "Allow only record reads, inserts and updates."
  }
}

run "no_storage_account_scope" {
  command = plan
  variables {
    spending_table_id = "/subscriptions/${jsondecode(file("../settings.json")).subscription_id}/resourceGroups/example/providers/Microsoft.Storage/storageAccounts/example"
  }
  expect_failures = [var.spending_table_id]
}
