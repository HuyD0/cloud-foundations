---
name: issue-logger
description: Use on every request in this project. Search past issues before a change, save every problem anyone reports or notices, check the technical risks the owner cannot see, trace fixes, and tell the owner in plain words. Also for bug reports, reviews, retests, and questions about recurring problems or which AI tool did better.
---

# Issue logger

One Markdown log per project, `docs/ISSUES.md`. A new finding is saved first in a private folder on
this computer, so parallel sessions cannot lose or overwrite it. It joins the log later.
Run the commands from the repository root. `python3 scripts/issues.py --help` lists the rest.

## On every request

1. **Before changing anything**, search open and closed issues by feature, symptom and file:
   `python3 scripts/issues.py --find TERM`. Turn matching checks into acceptance criteria.
2. **During the work**, save each finding when you see it. Include what the owner reports, what they
   correct, failed checks, review comments and problems you fix at once. One sighting is enough.
3. **Before finishing**, tell the owner every new finding in plain words: its ID, what could happen,
   what is still uncertain, and any decision they need to make.

A plain question that turns up no problem needs no entry and no remark. Never invent a finding to
have one. When asked only to read or review, still save findings with `--add`, but change no file in
the repository.
Saving a finding does not authorise a fix, a paid run or an upload.

## Look for what the owner cannot see

The owner is not a coder and cannot be expected to ask these. For any change to code, data,
infrastructure or an AI call, answer the ones that apply. Skip them for wording and small visual edits.

- **Growth.** What slows down or breaks with 100 times the users, data or requests? Look for work
  repeated per item, unlimited lists, missing indexes and one-at-a-time limits.
- **Cost.** What does it cost idle, and busy? Can a loop, a retry or a stranger run the bill up?
- **Access.** Who can reach it, and what stops the wrong person? Where are keys kept?
- **Data.** Can saved work be lost, doubled or half-written? Has getting it back been tried?
- **Failure.** What happens when it is slow, offline, tapped twice, or a service it needs is down?
- **Noticing.** If it broke tonight, who would find out, and how?
- **Change.** Is it still simple to change or undo? Does it lean on something close to being retired?

Back each concern with a measurement, a test or the exact line, not a feeling. Save it as a finding
and tell the owner four things: what could happen, when it would matter, the cheapest way to check,
and your advice to fix it **now**, **later** (name the trigger, such as "over 1,000 users") or
**never**. Most things in a proof of concept are "later". Access, lost data and runaway cost are "now".
Say so plainly when a question needs a human expert.

## Save a finding

```bash
python3 scripts/issues.py --add "Short screens hide the payment button" \
  --severity Medium --feature checkout --mode layout --source Owner --build 1a2b3c4 \
  --closing-check "On a short phone with the keyboard open, the button can be reached" \
  --text "Opened the cart with the keyboard up. Expected the button, saw only the total." \
  --made-by codex/gpt-6 --task feature
```

- **Severity.** Blocker stops a core task or risks data. High seriously disrupts or misleads.
  Medium adds friction. Low is a smaller inconsistency.
- **Failure type** (`--mode`). layout, accessibility, feedback, navigation, content, state, logic, privacy,
  performance, reliability, security or cost. Growth problems are performance.
- **Source.** `Owner`, `Claude`, `Codex`, `Gemini` or the check's name. Never a person's name.
- **Made by** and **task.** The tool and model that made the work with the problem, when the commit or
  session shows it. Leave it out when unknown. Owner corrections count too. These notes show over
  time which tool suits which job, so never guess.

The same problem seen again belongs to its first ID. Use `--event ID --kind KIND`:

| Kind | When |
|---|---|
| `report` | someone sees it again |
| `confirm` | it is proven on a known build |
| `fix` | a change should have fixed it. Name the test |
| `verify` | someone other than the fixer repeated the original check. Start the text with `PASS ` |
| `reopen` | a verified problem is proven back on a newer build, after a new `report` |
| `refute` | evidence shows it was not a problem |
| `note` | ideas, disagreement, partial results, decisions |

Failing to reproduce something under other conditions is a `note`, not a `refute`.

## Keep private things private

Never write a password, key or token anywhere, even privately. In a **public repository** a new
finding stays private unless you add `--public`. Do that only when any stranger may read it. There,
security and privacy findings always stay on this computer: never repeat them in commits, pull requests
or public issues. Do not paste lines marked `private` anywhere others can read. `--share ID` moves a
private finding to the queue once it is judged safe, and prints what others will read. A finding
saved with `--private` never moves. In a private repository, security findings do join the log.

If saving is refused, or the computer is temporary, as in a cloud session, put the finding in your
final message and say it has not been saved.

## Add findings to the log

Do not edit `docs/ISSUES.md` in a feature branch. When the owner asks, or about ten are waiting,
start a branch from current `main` and run `python3 scripts/issues.py --collect`, then `--check`.
Inspect the diff and open a small pull request holding only the log. Findings stay saved until `main`
has them, so an abandoned branch loses nothing. Never delete history. If two IDs turn out to be one
problem, say so with a `note` on both.

On that same branch, add one line under **Reviews** for each build reviewed since the last one:
`- YYYY-MM-DD | build | what was checked, by which tool, and gaps`, including when nothing was found.

A line that says **Needs attention** is a saved event that no longer fits, for example a second fix for
something already fixed. Save its evidence again as a `note`, then move the file to the `merged` folder.

## Report for the owner

`python3 scripts/issues.py` shows what is open. `--since YYYY-MM-DD` shows all activity, `--trends`
compares builds, and `--quality` counts findings by the tool that made the work. Counts are clues.
They cannot rank tools, because harder work attracts more problems. Compare tools on the same task.
A symptom that keeps returning needs a test, not another fix.
