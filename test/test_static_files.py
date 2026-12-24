"""The portals' public files: revalidated, compressed once, and the only answers a browser may keep."""

import gzip
import os
import re

import pytest
from starlette.requests import Request
from starlette.testclient import TestClient

from server import static_files
from server.app import create_app
from server.static_files import static_response
from test.conftest import HEADERS, PASSWORD, MemoryPolaris
from user_portal.app import create_app as create_user_app
from user_portal.directory import UserDirectory

GZIP = {"accept-encoding": "gzip"}
PLAIN = {"accept-encoding": "identity"}
SECURITY = ("content-security-policy", "x-content-type-options", "referrer-policy")


@pytest.fixture(params=["admin", "users"])
def portal(request):
    app = create_app(MemoryPolaris(), PASSWORD) if request.param == "admin" else create_user_app(UserDirectory({}))
    with TestClient(app) as client:
        yield client


def test_every_file_a_page_loads_is_kept_and_revalidated_without_a_body(portal):
    page = portal.get("/").text
    assets = ["/", "/fonts/space-grotesk.ttf", *re.findall(r'(?:src|href)="(/[^"]+\.(?:js|css|svg|ttf))"', page)]
    assert len(assets) > 8
    for asset in assets:
        for encoding in (GZIP, PLAIN):
            first = portal.get(asset, headers=encoding)
            assert first.status_code == 200 and first.headers["cache-control"] == "no-cache", asset
            again = portal.get(asset, headers={**encoding, "if-none-match": first.headers["etag"]})
            assert (again.status_code, again.content) == (304, b""), asset
            assert {k: again.headers.get(k) for k in ("etag", "vary", "cache-control", *SECURITY)} == {
                k: first.headers.get(k) for k in ("etag", "vary", "cache-control", *SECURITY)}
            assert all(again.headers.get(k) for k in SECURITY)


def test_a_file_is_sent_compressed_only_to_a_browser_that_accepts_it(portal):
    plain, zipped = portal.get("/app.js", headers=PLAIN), portal.get("/app.js", headers=GZIP)
    assert zipped.headers["content-encoding"] == "gzip" and "content-encoding" not in plain.headers
    assert zipped.content == plain.content and zipped.headers["content-type"] == plain.headers["content-type"]
    assert int(zipped.headers["content-length"]) < int(plain.headers["content-length"]) / 2
    assert plain.headers["vary"] == zipped.headers["vary"] == "Accept-Encoding"
    assert plain.headers["etag"] != zipped.headers["etag"]
    assert "content-encoding" not in portal.get("/app.js", headers={"accept-encoding": "br, gzip;q=0"}).headers
    # The ETag of the other form is not this one's.
    assert portal.get("/app.js", headers={**PLAIN, "if-none-match": zipped.headers["etag"]}).status_code == 200


def test_head_and_ranges(portal):
    plain = portal.get("/app.js", headers=PLAIN)
    head = portal.head("/app.js", headers=GZIP)
    assert head.status_code == 200 and head.headers["etag"] == portal.get("/app.js", headers=GZIP).headers["etag"]
    part = portal.get("/app.js", headers={**GZIP, "range": "bytes=10-19", "if-range": plain.headers["etag"]})
    assert (part.status_code, part.content) == (206, plain.content[10:20])
    assert "content-encoding" not in part.headers and part.headers["etag"] == plain.headers["etag"]
    # The rest of an older version, or of the compressed form, is never joined to this one.
    for stale in ('"older"', head.headers["etag"]):
        whole = portal.get("/app.js", headers={**GZIP, "range": "bytes=10-", "if-range": stale})
        assert (whole.status_code, whole.content) == (200, plain.content)


def test_nothing_else_is_kept_or_compressed(portal):
    portal.post("/api/session", json={"password": PASSWORD}, headers=HEADERS)
    for path in ("/api/health", "/api/session", "/api/overview", "/api/workspace", "/docs", "/openapi.json",
                 "/auth/login", "/mcp", "/missing.js", "/sql/missing.js", "/fonts/missing.ttf"):
        response = portal.get(path, headers={**GZIP, "if-none-match": "*"})
        assert response.status_code != 304 and response.headers["cache-control"] == "no-store", path
        assert "content-encoding" not in response.headers and "etag" not in response.headers, path


def test_a_file_is_compressed_once_and_again_after_it_changes(tmp_path, monkeypatch):
    calls = []
    compress = gzip.compress
    monkeypatch.setattr(static_files.gzip, "compress", lambda *a, **k: calls.append(1) or compress(*a, **k))
    file = tmp_path / "app.js"

    def get(**headers):
        return static_response(Request({"type": "http", "method": "GET", "headers": [
            (k.replace("_", "-").encode(), v.encode()) for k, v in {"accept_encoding": "gzip", **headers}.items()]}), file)

    file.write_text("old();" * 100)
    first = get()
    assert get().body == first.body and len(calls) == 1
    # A deploy that keeps the size and moves the file's time back still reaches a browser that has the old file.
    file.write_text("new();" * 100)
    os.utime(file, (1, 1))
    second = get(if_none_match=first.headers["etag"])
    assert second.status_code == 200 and gzip.decompress(second.body) == file.read_bytes() and len(calls) == 2
    assert get(if_none_match=f'"x", W/{second.headers["etag"]}').status_code == 304
