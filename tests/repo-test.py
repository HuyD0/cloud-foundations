#!/usr/bin/env python3
"""Checks on the whole repository that no single folder can make. Offline, about half a second.

  private    no ID, email address, home path or known kind of key, guides and file names included.
             This repository is public.
  size       no file over 5 MB. Git keeps every version forever.
  logs       every log workspace has a daily limit, and together they stay under the free 5 GB a month.

It reads the files as they are now, not earlier commits. Run it before you push: once pushed, a leaked key must be
replaced, because deleting it leaves it in the history.

Each check is first tried on a made-up bad case, so a check that stopped working fails here too.
Needs Python 3.9 or later and no packages.
"""
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIMIT = 5 * 1024 * 1024
FREE_GB = 5

spec = importlib.util.spec_from_file_location("scrub", ROOT / "services/ai-gateway/tools/scrub.py")
scrub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scrub)
scrub.ROOT = ROOT

# Safe values, each with its reason. Never add anything of the owner's. A value used in services/ai-gateway goes in
# its tools/scrub-allow.txt instead, which this check also reads.
ALLOWED = {
    # Built-in Azure roles. Public, the same for everyone.
    "0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3",  # Storage Table Data Contributor
    "ba92f5b4-2d11-453d-a403-e96b0029c9fe",  # Storage Blob Data Contributor
    "53ca6127-db72-4b80-b1b0-d745d6d5456d",  # Foundry User
    "5e0bd9bd-7b93-4f28-af87-19fc36ad61bd",  # Cognitive Services OpenAI User
    "8e3af657-a8ff-443c-a75c-2fe8c4bcb635",  # Owner
    "b24988ac-6180-42a0-ab88-20f7382dd24c",  # Contributor
    "f58310d9-a9f6-439a-9e8d-f62e7b41a168",  # Role Based Access Control Administrator
    "abcdabcd-abcd-abcd-abcd-abcdabcdabcd",  # made up, in a test
    "git@github.com",  # every GitHub clone address
    "gateway@project-a.iam.gserviceaccount.com",  # made up, in a test
    "unity-catalog@data.dfs.core.windows.net",  # made up, in a test
    "unity-catalog@stplatformdeveus2a1b2c3.dfs.core.windows.net",  # made up, in a test
    "/home/runner",  # the user inside GitHub's runner container
}
# Made-up IDs that are all zeros apart from a counter, as the Terraform tests use.
COUNTER = re.compile(r"0{8}-0{4}-[04]0{3}-[08]0{3}-0{8}\d{4}")
# A Databricks workspace's own address. The tests use short made-up numbers.
WORKSPACE = re.compile(r"adb-\d{12,}")
# settings.json names the accounts on purpose. They are allowed there and nowhere else.
SERVICE = "services/ai-gateway/"
SETTINGS = ("subscription_id", "tenant_id", "databricks_account_id")


def private(name, text):
    allowed = scrub.load_allowed()
    if not name.startswith(SERVICE):  # its own scan reads only its own list, so use the same one here
        allowed |= ALLOWED | {m.group(0) for m in COUNTER.finditer(text)}
    if name == "settings.json":
        allowed |= {json.loads(text)[key].lower() for key in SETTINGS}
    found = scrub.scan_text(text, allowed)
    found += [(number, "workspace address", "adb-...") for number, line in enumerate(text.splitlines(), 1)
              if any(value not in allowed for value in WORKSPACE.findall(line))]
    return [f"{name}:{line}: {rule}: {value}" for line, rule, value in found] + [
        f"a file name holds a private value ({rule}): {value}" for _, rule, value in scrub.scan_text(re.sub(r"@[1-4]x\.", ".", name), allowed)]


def as_text(data):
    """A file's text, or None for a picture or other binary file. PowerShell on Windows writes UTF-16."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    return None if b"\0" in data else data.decode("utf-8", "replace")


def too_big(name, size):
    return [f"{name}: {size / 1024 / 1024:.1f} MB, over the 5 MB limit"] if size > LIMIT else []


def check(name, data):
    """The problems in one file, and its text if it has any."""
    text = as_text(data)
    return too_big(name, len(data)) + private(name, text or ""), text


def log_limits(files):
    """files maps a Terraform file's name to its text."""
    problems, total = [], 0.0
    for name, text in files.items():
        code = re.sub(r"(?s)/\*.*?\*/", "", text)
        code = re.sub(r"(?m)^\s*(#|//).*$", "", code)
        blocks = re.findall(r'(?ms)^([ \t]*)(resource\s+"azurerm_log_analytics_workspace".*?^\1})', code)
        blocks = [block for _, block in blocks]
        limits = [re.findall(r"(?m)^\s*daily_quota_gb\s*=\s*(.+?)\s*(?:(?:#|//).*)?$", block) for block in blocks]
        elsewhere = "Microsoft.OperationalInsights/workspaces@" in code or (
            name.endswith(".json") and "azurerm_log_analytics_workspace" in code)
        if elsewhere or any(len(limit) != 1 for limit in limits):
            problems.append(f"{name}: a log workspace has no daily limit this check can read")
        found = [limit[0] for limit in limits if limit]
        if any(re.search(r"(?m)^\s*(count|for_each)\s*=", block) for block in blocks):
            problems.append(f"{name}: write each log workspace out, so its daily limit is counted every time")
        for value in found:
            if re.fullmatch(r"\d+(\.\d+)?", value):
                total += float(value)
            else:
                problems.append(f"{name}: write the daily log limit as a plain number, so it can be added up")
    if total * 31 >= FREE_GB:
        problems.append(f"the daily log limits add up to {total:g} GB, {total * 31:.2f} GB a month; the free amount is {FREE_GB}")
    return problems


