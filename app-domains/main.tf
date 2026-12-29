# Public subdomains for existing apps in app-hosting. The app keeps its own
# sign-in and identity. Only the address and HTTPS binding are managed here.
variable "sites" {
  description = "One subdomain per workload. Leave bind false until its DNS records are published."
  type = map(object({
    hostname = string
    bind     = optional(bool, false)
    # Addresses the app shows without a sign-in, such as a welcome page and its files. Each in full.
    public_paths = optional(list(string), [])
  }))
  nullable = false

  validation {
    condition = length(var.sites) > 0 && alltrue([
      for workload, site in var.sites :
      can(regex("^[a-z][a-z0-9-]*[a-z0-9]$", workload)) &&
      length(site.hostname) <= 253 && length(split(".", site.hostname)) >= 3 &&
      alltrue([for label in split(".", site.hostname) : can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", label))])
    ])
    error_message = "Specify at least one workload with a lowercase subdomain such as learn.example.com. Omit schemes, wildcards and paths."
  }

  validation {
    condition     = length(distinct([for site in var.sites : site.hostname])) == length(var.sites)
    error_message = "Each subdomain must point to one app."
  }

  validation {
    condition = alltrue(flatten([for site in var.sites : [
      for path in site.public_paths : can(regex("^(/[A-Za-z0-9_-]+(\\.[A-Za-z0-9]+)*)+/?$", path))
    ]]))
    error_message = "Name each public path in full, such as /welcome/ or /welcome/logo.webp. The front page and wildcards are not allowed."
  }
}

locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  suffix   = "${local.settings.environment}-${local.settings.location}"
  groups   = "/subscriptions/${local.settings.subscription_id}/resourceGroups"
  hosting  = "${local.groups}/rg-apps-${local.suffix}/providers/Microsoft.App/managedEnvironments/cae-apps-${local.suffix}"
  names    = { for key, site in var.sites : key => "${key}-${local.suffix}" }
  bound    = { for key, site in var.sites : key => site if site.bind }
}

# Only read the public address and ingress settings. Do not read the app's state or credentials.
data "azapi_resource" "app" {
  for_each    = local.names
  type        = "Microsoft.App/containerApps@2026-01-01"
  resource_id = "${local.groups}/rg-${each.value}/providers/Microsoft.App/containerApps/${trimsuffix(substr("ca-${each.value}", 0, 32), "-")}"

  response_export_values = {
    environment = "properties.environmentId"
    target      = "properties.configuration.ingress.fqdn"
    code        = "properties.customDomainVerificationId"
    external    = "properties.configuration.ingress.external"
    insecure    = "properties.configuration.ingress.allowInsecure"
    domains     = "properties.configuration.ingress.customDomains"
  }

  lifecycle {
    postcondition {
      condition     = lower(self.output.environment) == lower(local.hosting) && self.output.external && !self.output.insecure
      error_message = "The app must already be open over HTTPS in the shared hosting environment."
    }
  }
}

data "azapi_resource" "auth" {
  for_each    = local.bound
  type        = "Microsoft.App/containerApps/authConfigs@2026-01-01"
  resource_id = "${data.azapi_resource.app[each.key].resource_id}/authConfigs/current"

  response_export_values = {
    enabled  = "properties.platform.enabled"
    action   = "properties.globalValidation.unauthenticatedClientAction"
    excluded = "properties.globalValidation.excludedPaths"
  }

  lifecycle {
    postcondition {
      condition = self.output.enabled && self.output.action == "RedirectToLoginPage" && alltrue([
        for path in coalesce(self.output.excluded, []) : contains(each.value.public_paths, path)
      ])
      error_message = "All paths must require sign-in before connecting a domain, except the ones named in this site's public_paths."
    }
  }
}

# Cloudflare's dashboard owns the records. These outputs also work with other DNS providers.
output "dns_records" {
  description = "Create the TXT record first. Keep the CNAME set to DNS only for initial validation and each renewal."
  value = { for key, site in var.sites : key => {
    txt   = { name = "asuid.${site.hostname}", content = data.azapi_resource.app[key].output.code }
    cname = { name = site.hostname, content = data.azapi_resource.app[key].output.target, proxied = false }
  } }
}

data "dns_txt_record_set" "proof" {
  for_each = local.bound
  host     = "asuid.${each.value.hostname}"
}

data "dns_cname_record_set" "address" {
  for_each = local.bound
  host     = each.value.hostname
}

resource "azurerm_container_app_custom_domain" "site" {
  for_each         = local.bound
  name             = each.value.hostname
  container_app_id = data.azapi_resource.app[each.key].resource_id
  depends_on       = [data.azapi_resource.auth]

  lifecycle {
    # Azure changes these fields when it finishes issuing and binding a managed certificate.
    ignore_changes  = [certificate_binding_type, container_app_environment_certificate_id]
    prevent_destroy = true

    precondition {
      condition     = contains(data.dns_txt_record_set.proof[each.key].records, data.azapi_resource.app[each.key].output.code)
      error_message = "The public asuid TXT record must match this app's verification code."
    }
    precondition {
      condition     = trimsuffix(lower(data.dns_cname_record_set.address[each.key].cname), ".") == lower(data.azapi_resource.app[each.key].output.target)
      error_message = "The CNAME must point directly to the app. Turn off Cloudflare proxying and wait for DNS."
    }
    precondition {
      condition = alltrue([for domain in coalesce(try(data.azapi_resource.app[each.key].output.domains, null), []) :
        domain.name == each.value.hostname
      ])
      error_message = "Another hostname already exists. Stop before replacing any other bindings."
    }
  }
}

resource "azurerm_container_app_environment_managed_certificate" "site" {
  for_each                     = local.bound
  name                         = "cert-${each.key}-${substr(sha256(each.value.hostname), 0, 12)}"
  container_app_environment_id = local.hosting
  subject_name                 = azurerm_container_app_custom_domain.site[each.key].name
  domain_control_validation    = "CNAME"

  lifecycle {
    prevent_destroy = true
  }
}

# Azure requires the hostname first, then the certificate, then a secure binding.
# Only the customDomains field is owned here. Refuse extra names above because this is a list.
# Use PATCH. A full PUT of the app would also rewrite secrets whose values are hidden on read.
resource "azapi_resource_action" "https" {
  method      = "PATCH"
  for_each    = local.bound
  type        = "Microsoft.App/containerApps@2026-01-01"
  resource_id = data.azapi_resource.app[each.key].resource_id
  body = {
    properties = {
      configuration = {
        ingress = {
          customDomains = [{
            name          = each.value.hostname
            bindingType   = "SniEnabled"
            certificateId = azurerm_container_app_environment_managed_certificate.site[each.key].id
          }]
        }
      }
    }
  }
  response_export_values = []

  # Rebuilding an app can remove the hostname while the environment keeps its certificate.
  # Run the binding step again when Terraform has to put that hostname back.
  lifecycle {
    replace_triggered_by = [azurerm_container_app_custom_domain.site[each.key]]
  }
}

# The action is a one-time write. Verify the actual binding on every subsequent plan.
data "azapi_resource" "secured" {
  for_each    = local.bound
  type        = "Microsoft.App/containerApps@2026-01-01"
  resource_id = data.azapi_resource.app[each.key].resource_id
  depends_on  = [azapi_resource_action.https]

  response_export_values = {
    domains = "properties.configuration.ingress.customDomains"
  }

  lifecycle {
    postcondition {
      condition = try(anytrue([for domain in self.output.domains :
        domain.name == each.value.hostname && domain.bindingType == "SniEnabled" &&
        lower(domain.certificateId) == lower(azurerm_container_app_environment_managed_certificate.site[each.key].id)
      ]), false)
      error_message = "Azure does not show the expected HTTPS binding. Check the certificate, then reapply the binding as described in the domain guide."
    }
  }
}
