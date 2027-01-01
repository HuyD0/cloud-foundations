"""Exercise the production folder selector with fixed path records, without Terraform."""
import json
import subprocess


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def probes(root):
    workflow = (root / ".github/workflows/checks.yml").read_text()
    makefile = (root / "Makefile").read_text()
    folders = subprocess.check_output(["make", "--silent", "--no-print-directory", "folders"],
                                      cwd=root, text=True, timeout=15).split()
    service = "services/ai-gateway"
    stacks = [f for f in folders if f != service]
    mapping = json.loads((root / ".ci-review.json").read_text())["apps"]
    require(set(stacks) == {p for p in mapping["infra"] if "/" not in p and not p.endswith(".json")},
            "Review new or removed stack ownership in .ci-review.json")
    require(service in folders and service in mapping["gateway"], "Missing service route")
    gate = "ci:required-route"
    scripts = "scripts:offline-route"

    def identity(folder):
        return "gateway:service-route" if folder == service else "infra:route-" + folder

    full = [gate, scripts] + [identity(f) for f in folders]

    def check(paths, expected, event="pr", scope="verified"):
        command = 'source tools/changed-folders.sh; pick_folders "$1" "$2"'
        records = b"".join(p.encode() + b"\0" for p in paths)
        output = subprocess.check_output(["bash", "-c", command, "pick", " ".join(folders),
                                          "push" if event == "main" else "pull_request"],
                                         cwd=root, input=records, timeout=10)
        picked = json.loads(output)
        selected = [gate, scripts] + [identity(f) for f in picked]
        # Complete a routing check only after verifying its dispatch boundary.
        done = []
        require("needs: [changes, check, scripts]" in workflow and "make ci-review" in workflow
                and 'test "$ALWAYS" = "success success"' in workflow,
                "Missing required check dependency")
        done.append(gate)
        require("make check WHAT=scripts" in workflow and "check/scripts:" in makefile
                and "tests/family-hub-test.py" in makefile and "tests/runner-test.py" in makefile
                and "tests/repo-test.py" in makefile,
                "Missing script checks")
        done.append(scripts)
        for folder in picked:
            require(folder in folders and 'make check WHAT="$FOLDER"' in workflow,
                    "Unknown or missing matrix dispatch")
            marker = "Makefile" if folder == service else "versions.tf"
            require((root / folder / marker).is_file(), "Missing check entry point")
            done.append(identity(folder))
        return dict(event=event, scope=scope, paths=paths, seen=records.decode().split("\0")[:-1],
                    always=[gate], full=full, expected=[gate, scripts] + [identity(f) for f in expected],
                    selected=selected, completed=done)

    for stack in stacks:
        yield check([stack + "/main.tf"], [stack])
    yield check(["local/family-hub/control.py", "runners/runner.py"], [])
    yield check(["docs/guide.md"], [])
    yield check([service + "/service/app.py"], [service])
    yield check(["local/gateway/delivery.py"], [service])
    yield check(["ai-gateway/models.auto.tfvars"], ["ai-gateway", service])
    yield check(["azure/old.tf", "gcp/new.tf"], ["azure", "gcp"])
    yield check(["azure/main.tf", "local/gateway/runtime.py"], ["azure", service])
    for path in ("settings.json", "backend.json"):
        yield check([path], folders)
    yield check(["removed-stack/main.tf"], folders, scope="unknown")
    yield check(["azure/main.tf"], folders, event="main")
