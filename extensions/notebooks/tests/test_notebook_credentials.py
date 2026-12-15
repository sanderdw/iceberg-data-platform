"""Notebook token delivery uses runtime authorization, never portal cookies or refresh tokens, and caches each token."""

from unittest.mock import Mock

import httpx
import pytest
from notebook import credentials

ENDPOINT = "http://workspace-gateway:3016/internal/sessions/notebook-1/token"


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    monkeypatch.setattr(credentials, "_cached", {"token": None, "renew_at": 0.0})
    monkeypatch.setenv("ICEBERG_SESSION_TOKEN_URL", ENDPOINT)


def answers(*bodies):
    request = httpx.Request("GET", ENDPOINT)
    return Mock(side_effect=[httpx.Response(status, json=body, request=request) for status, body in bodies])


def test_notebook_caches_the_token_until_shortly_before_it_expires(monkeypatch, tmp_path):
    monkeypatch.setattr(credentials, "Path", lambda path: tmp_path / "absent-token")
    monkeypatch.setenv("MARIMO_GATEWAY_TOKEN", "runtime-secret")
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(credentials, "_clock", lambda: clock["now"])
    get = answers(
        (200, {"access_token": "first", "expires_in": 900}),
        (200, {"access_token": "second", "expires_in": 900}),
        (200, {"access_token": "third", "expires_in": 900}),
        (401, {"error": "private details"}),
    )
    monkeypatch.setattr(credentials.httpx, "get", get)
    assert credentials.access_token() == "first"
    clock["now"] += 900 - credentials.RENEW_BEFORE_SECONDS - 1
    assert credentials.access_token() == "first"  # Every catalog request in between: no gateway call.
    assert get.call_count == 1
    clock["now"] += 1
    assert credentials.access_token() == "second"
    assert credentials.access_token(fresh=True) == "third"
    with pytest.raises(RuntimeError, match="Could not renew this session's catalog access") as exc:
        credentials.access_token(fresh=True)
    assert "private" not in str(exc.value) and "runtime-secret" not in str(exc.value)
    # A failed renewal never leaves the old token in use.
    assert credentials._cached["token"] is None
    for call in get.call_args_list:
        assert call.args == (ENDPOINT,)
        assert call.kwargs["headers"] == {"Authorization": "Bearer runtime-secret"}
        assert call.kwargs["trust_env"] is False


def test_a_token_without_a_stated_lifetime_is_kept_a_minute(monkeypatch, tmp_path):
    monkeypatch.setenv("MARIMO_GATEWAY_TOKEN", "runtime-secret")
    monkeypatch.setattr(credentials, "Path", lambda path: tmp_path / "absent-token")
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(credentials, "_clock", lambda: clock["now"])
    monkeypatch.setattr(credentials.httpx, "get", answers((200, {"access_token": "opaque"})))
    assert credentials.access_token() == "opaque"
    assert credentials._cached["renew_at"] == clock["now"] + credentials.UNKNOWN_EXPIRY_SECONDS


def test_existing_pyiceberg_catalog_uses_the_current_token(monkeypatch):
    pytest.importorskip("pyiceberg")
    from notebook import connection

    token = Mock(side_effect=["first-token", "second-token"])
    monkeypatch.setattr(connection, "access_token", token)
    manager = connection.SessionAuthManager()
    assert manager.auth_header() == "Bearer first-token"
    assert manager.auth_header() == "Bearer second-token"


def test_notebook_reads_token_after_entrypoint_removes_environment(monkeypatch, tmp_path):
    token_file = tmp_path / "marimo-token"
    token_file.write_text("runtime-file-secret")
    token_file.chmod(0o600)
    monkeypatch.setattr(credentials, "Path", lambda path: token_file)
    monkeypatch.delenv("MARIMO_GATEWAY_TOKEN", raising=False)
    get = answers((200, {"access_token": "fresh-token", "expires_in": 900}))
    monkeypatch.setattr(credentials.httpx, "get", get)
    assert credentials.access_token() == "fresh-token"
    assert get.call_args.kwargs["headers"] == {"Authorization": "Bearer runtime-file-secret"}
    token_file.unlink()
    with pytest.raises(RuntimeError, match="Could not renew this session's catalog access"):
        credentials.access_token(fresh=True)
