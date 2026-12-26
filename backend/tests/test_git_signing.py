"""Exercise both automated commit paths under a signing-enabled Git configuration."""
import re

import pytest

from app.agents import AgentContext, git
from app.models import AgentRole, TaskStatus
from app.schemas import GitHubPublishRequest
from app.services import deliveries, publish


@pytest.fixture
def signing_config(tmp_path, monkeypatch):
    config = tmp_path / "gitconfig"
    config.write_text(
        "[commit]\n    gpgsign = true\n[tag]\n    gpgsign = true\n"
        f'[gpg]\n    program = "{tmp_path / "missing-gpg"}"\n'
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_DEFAULT_HASH", "sha1")
    previous = config.read_bytes()
    calls = []
    run = git._run_git

    async def record(args, cwd):
        if "commit" in args:
            calls.append(args)
        return await run(args, cwd)

    monkeypatch.setattr(git, "_run_git", record)
    monkeypatch.setattr(publish, "_run_git", record)
    yield calls
    assert config.read_bytes() == previous


async def test_git_agent_ignores_signing_for_initial_and_iteration_commits(tmp_path, signing_config):
    repo = tmp_path / "project"
    source = repo / "src/backend/app.py"
    source.parent.mkdir(parents=True)
    source.write_text("version = 1\n")
    ctx = AgentContext("git", "p", AgentRole.GIT, "Git", "", workspace_path=str(repo))
    agent = git.GitAgent()
    initial = await agent.run(ctx)
    assert initial.status == TaskStatus.SUCCESS, initial.error
    assert re.fullmatch("[0-9a-f]{40}", initial.output_data["hash"])

    # prepare-commit-msg still runs with --no-verify alone.
    hook = repo / ".git/hooks/prepare-commit-msg"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    source.write_text("version = 2\n")
    updated = await agent.run(ctx)
    assert updated.status == TaskStatus.SUCCESS, updated.error
    assert updated.output_data["hash"] != initial.output_data["hash"]
    assert (await git._run_git(["config", "--bool", "commit.gpgsign"], repo))[1].strip() == "true"
    assert len(signing_config) == 2
    for args in signing_config:
        assert "commit.gpgsign=false" in args and "--no-verify" in args


async def test_snapshot_commit_ignores_signing_without_changing_user_config(monkeypatch, signing_config):
    async def local_gh(gh, args, cwd, timeout):
        if args[0] == "auth":
            return 0, ""
        assert args[:2] == ["repo", "create"]
        code, head, err = await git._run_git(["rev-parse", "HEAD"], cwd)
        assert code == 0 and re.fullmatch("[0-9a-f]{40}", head.strip()), err
        assert (await git._run_git(["config", "--bool", "commit.gpgsign"], cwd))[1].strip() == "true"
        return 0, "https://github.com/example/demo"

    monkeypatch.setattr(publish, "_gh", local_gh)
    data = deliveries.archive({"src/backend/app.py": b"version = 2\n"})
    url = await publish.publish_snapshot("gh", data, GitHubPublishRequest(repo_name="demo"))
    assert url == "https://github.com/example/demo"
    assert len(signing_config) == 1
    assert "commit.gpgsign=false" in signing_config[0] and "--no-verify" in signing_config[0]
