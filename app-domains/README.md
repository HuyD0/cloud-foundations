# Connect a Cloudflare subdomain to an Azure app

Use this guide for a web app that already runs in [app-hosting](../app-hosting/README.md) and requires Microsoft sign-in.
The example gives the app `learn.example.com` and leaves `example.com` available for a homepage.
One registration covers both names. For registrar privacy, DNSSEC, certificate alerts and future sites, see [Maintain a Cloudflare domain](CLOUDFLARE.md).

## What happens when someone opens the link?

1. **Find the app.** The browser looks up `learn.example.com`. A DNS record called a **CNAME** gives it the app's existing Azure hostname. The visitor still sees the short name.
2. **Check the connection.** Azure recognizes the short name and presents a certificate for it. The browser checks that certificate before it sends any sign-in information.
3. **Sign in.** Azure sends the visitor to Microsoft. Microsoft is allowed to send the visitor back only to an exact address registered for this app. Both the original Azure address and the new one should work.

**Where does the TXT record fit?** Imagine someone asks Azure to attach your address to their app. Anyone can type your address into a form. Azure needs a way to check who can change its DNS.

Azure gives the subscription a verification code. You put that code in a second record at `asuid.learn.example.com`. Azure reads the record and compares it to the expected code. Someone using a different subscription would need to put their own code at that exact name. Reading your code doesn't give them the ability to edit your DNS.

The TXT record is public. It carries the proof. The CNAME tells visitors where to go. Keep both while the name is in use.

## Why does a website need a certificate?

Suppose you open `https://learn.example.com` on public Wi-Fi. DNS helps your browser find a server. Before sending a session cookie or a lesson answer, your browser needs to check that the server can speak for **that exact name**.

The server shows a public certificate. The browser checks that it covers the name, is still valid and was issued by an authority it trusts. The server also proves it holds the matching **private key** without sending the key to the browser. This is part of TLS, the protocol behind HTTPS. TLS encrypts the connection and detects changes to messages in transit.

This explains three common surprises.

- **The Azure address works but the new address shows a warning.** A certificate covering the original Azure name does not automatically cover your own name. A binding tells Azure which certificate to present when the browser asks for the new name.
- **The page uses HTTPS and still asks you to sign in.** The certificate helps the browser identify the server. Microsoft sign-in identifies the visitor. The app decides what that visitor may do.
- **The domain is paid for but the certificate can still expire.** The registrar renews your right to use the name. A certificate authority issues a separate, shorter-lived certificate. Each renewal has its own requirements.

### Should the certificate go in Azure Key Vault?

For this setup, **no**. Look at which service receives the browser's HTTPS connection.

| How the site is reached | Who looks after the certificate and private key? |
| --- | --- |
| Cloudflare **DNS only** points to Azure Container Apps | Azure serves and renews its managed certificate. Keep the direct CNAME, app and validation route available. |
| A future site uses the Cloudflare **proxy** | Cloudflare manages the certificate visitors see with Universal SSL. The connection from Cloudflare to the server has its own security settings. |
| You supply a certificate, for example because your organization requires a specific issuer | You own renewal and access to the private key. Key Vault can hold the certificate and key, limit access and provide new versions to Container Apps through a managed identity. Check the renewal process with your issuer. |

The certificate is meant to be seen. The private key must stay private. With a managed certificate there is no key file to download, copy into a vault or back up in Git. Terraform records the Azure resource reference. Never put private keys or certificate passwords in DNS, repository files or Terraform variables.

To check a live site, open the browser's connection details and inspect the certificate's names and expiry. Compare with **Container Apps → Custom domains** for a DNS-only site or **SSL/TLS → Edge Certificates** for a proxied site. Stop if the browser warns you.

