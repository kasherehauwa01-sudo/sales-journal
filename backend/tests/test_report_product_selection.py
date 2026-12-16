import asyncio
from datetime import date

import pytest
from sqlalchemy import create_engine, select, text

from app.models import Sale, SaleItem
from app.routers import product_reports, sales_dynamics_report
from app.services.product_search import identifier_condition, identifier_tokens, product_search_condition


@pytest.fixture
def ledger():
    engine = create_engine('sqlite://')
    with engine.begin() as db:
        db.execute(text('CREATE TABLE sales(id INTEGER PRIMARY KEY, client TEXT, document_number TEXT, department TEXT, sale_date DATE, total_amount NUMERIC)'))
        db.execute(text('CREATE TABLE sale_items(id INTEGER PRIMARY KEY, sale_id INTEGER, code TEXT, article TEXT, name TEXT, quantity NUMERIC, actual_price NUMERIC)'))
        db.execute(text("INSERT INTO sales VALUES (1,'Buyer','N1','A','2026-09-01',90),(2,'Buyer','N2','A','2026-09-02',50),(3,'Other','N3','B','2026-09-03',20),(4,'Old','N4','A','2025-01-01',10)"))
        db.execute(text("INSERT INTO sale_items VALUES (1,1,'001','AA','Red shoe',1,10),(2,1,'002','BB','Blue shoe',2,20),(3,1,'003','CC','Other',1,40),(4,2,'001','AA','Red shoe',1,50),(5,3,'001','AA','Red shoe',1,20),(6,4,'001','AA','Red shoe',1,10),(7,2,'P%_','ZZ','Literal',0,0)"))
        yield db
    engine.dispose()


def test_multiple_identifiers_and_literal_wildcards(ledger):
    assert identifier_tokens(' 001, BB  001,\tbb\n') == ['001', 'bb']
    assert set(ledger.scalars(select(SaleItem.code).where(identifier_condition('001, BB')))) == {'001', '002'}
    assert set(ledger.scalars(select(SaleItem.code).where(identifier_condition('%_')))) == {'P%_'}
    assert set(ledger.scalars(select(SaleItem.code).where(product_search_condition('Red shoe')))) == {'001'}


def test_dynamics_only_counts_selected_lines_and_unique_checks(ledger):
    rows = sales_dynamics_report._sales_rows(date(2026,9,1), date(2026,9,30), 'A', None, article='001, BB')
    result = ledger.execute(select(rows).order_by(rows.c.id)).all()
    assert [(r.id, float(r.total_amount), float(r.items_count)) for r in result] == [(1,50,3),(2,50,1)]


def test_receipt_list_deduplicates_and_paginates_with_filters(ledger, monkeypatch):
    async def conditions(data):
        return [Sale.sale_date>=data.date_from, Sale.sale_date<=data.date_to, Sale.department=='A', identifier_condition('001 BB')]
    monkeypatch.setattr(product_reports, '_conditions', conditions)
    class DB:
        async def scalar(self, query): return ledger.scalar(query)
        async def execute(self, query): return ledger.execute(query)
    request=product_reports.ReportRequest(date_from='2026-09-01', date_to='2026-09-30')
    first=asyncio.run(product_reports.receipts(request,page=1,page_size=1,db=DB()))
    second=asyncio.run(product_reports.receipts(request,page=2,page_size=1,db=DB()))
    assert first['total'] == second['total'] == 2
    assert first['pages'] == 2
    assert [first['items'][0]['id'],second['items'][0]['id']] == [2,1]
    assert float(second['items'][0]['total_amount']) == 90
    assert float(second['items'][0]['selected_amount']) == 50
    assert float(first['items'][0]['selected_amount']) == 50


def test_catalog_identifier_union_keeps_filters_and_deduplicates(monkeypatch):
    calls=[]
    async def search(**kwargs):
        calls.append(kwargs)
        return {'items':[{'code':'001','article':'AA','name':'Red shoe'},{'code':'002','article':'BB','name':'Blue shoe'}]}
    monkeypatch.setattr(product_reports,'search_catalog_products',search)
    request=product_reports.CatalogSearch(identifiers='001,AA BB',filters={'brand':['Brand']},page_size=1)
    result=asyncio.run(product_reports.catalog_products_search(request))
    assert result['total']==2 and result['pages']==2 and len(result['items'])==1
    assert len(calls)==3 and all(c['filters']==request.filters for c in calls)


def test_catalog_identifier_search_follows_remote_pagination(monkeypatch):
    calls=[]
    async def search(**kwargs):
        calls.append(kwargs['page'])
        return {'items':[{'code':f"001-{kwargs['page']}",'name':'Product'}], 'pagination':{'page':kwargs['page'],'pages':2,'page_size':1,'total':2}}
    monkeypatch.setattr(product_reports,'search_catalog_products',search)
    result=asyncio.run(product_reports.catalog_products_search(product_reports.CatalogSearch(identifiers='001')))
    assert result['total']==2
    assert calls==[1,2]
