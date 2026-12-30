# Prepare the shared website on a Mac

This optional profile keeps the existing public homepage links and app approvals while
moving the course server behind its own sign-in proxy. The normal Alpha and Beta do not
select it. Keep the original host, login, domain verification, storage and recovery route
until separate approval. A healthy test site alone never makes it safe to change DNS.

Testing on a phone? [Choose the right site](../README.md#which-site-should-i-open).
The phone preview uses test profiles. Keep it separate from the protected staging
copy used to verify real accounts and saved work.

## Check the settings offline

Use the repository root with Python 3.11 or later, kubectl with Kustomize, and uv with
the pinned test packages cached. Kustomize assembles the proposed Kubernetes files
without connecting to a cluster. Start with these fictional addresses.

```sh
printf '%s\n' '{"hostname":"course.example.invalid","home":"example.invalid"}' |
  python3 -IB local/course/home/settings.py
kubectl kustomize local/course/home/workload
kubectl kustomize local/course/home/proxy
uv run --offline -q --script tests/course-beta-test.py
```

The first command prints a small immutable ConfigMap named `course-home`. It supplies
one HTTPS origin for both the app and the login service. The course must be one label below
the exact parent. A wildcard, port, path or unrelated parent stops the command. Use private
settings outside Git for a real installation. The outputs above are for review only.
Do not apply the rendered example or put real settings in a pull request.

## Follow one learner

1. A homepage sign-in link lands at the existing course sign-in path.
   [The fixed routes](proxy/home-routes.conf) open OAuth2 Proxy's account chooser.
   Login always returns through the app list. The links do not select a provider directly
   in this profile. Check each intended provider on the account chooser.
2. Keep the same Entra directory. The [private login](../beta/proxy/login.yaml) verifies
   the token and checks the approved account IDs. Its `oid` claim identifies the same
   person across app registrations. The isolated service supplies that ID to the app.
   [The gateway](../beta/proxy/upstream.conf) strips browser identity headers. The course
   needs its new `drill.server.identity:entra_proxy` provider. Never expose its raw port.
3. The app's own approval records decide who gets lessons. An approved learner should
   see previous progress. A signed-in visitor without approval must be able to request
   access without reading lessons. A removed account stays blocked. The current owner-only
   login cannot admit other learners. Keep the login list separate from the admin list.
   Adding an administrator to admit a learner would give that person control of the site.
4. Signing out clears the proxy cookie and returns to the configured homepage.
   The provider may remember its own login. Switching accounts starts a fresh chooser.
   The [proxy endpoints](https://oauth2-proxy.github.io/oauth2-proxy/features/endpoints/)
   and [API route options](https://oauth2-proxy.github.io/oauth2-proxy/configuration/overview/)
   describe this distinction. A signed-out app list gets a 401 with a fixed allowed origin.

## Before any switch

* Follow [the web release procedure](../RELEASES.md). Test the exact main Alpha image
  and obtain approval before promoting it. Include the reviewed private app bundle so
  the shopping list and game work as well as the course. Keep preview test roles out.
  Use the [read-only image check](../RELEASES.md#first-use) on Alpha and Beta
  before selecting the shared paths. Turn automatic pruning off for both shared
  applications. The ordinary course template enables it for the workload.
* After review, use the matching pinned infrastructure revision for the existing course
  and login Argo applications. Their candidate paths are `local/course/home/workload`
  and `local/course/home/proxy`. Supply the privately rendered ConfigMap first and
  preserve the exact image override. Review the difference before sync. The profile
  inherits the retained disk, database settings, restricted network and login rules.
  It creates no database, tunnel or public record. A change to the configuration requires
  checking the running pods again. Check both paths after any later bootstrap.
* The release controller defaults to the original Beta paths. Keep the private
  [shared-site release setting](../RELEASES.md#shared-website-releases) and the two
  Argo paths together. Confirm the login, workload and database all report the same
  infrastructure revision. Leave the existing database manifest and disk intact.
* Keep the owner-only rehearsal separate. Before adding approved learners, review the
  sign-in list, including the request path for new applicants. Never turn off the login
  checks. An approved staging host needs its own reviewed callback, certificate and
  matching isolated route. Check approved, waiting, removed and anonymous visits,
  identity isolation, account switch, expiry, logout and each app. Confirm owner access
  again before proceeding. Test the tunnel from outside the network.
* Follow `docs/WEBSITE_MOVE.md` in the application checkout. The reporting copy omits
  cached records. The count-only rehearsal rolls back. The optional account check
  retains the rows in the temporary database only long enough to test a restart.
  Both remove the disposable database. Neither populates Beta.
  Get approval before reading personal data or incurring storage charges. No paid model
  is needed. Take a separate verified backup. Schedule a write pause, allow existing
  requests to finish, copy into a fresh destination and compare everything again.
  Keep only one live writer. Restore and restart tests must preserve progress and approvals.
* Review the public address and its Azure checks in [app-domains](../../../app-domains/README.md).
  Record the original target privately. Get explicit approval for routing and, later,
  a separate narrowly scoped removal plan. Keep the public homepage, slide sites and
  unrelated tunnels out of any course change. The AI gateway has its [own procedure](../../gateway/README.md).

## Support and recovery

A missing app list calls for a check of the exact homepage origin, login redirect, private
bundle and cookie. For a repeated login, check the allowed ID and the pinned course image.
If someone appears new, compare their stable directory ID and stored owner key privately.
Stop if either changed. A second empty account is not a recovery strategy.

Before switching, rollback means retaining the current public route and reverting only the
reviewed overlay paths and pins. After switching, keep writes paused until smoke checks pass.
If new data was saved on the Mac, pause writes again and reconcile it before returning to the
old target. Keep both backups. Never delete a claim or run a stack-wide destroy to roll back.
A power, disk or Internet outage on the Mac can interrupt the site. Practice restoring away
from the original disk before retiring the cloud host.
