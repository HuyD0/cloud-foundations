# App hosting

A place where web apps can run behind Azure's built-in sign-in. Built once and then left alone.

| Made here | What it is |
|---|---|
| Resource group `rg-apps-dev-eastus2` | It holds the two below |
| Container Apps environment `cae-apps-dev-eastus2` | Where the apps run. Half of each app's web address comes from it |
| Log workspace `log-apps-dev-eastus2` | What the apps print, for 30 days. A daily limit of 0.05 GB keeps it, together with the gateway's logs, inside the 5 GB a month Azure gives free |

**No app is made here.** An app's container, its sign-in and its data stay in its own repo, under `infra/`. It needs one
value from here:

```shell
make deploy WHAT=app-hosting
terraform -chdir=app-hosting output -raw environment_id
```

**What is shared, and what is not.** Apps here share the environment and its logs. Each app has its own sign-in
registration, identity and data. Apps in one environment can reach each other, so put only apps you trust in it.

**Why not the gateway's environment?** That one is express: it wakes faster, but has no built-in sign-in.

**What it costs:** nothing by itself. An app here is billed per second while it runs, after a free amount each month that
all container apps in the subscription share.

**Destroying it.** `make destroy WHAT=all` leaves this folder alone. To remove it, first remove the apps in it, then
`make destroy WHAT=app-hosting`. A new one gives every app a new web address, and each app's own Terraform must be run
again so that its sign-in knows the new address.

The environment is deployed and hosts a web app with built-in sign-in. Tests in this folder run offline. For a custom hostname, follow [Connect a Cloudflare subdomain to an Azure app](../app-domains/README.md).
