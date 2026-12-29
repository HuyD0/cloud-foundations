# Independent gateway identity

This root survives a container release. It is outside bulk deployments and teardown. It creates a
single-tenant Entra application, a service principal, public certificates, a custom role and one
table assignment. There is no private key, Databricks principal, SQL warehouse grant or Foundry grant. Reassess
the last item if a Foundry model is enabled. See the [staged migration](../local/gateway/README.md).

## What the gateway can do

The gateway reads device and spending records. It adds new records and replaces existing ones
only if their version still matches. A stale update must fail so two callers cannot overwrite
each other's spending. The version check lives in the gateway. A writer with its credential
could still change records, so keep the private key on the host.

The role definition lists the allowed [record operations](https://learn.microsoft.com/en-us/azure/role-based-access-control/permissions/storage).
Its resource group determines where the role can be assigned. The [assignment](https://learn.microsoft.com/en-us/azure/storage/tables/assign-azure-role-data-access)
gives the gateway identity access to **one table**. This role grants no record deletion or table
administration. Check for inherited permissions separately because Azure adds grants together.

## Review the identity plan

Use the signed-in owner account and a private absolute directory in `PRIVATE`. Confirm the checkout,
subscription, approved name, table and absence of competing plans first. Keep the binary plans private.
Do not paste plan text or commit output files. The following commands are for the **plan stage only**.
Initializing the Azure backend can create an empty state file. For a first review with no cloud
writes, first confirm there is no state for this identity. In a private copy, override only the
[backend](https://developer.hashicorp.com/terraform/language/files/override) with a local one.
Never apply a preview from that copy. Always generate and review a fresh plan against the real
backend before applying. If state exists, an empty preview cannot represent it.

```sh
umask 077
terraform -chdir=gateway-identity init -lockfile=readonly -backend-config=../backend.json
terraform -chdir=gateway-identity plan -var-file="$PRIVATE/identity.tfvars.json" -out="$PRIVATE/identity.plan"
python3 local/gateway/guard.py gateway-identity "$PRIVATE/identity.plan"
```

On first setup with one certificate, expect five additions and no changes or removals. Confirm
the input table against the running gateway. Check that the role and principal point to the
new resources. During renewal, expect only the new certificate. Stop if the assignment would
be replaced or the permissions changed. Do not remove existing grants to get a clean plan.

The guard checks the permissions and Terraform references. Offline tests cover a batch insert,
a versioned update and a stale write. They cannot prove Azure will authorize a live batch.
After separate approval, verify effective access and test with disposable records before
moving traffic. Never test deletion against the live table.

## Review Google separately

Only after the approved identity was created and bound, add the new Google input beside the existing
private settings. Preserve this file for every subsequent plan. Check that the effective account and
cap are unchanged. Never replace the original workload map. On the machine managing this state, install
the private `google.tfvars.json` as an ignored `gcp/gateway.auto.tfvars.json` with mode 600 without
overwriting an existing file. Do not allow competing checkouts to apply an older configuration.

```sh
terraform -chdir=gcp init -lockfile=readonly -backend-config=../backend.json
terraform -chdir=gcp plan -var-file="$PRIVATE/google.tfvars.json" -out="$PRIVATE/google.plan"
python3 local/gateway/guard.py gcp "$PRIVATE/google.plan"
```

The guard rejects drift, removals and replacements. It allows only the reviewed additions and appending
one verified subject to the Google provider condition. The original managed identity must still be
a managed identity. The second caller must be an application whose name and object ID agree. It can use
the existing gateway service account and, only when enabled, the separate speech account.
The project, models and budget remain as they were. The guard never runs an apply. Review actual
resource identities, grants, saved plan age and cost separately, then ask for fresh approval for each
apply. Discard plans if a concurrent run changes state or the inputs change.