def workspace(limit):
    return 'resource "azurerm_log_analytics_workspace" "a" {\n' + (f"  daily_quota_gb = {limit}\n" if limit else "") + "}\n"


def prove_the_checks_work():
    planted = "a1b2c3d4-1111-4222-8333-" + "444455556666"
    assert private("README.md", "ask someone@" + "real-company.com")
    assert private("docs/X.md", "see /Users/" + "somebody/work")
    assert private("docs/X.md", planted)
    ids = json.dumps({**dict.fromkeys(SETTINGS, planted)})
    assert not private("settings.json", ids) and private("docs/X.md", ids)
    assert private("settings.json", json.dumps({**json.loads(ids), "other": planted[:-1] + "7"}))
    for key in ("dapi" + "0123456789abcdef" * 2, "AccountKey=" + "Ab1/" * 20, "AIza" + "Sy0" * 12,
                "sk-svcacct-" + "a1B2" * 6, "-----BEGIN RSA " + "PRIVATE KEY-----", "ab18" + "Q~" + "x" * 34):
        assert private("docs/X.md", key), key[:6]
    assert private("docs/X.md", "https://adb-" + "1234567890123456.7.azuredatabricks.net")
    assert private("docs/someone@" + "real-company.com.txt", "")
    assert private("docs/X.md", as_text(("tenant " + planted).encode("utf-16")))
    assert as_text(b"\x89PNG\0") is None
    png = b"\x89PNG\0"
    assert not check("docs/icon@" + "2x.png", png)[0] and check("docs/someone@" + "real-company.com.png", png)[0]
    role = "8e3af657-a8ff-443c-a75c-2fe8c4bcb635"
    assert not private("azure/main.tf", role) and private(SERVICE + "README.md", role), "the service has its own list"
    assert private("docs/X.md", "docker run -v/home/" + "somebody/data:/data")
    for fine in ("00000000-0000-4000-8000-000000000101", "noreply@example.com", "local/course/home/backup.py",
                 "https://example.com/home/dashboard", "the user is /home/runner.",
                 "${repo}/home/workload"):
        assert not private("docs/X.md", fine), fine
    assert too_big("a.png", LIMIT + 1) and not too_big("a.png", LIMIT)
    assert not log_limits({"a": workspace(0.1), "b": workspace(0.05)})
    assert log_limits({"a": workspace(0.1), "b": workspace(0.1)}), "each is fine alone, too much together"
    assert log_limits({"a": workspace(None)}) and log_limits({"a": workspace("var.limit")})
    assert not log_limits({"a": workspace("0.05 // small")})
    assert log_limits({"a": workspace("0.1\n  count = 2")}), "two copies are counted once"
    assert log_limits({"a": 'type = "Microsoft.OperationalInsights/workspaces@' + '2023-09-01"'})
    assert log_limits({"a": "locals {\n  daily_quota_gb = 0.1\n}\n" + workspace(None)}), "a limit that is not the workspace's"
    assert log_limits({"a": re.sub("(?m)^", "  ", workspace(None)).rstrip(" ")})
    assert log_limits({"a.tf.json": '{"resource": {"azurerm_log_analytics_workspace": {"a": {}}}}'})
    assert log_limits({"a": workspace(None).replace("}", "/*\n  daily_quota_gb = 0.1\n*/\n}")})


def main():
    prove_the_checks_work()
    problems, terraform, unread = [], {}, 0
    for path in scrub.repo_files():
        name = path.relative_to(ROOT).as_posix()
        if path.is_symlink():  # git publishes where a link points
            problems += private(name, os.readlink(path))
            continue
        if not path.is_file():
            continue
        found, text = check(name, path.read_bytes())
        problems += found
        if text is None:
            unread += 1
            continue
        if name.endswith((".tf", ".tf.json")):
            terraform[name] = text
    assert any("azurerm_log_analytics_workspace" in text for text in terraform.values()), "no log workspace found"
    problems += log_limits(terraform)
    if problems:
        print(*problems, sep="\n")
        print("Values are cut short on purpose. If one is made up, or public and the same for everyone, allow it with the "
              f"reason: in {SERVICE}tools/scrub-allow.txt for that folder, or in ALLOWED in tests/repo-test.py.")
        return 1
    print("repo: no private values, no file over 5 MB, log limits under the free amount"
          + (f" ({unread} pictures or other binary files had only their name and size checked)" if unread else ""))
    return 0


sys.exit(main())
