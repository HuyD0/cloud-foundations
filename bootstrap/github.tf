# The GitHub side: what must be true before a job gets a cloud sign-in.
# Signs in with your GitHub CLI login ('gh auth login').

provider "github" {
  owner = local.settings.github_owner
}

locals {
  repo = local.settings.github_repo

  # As ai-gateway-foundation/ and ai-gateway/ name them. They are built later, so they cannot be read here.
  service_name = "ai-gateway-${local.settings.environment}-${local.settings.location}"

  # IDs, not secrets.
  variables = {
    gateway = {
      AZURE_CLIENT_ID       = azuread_application.github["gateway"].client_id
      AZURE_TENANT_ID       = local.settings.tenant_id
      AZURE_SUBSCRIPTION_ID = local.settings.subscription_id
      DATABRICKS_CLIENT_ID  = databricks_service_principal.gateway.application_id

      # The provider would otherwise ask for a token meant for one workspace, and that changes.
      DATABRICKS_TOKEN_AUDIENCE = local.settings.databricks_account_id
    }
    ai-gateway = {
      AZURE_CLIENT_ID       = azuread_application.github["ai-gateway"].client_id
      AZURE_TENANT_ID       = local.settings.tenant_id
      AZURE_SUBSCRIPTION_ID = local.settings.subscription_id
      RESOURCE_GROUP        = "rg-${local.service_name}"
      APP_NAME              = "ca-${local.service_name}"
      GATEWAY_IMAGE         = "ghcr.io/${lower(local.settings.github_owner)}/ai-gateway"
    }
    infrastructure = {
      AZURE_CLIENT_ID       = azuread_application.github["infrastructure"].client_id
      AZURE_TENANT_ID       = local.settings.tenant_id
      AZURE_SUBSCRIPTION_ID = local.settings.subscription_id
    }
  }
}

# A job in a pipeline's environment waits for your approval, and may only come from main.
resource "github_repository_environment" "pipeline" {
  for_each = local.pipelines

  repository          = local.repo
  environment         = each.key
  can_admins_bypass   = false
  prevent_self_review = false # there is one owner, who both starts and approves

  reviewers {
    users = [tonumber(local.settings.github_owner_id)]
  }
  deployment_branch_policy {
    protected_branches     = false
    custom_branch_policies = true
  }
}

resource "github_repository_environment_deployment_policy" "main_only" {
  for_each = local.pipelines

  repository     = local.repo
  environment    = github_repository_environment.pipeline[each.key].environment
  branch_pattern = "main"
}

resource "github_actions_environment_variable" "id" {
  for_each = merge([for pipeline, ids in local.variables : {
    for name, id in ids : "${pipeline}/${name}" => { pipeline = pipeline, name = name, value = id }
  }]...)

  repository    = local.repo
  environment   = github_repository_environment.pipeline[each.value.pipeline].environment
  variable_name = each.value.name
  value         = each.value.value
}

# main changes only through a pull request whose checks passed.
resource "github_repository_ruleset" "main" {
  name        = "protect-main"
  repository  = local.repo
  target      = "branch"
  enforcement = "active"

  conditions {
    ref_name {
      include = ["~DEFAULT_BRANCH"]
      exclude = []
    }
  }

  rules {
    deletion         = true
    non_fast_forward = true

    pull_request {
      required_approving_review_count = 0 # GitHub does not let you approve your own
    }
    required_status_checks {
      required_check {
        context        = "all-checks"
        integration_id = 15368 # GitHub Actions, so nothing else can report it as passed
      }
    }
  }
}

# Only the actions we use, each fixed to an exact commit.
resource "github_actions_repository_permissions" "repo" {
  repository           = local.repo
  allowed_actions      = "selected"
  sha_pinning_required = true

  allowed_actions_config {
    github_owned_allowed = true
    patterns_allowed     = ["hashicorp/setup-terraform@*"]
    verified_allowed     = false
  }
}
