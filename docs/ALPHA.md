# Sending a pull request to alpha

Put a label on a pull request, and your Mac builds that branch and uploads it to the alpha app on your iPhone. Nothing has to be merged. What alpha is: [README](../README.md#alpha-and-beta).

| App | Label | In the repository of |
|---|---|---|
| BotLane Alpha | `alpha` | BotLane |
| Play Alpha | `alpha-play` | BotLane |
| Drill Alpha | `alpha` | Daily Drill |

It costs nothing: the Mac does the work, and no hosted runner or model is used.

## What happens

1. Every 5 minutes the Mac asks GitHub which pull requests have a label.
2. For a commit it has not tried yet, it checks out that commit in a folder of its own, `~/.alpha`. Your own folders are not touched.
3. Only an open pull request authored by the owner in this repository qualifies.
   A busy [Mac slot](../runners/README.md#check-the-shared-slot), high memory pressure or less than 20 GiB free defers the build. It runs the app's tests. If they fail, nothing is uploaded.
   The same slot covers tests and the immediate archive for this app. The controller monitors Python tests on older branches too.
4. After tests it checks the label, author, exact revision, tracked files and upload script again.
   A changed upload script must reach main first. Keep the label only on branches you trust.
   It uploads with the app's own script and `--alpha`, which refuses any other app's record.
5. It says on the pull request which build has the change, or what failed. It keeps to one comment and changes that.

While the label stays, each new push is checked for upload. A commit that failed is not tried again until you push, or run `make alpha AGAIN=1`.

## Which checks run

Only the labelled job can narrow the checks. It compares the approved commit to the pull request's
exact main revision with a local Git diff. A move counts under both paths. Missing history, a branch
behind main, local changes, an empty comparison, a new or changed selector, a trial or an explicit
retry all run the original full preflight. A changed approval or base during testing defers signing.

- Notes alone (the listed root guides, the iOS readme and Markdown under docs) run Git's whitespace
  check without an archive or upload. Use `make alpha AGAIN=1` to request a full rebuild.
- Each app owns `scripts/alpha_checks.py`. The controller passes NUL-separated paths on standard input.
  BotLane has widget, watch, palette and game checks. Play verifies its game inputs and lessons.
  Drill checks the phone bundle, the wider UI or the UI and deck. A file outside the reviewed groups
  takes the full suite. The local `tests.txt` records the selection and `log.txt` records test time.
- The app's own archive and identity checks still run before every upload. Beta requires the normal
  release checks on main and full tests. An alpha result cannot satisfy beta.

### Keeping the rules current

When a build input, test name or Xcode target moves, update its selector and `scripts/test_ci.py`
in the same change. In particular, Play compiles some shared Swift files directly, and the phone
bundles Drill's web page, deck and wrapper from outside the iOS folder. Protect both sides of a
rename. Run `make check WHAT=scripts` here and the app's full checks before merging.

To compare the current rules with recent first-parent changes, use trusted, up-to-date local
checkouts of both apps. This reads Git and the current selectors without running historical code,
building, signing or contacting a service.

```sh
python3 tools/alpha_replay.py --botlane <botlane-folder> --drill <drill-folder> --count 100
```

Treat replay counts as potential savings. They include changes that never had an alpha label.
Measure the same revision with warm caches for a full and a selected run. Keep test time separate
from waiting, signing and upload. A quick result only counts when the expected suites actually ran.

## Set it up

```bash
make alpha-auto APPS="<your BotLane checkout> <your Daily Drill checkout>"
```

Both need their `Local.xcconfig`, as each app's `ios/README.md` says. This makes the labels and copies the script and those settings to `~/.alpha`, so run it again after changing any of them. `make alpha-auto OFF=1` stops it.

## Sign while the Mac is locked

```bash
make alpha-auto KEY=<file>
```

The file sets three values, whose names end in `ASC_KEY_ID`, `ASC_ISSUER_ID` and `ASC_KEY_PATH` (the `.p8` file). Make the key in App Store Connect with the Admin role: Apple refuses to sign with less.

- It is one key for all the apps, and it can change anything in your App Store Connect account. Keep both files in a folder only you can open, never in a repository.
- The job remembers where the file is, not what is in it. An app's tests do not get the key; its build script does.
- `make alpha-auto KEY=off` goes back to Xcode's account.
- With a key, a failed build counts as failed. It is not put down to the lock.

## Good to know

- **The Mac must be on and awake.** Without a key it must be unlocked too: Xcode's account does not sign on a locked Mac, so the job waits.
- **One pull request for each app.** There is one of each app on your phone. With the same label on two, it builds neither and says so in the log.
- **Only your own branches.** Building runs the branch's code on your Mac, so a pull request from somebody else's copy is never built, whatever its labels.
- **Comments can be public**, so they never hold build output. That stays in `~/.alpha/<app>/tests.txt` and `build.txt`. What the job did is in `~/.alpha/log.txt`.
- **BotLane and Play previews** use the private developer gateway. Start it with
  `make -C services/ai-gateway dev-phone`. The job does not start it. A protected
  candidate uses [Apple verification and the app's shared budget](../local/gateway/README.md#share-a-phone-apps-budget-with-alpha).
  Keep the developer sign-in off the tunnel.
- **The game in Play Alpha** comes from the version the BotLane branch points to.

## Try it without uploading

```bash
tools/alpha.py trial "Drill Alpha" <pull request number>
```

This tests and builds, and leaves out the label, the upload and the comment.
