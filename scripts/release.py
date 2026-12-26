"""Publish from validated main, or explicitly resume a verified version bump."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .set_release_version import (
    ROOT,
    SEMVER,
    SPECS,
    current_version,
    set_release_version,
)


def command(*args: str, root: Path = ROOT) -> str:
    """Fail closed on CLI errors, including remote and authentication failures."""
    return subprocess.run(
        args,
        check=True,
        capture_output=False,
        stdout=subprocess.PIPE,
        text=True,
        cwd=root,
    ).stdout.strip()


def github(*args: str) -> str:
    """Keep the live GitHub calls separate from local recovery tests."""
    return command("gh", *args)


def version_tuple(version: str) -> tuple[int, ...]:
    if not SEMVER.fullmatch(version) or any(
        part != str(int(part)) for part in version.split(".")
    ):
        raise ValueError(f"Expected version X.Y.Z, got {version!r}")
    return tuple(map(int, version.split(".")))


def require_validation(sha: str) -> None:
    """Validate the source, not a workflow-created metadata commit."""
    runs = json.loads(
        github(
            "run",
            "list",
            "--workflow",
            "validate.yml",
            "--branch",
            "main",
            "--event",
            "push",
            "--commit",
            sha,
            "--limit",
            "1",
            "--json",
            "headSha,status,conclusion",
        )
    )
    if not runs or runs[0] != {
        "headSha": sha,
        "status": "completed",
        "conclusion": "success",
    }:
        raise RuntimeError(f"Validate must pass on main at {sha} before release")


def verified_parent(root: Path, target: str, previous: str) -> str:
    """Prove HEAD contains exactly our three generated changes, no other edits."""

    def git(*args: str) -> str:
        return command("git", *args, root=root)

    parents = git("show", "-s", "--format=%P", "HEAD").split()
    if (
        len(parents) != 1
        or git("show", "-s", "--format=%s", "HEAD")
        != f"chore: bump version to {target}"
    ):
        raise RuntimeError("Resume requires the original version bump commit at main")
    parent = parents[0]
    paths = {spec.path for spec in SPECS}
    if set(git("diff", "--name-only", parent, "HEAD").splitlines()) != paths or git(
        "diff", "--summary", parent, "HEAD"
    ):
        raise RuntimeError("The bump must only change version metadata")
    with TemporaryDirectory() as tmp:
        staged = Path(tmp)
        for path in paths:
            output = staged / path
            output.parent.mkdir(exist_ok=True, parents=True)
            output.write_bytes(
                subprocess.check_output(["git", "show", f"{parent}:{path}"], cwd=root)
            )
        if current_version(staged) != previous:
            raise RuntimeError(
                "Parent version differs from the latest published release"
            )
        set_release_version(target, staged)
        for path in paths:
            if (staged / path).read_bytes() != (root / path).read_bytes():
                raise RuntimeError(f"Unexpected edits in {path} during version bump")
    return parent


def release(root: Path, version: str, expected_head: str, *, resume: bool) -> None:
    """Never move tags, force-push main, or repeat a completed publication."""
    target = version_tuple(version)
    current = current_version(root)
    tag = f"v{version}"
    tag_ref = f"refs/tags/{tag}"

    def git(*args: str) -> str:
        return command("git", *args, root=root)

    def verify_remote(sha: str) -> str | None:
        lines = git(
            "ls-remote", "origin", "refs/heads/main", tag_ref, tag_ref + "^{}"
        ).splitlines()
        refs = {ref: oid for oid, ref in (line.split() for line in lines)}
        if refs.get("refs/heads/main") != sha:
            raise RuntimeError("main moved during release preparation")
        return refs.get(tag_ref + "^{}", refs.get(tag_ref))

    head = git("rev-parse", "HEAD")
    if head != expected_head or git("status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError(
            "Release requires a clean checkout of the dispatched revision"
        )
    remote_tag = verify_remote(head)
    latest = github("api", "repos/{owner}/{repo}/releases/latest", "--jq", ".tag_name")
    if latest == tag and current == version and remote_tag == head:
        print(f"{tag} has already been published at {head}")
        return
    if not latest.startswith("v") or target <= version_tuple(latest[1:]):
        raise RuntimeError(f"{tag} must be newer than the latest release {latest}")
    if (
        tag
        in github(
            "api", "repos/{owner}/{repo}/releases", "--paginate", "--jq", ".[].tag_name"
        ).splitlines()
    ):
        raise RuntimeError(
            f"Review the existing draft or prerelease for {tag} before continuing"
        )

    if resume:
        if current != version or remote_tag not in (None, head):
            raise RuntimeError("Resume target or existing tag does not match main")
        source = verified_parent(root, version, latest[1:])
        require_validation(source)
    else:
        if current != latest[1:] or remote_tag:
            raise RuntimeError(
                "Unexpected version or tag. Use resume only for a verified pending bump"
            )
        require_validation(head)
        set_release_version(version, root)
        git("diff", "--check")
        git("add", "--", *(spec.path for spec in SPECS))
        git(
            "-c",
            "user.name=github-actions[bot]",
            "-c",
            "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit",
            "-m",
            f"chore: bump version to {version}",
        )
        if verify_remote(head):
            raise RuntimeError("Target tag appeared during preparation")
        head = git("rev-parse", "HEAD")
        # A normal push also rejects a concurrent non-fast-forward change.
        git("push", "origin", f"{head}:refs/heads/main")

    remote_tag = verify_remote(head)
    if remote_tag is None:
        git("push", "origin", f"{head}:{tag_ref}")
    if verify_remote(head) != head:
        raise RuntimeError(f"{tag} does not identify the release commit")
    github(
        "release",
        "create",
        tag,
        "--verify-tag",
        "--target",
        head,
        "--title",
        tag,
        "--generate-notes",
    )


if __name__ == "__main__":
    release(
        ROOT,
        os.environ["TARGET_VERSION"],
        os.environ["GITHUB_SHA"],
        resume=os.environ.get("RESUME") == "true",
    )
