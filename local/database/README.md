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

**This is switched off for now.** Alpha is mostly test progress, but it also holds names, emails,
visits, decisions about who may enter, and personal shopping lists. The `move` command refuses
until an encrypted copy off this Mac's own disk exists and was restored. That is not built yet.

Before the move: install the server, turn on the nightly backup, and run a Daily Drill
version that has `DRILL_DB_POOL`. Pause the web updates. The move teaches the update job where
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

`make database-drill-undo COURSE_REPO=… APPROVED=yes` goes back to Azure. A move never
changes Azure's copy. After `open`, `undo` first keeps a private copy of Azure's older records.
Then it carries everything back as it is now and compares it: new progress, shopping lists,
deletions, and every person or connection that was removed. Meanwhile nobody can write in the
shared database. Before Alpha opens, it checks the website's version, its administrators, and that
it saves in the store that was compared. An Alpha that was closed before the move stays closed.

If `undo` is interrupted, Alpha stays closed and `undo` can be run again. Each try compares
everything again and notes each write before and after it. If anyone changed either copy
meanwhile, it stops until a person has compared the two.

**`LOOKED=yes`** is for the few times `undo` stops with a question that only a person can answer. It then
says so. Look first, and add it to that one run only when the answer is the one it describes:

| `undo` says | Look at |
|---|---|
| It was cut off before it noted what the shared database holds | Did anyone change that database since? |
| One record it was adding to Azure is not there | Did anyone delete a record in Azure since? |
| The website is down and cannot name its administrators | Is the list in its settings right? |
| Azure is not as it was when Alpha closed, and nobody was let in yet | Is Azure right as it is now? |

`undo` never deletes a database. The copy stays, shut, and another move refuses while it is there.
Once the owner agrees it is not needed, `make database-drill-clear APPROVED=yes` deletes it. It
refuses when anyone changed that copy since the `undo`.

A change of storage never changes the release job's receipt. So after a move, Beta cannot take the
running version. It waits for the next tested build, as
[the release guide](../course/RELEASES.md#opting-alpha-into-azure-tables) explains. After an `undo`
with no new version in between, Alpha is again exactly what the receipt describes, so it counts again.

**Not ready for a real move.** Going back is practised with made-up data, and a review still found
points to fix first. The move stays switched off until they are fixed and reviewed again.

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
- One server means one fault can stop every app on it. Add an app only after its own practice run.

## What the practice run cannot show

It uses real PostgreSQL, Kubernetes network rules, Daily Drill's own code and Microsoft's stand-in
for Azure tables. A small script plays Argo CD. It does not test the real Argo CD, the cluster's
name service, its real disk, reading real Azure, or how long the Mac's own connection keeps the
shared database closed to writing. If that is lost, `undo` stops with Alpha closed. Alpha is closed while those are tried for the
first time, and `undo` is the way back.

Daily Drill's Beta has its own PostgreSQL. Moving it is not built yet.
