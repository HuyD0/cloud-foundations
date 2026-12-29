# Tests use example.com and mocked providers, including DNS.
mock_provider "azurerm" {}
mock_provider "azapi" {}
mock_provider "dns" {
  mock_data "dns_cname_record_set" {
    defaults = { cname = "course.example.com." }
  }
  mock_data "dns_txt_record_set" {
    defaults = { records = ["proof"] }
  }
}

variables {
  sites = { course = { hostname = "learn.example.com", bind = true } }
}

override_data {
  target = data.azapi_resource.app
  values = {
    output = {
      environment = "/subscriptions/${jsondecode(file("../settings.json")).subscription_id}/resourceGroups/rg-apps-dev-eastus2/providers/Microsoft.App/managedEnvironments/cae-apps-dev-eastus2"
      external    = true
      insecure    = false
      code        = "proof"
      target      = "course.example.com"
      domains     = null
    }
  }
}
override_data {
  target = data.azapi_resource.auth
  values = { output = { enabled = true, action = "RedirectToLoginPage", excluded = null } }
}

run "dns_instructions_do_not_create_a_binding" {
  command = plan
  variables {
    sites = { course = { hostname = "learn.example.com" } }
  }
  assert {
    condition = (
      output.dns_records["course"].txt.name == "asuid.learn.example.com" &&
      output.dns_records["course"].txt.content == "proof" &&
      output.dns_records["course"].cname.name == "learn.example.com" &&
      output.dns_records["course"].cname.content == "course.example.com" &&
      !output.dns_records["course"].cname.proxied &&
      length(azurerm_container_app_custom_domain.site) == 0 &&
      length(azurerm_container_app_environment_managed_certificate.site) == 0 &&
      length(azapi_resource_action.https) == 0
    )
    error_message = "Only publish the instructions until the records have been added."
  }
}

run "binds_the_verified_hostname_to_its_certificate" {
  command = plan
  assert {
    condition = (
      azurerm_container_app_environment_managed_certificate.site["course"].subject_name == "learn.example.com" &&
      azurerm_container_app_environment_managed_certificate.site["course"].domain_control_validation == "CNAME" &&
      azapi_resource_action.https["course"].method == "PATCH" &&
      length(keys(azapi_resource_action.https["course"].body.properties.configuration)) == 1 &&
      length(keys(azapi_resource_action.https["course"].body.properties.configuration.ingress)) == 1 &&
      azapi_resource_action.https["course"].body.properties.configuration.ingress.customDomains[0].name == "learn.example.com" &&
      azapi_resource_action.https["course"].body.properties.configuration.ingress.customDomains[0].bindingType == "SniEnabled"
    )
    error_message = "Use a managed certificate for the exact name validated by CNAME."
  }
}

run "refuses_the_wrong_dns_target" {
  command = plan
  override_data {
    target = data.dns_cname_record_set.address
    values = { cname = "another.example.com." }
  }
  expect_failures = [azurerm_container_app_custom_domain.site]
}
run "refuses_a_missing_proof" {
  command = plan
  override_data {
    target = data.dns_txt_record_set.proof
    values = { records = [] }
  }
  expect_failures = [azurerm_container_app_custom_domain.site]
}
run "refuses_an_app_without_sign_in" {
  command = plan
  override_data {
    target = data.azapi_resource.auth
    values = { output = { enabled = false, action = "AllowAnonymous", excluded = [] } }
  }
  expect_failures = [data.azapi_resource.auth]
}
run "refuses_paths_that_skip_sign_in" {
  command = plan
  override_data {
    target = data.azapi_resource.auth
    values = { output = { enabled = true, action = "RedirectToLoginPage", excluded = ["/public"] } }
  }
  expect_failures = [data.azapi_resource.auth]
}

