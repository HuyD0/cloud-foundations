# Working in this repo

For a fresh Codex Cloud checkout, run `python3 -IB .ci/review.py` at the root
before changing CI. Use Python 3.9 or later, GNU Make and Bash. No provider
credentials, deployment, Docker or network are needed for this routing check.
See [Checks](README.md#checks) for the independent required checks.

For people and for coding agents. [README.md](README.md) has the layout, and `make help` lists the commands. The gateway's code has [its own rules](services/ai-gateway/AGENTS.md) as well.

- **Do not create cost without asking.** Read [docs/COSTS.md](docs/COSTS.md) before running anything on Databricks, Azure, Google or a model. To look at AI traces, use `make query`, which is free.
- **Nothing is deployed, changed or destroyed without the owner's yes.** `make check` and `make plan` are fine. Say what a change would create and what it would cost each month, then wait.
- **New infrastructure sleeps when idle.** Containers go down to zero copies, warehouses are the smallest size and stop after 5 minutes, and logs have a daily limit. If something would cost money while nobody uses it, say so first.
- **This repo is public.** No names, e-mail addresses, IDs or keys.
- **Log issues.** Use the [issue-logger skill](.agents/skills/issue-logger/SKILL.md) on every request. Search past issues before changing anything (`python3 scripts/issues.py --find TERM`), save every problem the owner reports or you notice with `--add`, and tell the owner each one in plain words. For code, data, infrastructure or AI calls, answer its technical questions for the owner (growth, cost, access, data loss, failure), who is not a coder. A plain question with no problem needs no entry. New findings stay private on this computer because the repo is public. Security findings always do: never put them in a file here, a commit or a pull request.
- **Course web releases** use the [Mac controller](local/course/RELEASES.md). Keep CI isolated from the persistent cluster. Promote the exact verified main Alpha image only after explicit owner approval for web Beta. Never rebuild for promotion or use a merge as permission.
- **Finish with `make check`.**

## Keep the guides current

For every addition, fix, change or removal, read the [documentation skill](.agents/skills/maintain-docs/SKILL.md)
before editing. Follow the affected example from the README, check the callers and update the
beginner, reference and support instructions in the same change. Verify the steps or report what
remains untested. If the guides still match, say why. Keep review-only requests read-only.
