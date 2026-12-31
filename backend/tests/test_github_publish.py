"""Confirm publication receipts without contacting an external service."""
from fastapi import HTTPException
import pytest
from pydantic import ValidationError

from app.schemas import GitHubPublishRequest
from app.services.publish import repository_url


@pytest.mark.parametrize("flag", [0, 1, "0", "false", "no", "", None])
def test_public_access_needs_an_explicit_json_boolean(flag):
    with pytest.raises(ValidationError):
        GitHubPublishRequest(repo_name="ledger", private=flag)


def test_default_is_private_and_misspelled_fields_are_rejected():
    assert GitHubPublishRequest(repo_name="ledger").private is True
    assert GitHubPublishRequest(repo_name="ledger", private=False).private is False
    with pytest.raises(ValidationError):
        GitHubPublishRequest(repo_name="ledger", privte=True)


@pytest.mark.parametrize("output", [
    "", "https://example.com/org/app", "https://github.com/org/app-other", "https://github.com/org/app.git",
    "https://github.com/org/app/tree/main", "https://github.com/org/app?source=cli",
    "https://example.com/https://github.com/org/app", "https://github.com/../app",
    "https://github.com/owner/app\nhttps://github.com/another/app",
])
def test_missing_ambiguous_or_mismatched_repository_is_not_success(output):
    with pytest.raises(HTTPException) as exc:
        repository_url(output, "app")
    assert exc.value.status_code == 502
    assert "核对" in exc.value.detail


def test_creation_uses_the_exact_url_and_tolerates_duplicate_cli_lines():
    url = "https://github.com/team-1/a.b"
    assert repository_url(f"Created {url}/\n{url}\nTo github.com:team-1/a.b.git", "a.b") == url
    with pytest.raises(HTTPException):
        repository_url("https://github.com/team-1/a-b", "a.b")


@pytest.mark.parametrize("login,exit_code", [
    ("", 1), ("owner", 1), ("other", 0), ("../owner", 0), ("owner\nmore", 0), ("", 0),
])
async def test_account_switch_is_detected_before_create(monkeypatch, login, exit_code):
    from app.services import deliveries, publish

    async def logged_in(gh, args, cwd, timeout):
        assert args == ["api", "--hostname", "github.com", "user", "--jq", ".login"]
        return exit_code, login

    monkeypatch.setattr(publish, "_gh", logged_in)
    body = GitHubPublishRequest(repo_name="demo", expected_account="owner")
    with pytest.raises(HTTPException) as exc:
        await publish.publish_snapshot("gh", deliveries.archive({"src/app.py": b"# test"}), body)
    assert exc.value.status_code == 409


async def test_create_binds_account_and_validates_the_returned_owner(monkeypatch):
    from app.services import deliveries, publish

    async def gh(gh, args, cwd, timeout):
        if args[0] == "api":
            return 0, "Owner\n"
        assert args[:4] == ["repo", "create", "Owner/demo", "--private"]
        return 0, "https://github.com/Owner/demo"

    async def git(args, cwd):
        return 0, "", ""

    monkeypatch.setattr(publish, "_gh", gh)
    monkeypatch.setattr(publish, "_run_git", git)
    body = GitHubPublishRequest(repo_name="demo", expected_account="owner")
    result = await publish.publish_snapshot("gh", deliveries.archive({"src/app.py": b"# test"}), body)
    assert result == "https://github.com/Owner/demo"
    with pytest.raises(HTTPException, match="核对"):
        repository_url("https://github.com/other/demo", "demo", "owner")


@pytest.mark.parametrize("bad", ["", "alice/bob", "@owner", "\n", " user", ".", 3, False, "-owner"])
def test_refuse_malformed_account(bad):
    with pytest.raises(ValidationError):
        GitHubPublishRequest(repo_name="demo", expected_account=bad)


async def test_status_only_returns_the_verified_login(monkeypatch):
    from app.api import system
    from app.services import publish

    monkeypatch.setattr(system, "which", lambda _: "gh")
    reply = (0, "team\n")

    async def gh(*args):
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(publish, "_gh", gh)
    assert await system._check_github_cli() == dict(cli_available=True, authenticated=True, account="team")
    for reply in ((1, "not logged in"), (0, "untrusted user details"), TimeoutError()):
        assert await system._check_github_cli() == dict(cli_available=True, authenticated=False, account=None)
    reply = FileNotFoundError()
    assert await system._check_github_cli() == dict(cli_available=False, authenticated=False, account=None)
