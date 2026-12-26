"""Interrupt release publishing against a temporary bare remote and fake GitHub."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from scripts import release as job
from scripts.set_release_version import ROOT, SPECS, set_release_version

TARGET = "2.0.0"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()

    def git(*args):
        return job.command("git", *args, root=root)

    git("init", "--bare", str(tmp_path / "remote"))
    git("init", "-b", "main")
    git("config", "user.name", "Test Author")
    git("config", "user.email", "test@example.com")
    git("config", "commit.gpgsign", "false")
    git("config", "core.autocrlf", "false")
    git("remote", "add", "origin", str(tmp_path / "remote"))
    for spec in SPECS:
        path = root / spec.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            (ROOT / spec.path).read_text(encoding="utf-8"), encoding="utf-8"
        )
    set_release_version("1.0.0", root)
    git("add", ".")
    git("commit", "-m", "Validated source")
    git("push", "origin", "HEAD:main")
    source = git("rev-parse", "HEAD")
    state = {
        "latest": "v1.0.0",
        "published": [],
        "validation": "success",
        "source": source,
        "draft": False,
    }

    def github(*args):
        if args[:2] == ("run", "list"):
            assert args[args.index("--commit") + 1] == source
            assert args[args.index("--branch") + 1] == "main"
            assert args[args.index("--workflow") + 1] == "validate.yml"
            assert args[args.index("--event") + 1] == "push"
            return json.dumps(
                [
                    {
                        "headSha": state["source"],
                        "status": "completed",
                        "conclusion": state["validation"],
                    }
                ]
            )
        if args[0] == "api":
            if args[1].endswith("/latest"):
                return state["latest"]
            assert "--paginate" in args
            return "v2.0.0" if state["draft"] else "v1.0.0"
        assert args[:3] == ("release", "create", "v2.0.0") and "--verify-tag" in args
        commit = args[args.index("--target") + 1]
        assert git("ls-remote", "origin", "refs/tags/v2.0.0").split()[0] == commit
        state["published"].append(commit)
        state["latest"] = "v2.0.0"
        return "published"

    monkeypatch.setattr(job, "github", github)
    return root, git, source, state


@pytest.mark.parametrize("interrupt", ["after_push", "after_tag", "published"])
def test_resume_at_each_boundary_is_idempotent(repo, interrupt):
    root, git, source, state = repo
    run = job.command

    def stop_after_push(*args, **kwargs):
        result = run(*args, **kwargs)
        if args[:2] == ("git", "push"):
            if interrupt == "after_push" and args[-1].endswith(":refs/heads/main"):
                raise InterruptedError
            if interrupt == "after_tag" and args[-1].endswith(":refs/tags/v2.0.0"):
                raise InterruptedError
        return result

    if interrupt == "published":
        job.release(root, TARGET, source, resume=False)
    else:
        with (
            patch.object(job, "command", side_effect=stop_after_push),
            pytest.raises(InterruptedError),
        ):
            job.release(root, TARGET, source, resume=False)
        assert not state["published"]
    bump = git("rev-parse", "HEAD")
    assert git("rev-parse", "HEAD^") == source
    assert git("ls-remote", "origin", "refs/heads/main").split()[0] == bump
    job.release(root, TARGET, bump, resume=True)
    job.release(root, TARGET, bump, resume=True)
    assert git("rev-parse", "HEAD") == bump
    assert state["published"] == [bump]


@pytest.mark.parametrize(
    "failure",
    [
        "failed_tests",
        "different_commit",
        "draft",
        "wrong_head",
        "tag_conflict",
        "main_moved",
    ],
)
def test_release_fails_closed_before_writes(repo, failure):
    root, git, source, state = repo
    expected = source
    if failure == "failed_tests":
        state["validation"] = "failure"
    if failure == "different_commit":
        state["source"] = "0" * 40
    if failure == "draft":
        state["draft"] = True
    if failure == "wrong_head":
        expected = "0" * 40
    if failure == "tag_conflict":
        git("push", "origin", "HEAD:refs/tags/v2.0.0")
    if failure == "main_moved":
        git("commit", "--allow-empty", "-m", "Unpublished change")
        expected = git("rev-parse", "HEAD")
    with pytest.raises(RuntimeError):
        job.release(root, TARGET, expected, resume=False)
    assert git("ls-remote", "origin", "refs/heads/main").split()[0] == source
    assert not state["published"]


@pytest.mark.parametrize(
    "failure",
    [
        "tag_conflict",
        "extra_file",
        "extra_edit",
        "wrong_message",
        "no_consent",
        "wrong_version",
    ],
)
def test_resume_rejects_mismatches(repo, failure):
    root, git, source, state = repo
    set_release_version(TARGET, root)
    if failure == "extra_file":
        (root / "unexpected.txt").write_text("extra")
    if failure == "extra_edit":
        path = root / "pyproject.toml"
        path.write_text(path.read_text() + "\n# Unrelated change\n")
    git("add", ".")
    git(
        "commit",
        "-m",
        "Not a bump"
        if failure == "wrong_message"
        else f"chore: bump version to {TARGET}",
    )
    git("push", "origin", "HEAD:main")
    if failure == "tag_conflict":
        git("push", "origin", f"{source}:refs/tags/v2.0.0")
    elif failure == "wrong_version":
        state["latest"] = "v1.1.0"
    with pytest.raises(RuntimeError):
        job.release(
            root, TARGET, git("rev-parse", "HEAD"), resume=failure != "no_consent"
        )
    assert not state["published"]
    tag = git("ls-remote", "origin", "refs/tags/v2.0.0")
    if failure == "tag_conflict":
        assert tag.split()[0] == source
    else:
        assert not tag


@pytest.mark.parametrize(
    "version", ["v1.0.0", "1.0", "1.0.0-beta", "01.0.0", "1.0.0\n"]
)
def test_version_input_validation(version):
    with pytest.raises(ValueError):
        job.version_tuple(version)
