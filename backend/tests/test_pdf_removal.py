"""Retired PDF endpoint cannot start a browser or consume report resources."""
import asyncio

import httpx

from app.main import app


def test_pdf_endpoint_is_absent_and_rejects_old_clients():
    assert "/api/reports/pdf" not in app.openapi()["paths"]

    async def check():
        # Exercise routing without production lifespan, middleware or database.
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.router), base_url="http://test"
        ) as client:
            response = await client.post("/api/reports/pdf", json={
                "report": "sales-dynamics", "html": "<h1>Report</h1>",
                "period": "2026-12-01", "filename": "report.pdf",
            })
            assert response.status_code == 404

    asyncio.run(check())
