"""Select checks for the merged tree. A previous success applies only to the same inputs."""
import hashlib
import os
import subprocess

PLATFORMS = ("linux", "macos", "windows")


def checks(path):
    if path.startswith("apps/site/"):
        return ("site",) if path.endswith((".blood", ".lock", "/build.sh")) else ()
    if (path in ("workspace.blood", "package.lock", ".github/workflows/ci.yml", "tests/ci/changes.py")
            or path.startswith(".github/actions/blood/")):
        return (*PLATFORMS, "site")
    if path in ("THIRD_PARTY_NOTICES.md", "node/README.md", "python/README.md"):
        return PLATFORMS  # The installed packages include these files.
    if path.endswith(".md") or path.startswith("docs/") or path == ".gitignore":
        return ()
    if path.startswith("tests/notebook/"):
        return ("macos",) if path.split("/")[-1] in ("launch.sh", "buttons.py", "saves.py", "app.sh") else ()
    if path.startswith("tests/") and not path.startswith(("tests/python/", "tests/node/", "tests/ci/")):
        return ()  # Compare runs its own checks, independently of the platform jobs.
    return PLATFORMS


def keys(tree):
    # Include modes, object IDs and paths, even for unchanged files that the PR depends on.
    hashes = {job: hashlib.sha256() for job in (*PLATFORMS, "site")}
    for entry in tree.split(b"\0"):
        if entry:
            path = os.fsdecode(entry.split(b"\t", 1)[1])
            for job in checks(path):
                hashes[job].update(entry + b"\0")
    return {job: digest.hexdigest() for job, digest in hashes.items()}


def plan(base, head, event, same_repo):
    outputs = {}
    for job, digest in head.items():
        changed = event == "workflow_dispatch" or digest != base.get(job)
        outputs[job] = "true" if changed else "false"
        if changed and event == "pull_request" and same_repo and job in PLATFORMS:
            outputs[job + "_key"] = f"green-{job}-{digest}"
    return outputs


def inputs(revision):
    return keys(subprocess.check_output(["git", "ls-tree", "-rz", revision]))


if __name__ == "__main__":
    event = os.environ["GITHUB_EVENT_NAME"]
    # The first parent is main before this push or before the synthetic PR merge.
    before = {} if event == "workflow_dispatch" else inputs("HEAD^1")
    same_repo = os.environ.get("HEAD_REPO") == os.environ["GITHUB_REPOSITORY"]
    for name, value in plan(before, inputs("HEAD"), event, same_repo).items():
        print(f"{name}={value}")
