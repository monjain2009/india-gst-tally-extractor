from __future__ import annotations

import io
from fastapi.testclient import TestClient

from app.main_demo import app

client = TestClient(app)


def test_demo_quota_health_and_ui() -> None:
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["mode"] == "freemium-demo-10-limit"

    ui = client.get("/")
    assert ui.status_code == 200
    assert "Free 10-PDF Trial Limit Reached!" in ui.text
    assert "10-PDF Demo Trial" in ui.text


def test_10_pdf_quota_enforcement() -> None:
    # Check initial quota
    q = client.get("/api/quota")
    assert q.status_code == 200
    assert q.json()["pdfs_processed"] == 0
    assert q.json()["pdfs_remaining"] == 10
    assert q.json()["quota_exceeded"] is False

    # Extract 5 sample docs (calling /api/demo) -> consumes 2 PDFs
    demo1 = client.post("/api/demo")
    assert demo1.status_code == 200
    data1 = demo1.json()
    assert data1["pdfs_processed"] == 2
    assert data1["pdfs_remaining"] == 8

    # Extract 4 more calls to /api/demo (8 more PDFs) -> reaches 10 PDFs
    for _ in range(4):
        res = client.post("/api/demo")
        assert res.status_code == 200

    q_full = client.get("/api/quota")
    assert q_full.json()["pdfs_processed"] == 10
    assert q_full.json()["pdfs_remaining"] == 0
    assert q_full.json()["quota_exceeded"] is True

    # 11th PDF extraction must be blocked with HTTP 429
    blocked = client.post("/api/demo")
    assert blocked.status_code == 429
    assert "Demo Quota Reached!" in blocked.json()["detail"]
