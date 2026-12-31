# Prepare the shared website on a Mac

For a website offering signed-in lessons by default, use the [Beta Tables procedure](../../../course-beta-tables/README.md). The PostgreSQL example below assumes approval is required and cannot infer a lesson-only decision from a missing state.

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
   see previous progress. In the approval-only profile a visitor must be able to request
   access without reading lessons. The Tables profile preserves the website’s
   lesson-only default for known visitors with no prior decision or removal. A removed account stays blocked. The standard owner-only
   login cannot admit other learners. Keep the login list separate from the admin list.
   Adding an administrator to admit a learner would give that person control of the site.
4. Signing out clears the proxy cookie and returns to the configured homepage.
   The provider may remember its own login. Switching accounts starts a fresh chooser.
   The [proxy endpoints](https://oauth2-proxy.github.io/oauth2-proxy/features/endpoints/)
   and [API route options](https://oauth2-proxy.github.io/oauth2-proxy/configuration/overview/)
   describe this distinction. A signed-out app list gets a 401 with a fixed allowed origin.

## Preserve both administrators and existing learners

Only the shared profile uses this procedure. Standard Beta and Alpha keep their own
settings. The shared site has two decisions to make. The proxy checks who can sign
in. The course checks what that person can do. A learner may open their saved lesson
without gaining the power to approve another person.

| Account when the copy is taken | Sign in | Lessons | Manage people |
|---|---|---|---|
| Either named administrator | Yes | Yes | Yes |
| Approved learner | Yes | Yes, under the same directory ID | No |
| Explicitly waiting for approval | Yes | Only after approval | No |
| Known visitor without a decision or prior removal | Yes | Only on the lesson-default profile | No |
| Removed or unlisted account | No | No | No |

This is a migration of existing accounts. A new visitor who has never signed in
cannot request access through this list. Resolve new registrations separately before
replacing a site that accepts them. A later removal in the app still blocks lessons,
but a signed-in user may have other apps. Review the proxy list as well when revoking
site access. Never grant admin rights to add someone to the sign-in list.

### Prepare privately

Use Python 3.11 or newer from the infrastructure repository. Store inputs outside Git
in a private folder on the Mac (mode 700, files 600). Keep them away from Actions,
Terraform state, logs and Drive. The existing Beta settings stay in their protected
location. Set `BETA` to that file if it lives in a different checkout.

The private `policy.json` contains exactly three fields. Copy `directory` from the
source app's `sign_in.tenant_id`, `hostname` from `custom_hostname` and `admins` from
the two explicitly reviewed source administrator object IDs. Match the source settings
again before the move. The original Beta owner must be one of the two. Stop if
group-based admins, a different directory or another access policy are in use.
An email, display name or saved course record cannot add an administrator.

```sh
umask 077
ACCESS="$HOME/Library/Application Support/foundations-course-access"
BETA="local/course/beta/private.json"
python3 -IB local/course/home/access.py --beta "$BETA" --policy "$ACCESS/policy.json"
```

This first check reads local files only. It should confirm the two administrators
and say that the learners still need comparison. It cannot prove who is in a live
directory. The private policy is a reviewed input. Keep an independent copy under
the same access controls as the source configuration.

### Compare two independent copies

Only after a separately approved transfer, use the verified source copy and the
independently restored destination, with writes paused. Follow the app's migration
guide for the full data comparison. Both isolated PostgreSQL databases must already
contain the course in the `drill` schema with the default app owner. The application
rehearsal's temporary schema and the reporting copy are unsuitable as direct inputs.
The example uses two operator-selected local Docker containers with the database
named `course`. Check their identities first. Never point these commands at Azure,
the active cluster or a real learner database without approval.

```sh
# SOURCE_COPY and RESTORED_COPY identify separate, verified local containers.
(
  set -eu
  umask 077
  test "${SOURCE_COPY:?}" != "${RESTORED_COPY:?}"
  run=$(mktemp -d "$ACCESS/check.XXXXXXXX")
  docker exec -i "$SOURCE_COPY" psql -XqAt -v ON_ERROR_STOP=1 -U postgres -d course -f - \
    < local/course/home/people.sql > "$run/source.json"
  docker exec -i "$RESTORED_COPY" psql -XqAt -v ON_ERROR_STOP=1 -U postgres -d course -f - \
    < local/course/home/people.sql > "$run/restored.json"
  python3 -IB local/course/home/access.py --beta "$BETA" --policy "$ACCESS/policy.json" \
    --source "$run/source.json" --restored "$run/restored.json" --write "$run/access.json"
)
```

[The read-only query](people.sql) extracts each People path, directory ID and
decision. On this PostgreSQL profile a first visit without a decision means waiting. [The comparison](access.py)
checks each path against the app's short ID and compares the full IDs and states in
both directions, regardless of order. An empty list, a duplicate, more than 10,000
rows, an unexpected state, a removed admin or a mismatch stops preparation.
Investigate the source or repeat the restore. Never repair this by discarding rows.
Two equal files alone cannot prove that the right databases were selected.

Without `--write`, comparison prints counts only. With it, the command creates one
new private file and refuses to overwrite an old result. It never applies it.
Treat this file as sensitive. Before a separately approved rollout, create the
immutable `course-home-access` Secret from that reviewed file in the local Beta
namespace only. Use `kubectl create` in the verified local context. Avoid logging
the manifest. The proxy mounts only the allowed IDs. The course reads only the
administrator field and keeps its original database credential. Without the Secret
the shared pods cannot start. Leave the existing owner-only Secrets intact.

Keep the site private during the change. Test both admins and an ordinary learner
against the restored database. Check waiting, removed and unlisted accounts too.
For a later roster revision, compare new copies and use a fresh versioned Secret
name in both reviewed overlays before rolling them together. Preserve the old
selection for rollback. Do not overwrite a live list or delete a mounted Secret.
Return to the standard pair of paths to recover the owner-only rehearsal.

## Before any switch

* Follow [the web release procedure](../RELEASES.md). Test the exact main Alpha image
  and obtain approval before promoting it. Include the reviewed private app bundle so
  the shopping list and game work as well as the course. Keep preview test roles out.
  Use the [read-only image check](../RELEASES.md#first-use) on Alpha and Beta
  before selecting the shared paths. Turn automatic pruning off for both shared
  applications. The ordinary course template enables it for the workload.
* After review, use the matching pinned infrastructure revision for the existing course
  and login Argo applications. Their candidate paths are `local/course/home/workload`
  and `local/course/home/proxy`. Supply the private homepage ConfigMap and reviewed
  access Secret first and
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
