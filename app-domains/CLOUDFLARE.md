# Maintain a Cloudflare domain

Use this with the [Azure connection guide](README.md). Cloudflare is the registrar and publishes the DNS records. This project checks the answers and manages the Azure side. These account settings are managed in the dashboard. Running Terraform does not turn them on or off.

## Settings chosen for this setup

Use this list when checking the dashboard or setting up another domain. These options are available on the Free plan. Domain registration and renewal are separate charges.

| Setting | Choice | Why keep it? |
| --- | --- | --- |
| WHOIS privacy and transfer lock | Both on | Limit exposure of contact details and help prevent an unwanted transfer. |
| DNSSEC | Enabled with Cloudflare Registrar | Let resolvers check signed DNS answers. Confirm the parent DS record after activation. |
| Certificate Transparency Monitoring | Active with one account email recipient | Get an email when a new public certificate is detected and investigate unexpected ones. |
| Always Use HTTPS | On | Redirect HTTP to HTTPS for proxied sites. |
| Minimum TLS Version | TLS 1.2, with TLS 1.3 enabled | Refuse older protocols for proxied sites while supporting modern browsers. |
| Proxy for the Azure app | DNS only | Keep the direct CNAME that Azure's certificate renewal requires. |

Always Use HTTPS and the minimum TLS version apply only to proxied sites. The Azure app uses its own HTTPS settings and certificate. See [why certificates are needed and when to use Key Vault](README.md#why-does-a-website-need-a-certificate).

## What matters for a direct Azure connection

The registered domain has a **Free** Cloudflare zone. The registration itself renews separately. In **Domains → Registrations**, select the name. Check **Overview** for Active, the renewal amount, auto-renew and the next charge date. In **Settings**, keep **WHOIS privacy** enabled and the domain locked against transfers unless you are deliberately moving it. Review the contact address and renewal payment method before the charge date. An automatic renewal can run before the expiry date.

Select the domain and open **DNS → Records**. The host for each Azure app should have a **DNS only** CNAME to the generated app address and a TXT record for ownership. Do not enable proxying for this host. Azure needs to see the direct CNAME to issue and renew its certificate.

**Why the distinction matters.** Cloudflare answers the question “Where is this site?” The browser then connects directly to Azure. Azure presents the certificate, enforces HTTPS and starts Microsoft sign-in. Cloudflare's cache, web firewall and rules for proxied traffic do not see these requests. An active Cloudflare edge certificate alone does not secure a DNS-only app. Check the certificate in Azure.

## Two protections that work even with DNS only

### DNSSEC

DNSSEC lets a validating DNS resolver detect forged answers about the domain. A forged answer could send a visitor to the wrong server. DNSSEC does not hide records, grant access to the site or replace HTTPS.

In **Domains → Registrations → the domain → Settings**, find **DNSSEC**. When the registrar and DNS host are both Cloudflare, the single-provider option handles the parent registry automatically. Leave multi-signer and multi-provider DNS off unless a second DNS provider is actually involved.

If switching it on, wait for the dashboard to confirm activation. Check that a validating resolver returns the expected answer and the `ad` flag. Use a real name you control in place of the example.

```sh
dig @1.1.1.1 example.com DS +short
dig @1.1.1.1 example.com SOA +dnssec
dig @1.1.1.1 learn.example.com CNAME +dnssec
```

The DS record links the registration to the zone's signing key. If switching DNS providers, coordinate the signing keys and parent DS record **before** changing nameservers. A stale DS can prevent validating resolvers from returning any addresses. Follow the registrar's migration process.

### Certificate Transparency Monitoring

In **SSL/TLS → Edge Certificates**, find **Certificate Transparency Monitoring**. Alerts go to the email addresses configured there. Review the recipient and complete verification if prompted. This is an early warning about new public certificates. It cannot block issuance or renew a certificate.

A message after Azure issues or renews a certificate can be expected. For an unfamiliar certificate, open Azure and Cloudflare directly. Compare the hostname, issue date and issuer. If you cannot account for it, check who has access and contact the issuing certificate authority. Cloudflare can suppress alerts for certificates it issues itself.

## Future websites routed through Cloudflare

Only change these settings after checking the effect on every proxied site in the zone.

- **Always Use HTTPS** redirects ordinary HTTP requests to HTTPS. Check that your origin does not redirect visitors back to HTTP. Browsers already enforce HTTPS for the whole `.app` extension.
- **Minimum TLS Version** sets the oldest encryption protocol visitors can use. A minimum of TLS 1.2 supports modern browsers and excludes older clients. Keep TLS 1.3 available.
- **Origin encryption** is a different setting. When proxying to a public HTTPS server, check its certificate and hostname before using Full (strict). Leave Automatic in place while the only app uses DNS only.
- **Bot challenges and caching** can interfere with app clients and sign-in. Leave them alone until a specific proxied site needs them. Keep account-only pages and personal responses out of shared caches.

## Hosting a service on a Mac

For a web app you want to open in a browser, use a separate hostname. Keep the service listening on localhost, set up an Access policy for the intended users first, and use a Cloudflare Tunnel to connect only that service. Test from a signed-out browser and an unauthorized account. The Mac must stay awake and online. Avoid putting a development AI gateway or a financial service on a public route.

For an existing native app, first check how it proves identity. Tailscale Serve can pass the signed-in user's identity to a service. Cloudflare Access uses a different sign-in mechanism. A DNS change cannot translate those credentials. Verify every client before retiring the old connection. Never embed a shared service secret in a distributed app.

## Receive mail at a domain and sign in to a personal Microsoft account

Suppose you want to sign in as `person@example.com` and keep an existing inbox. [Cloudflare Email Routing](https://developers.cloudflare.com/email-service/get-started/route-emails/) delivers incoming mail to that inbox. [Microsoft account aliases](https://support.microsoft.com/en-us/accounts-billing/manage/change-the-email-address-or-phone-number-for-your-microsoft-account) let you use another address to sign in to the same personal account. You keep its password, passkeys and permissions. The address shown in some apps may still be your primary username.

These steps are optional. Basic forwarding and the personal alias have no extra monthly fee. Renew the domain as usual. Forwarding alone gives you no new mailbox or outbound mail service. Your website, tunnel and Entra tenant can stay as they are. Keep these account settings in their dashboards and personal addresses, verification links and recovery details out of Git and Terraform state.

1. **Check for existing mail.** Look up the domain's MX records and any TXT record starting with `v=spf1`. If mail already goes to another provider, plan the migration first. Replacing MX records can interrupt mail for everyone at the domain.
2. **Verify the inbox.** In Cloudflare, open **Email Service → Email Routing → Destination addresses**. Add the inbox you already control and follow the verification link there.
3. **Enable routing.** Select **Onboard Domain** and review the proposed mail records. MX tells senders where to deliver messages. SPF and DKIM help the receiving mail system check forwarded mail. Let Cloudflare manage those records. Keep the website CNAME and Azure ownership TXT records in place.
4. **Forward one address.** Create an exact rule for `person@example.com` with **Send to an email** and the verified destination. Leave catch-all disabled. Check that the domain shows **Enabled** and the rule shows **Active**.
5. **Add a username.** Sign in to [Manage how you sign in](https://account.live.com/names/manage) with the existing personal account. Choose **Add email** and the option to use an existing address. Enter the new address and verify it in the original inbox. Keep the original username primary. In **Sign-in preferences**, check that both usernames are enabled.
6. **Test end to end.** Match the verification message to a **Forwarded** entry in Cloudflare's activity log and confirm receipt. Sign in from a private window with the new address. Check the expected account and subscription before closing your existing session. If prompted, choose **Personal account**.

**Account security.** [Two-step verification](https://support.microsoft.com/en-gb/accounts-billing/security/how-to-use-two-step-verification-with-your-microsoft-account) applies to the account across its usernames. Keep a passkey or authenticator available. An address that forwards to the same inbox gives you no independent way back in if you lose access to that inbox.

For troubleshooting, check the public records with `dig +short MX example.com` and `dig +short TXT example.com`. Use your own domain. Then check Cloudflare's activity log and the destination's junk folder. Send any additional test from a different inbox to avoid loop filtering.

**Before disabling forwarding or letting the domain expire**, test a separate sign-in and recovery method. Remove the custom address from every account that uses it for sign-in or recovery while you still control it. Keep the original Microsoft address. Only then retire the forwarding rule. A future domain owner could receive mail sent to the old address.

## Further reading

[Cloudflare Registrar and DNSSEC](https://developers.cloudflare.com/registrar/get-started/enable-dnssec/) · [Proxy status](https://developers.cloudflare.com/dns/proxy-status/) · [Certificate alerts](https://developers.cloudflare.com/ssl/edge-certificates/additional-options/certificate-transparency-monitoring/) · [Minimum TLS](https://developers.cloudflare.com/ssl/edge-certificates/additional-options/minimum-tls/) · [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/) · [Protect a web application](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/)
