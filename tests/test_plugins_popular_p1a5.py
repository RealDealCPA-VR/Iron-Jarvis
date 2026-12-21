"""Popular plug-ins discovery grid data tests (plug-in plan P1a.5)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.connectors.catalog import POPULAR_IDS, PRACTICE_IDS
from iron_jarvis.daemon.app import create_app

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]


def test_get_plugins_includes_popular_and_practice_entries(tmp_path):
    app = create_app(str(tmp_path / "home"))
    res = TestClient(app).get("/plugins")
    assert res.status_code == 200, res.text
    body = res.json()
    popular = body["popular"]
    pop_ids = [item["id"] for item in popular if item["group"] == "popular"]
    prac_ids = [item["id"] for item in popular if item["group"] == "practice"]
    assert pop_ids == list(POPULAR_IDS)
    assert prac_ids == list(PRACTICE_IDS)

    by_id = {item["id"]: item for item in popular}
    # Honest trust metadata: Notion is HOSTED with checked date; Dropbox has no official MCP server badge.
    assert by_id["notion"]["hosted"] is True
    assert by_id["notion"]["verified"] is True
    assert "Checked" in by_id["notion"]["verified_note"]
    assert by_id["notion"]["maker"] == "Notion"
    assert by_id["notion"]["kind_label"] == "Hosted extension"

    assert by_id["microsoft_365"]["verified"] is True
    assert "Pinned" in by_id["microsoft_365"]["verified_note"]
    assert by_id["microsoft_365"]["maker"] == "Microsoft"

    assert by_id["dropbox"]["verified"] is False
    assert by_id["dropbox"]["verified_note"] == ""
    assert by_id["dropbox"]["kind_label"] == "Connection"

    # Zero retired vocabulary words in user-facing labels.
    for item in popular:
        assert item["kind_label"] in ("Connection", "Extension", "Hosted extension", "Built in")
        assert "connector" not in item["kind_label"].lower()
        assert "integration" not in item["kind_label"].lower()
        assert item["maker"], f"missing maker for {item['id']}"


def test_popular_entry_marks_connected_when_server_is_configured(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    platform.config.mcp_servers = [{"name": "notion", "transport": "http", "url": "https://mcp.notion.com/mcp"}]
    res = TestClient(app).get("/plugins")
    assert res.status_code == 200
    by_id = {item["id"]: item for item in res.json()["popular"]}
    assert by_id["notion"]["connected"] is True
    assert by_id["github"]["connected"] is False
