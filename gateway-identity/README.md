# Independent gateway identity

This root survives a container release. It is outside bulk deployments and teardown. It creates a
single-tenant Entra application, a service principal, public certificates and one role on the spending
table. There is no private key, Databricks principal, SQL warehouse grant or Foundry grant. Reassess
the last item if a Foundry model is enabled. See the [staged migration](../local/gateway/README.md).

Use the signed-in owner account and a private absolute directory in `PRIVATE`. Confirm the checkout,
subscription, approved name, table and absence of competing plans first. Keep the binary plans private.
Do not paste plan text or commit output files. The following commands are for the **plan stage only**.
Run the two sections at different times. The second depends on an approved application already existing.

```sh
umask 077
terraform -chdir=gateway-identity init -lockfile=readonly -backend-config=../backend.json
terraform -chdir=gateway-identity plan -var-file="$PRIVATE/identity.tfvars.json" -out="$PRIVATE/identity.plan"
python3 local/gateway/guard.py gateway-identity "$PRIVATE/identity.plan"
```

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
