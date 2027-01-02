# Working from the cloud

You can change and check this repo, and approve deployments, from a browser or phone with your Mac off. A temporary Linux machine
holds the code while you work. The apps and services on your Mac stay there: this moves the work, not what is running.

## Set up once, in Claude

1. Open [claude.ai/code](https://claude.ai/code) and connect GitHub, if you have not. Give it this repository.
2. Open the settings of your cloud environment. Keep network access on **Limited** with package managers allowed.
3. Under **Allowed domains** add `registry.terraform.io`. Terraform finds its plugins there, and it is not on the
   standard list. Without it only the infrastructure checks fail.
4. Leave the setup script and environment variables empty. Never put a password or key there: no check needs one.

Then start a session on this repository. [`.claude/settings.json`](../.claude/settings.json) runs
[`tools/cloud-setup.sh`](../tools/cloud-setup.sh), which installs the missing tools at the versions GitHub uses. It
should end with "Cloud machine ready" and say whether the plugin address is reachable. On your Mac it does nothing.

**Not tried yet.** The same script works on a Codex machine, but no Claude session has run it. Try one while your Mac is
near, before you rely on it.

There is no separate charge for the machine. A session counts toward your Claude plan's usage, like any other.

## Set up once, in Codex

1. In the ChatGPT desktop app, open **Settings**, then **Codex Cloud**. Edit the environment for this repository, or
   create one.
2. Leave unrestricted internet access off. Allow package manager domains. If the setup says the plugin registry is
   blocked, add `registry.terraform.io` to the additional domains.
3. Turn on **SSH access**, and save.
4. Start a task in that environment. In its summary panel select **SSH connection**, name the profile
   `foundations-cloud` and create it. The app adds it to your SSH settings.
5. Connect, and install the tools once:

```shell
ssh foundations-cloud
bash tools/cloud-setup.sh     # in this repository's folder, under /workspace
```

Open a new connection afterwards, so that it finds the new tools. To have every new task do this by itself, run that
same line in the environment's install script.

### Claude Code on the Codex machine

1. Under **Additional allowed domains** add `api.anthropic.com`, `claude.ai` and `platform.claude.com`. Only machines
   made after that can reach them.
2. Add this to the install script. It names one version, so that every machine gets the same one:

```shell
export PATH="$PATH:/opt/codex/runtimes/codex-primary-runtime/dependencies/node/bin"
npm install --global --prefix "$HOME/.local" --no-fund --no-audit @anthropic-ai/claude-code@2.1.358
```

3. Connect over SSH, run `claude` in the project's folder and sign in yourself. Every new machine asks again. The
   sign-in stays on that machine, where Codex could read it, so sign out with `/logout` when you finish.

The install is tested. Signing in and asking Claude something there is not.

### More than one repository

An environment can hold several. Codex offers only those its GitHub connection may see, so a new private repository has
to be added on GitHub first, in the settings of the Codex app there. Then choose **Manage** beside **Repositories**.

A profile belongs to one task's machine. Codex keeps a task's files for up to seven days after you last used the task,
so later you can need a new task and profile. Cloud tasks use your ChatGPT plan's allowance. OpenAI's
[guide](https://learn.chatgpt.com/docs/environments/cloud-environments) does not say whether an open SSH connection
uses more.

## From a change to live

1. Ask for the change. The session runs `make check WHAT=<folder>`.
2. Create the pull request with the button in the session. GitHub runs the checks again.
3. Merge it on GitHub. If you run a merge check of your own on the Mac, merging waits for the Mac.
4. For Azure, Databricks and the gateway's code, approve the job that starts
   ([which ones](../README.md#deploying-from-github)). GitHub signs in by itself, so no key is ever on the cloud machine.

To go back, revert the pull request on GitHub, merge that, and approve the job again. If that
removes or replaces something in Azure or Databricks, start `infrastructure` by hand instead, with **Allow deleting and
replacing things** ticked. Until then it stays, and can keep costing money. `make rollback` needs the Mac.

## What still needs your Mac

| What | Why | From the cloud |
|---|---|---|
| The website, Family Hub and gateway running on the Mac, and every `local-`, `course-`, `family-`, `database-` and `gateway-` command | They run there, with their data | Change and check the code. Install it at the Mac |
| `make query`, `make sync` | The copy of the traces is on the Mac | Nothing |
| `make plan`, `make rollback`, `make logs`, `make settings-save` and `make settings-restore` | They sign in as you | After a merge, `infrastructure` on GitHub asks once before it looks and again before it changes anything. A change that is not merged can only be planned at the Mac. For logs, use the Azure portal |
| `bootstrap/`, `ai-gateway-foundation/`, `app-hosting/`, `gcp/`, and the folders deployed by name | They need your own, wider rights | Change and check the code |
| iPhone builds and the alpha apps | They need Xcode | Nothing here |
| Private issue findings | They are kept out of this public repo | The session lists new ones in its last message. Ask for them to be saved when you are at the Mac |

Your personal instructions and skills on the Mac do not reach a cloud session. It follows [`AGENTS.md`](../AGENTS.md)
and the skills in this repository.

## When something goes wrong

| You see | Do this |
|---|---|
| "Terraform plugin registry: BLOCKED" | Add `registry.terraform.io` to the allowed domains, then start a new session |
| "Cloud machine NOT ready", or neither line | Ask the session to run `bash tools/cloud-setup.sh` and show the error. Running it again is safe. Its downloads come from `releases.hashicorp.com`, `github.com` and `release-assets.githubusercontent.com`, so the network settings must allow all three. Threads in a Claude project do not run it by themselves |
| A checksum does not match | Stop. The download is not the file we chose. Do not change the checksum to get past it |
| SSH to Codex closes at once, or the tunnel says 503 | The machine could not be reached, most likely because it is asleep or expired. Open its task in the app and send a message, then try again. If it still fails, set up SSH again from a new task |
| `gh pr` fails with 403 | Claude's connection to GitHub does not allow it. Use the button, or `gh api` |

The machine is temporary. Work that is not pushed to a branch can be lost.
