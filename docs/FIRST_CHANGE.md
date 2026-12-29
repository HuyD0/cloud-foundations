# Give a practice website a new address

What does it mean to connect an app to a domain? Imagine a course is already online.
You want learners to type `learn.example.com`. The system needs a record showing where
the app lives and proof that you control the name. Only then should it connect the address.

You can try this with a simulation. Terraform is the tool that compares a written description
with running infrastructure. Its **plan** describes a proposed change. Here the tests supply
invented answers for Azure and DNS, the directory of internet names.

## Run one check

Use Git, Make, Bash and Terraform 1.17 or newer. Start at the repository root. The first run
may download Terraform providers, the programs that know how to talk to each service.
You need no account or private settings for this check.

```sh
make check WHAT=app-domains
```

Look for `dns_instructions_do_not_create_a_binding` and a summary with zero failures.
[The check script](../tools/check-terraform.sh) tests a copy of the files without the real
state connection or ignored settings. It never edits DNS or deploys an app.

## Follow the example

1. Open [the test cases](../app-domains/tests/sites.tftest.hcl). The first case supplies
   `learn.example.com`. The simulated app lives at `course.example.com`.
2. In [the domain configuration](../app-domains/main.tf), follow `sites` to `dns_records`.
   With `bind` omitted, its default is false. The output describes a CNAME that points the
   short address at the app and a TXT record named `asuid.learn.example.com` for ownership.
3. No binding, certificate or HTTPS action should be created yet. The next case exercises
   a verified name. Cases with `expect_failures` pass only when Terraform refuses a bad setup.

## Try one reversible edit

In the first test case only, change the input hostname to `class.example.com`. Leave the two
expected record names alone and run the command again. The assertion should fail because
the expected names still contain `learn`. Change both expected names to match `class`,
including the `asuid.` prefix on the TXT record. Keep the simulated destination unchanged.
Run the check again, then undo just those three edits and confirm the original test passes.
Review your work with `git diff -- app-domains/tests/sites.tftest.hcl`.

## If the check stops

- **No tests start** — check `terraform version` and whether the first installation can reach
  the provider registry or a configured mirror. Keep the dependency lock file intact.
- **A record differs** — compare the input, expected name and simulated destination in that
  order. Keep the checks for proof of ownership and sign-in in place.
- **The test passes but the real address fails** — the test never consulted live DNS. Follow
  the [domain guide](../app-domains/README.md) to compare the published records, certificate
  and sign-in return address. Involve the domain owner before any live change. Record the
  failing step and time privately. Omit credentials, state and full authentication URLs.

Continue with the [guided tour](LEARN.md), [glossary](GLOSSARY.md) and
[maintenance guide](MAINTAINING.md). Real plans require access. A deployment needs separate
approval and can incur costs.
