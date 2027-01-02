# One small database for the apps on the Mac

**Not installed.** A merge, a check or Argo CD never installs it. It appears only when someone
runs the install command below, after the owner says yes.

It is one PostgreSQL server in its own space on the Mac's cluster. Each app gets its own database
and its own login. It has no address outside the cluster. The first app will be Daily Drill's
web Alpha, which saves in Azure tables today.

| Part | What it does |
|---|---|
| [foundation.yaml](foundation.yaml), [claim.yaml](claim.yaml) | The space, who may knock, and the disk. Created once, never managed by Argo CD |
| [server/](server/server.yaml) | PostgreSQL, and [the door list](server/door-list.conf) of which login may enter which database |
| [control.py](control.py), [pg.py](pg.py) | Install, check, back up |
| [move.py](move.py), [alpha.py](alpha.py) | Copy Daily Drill's records, compare them, and go back |
| [daily-drill/](daily-drill/kustomization.yaml) | Web Alpha, changed only in where it saves |

## Commands

Only `check` and `rehearse` can run without the owner's yes. The rest refuse until you add
`APPROVED=yes`, which means the owner agreed to that one step.

| I want to | Run |
|---|---|
| Practise everything with made-up data | `make database-rehearse COURSE_REPO=… COURSE_REVISION=…` |
| Install the empty server | `make database-install APPROVED=yes` |
| Check it, and the age of its backups | `make database-check` |
| Make a backup now | `make database-backup APPROVED=yes` |
| Back up every night at 03:30, or stop | `make database-timer-on APPROVED=yes`, `make database-timer-off APPROVED=yes` |

`COURSE_REPO` is a Daily Drill checkout. `COURSE_REVISION` is a full commit in it.

## Move Daily Drill's web Alpha

**Every step needs the owner's yes.** Alpha is a proof of concept, and the owner accepts that its
records may be lost. That is why this move does not wait for a copy outside this Mac. It counts for
this site only: any other app needs an encrypted copy off this Mac's own disk, restored once, before
it moves. Alpha also holds names, emails, visits and decisions about who may enter. Those stay
private, and a person who was removed must stay removed.

Before the move: install the server, turn on the nightly backup, and run a Daily Drill
version that has `DRILL_DB_POOL`. Reinstall the web update job from this checkout, so it knows the
shared database, then pause it. [The release guide](../course/RELEASES.md) has both commands. The move teaches the update job where
Alpha saves, so later updates back up the right database.

1. `make database-drill-people COURSE_REPO=… APPROVED=yes` copies who was let in or removed. It
   restores that copy into an empty database with no network, compares it, and prints only how
   many people it holds. **The copy can contain names and emails.** It stays on this Mac in
   `~/Library/Application Support/shared-database/daily-drill-alpha/people/`, readable only by
   this Mac account. Never put it in Git or Google Drive. Reading Azure costs a fraction of a cent.
2. `make database-drill-move COURSE_REPO=… APPROVED=yes` closes Alpha and copies all five
   collections in one go. It first checks that the website saves in the same Azure store as the one
   it reads, and runs the version the release job tested. It compares every value, starts Alpha on the new database, checks that
   it would let in exactly the same people, saves and restarts, then makes a tested backup. It
   refuses when the copy of people is missing, over a day old or out of date. **Alpha stays closed.**
3. Look at it. Then `make database-drill-open COURSE_REPO=… APPROVED=yes` lets people in. It refuses if
   the site, its records, its people, its backup or Azure's copy changed since step 2.

4. Turn the web updates on again with `python3 -IB local/course/install_release.py resume`, also
   after an `undo`. It refuses if the installed update job is not the one in this checkout.

`make database-drill-undo COURSE_REPO=… APPROVED=yes` goes back to Azure. It follows one rule: **the
store that people used last is right, and it is never changed.**

- **Nobody was let in yet:** Azure is right. `undo` only starts Alpha there again.
- **After `open`:** the shared database is right. `undo` closes Alpha, lets nobody write in that
  database, keeps a private copy of Azure's older records, and makes Azure the same: new progress,
  shopping lists, deletions, and every person or connection that was removed. Then it compares all
  of it, starts Alpha there, compares again and lets people in.
- **Someone removed stays removed.** If either store was changed by hand, or a try was cut off after
  it began to write, everyone but the administrators loses access until an administrator lets them
  in again. Their progress is kept.
- **A document too big for Azure** cannot go back. `undo` says how many there are, and after the
  owner agrees it leaves them out. They stay in the shared database's copy.
- **The shared database is lost or unreadable after `open`:** if it is only stopped, start it first.
  Otherwise `undo` can go back to Azure's older copy, with everything saved since the move missing.
  Everyone but the administrators must be let in again here too.

`undo` goes straight through once. It never picks up a try that was cut off. When that happened, or
when anything is not as it was, **Alpha stays closed and a person decides.** `undo` says what it
found, without names: how many records each side holds, how many people are let in or removed, and
what would change. It also prints a code. Look first. To go on from exactly that state:

`make database-drill-undo COURSE_REPO=… APPROVED=yes AGREED=…`

The code fits only what was described. If anything changes after that, it no longer works and `undo`
asks again. Some things no code can pass: another Azure store, an untested version of the website,
or a change to how Argo CD runs it. Those must be put right first.

An Alpha that was closed before the move stays closed. `undo` never deletes a database. The copy
stays, shut, and another move refuses while it is there. Once the owner agrees it is not needed,
`make database-drill-clear APPROVED=yes` deletes it, unless anyone changed it since the `undo`.

A change of storage never changes the release job's receipt. So after a move, Beta cannot take the
running version. It waits for the next tested build, as
[the release guide](../course/RELEASES.md#opting-alpha-into-azure-tables) explains. After an `undo`
with no new version in between, Alpha is again exactly what the receipt describes, so it counts again.

## Backups

Each copy is restored into a trial database and compared before it counts. The Mac keeps the
newest of 7 days, 4 weeks and 6 months in `~/Library/Application Support/shared-database/backups/`.
A failed night shows a notice on the Mac.

These copies are on the same Mac as the database, and they are not locked with a password. They
help after a mistake. They do not help if the Mac is lost. Restoring one also brings back people
and connections removed after it was made, so a restored site stays closed until those are
removed again. A list of removals kept elsewhere does not exist yet.

## Limits

- The server may use 384 MB. It used 112 MB at most in practice with a small amount of data.
- It allows 60 connections. Each app has its own share. Alpha's share is 5 and the website uses 3.
- While the Mac sleeps, the database and everything that uses it are down.
- If the database is lost while a web update is under way, `undo` refuses until that update's own
  note is settled by hand. That has no command yet. Pause updates before any work here.
- One server means one fault can stop every app on it. Add an app only after its own practice run.

## What the practice run cannot show

It uses real PostgreSQL, Kubernetes network rules, Daily Drill's own code and Microsoft's stand-in
for Azure tables. A small script plays Argo CD. It does not test the real Argo CD, the cluster's
name service, its real disk, reading real Azure, or how long the Mac's own connection keeps the
shared database closed to writing. If that is lost, `undo` stops with Alpha closed. Alpha is closed while those are tried for the
first time, and `undo` is the way back.

Daily Drill's Beta has its own PostgreSQL. Moving it is not built yet.
