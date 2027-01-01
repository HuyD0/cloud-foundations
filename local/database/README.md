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

Before the move: install the server, turn on the nightly backup, and run a Daily Drill
version that has `DRILL_DB_POOL`. Pause the web updates. The move teaches the update job where
Alpha saves, so later updates back up the right database.

1. `make database-drill-people COURSE_REPO=… APPROVED=yes` copies who was let in or removed. It
   restores that copy into an empty database with no network, compares it, and prints only how
   many people it holds. **The copy can contain names and emails.** It stays on this Mac in
   `~/Library/Application Support/shared-database/daily-drill-alpha/people/`, readable only by
   this Mac account. Never put it in Git or Google Drive. Reading Azure costs a fraction of a cent.
2. `make database-drill-move COURSE_REPO=… APPROVED=yes` closes Alpha and copies all five
   collections in one go. It compares every value, starts Alpha on the new database, checks that
   it would let in exactly the same people, saves and restarts, then makes a tested backup. It
   refuses when the copy of people is missing, over a day old or out of date. **Alpha stays closed.**
3. Look at it. Then `make database-drill-open APPROVED=yes` lets people in.

`make database-drill-undo COURSE_REPO=… APPROVED=yes` goes back to Azure. Azure's copy is never
changed by a move. Before `open`, nothing is lost. After `open`, going back loses progress made
since the move, but every decision about people is carried back first, so someone removed stays
out.

## Backups

Each copy is restored into a trial database and compared before it counts. The Mac keeps the
newest of 7 days, 4 weeks and 6 months in `~/Library/Application Support/shared-database/backups/`.
A failed night shows a notice on the Mac.

These copies are on the same Mac as the database, and they are not locked with a password. They
help after a mistake. They do not help if the Mac is lost. A copy on an external disk comes later.

## Limits

- The server may use 384 MB. It used 112 MB at most in practice with a small amount of data.
- It allows 60 connections. Each app has its own share. Alpha's share is 5 and the website uses 3.
- While the Mac sleeps, the database and everything that uses it are down.
- One server means one fault can stop every app on it. Add an app only after its own practice run.

## What the practice run cannot show

It uses real PostgreSQL, Kubernetes network rules, Daily Drill's own code and Microsoft's stand-in
for Azure tables. A small script plays Argo CD. It does not test the real Argo CD, the cluster's
name service, its real disk, or reading real Azure. Alpha is closed while those are tried for the
first time, and `undo` is the way back.

Daily Drill's Beta has its own PostgreSQL. Moving it is not built yet.
