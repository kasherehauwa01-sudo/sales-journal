from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects.postgresql import asyncpg

from app.database import get_db
from app.routers import sales_dynamics_report as dynamics
from app.services import report_folders


@pytest.mark.parametrize("article", [None, "ABC-1, 002 XYZ"])
def test_dynamics_filters_reach_metrics_and_charts_for_all_periods(monkeypatch, article):
    app = FastAPI()
    app.include_router(dynamics.router)
    clients = AsyncMock(return_value=["Alice", "Bob"])
    folders = AsyncMock(return_value=(("002", "abc-1"),))
    monkeypatch.setattr(dynamics, "get_sales_filter_clients", clients)
    monkeypatch.setattr(report_folders, "resolve_folders", folders)

    db = AsyncMock()
    results = []
    for day, revenue in [("2025-03-10", 30), ("2025-03-09", 20), ("2024-03-10", 10)]:
        metrics, chart = Mock(), Mock()
        metrics.one.return_value = (revenue, 1, 2)
        chart.all.return_value = [SimpleNamespace(
            period=datetime.fromisoformat(day), revenue=revenue, sales_count=1, items_count=2
        )]
        results.extend([metrics, chart])
    db.execute.side_effect = results
    app.dependency_overrides[get_db] = lambda: db
    params = {
        "date_from": "2025-03-10", "date_to": "2025-03-10",
        "include_both": True, "include_groupings": True, "group_by": "week",
        "departments": ["North", "South"], "manager": "M", "clients": ["Alice", "Eve"],
        "brands": "Brand", "categories": "Food", "folders": "Root",
    }
    if article is not None:
        params["article"] = article
    response = TestClient(app).get("/reports/sales-dynamics", params=params)
    assert response.status_code == 200
    clients.assert_awaited_once_with(db, ["M"], None)
    folders.assert_awaited_once_with(["Root"])
    assert db.execute.await_count == 6
    for call in db.execute.await_args_list:
        compiled = call.args[0].compile(dialect=asyncpg.dialect())
        values = list(compiled.params.values())
        for selection in (["North", "South"], ["alice"], ["brand"], ["Food"], ["3:002abc-1"]):
            assert selection in values
        for token in ("abc-1", "002", "xyz"):
            assert values.count(token) == (2 if article else 0)

    comparisons = response.json()["comparisons"]
    for mode, previous in [("previous_period", 20), ("previous_year", 10)]:
        result = comparisons[mode]
        assert result["metrics"]["revenue"]["current"] == 30
        assert result["metrics"]["revenue"]["previous"] == previous
        assert result["chart"] == result["chart_groupings"]["week"]
        for grouping in ("day", "week", "month"):
            point, = result["chart_groupings"][grouping]["points"]
            assert point["current"]["revenue"] == 30
            assert point["previous"]["revenue"] == previous
