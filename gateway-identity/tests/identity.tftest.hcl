mock_provider "azuread" {}
mock_provider "azurerm" {}
variables {
  name = "example-writer"
  certificates = {
    first = { pem = "-----BEGIN CERTIFICATE-----\nYQ==\n-----END CERTIFICATE-----", expires = "2032-01-01T00:00:00Z" }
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
run "no_account_grant" {
  command = plan
  variables { spending_table_id = "/subscriptions/example" }
  expect_failures = [var.spending_table_id]
}
