import asyncio
from datetime import date
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, event, func, text

from app.schemas.calltrack import CalltrackDashboardSalesRequest
from app.services import calltrack_dashboard as service


@pytest.mark.parametrize('period', [
    {'date_from': '2026-01-01'}, {'date_to': '2026-01-01'},
    {'date_from': '2026-02-30', 'date_to': '2026-03-01'},
    {'date_from': '2026-02-01', 'date_to': '2026-01-01'},
])
def test_invalid_period(period):
    with pytest.raises(ValidationError):
        CalltrackDashboardSalesRequest(year=2026, managers=['A'], **period)


def test_period_exact_days_and_manager_subset(monkeypatch):
    monkeypatch.setattr(service, 'business_today', lambda: date(2026, 12, 2))
    monkeypatch.setattr(service, 'get_client_managers', AsyncMock(return_value={'one': 'A', 'two': 'B'}))
    monkeypatch.setattr(service, 'dashboard_client_condition', lambda names: func.lower(service.Sale.client).in_(names))
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE sales(id INTEGER, sale_date DATE, client TEXT, total_amount NUMERIC)'))
        conn.execute(text('CREATE TABLE sale_items(sale_id INTEGER, quantity NUMERIC)'))
        conn.execute(text("INSERT INTO sales VALUES (1,'2025-12-27','one',999),(2,'2025-12-28','one',10),(3,'2026-01-03','one',20),(4,'2026-01-04','one',999),(5,'2026-01-02','two',999),(6,'2024-12-28','one',5),(7,'2025-01-03','one',8)"))
        conn.execute(text('INSERT INTO sale_items VALUES (2,1),(2,2),(3,4),(5,99),(6,2),(7,3)'))
        db = AsyncMock()
        db.execute.side_effect = lambda query: conn.execute(query)
        request = CalltrackDashboardSalesRequest(year=2026, managers=['A'], date_from='2025-12-28', date_to='2026-01-03')
        result = asyncio.run(service.dashboard_sales(db, request))
    assert [row['revenue'] for row in result['items']] == [10, 20]
    assert [row['checks'] for row in result['items']] == [1, 1]
    assert [row['units'] for row in result['items']] == [3, 4]
    assert [row['revenue'] for row in result['previous_items']] == [5, 8]
    assert result['date_from'] == date(2025, 12, 28)


def test_empty_selection_and_leap_day(monkeypatch):
    loader = AsyncMock()
    monkeypatch.setattr(service, 'get_client_managers', loader)
    db = AsyncMock()
    result = asyncio.run(service.dashboard_sales(db, CalltrackDashboardSalesRequest(
        year=2024, managers=[], date_from='2024-02-29', date_to='2024-02-29')))
    assert len(result['items']) == len(result['previous_items']) == 1
    assert result['items'][0]['checks'] == 0
    assert service.previous_year_day(date(2024, 2, 29)) == date(2023, 2, 28)
    loader.assert_not_awaited()
    db.execute.assert_not_awaited()


def test_http_period_contract_and_legacy_response(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from app.config import settings
    from app.database import get_db
    from app.routers.calltrack_integration import router
    app = FastAPI()
    app.include_router(router, prefix='/api')
    monkeypatch.setattr(settings, 'calltrack_integration_token', 'test-only')
    async def db_override():
        yield AsyncMock()
    app.dependency_overrides[get_db] = db_override

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            path = '/api/integrations/calltrack/dashboard-sales'
            headers = {'Authorization': 'Bearer test-only'}
            body = {'year': 2026, 'managers': []}
            assert (await client.post(path, json=body)).status_code == 401
            response = await client.post(path, json=body, headers=headers)
            assert response.status_code == 200
            assert set(response.json()) == {'items', 'previous_items', 'year', 'previous_year', 'as_of'}
            assert set(response.json()['items'][0]) == {'month', 'revenue', 'checks', 'units'}
            body.update(date_from='2025-12-28', date_to='2026-01-03')
            response = await client.post(path, json=body, headers=headers)
            assert response.status_code == 200
            data = response.json()
            assert data['date_from'] == body['date_from'] and data['date_to'] == body['date_to']
            assert [(r['year'], r['month']) for r in data['items']] == [(2025, 12), (2026, 1)]
            assert [(r['year'], r['month']) for r in data['previous_items']] == [(2024, 12), (2025, 1)]
            body['date_from'] = '2026-01-04'
            assert (await client.post(path, json=body, headers=headers)).status_code == 422
    asyncio.run(run())
