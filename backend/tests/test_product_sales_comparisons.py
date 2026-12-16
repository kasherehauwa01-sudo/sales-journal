import asyncio
from datetime import date
from app.routers import product_reports
from app.services.product_comparisons import complete_points, align_comparisons


def test_empty_days_keep_comparisons_aligned():
    points=complete_points([{"period":date(2026,9,3),"revenue":30,"units":3}],date(2026,9,1),date(2026,9,3),"day")
    assert [row["revenue"] for row in points]==[0,0,30]
    previous=complete_points([{"period":date(2026,8,30),"revenue":10,"units":1}],date(2026,8,29),date(2026,8,31),"day")
    aligned=align_comparisons(points,{"previous_period":previous})
    assert [row["previous_period_revenue"] for row in aligned]==[0,10,0]


def test_calendar_buckets_and_unequal_leap_year_periods():
    rows=complete_points([],date(2026,9,30),date(2026,10,2),"month")
    assert [row["period"] for row in rows]==[date(2026,9,1),date(2026,10,1)]
    weeks=complete_points([],date(2026,9,6),date(2026,9,8),"week")
    assert [row["period"] for row in weeks]==[date(2026,8,31),date(2026,9,7)]
    current=complete_points([],date(2025,2,28),date(2025,3,1),"day")
    previous=complete_points([],date(2024,2,28),date(2024,3,1),"day")
    aligned=align_comparisons(current,{"previous_year":previous})
    assert len(aligned)==3
    assert aligned[-1]["revenue"] is None
    assert aligned[-1]["previous_year_date"]==date(2024,3,1)


def test_dynamics_loads_both_comparisons_with_same_filters(monkeypatch):
    calls=[]
    async def points(data,group,db,start,end):
        calls.append((data.products,data.brands,group,start,end))
        return [{"period":start,"revenue":10,"units":1}]
    monkeypatch.setattr(product_reports,"_dynamics_points",points)
    data=product_reports.ReportRequest(date_from="2026-09-01",date_to="2026-09-03",products=[{"code":"001","name":"Product"}],brands=["Brand"],compare=True,comparison_modes=["previous_period","previous_year"])
    result=asyncio.run(product_reports.dynamics(data,group_by="day",db=None))
    assert [(call[3],call[4]) for call in calls]==[(date(2026,9,1),date(2026,9,3)),(date(2026,8,29),date(2026,8,31)),(date(2025,9,1),date(2025,9,3))]
    assert all(call[0]==data.products and call[1]==["Brand"] for call in calls)
    assert result[0]["previous_period_revenue"]==result[0]["previous_year_revenue"]==10
    calls.clear()
    asyncio.run(product_reports.dynamics(data.model_copy(update={"compare":False}),group_by="day",db=None))
    assert len(calls)==1


def test_product_and_department_charts_receive_both_comparisons(monkeypatch):
    async def products(data,db,start=None,end=None):
        value=100 if start is None else 20 if start.year==2025 else 50
        return [{"key":"code:001","revenue":value,"units":value,"checks":value}]
    async def departments(data,db):
        value=100 if data.date_from.month==9 and data.date_from.year==2026 else 20 if data.date_from.year==2025 else 50
        return [{"department":"Shop","revenue":value,"units":1,"checks":1,"clients":1}]
    monkeypatch.setattr(product_reports,"_products",products)
    monkeypatch.setattr(product_reports,"_departments",departments)
    data=product_reports.ReportRequest(date_from="2026-09-01",date_to="2026-09-03",compare=True,comparison_modes=["previous_period","previous_year"])
    rows=asyncio.run(product_reports.products(data,page=1,page_size=100,db=None))["items"]
    stores=asyncio.run(product_reports.departments(data,db=None))
    for row in [rows[0],stores[0]]:
        assert row["revenue"]==100
        assert row["previous_period_revenue"]==50
        assert row["previous_year_revenue"]==20
    assert rows[0]["previous_period_checks"]==50


def test_summary_returns_both_comparisons_and_keeps_primary_compatibility(monkeypatch):
    calls=[]
    async def summary(data,db,start=None,end=None):
        calls.append((start,end,data.products))
        amount=3000 if start is None else 1000 if start.year==2025 else 2000
        return {"revenue":amount,"checks":10 if start is None else 5}
    monkeypatch.setattr(product_reports,"_summary",summary)
    data=product_reports.ReportRequest(date_from="2026-09-01",date_to="2026-09-03",products=[{"code":"001","name":"Product"}],compare=True,comparison_modes=["previous_period","previous_year"])
    result=asyncio.run(product_reports.summary(data,db=None))
    assert len(calls)==3
    assert all(call[2]==data.products for call in calls)
    previous=result["comparisons"]["previous_period"]
    year=result["comparisons"]["previous_year"]
    assert previous["previous"]["revenue"]==2000
    assert year["previous"]["revenue"]==1000
    assert previous["changes"]["revenue"]=={"absolute":1000,"percent":50}
    assert year["changes"]["revenue"]=={"absolute":2000,"percent":200}
    assert result["changes"]==previous["changes"]
    assert result["previous"]==previous["previous"]
    calls.clear()
    result=asyncio.run(product_reports.summary(data.model_copy(update={"compare":False}),db=None))
    assert len(calls)==1
    assert result["comparisons"]=={}
    assert result["changes"] is None
