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
