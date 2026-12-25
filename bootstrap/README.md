# Bootstrap

The part that stays up when everything else is destroyed. Run it once, by hand:

```shell
./stack.sh bootstrap      # from the top folder
```

| File | What it makes |
|---|---|
| `main.tf` | State storage, `sttfstatesharedcf01`: sign-in only (no keys), old versions kept |
| `pipelines.tf` | An identity for each pipeline, `gateway` and `foundations`, and exactly what each may do |
| `admins.tf` | The group `sg-platform-dev-admins`: you, the `foundations` pipeline, and anyone in `admins` |
| `github.tf` | The GitHub environments that wait for your approval, the IDs they need, the rules on `main`, and which actions may run |

It uses your own `az` and `gh` logins, and needs the most rights of any folder: Owner of the subscription,
Global Administrator in Entra ID, Databricks account admin, and admin of the GitHub repo. That is why no
pipeline runs it.

**How a job proves who it is.** GitHub signs a token that says "this is repo X, in environment Y". Azure and
Databricks each hold a rule that accepts exactly that sentence. GitHub gives out the token only after the
environment's own rules are met: the job comes from `main`, and you approved it.

If you create a new kind of role assignment in a folder, add the role to `assignable_roles` in
`pipelines.tf` and run this again. Otherwise the `deploy` workflow is refused.

**Check once, in the Databricks account console:** Security > Identity provider setup must have automatic identity
management on. That is how Databricks learns who is in the admins group. It can take 40 minutes to notice
a new member, so wait that long after the first `bootstrap` before the first `./stack.sh up` or `deploy`.
If `databricks/` still fails with a permission error, run it again a few minutes later.

The first run keeps its state in a local file, because the storage does not exist yet, and then
moves it to Azure. If that is interrupted, run the same command again.

## Renaming the repo

GitHub puts the repo's name in its token. After a rename, change `github_repo` in
`settings.json` and run `./stack.sh bootstrap`, or the pipeline cannot sign in.

## Removing it too

Only after `./stack.sh down`. It deletes every state file, so anything still running would have
to be cleaned up by hand.

1. Delete the `prevent_destroy` block in `main.tf`.
2. Move the state back to a local file:
   ```shell
   cd bootstrap
   printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf
   terraform init -migrate-state
   terraform destroy
   rm -f backend_override.tf terraform.tfstate*
   ```
