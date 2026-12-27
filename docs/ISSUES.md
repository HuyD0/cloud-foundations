# Issue log

## Review first

<!-- review:start -->

**2 active** · 2 medium

- [CF-475C5E](#cf-475c5e) · Medium · Needs check · traces · make query dropped the dollar sign from a question
- [CF-5EFDC1](#cf-5efdc1) · Medium · Retest · alpha-job · Alpha job kept BotLane's Play folder when switching to an older branch

2 issues · 2 reports · 0 regressions

**Status** · Retest 1, Needs check 1

**Active by failure type** · logic 1, state 1

<!-- review:end -->

## How to read this log

See the [issue logger](../.agents/skills/issue-logger/SKILL.md) for the format.
Blocker stops a core task or puts data at risk. High seriously disrupts or misleads.
Medium causes friction. Low is a smaller inconsistency.

## Reviews

## History

### CF-5EFDC1

Medium · alpha-job · state · Alpha job kept BotLane's Play folder when switching to an older branch

**Check** Check a branch with play/, then one without it, and see that play/ is gone

- 2026-12-27 | report | Claude | c352949 | git clean -fd leaves a nested repository in place, so the next branch was scanned with the previous one's files. Four pull requests got a false red mark in a trial run. An alpha build could have used the wrong files too. [task=bug-fix e=36da34]
- 2026-12-27 | confirm | Claude | c352949 | Repeated by hand: the scan of an older branch listed files from play/. [e=28c825]
- 2026-12-27 | fix | Claude | 13baa1a | Cleans nested repositories too. The new test fails with the old command. The four pull requests then passed. [e=4f6181]

### CF-475C5E

Medium · traces · logic · make query dropped the dollar sign from a question

**Check** tests/make-test.sh: a question arrives exactly as typed

- 2026-12-27 | report | independent review | c352949 | A question using a JSON path such as $.name got a wrong answer with no error, because make read the dollar sign as its own. Questions without one were right. Fixed on fix/query-dollar. [made-by=Claude-Code task=infrastructure e=a24dbd]