Read more about [Azure managed certificates](https://learn.microsoft.com/azure/container-apps/custom-domains-managed-certificates), [importing your own certificate from Key Vault](https://learn.microsoft.com/azure/container-apps/key-vault-certificates-manage) and [Cloudflare Universal SSL](https://developers.cloudflare.com/ssl/edge-certificates/universal-ssl/).

## Who changes what?

| Change | Where to do it |
| --- | --- |
| Buy the domain, renew it, check the payment method and edit DNS | Cloudflare dashboard |
| Describe the records, check public DNS, attach the hostname and manage HTTPS | This folder in the shared infrastructure repo |
| Accept the new sign-in return address and control who gets in | The app's own Terraform under `infra/app` |

The shared setup reads a few fields from Azure. It needs no Cloudflare API token and has no access to DNS through Terraform. It never buys a domain. The app's identity and sign-in settings have one owner, so deploying the app again keeps the same return addresses.

## Set it up on your Mac

### 1. Choose the address and find the app

In Cloudflare, open **Domains → Registrations**. Check that the domain is active and complete any contact verification requested by the registrar. Look at the renewal price as well as the first-year price.

In Azure, open **Container Apps → your app → Networking → Custom domains**. Check the existing Azure address works and prompts for sign-in in a private window. Use the shared standard environment. Express apps currently do not support this setup.

This folder expects one subdomain per app and the resource naming used by the shared environment. The workload in this example is `course`. It is the part after `ca-` and before the environment and region in the Azure app name. For a domain like `example.co.uk`, use a subdomain such as `learn.example.co.uk`. Never enter the bare registered domain.

### 2. Ask Terraform for the two records

From the shared repo, use the subscription in `settings.json` and sign in with the Azure CLI. You need access to the existing private `tfstate-apps` container, the app and its hosting environment. This folder uses its own state key. The first time, copy `app-domains/terraform.tfvars.example` to `app-domains/terraform.tfvars`. If the file exists, add to its map and preserve every existing entry.

```hcl
sites = {
  course = { hostname = "learn.example.com", bind = false }
}
```

Run `make plan WHAT=app-domains`. Look for `dns_records` in the output. With a new entry set to `false`, Terraform can show what to enter before connecting anything. Stop if the plan would change an existing site. For a deployed site, use `terraform -chdir=app-domains output dns_records` after initialization.

### 3. Add the records in Cloudflare

Open **Domains → your domain → DNS → Records → Add record**. Check that the names are unused. Use automatic TTL. The dashboard adds the zone ending for you. Check the full name in the preview before saving.

| Type | Name in Cloudflare | What to enter |
| --- | --- | --- |
| TXT | `asuid.learn` | The value shown as `txt.content`. This is Azure's verification code. |
| CNAME | `learn` | The value shown as `cname.content`. Use the bare Azure hostname without a scheme or path. Switch **Proxy status** to **DNS only**. |

Add the TXT record first. Leave the CNAME direct so Azure can check it again when renewing the certificate. Keep the original Azure hostname and the domain's homepage, email and nameserver records intact.

On the Mac, replace the examples with your own names and check what the public sees.

```sh
dig +short TXT asuid.learn.example.com
dig +short CNAME learn.example.com
```

Expect the verification code in quotes and the Azure hostname with a final dot. If either differs, wait for cached answers to expire and check the spelling and proxy switch.

### 4. Secure the address in Azure

Change only the new entry to `bind = true`. Run these commands from the shared repo. Review the plan and confirm the deploy only when it matches the intended hostname.

```sh
make check WHAT=app-domains
make plan WHAT=app-domains
make deploy WHAT=app-domains
```

Expect a custom hostname, a managed certificate validated through the CNAME, and a secure binding that selects that certificate for this name. Certificate issuance can take several minutes. Wait for **Secured** in Azure. Run the plan again and expect no further changes. If an apply was interrupted, inspect the plan and Azure before retrying. Avoid creating a duplicate certificate.

If another deployment is working on the app, wait for it to finish. A temporary switch to internal access changes the Azure hostname. Do not point public DNS at an internal address or change the app's access rules to get past a check.

This folder runs only when named on your Mac. Bulk deploys, bulk cleanup and settings backups skip it. Its state is private. The hostname and certificate are protected against accidental replacement.

### 5. Let Microsoft send people back

In the app repo's private `infra/app/terraform.tfvars`, set `custom_hostname = "learn.example.com"` after Azure secures the address. Run that app's documented Terraform plan. Verify that the only sign-in change adds the line below and keeps the callback on the original Azure hostname. Apply the reviewed change using that app's deployment procedure.

```text
https://learn.example.com/.auth/login/aad/callback
```

Open the new address in a private browser window. Expect Microsoft sign-in, followed by a return to the same hostname. Confirm your saved work appears. Test the original address too. A certificate alone never gives someone permission to enter.

## Show one page without a sign-in

This folder refuses an app that leaves any address out of its sign-in. If the app has a welcome page that anyone may see, name
the page and each of its files in full. Wildcards and the front page are refused.

```hcl
course = { hostname = "learn.example.com", bind = true, public_paths = ["/welcome/", "/welcome/logo.webp"] }
```

1. Add the list here first and run `make plan WHAT=app-domains`. Expect no changes.
2. Switch the page on in the app's own Terraform, which decides what Azure really leaves out. Before you confirm, compare the
   `excludedPaths` in its plan with your list.
3. Run `make plan WHAT=app-domains` again. It reads what Azure now leaves out and refuses anything that isn't on your list.

## Recover a missing HTTPS binding

In the Azure portal, check **Custom domains** on the app and **Certificates** on its environment. If the hostname is already present and the managed certificate has succeeded, a missing secure binding can be repaired without buying another certificate. Check that the app is open and the sign-in and DNS checks pass. Run `terraform -chdir=app-domains state list` after initialization. If the HTTPS action was never recorded, the normal plan should propose it.

If the action was recorded but its binding was later lost, review a plan that repeats only that action. Replace `course` with the workload key you used.

```sh
terraform -chdir=app-domains plan -replace='azapi_resource_action.https["course"]'
```

Only proceed when the plan replaces just that action and the hostname and certificate stay intact. Run the same command with `apply` instead of `plan` and review before confirming. The action sends a PATCH for the custom hostname list. It leaves the app's secrets alone. Check the status and both addresses again.

## Maintain it

- **Before the domain renews**, check Cloudflare's registration status, contact email, payment method, automatic renewal setting and renewal price. You pay the registrar for the name. Azure renews its managed certificate separately and at no certificate charge while the app and DNS remain eligible. Normal app traffic and storage still use your Azure plan.
- **When you deploy an app update**, keep the hostname setting and check both callbacks in Microsoft Entra → App registrations → your app → Authentication. New app versions normally keep the same hostname.
- **If the address disappears**, check the domain status, both DNS answers and the Cloudflare proxy setting. Terraform checks the records and reports differences. Correct them in Cloudflare.
- **If the browser warns about HTTPS**, stop. Check the hostname binding and certificate status in Azure. Confirm the CNAME still points directly at the app, the app is running and accessible to the certificate authority, and any restrictive CAA records permit DigiCert. Never bypass the warning.
- **If Microsoft reports AADSTS50011**, compare the exact callback above with the web redirect URIs in Entra. Check the hostname, scheme and path. Keep access restrictions on.
- **Before moving or retiring the app**, test the fallback Azure address. Remove the custom callback through the app's Terraform first. Remove the CNAME while you still control the Azure destination. Keep the verification TXT in place. Review a maintenance plan to detach the certificate, remove the binding and delete the unused certificate in that order. The normal deployment refuses deletion. Never delete an app while a public CNAME still points to its abandoned address. Update the private map and remove obsolete proof only after the old binding is gone.
- **Keep private values off GitHub.** Use example names in documentation. Leave actual hostnames and IDs in ignored settings. Never commit state, saved plans, tokens, credentials or screenshots of the account.

## References

[Azure custom domains and free certificates](https://learn.microsoft.com/azure/container-apps/custom-domains-managed-certificates) · [Microsoft sign-in for Container Apps](https://learn.microsoft.com/azure/container-apps/authentication-entra) · [Cloudflare DNS records](https://developers.cloudflare.com/dns/manage-dns-records/how-to/create-dns-records/) · [Domain renewals](https://developers.cloudflare.com/registrar/account-options/renew-domains/) · [Prevent dangling DNS entries](https://learn.microsoft.com/azure/security/fundamentals/subdomain-takeover)
