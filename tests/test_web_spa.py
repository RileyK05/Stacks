"""The web API serves the static web app at `/` (DE-05, phase 5b)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src.backend.editions.web import spa


@pytest.fixture
def site(tmp_path: Path) -> TestClient:
    dist = tmp_path / "build"
    (dist / "_app" / "immutable").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><p>shell</p>", encoding="utf-8")
    (dist / "_app" / "immutable" / "entry.abc.js").write_text("1", encoding="utf-8")
    (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside the build", encoding="utf-8")

    app = FastAPI()
    api = FastAPI()

    @api.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.mount("/api", api)
    spa.mount_spa(app, dist)
    app.add_middleware(spa.Hardening)
    return TestClient(app)


def test_files_in_the_build_are_served_with_their_cache_policy(
    site: TestClient,
) -> None:
    bundle = site.get("/_app/immutable/entry.abc.js")
    assert bundle.status_code == 200
    assert "immutable" in bundle.headers["cache-control"]
    icon = site.get("/favicon.svg")
    assert icon.status_code == 200
    assert icon.headers["cache-control"] == "no-cache"


def test_any_other_page_gets_the_shell_for_the_client_router(
    site: TestClient,
) -> None:
    for path in ("/", "/login", "/courses/123", "/verify?token=abc"):
        page = site.get(path)
        assert page.status_code == 200, path
        assert "shell" in page.text
        assert page.headers["cache-control"] == "no-cache"


def test_api_paths_never_fall_back_to_the_page(site: TestClient) -> None:
    assert site.get("/api/health").json() == {"status": "ok"}
    missing = site.get("/api/not-a-route")
    assert missing.status_code == 404
    assert "shell" not in missing.text


def test_paths_outside_the_build_are_never_served(site: TestClient) -> None:
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt"):
        page = site.get(path)
        assert "outside the build" not in page.text, path


def test_every_response_carries_the_hardening_headers(site: TestClient) -> None:
    for path in ("/", "/api/health", "/api/not-a-route"):
        headers = site.get(path).headers
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"


def test_no_build_means_no_page_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STACKS_WEB_DIST", str(tmp_path / "missing"))
    assert spa.web_dist() is None
    (tmp_path / "missing").mkdir()
    (tmp_path / "missing" / "index.html").write_text("x", encoding="utf-8")
    assert spa.web_dist() == tmp_path / "missing"


def test_head_requests_get_the_page_too(site: TestClient) -> None:
    assert site.head("/").status_code == 200
    assert site.head("/courses/x").status_code == 200