run "allows_only_the_public_paths_named_for_this_site" {
  command = plan
  variables {
    sites = { course = { hostname = "learn.example.com", bind = true, public_paths = ["/welcome/", "/welcome/logo.webp"] } }
  }
  override_data {
    target = data.azapi_resource.auth
    values = { output = { enabled = true, action = "RedirectToLoginPage", excluded = ["/welcome/", "/welcome/logo.webp"] } }
  }
  assert {
    condition     = length(azurerm_container_app_custom_domain.site) == 1
    error_message = "Named public paths must not stop the address."
  }
}
run "naming_paths_before_the_app_uses_them_is_fine" {
  command = plan
  variables {
    sites = { course = { hostname = "learn.example.com", bind = true, public_paths = ["/welcome/", "/welcome/logo.webp"] } }
  }
  override_data {
    target = data.azapi_resource.auth
    values = { output = { enabled = true, action = "RedirectToLoginPage", excluded = null } }
  }
  assert {
    condition     = length(azurerm_container_app_custom_domain.site) == 1
    error_message = "Named public paths must not stop the address."
  }
}
run "refuses_a_path_beside_the_named_ones" {
  command = plan
  variables {
    sites = { course = { hostname = "learn.example.com", bind = true, public_paths = ["/welcome/", "/welcome/logo.webp"] } }
  }
  override_data {
    target = data.azapi_resource.auth
    values = { output = { enabled = true, action = "RedirectToLoginPage", excluded = ["/welcome/", "/api/people"] } }
  }
  expect_failures = [data.azapi_resource.auth]
}
run "refuses_a_wildcard_in_azure" {
  command = plan
  variables {
    sites = { course = { hostname = "learn.example.com", bind = true, public_paths = ["/welcome/", "/welcome/logo.webp"] } }
  }
  override_data {
    target = data.azapi_resource.auth
    values = { output = { enabled = true, action = "RedirectToLoginPage", excluded = ["/welcome/*"] } }
  }
  expect_failures = [data.azapi_resource.auth]
}
run "naming_paths_never_allows_everyone_through" {
  command = plan
  variables {
    sites = { course = { hostname = "learn.example.com", bind = true, public_paths = ["/welcome/", "/welcome/logo.webp"] } }
  }
  override_data {
    target = data.azapi_resource.auth
    values = { output = { enabled = true, action = "AllowAnonymous", excluded = ["/welcome/", "/welcome/logo.webp"] } }
  }
  expect_failures = [data.azapi_resource.auth]
}
run "refuses_public_paths_that_are_not_exact" {
  command = plan
  variables {
    sites = { course = { hostname = "learn.example.com", public_paths = ["/welcome/*"] } }
  }
  expect_failures = [var.sites]
}
run "refuses_the_front_page_as_public" {
  command = plan
  variables {
    sites = { course = { hostname = "learn.example.com", public_paths = ["/"] } }
  }
  expect_failures = [var.sites]
}
run "refuses_a_path_that_climbs_out" {
  command = plan
  variables {
    sites = { course = { hostname = "learn.example.com", public_paths = ["/welcome/../api"] } }
  }
  expect_failures = [var.sites]
}

run "refuses_two_apps_with_one_hostname" {
  command = plan
  variables {
    sites = {
      course = { hostname = "learn.example.com" }
      other  = { hostname = "learn.example.com" }
    }
  }
  expect_failures = [var.sites]
}

run "never_assigns_the_root_name" {
  command = plan
  variables {
    sites = { course = { hostname = "example.com", bind = true } }
  }
  expect_failures = [var.sites]
}

run "preserves_existing_hostnames" {
  command = plan
  override_data {
    target = data.azapi_resource.app
    values = {
      output = {
        environment = "/subscriptions/${jsondecode(file("../settings.json")).subscription_id}/resourceGroups/rg-apps-dev-eastus2/providers/Microsoft.App/managedEnvironments/cae-apps-dev-eastus2"
        external    = true
        insecure    = false
        code        = "proof"
        target      = "course.example.com"
        domains     = [{ name = "other.example.com" }]
      }
    }
  }
  expect_failures = [azurerm_container_app_custom_domain.site]
}

run "refuses_an_internal_app" {
  command = plan
  variables {
    sites = { course = { hostname = "learn.example.com", bind = false } }
  }
  override_data {
    target = data.azapi_resource.app
    values = {
      output = {
        environment = "/subscriptions/${jsondecode(file("../settings.json")).subscription_id}/resourceGroups/rg-apps-dev-eastus2/providers/Microsoft.App/managedEnvironments/cae-apps-dev-eastus2"
        external    = false
        insecure    = false
        code        = "proof"
        target      = "course.internal.example.com"
      }
    }
  }
  expect_failures = [data.azapi_resource.app]
}
