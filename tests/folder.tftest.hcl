# Offline tests: the Databricks provider is mocked, so these do not sign in
# or create anything. Run them with: terraform test

mock_provider "databricks" {
  mock_data "databricks_current_user" {
    defaults = {
      alphanumeric  = "Jane_Doe"
      user_name     = "jane.doe@example.com"
      workspace_url = "https://adb-1234567890123456.7.azuredatabricks.net"
    }
  }
}

run "default_name_includes_user_name" {
  command = plan

  variables {
    create_smoke_test_directory = true
  }

  assert {
    condition     = databricks_directory.tf_smoke_test[0].path == "/terraform-local-test-jane_doe"
    error_message = "Default folder should be /terraform-local-test-<lower-case user name>."
  }
}

run "custom_name_is_used" {
  command = plan

  variables {
    create_smoke_test_directory = true
    directory_name              = "my-terraform-test"
  }

  assert {
    condition     = databricks_directory.tf_smoke_test[0].path == "/my-terraform-test"
    error_message = "A custom directory_name should be used as the folder name."
  }
}

run "rejects_slash" {
  command = plan

  variables {
    directory_name = "parent/child"
  }

  expect_failures = [var.directory_name]
}

run "rejects_space" {
  command = plan

  variables {
    directory_name = " my folder"
  }

  expect_failures = [var.directory_name]
}

run "rejects_parent_directory" {
  command = plan

  variables {
    directory_name = ".."
  }

  expect_failures = [var.directory_name]
}

run "rejects_empty" {
  command = plan

  variables {
    directory_name = ""
  }

  expect_failures = [var.directory_name]
}
