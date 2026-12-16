from app.services.report_folders import FolderRequest, folder_item_condition, resolve_folders
from typing import Literal
from app.services.product_comparisons import comparison_modes, complete_points, align_comparisons
from app.services.product_search import product_search_condition, identifier_tokens
from datetime import date,timedelta
from io import BytesIO
from fastapi import APIRouter,Depends,HTTPException,Query,Response
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from pydantic import BaseModel,Field
from sqlalchemy import delete,distinct,func,or_,select
from sqlalchemy.ext.asyncio import AsyncSession
from app.database import get_db
from app.services.report_execution import ReportRoute, get_report_db
from app.services.product_analytics_runtime import ensure_headroom
from app.models import ProductReportSet,Sale,SaleItem
from app.services.clients_vr import ClientsVrError,get_buyer_type_clients,get_client_managers,get_manager_clients
from app.services.report_filters import client_names_condition, brand_item_condition, array_membership
from app.services.sales_client_filters import selected_values
from app.services.report_periods import comparison_period
from app.services.product_report_utils import localized_summary_rows,normalize_identifier as _norm,percent_change as _change,product_key as _product_key
from app.services.vrcatalog import VrCatalogError,get_catalog_brands,get_catalog_tree,get_product_filter_options,get_product_filters,search_catalog_products

router=APIRouter(route_class=ReportRoute,prefix="/reports/product-sales",tags=["Отчеты"])

class ProductRef(BaseModel):article:str|None=None;code:str|None=None;name:str;image_url:str|None=None
class ReportRequest(FolderRequest):
 comparison_modes:list[Literal["previous_period","previous_year"]]=Field(default_factory=list)
 date_from:date;date_to:date;brands:list[str]=Field(default_factory=list);manager: str | list[str] | None=None;buyer_type: str | list[str] | None=None;departments:list[str]=Field(default_factory=list);products:list[ProductRef]=Field(default_factory=list);compare:bool=False;comparison_mode:str=Field("previous_period",pattern="^(previous_period|previous_year)$")
class DetailRequest(ReportRequest):product:ProductRef
class SetIn(BaseModel):name:str=Field(min_length=1,max_length=255);products:list[ProductRef]
class CatalogSearch(BaseModel):identifiers:str="";filters:dict[str,list[str]]=Field(default_factory=dict);search:str="";page:int=Field(1,ge=1);page_size:int=Field(50,ge=1,le=500)

def _product_condition(products):
    # One pass and one normalized identity per selected product. Preserve the
    # original precedence and matching semantics: code, otherwise article/name.
    codes, articles, names = set(), set(), set()
    for index, product in enumerate(products):
        if index % 1024 == 0:
            ensure_headroom()
        code = _norm(product.code)
        article = _norm(product.article) if not code else ""
        if code:
            codes.add(code)
        elif article:
            articles.add(article)
        else:
            names.add(_norm(product.name))
    parts = []
    for column, values, label in (
        (SaleItem.code, codes, "product_codes"),
        (SaleItem.article, articles, "product_articles"),
        (SaleItem.name, names, "product_names"),
    ):
        if values:
            parts.append(array_membership(func.lower(func.trim(column)), sorted(values), parameter_name=label))
    return or_(*parts) if parts else None


async def _conditions(data:ReportRequest,start=None,end=None):
 conditions=[Sale.sale_date>=(start or data.date_from),Sale.sale_date<=(end or data.date_to)]
 conditions.append(brand_item_condition(data.brands, await resolve_folders(data.folders)))
 if data.departments:conditions.append(array_membership(Sale.department, data.departments, parameter_name="report_departments"))
 product_condition=_product_condition(data.products)
 if product_condition is None:
  if not data.folders:conditions.append(False)
 else:conditions.append(product_condition)
 for value, loader in ((data.manager, get_manager_clients), (data.buyer_type, get_buyer_type_clients)):
  if value:
   try:
    clients=[]
    for selected in selected_values(value):clients.extend(await loader(selected))
   except ClientsVrError as exc:raise HTTPException(502,str(exc)) from exc
   conditions.append(client_names_condition(Sale.client, clients))
 return conditions

@router.get("/products/search")
async def search_products(search:str="",page:int=Query(1,ge=1),page_size:int=Query(50,ge=1,le=200),db:AsyncSession=Depends(get_report_db)):
 base=select(SaleItem.article,SaleItem.code,SaleItem.name).group_by(SaleItem.article,SaleItem.code,SaleItem.name)
 if search.strip():
  base=base.where(product_search_condition(search))
 total=await db.scalar(select(func.count()).select_from(base.subquery())) or 0
 rows=(await db.execute(base.order_by(SaleItem.name).offset((page-1)*page_size).limit(page_size))).all()
 return {"items":[{"key":_product_key(*row),"article":row[0],"code":row[1],"name":row[2]} for row in rows],"total":total,"page":page,"page_size":page_size,"pages":max(1,(total+page_size-1)//page_size)}

def _summary_query(conditions):
    # Collapse matching positions to one row per receipt before DISTINCT client
    # counting. No wide sales projection, product join duplication or per-SKU
    # query fan-out. Nullable prices, returns and raw client identity are retained.
    receipts = select(
        Sale.id.label("sale_id"), Sale.client.label("client"),
        func.sum(SaleItem.quantity * SaleItem.actual_price).label("revenue"),
        func.sum(SaleItem.quantity).label("units"),
        func.sum(SaleItem.quantity * SaleItem.base_price).label("base"),
    ).select_from(SaleItem).join(Sale, Sale.id == SaleItem.sale_id).where(
        *conditions
    ).group_by(Sale.id, Sale.client).subquery("product_receipts")
    return select(
        func.coalesce(func.sum(receipts.c.revenue), 0).label("revenue"),
        func.coalesce(func.sum(receipts.c.units), 0).label("units"),
        func.count(receipts.c.sale_id).label("checks"),
        func.count(distinct(receipts.c.client)).label("clients"),
        func.coalesce(func.sum(receipts.c.base), 0).label("base"),
    )


async def _summary(data, db, start=None, end=None):
    conditions = await _conditions(data, start, end)
    row = (await db.execute(_summary_query(conditions))).one()
    rev, qty, checks, clients, base = float(row[0]), float(row[1]), row[2], row[3], float(row[4])
    discount = base - rev
    return {"revenue":rev, "units":qty, "checks":checks, "clients":clients,
            "average_price":rev/qty if qty else 0, "items_per_check":qty/checks if checks else 0,
            "discount_amount":discount, "average_discount":discount/base*100 if base else 0}

@router.post("/summary")
async def summary(data:ReportRequest,db:AsyncSession=Depends(get_report_db)):
 modes=comparison_modes(data)
 current=await _summary(data,db)
 comparisons={}
 for mode in modes:
  start,end=comparison_period(data.date_from,data.date_to,mode)
  previous=await _summary(data,db,start,end)
  comparisons[mode]={"previous":previous,"changes":{key:{"absolute":current[key]-previous[key],"percent":_change(current[key],previous[key])} for key in current},"period":{"start":start,"end":end}}
 primary=comparisons.get(modes[0]) if modes else None
 return {"current":current,"previous":primary["previous"] if primary else None,"changes":primary["changes"] if primary else None,"period":{"start":data.date_from,"end":data.date_to},"comparison_period":primary["period"] if primary else None,"comparisons":comparisons}

async def _products(data,db,start=None,end=None):
 c=await _conditions(data,start,end);revenue=func.sum(SaleItem.quantity*SaleItem.actual_price);units=func.sum(SaleItem.quantity);base=func.sum(SaleItem.quantity*SaleItem.base_price)
 q=select(SaleItem.article,SaleItem.code,SaleItem.name,units.label("units"),revenue.label("revenue"),func.count(distinct(Sale.id)).label("checks"),func.count(distinct(Sale.client)).label("clients"),(revenue/func.nullif(units,0)).label("average_price"),(base-revenue).label("discount_amount"),((base-revenue)/func.nullif(base,0)*100).label("average_discount"),func.max(Sale.sale_date).label("last_sale")).join(Sale,Sale.id==SaleItem.sale_id).where(*c).group_by(SaleItem.article,SaleItem.code,SaleItem.name)
 rows=(await db.execute(q)).all();total=sum(float(x.revenue or 0) for x in rows)
 return [{**dict(x._mapping),"key":_product_key(x.article,x.code,x.name),"units":float(x.units or 0),"revenue":float(x.revenue or 0),"average_price":float(x.average_price or 0),"discount_amount":float(x.discount_amount or 0),"average_discount":float(x.average_discount or 0),"revenue_share":float(x.revenue or 0)/total*100 if total else 0} for x in rows]
@router.post("/products")
async def products(data:ReportRequest,sort_by:str="revenue",sort_dir:str="desc",page:int=Query(1,ge=1),page_size:int=Query(100,ge=1,le=500),db:AsyncSession=Depends(get_report_db),full:bool=False):
 current=await _products(data,db)
 comparisons={mode:{x["key"]:x for x in await _products(data,db,*comparison_period(data.date_from,data.date_to,mode))} for mode in comparison_modes(data)}
 for item in current:
  for mode,previous_by in comparisons.items():
   old=previous_by.get(item["key"],{})
   for metric in ("revenue","units","checks"):item[f"{mode}_{metric}"]=old.get(metric,0)
  primary=next(iter(comparisons.values()),{})
  old=primary.get(item["key"],{})
  item["previous_revenue"]=old.get("revenue",0);item["previous_units"]=old.get("units",0);item["revenue_change_percent"]=_change(item["revenue"],item["previous_revenue"]);item["units_change_percent"]=_change(item["units"],item["previous_units"])
 allowed={"revenue","units","checks","clients","average_price","discount_amount","last_sale"};key=sort_by if sort_by in allowed else "revenue";current.sort(key=lambda x:(x[key] is not None,x[key]),reverse=sort_dir=="desc")
 start=(page-1)*page_size;return {"items":current if full else current[start:start+page_size],"total":len(current),"page":page,"pages":max(1,(len(current)+page_size-1)//page_size)}

async def _dynamics_points(data, group_by, db, start, end):
 c=await _conditions(data,start,end);period=func.date_trunc(group_by,Sale.sale_date).label("period")
 q=select(period,func.sum(SaleItem.quantity*SaleItem.actual_price).label("revenue"),func.sum(SaleItem.quantity).label("units")).join(Sale,Sale.id==SaleItem.sale_id).where(*c).group_by(period).order_by(period)
 rows=[{"period":x.period.date(),"revenue":float(x.revenue or 0),"units":float(x.units or 0)} for x in (await db.execute(q))]
 return complete_points(rows,start,end,group_by)

@router.post("/dynamics")
async def dynamics(data:ReportRequest,group_by:str=Query("day",pattern="^(day|week|month)$"),db:AsyncSession=Depends(get_report_db)):
 current=await _dynamics_points(data,group_by,db,data.date_from,data.date_to)
 comparisons={}
 for mode in comparison_modes(data):
  start,end=comparison_period(data.date_from,data.date_to,mode)
  comparisons[mode]=await _dynamics_points(data,group_by,db,start,end)
 return align_comparisons(current,comparisons)

async def _departments(data,db):
 c=await _conditions(data);q=select(Sale.department,func.sum(SaleItem.quantity*SaleItem.actual_price),func.sum(SaleItem.quantity),func.count(distinct(Sale.id)),func.count(distinct(Sale.client))).join(Sale,Sale.id==SaleItem.sale_id).where(*c).group_by(Sale.department).order_by(func.sum(SaleItem.quantity*SaleItem.actual_price).desc())
 return [{"department":x[0],"revenue":float(x[1] or 0),"units":float(x[2] or 0),"checks":x[3],"clients":x[4]} for x in (await db.execute(q))]

@router.post("/departments")
async def departments(data:ReportRequest,db:AsyncSession=Depends(get_report_db)):
 current=await _departments(data,db)
 by_department={row["department"]:row for row in current}
 for mode in comparison_modes(data):
  start,end=comparison_period(data.date_from,data.date_to,mode)
  previous=await _departments(data.model_copy(update={"date_from":start,"date_to":end}),db)
  for old in previous:
   row=by_department.setdefault(old["department"],{"department":old["department"],"revenue":0,"units":0,"checks":0,"clients":0})
   row[f"{mode}_revenue"]=old["revenue"]
 for row in by_department.values():
  for mode in comparison_modes(data):row.setdefault(f"{mode}_revenue",0)
 return list(by_department.values())

@router.post("/managers")
async def managers(data:ReportRequest,db:AsyncSession=Depends(get_report_db)):
 c=await _conditions(data);q=select(Sale.client,func.sum(SaleItem.quantity*SaleItem.actual_price),func.sum(SaleItem.quantity),func.count(distinct(Sale.id))).join(Sale,Sale.id==SaleItem.sale_id).where(*c).group_by(Sale.client);rows=(await db.execute(q)).all()
 if isinstance(data.manager,str):
  return [{"manager":data.manager,"revenue":sum(float(x[1] or 0) for x in rows),"units":sum(float(x[2] or 0) for x in rows),"checks":sum(x[3] for x in rows),"clients":sum(1 for x in rows if x[0])}] if rows else []
 try:mapping=await get_client_managers()
 except ClientsVrError as exc:raise HTTPException(502,str(exc)) from exc
 totals={}
 for client,revenue,units,checks in rows:
  manager=mapping.get(_norm(client),"Нет менеджера");item=totals.setdefault(manager,{"manager":manager,"revenue":0.0,"units":0.0,"checks":0,"clients":0});item["revenue"]+=float(revenue or 0);item["units"]+=float(units or 0);item["checks"]+=checks;item["clients"]+=1 if client else 0
 return sorted(totals.values(),key=lambda x:-x["revenue"])

@router.post("/receipts")
async def receipts(data:ReportRequest,page:int=Query(1,ge=1),page_size:int=Query(50,ge=1,le=200),db:AsyncSession=Depends(get_report_db)):
 conditions=await _conditions(data)
 matching=select(SaleItem.sale_id,func.coalesce(func.sum(SaleItem.quantity*SaleItem.actual_price),0).label("selected_amount")).join(Sale,Sale.id==SaleItem.sale_id).where(*conditions).group_by(SaleItem.sale_id).subquery()
 base=select(Sale.id,Sale.sale_date,Sale.document_number,Sale.client,Sale.department,Sale.total_amount,matching.c.selected_amount).join(matching,matching.c.sale_id==Sale.id)
 total=await db.scalar(select(func.count()).select_from(base.subquery())) or 0
 rows=(await db.execute(base.order_by(Sale.sale_date.desc(),Sale.id.desc()).offset((page-1)*page_size).limit(page_size))).all()
 return {"items":[dict(row._mapping) for row in rows],"total":total,"page":page,"pages":max(1,(total+page_size-1)//page_size)}

@router.post("/details")
async def details(data:DetailRequest,page:int=Query(1,ge=1),page_size:int=Query(50,ge=1,le=200),db:AsyncSession=Depends(get_report_db),full:bool=False):
 scoped=ReportRequest(**data.model_dump(exclude={"product","products"}),products=[data.product]);c=await _conditions(scoped);q=select(Sale.id,Sale.sale_date,Sale.document_number,Sale.client,Sale.department,SaleItem.quantity,(SaleItem.quantity*SaleItem.actual_price).label("amount"),SaleItem.actual_price,((SaleItem.base_price-SaleItem.actual_price)/func.nullif(SaleItem.base_price,0)*100).label("discount")).join(Sale,Sale.id==SaleItem.sale_id).where(*c).order_by(Sale.sale_date.desc());total=await db.scalar(select(func.count()).select_from(q.subquery())) or 0;rows=(await db.execute(q if full else q.offset((page-1)*page_size).limit(page_size))).all()
 try:mapping=await get_client_managers()
 except ClientsVrError as exc:raise HTTPException(502,str(exc)) from exc
 return {"items":[{**dict(x._mapping),"manager":mapping.get(_norm(x.client),"Нет менеджера"),"quantity":float(x.quantity),"amount":float(x.amount or 0),"actual_price":float(x.actual_price or 0),"discount":float(x.discount or 0)} for x in rows],"total":total,"page":page,"pages":max(1,(total+page_size-1)//page_size)}

@router.get("/sets")
async def sets(db:AsyncSession=Depends(get_db)):
 rows=(await db.scalars(select(ProductReportSet).order_by(ProductReportSet.name))).all();return [{"id":row.id,"name":row.name,"products":[{**item,"key":_product_key(item.get("article"),item.get("code"),item.get("name"))} for item in row.products]} for row in rows]
@router.post("/sets")
async def create_set(data:SetIn,db:AsyncSession=Depends(get_db)):
 row=ProductReportSet(name=data.name.strip(),products=[x.model_dump() for x in data.products]);db.add(row)
 try:await db.commit();await db.refresh(row)
 except Exception as exc:await db.rollback();raise HTTPException(409,"Набор с таким названием уже существует") from exc
 return row
@router.put("/sets/{set_id}")
async def update_set(set_id:int,data:SetIn,db:AsyncSession=Depends(get_db)):
 row=await db.get(ProductReportSet,set_id)
 if not row:raise HTTPException(404,"Набор не найден")
 row.name=data.name.strip();row.products=[x.model_dump() for x in data.products];await db.commit();await db.refresh(row);return row
@router.delete("/sets/{set_id}",status_code=204)
async def delete_set(set_id:int,db:AsyncSession=Depends(get_db)):await db.execute(delete(ProductReportSet).where(ProductReportSet.id==set_id));await db.commit();return Response(status_code=204)

@router.get("/catalog/filters")
async def catalog_filters():
 try:return await get_product_filters()
 except VrCatalogError as exc:raise HTTPException(502,str(exc)) from exc

@router.get("/catalog/category-tree")
async def catalog_category_tree(db:AsyncSession=Depends(get_db)):
 from app.services.catalog_category_tree import category_tree
 return await category_tree(db)

@router.get("/catalog/tree")
async def catalog_tree():
 try:return await get_catalog_tree()
 except VrCatalogError as exc:raise HTTPException(502,str(exc)) from exc

@router.get("/catalog/brands")
async def catalog_brands(search:str="",page:int=Query(1,ge=1),page_size:int=Query(100,ge=1,le=500)):
 try:return await get_catalog_brands(search=search,page=page,page_size=page_size)
 except VrCatalogError as exc:raise HTTPException(502,str(exc)) from exc

@router.get("/catalog/filters/{filter_key}/options")
async def catalog_filter_options(filter_key:str,search:str="",page:int=Query(1,ge=1),page_size:int=Query(100,ge=1,le=500)):
 try:return await get_product_filter_options(filter_key,search=search,page=page,page_size=page_size)
 except VrCatalogError as exc:raise HTTPException(502,str(exc)) from exc

@router.post("/catalog/products/search")
async def catalog_products_search(data:CatalogSearch):
 try:
  tokens=identifier_tokens(data.identifiers)
  if not tokens:return await search_catalog_products(filters=data.filters,search=data.search,page=data.page,page_size=data.page_size)
  from app.services.vrcatalog import _source
  found={}
  for token in tokens:
   source_page=1
   received=0
   while True:
    payload=await search_catalog_products(filters=data.filters,search=token,page=source_page,page_size=500)
    items=_source(payload)
    for item in items:
     code=str(item.get("code") or item.get("product_code") or "").strip()
     article=str(item.get("article") or item.get("sku") or "").strip()
     name=str(item.get("name") or item.get("title") or "")
     if token not in code.lower() and token not in article.lower():continue
     if data.search.strip() and data.search.strip().lower() not in f"{code} {article} {name}".lower():continue
     found[_product_key(article,code,name)]=item
    received+=len(items)
    meta=payload if isinstance(payload,dict) else {}
    meta=meta.get("pagination") or (meta.get("data") if isinstance(meta.get("data"),dict) else meta)
    meta=meta.get("pagination") or meta
    pages=meta.get("pages",meta.get("total_pages"))
    total=meta.get("total")
    if not items:break
    if pages is not None:
     if source_page>=int(pages):break
    elif total is not None:
     if received>=int(total):break
    elif len(items)<int(meta.get("page_size") or 500):break
    source_page+=1
  items=sorted(found.values(),key=lambda item:str(item.get("name") or item.get("title") or ""))
  total=len(items);offset=(data.page-1)*data.page_size
  return {"items":items[offset:offset+data.page_size],"total":total,"page":data.page,"pages":max(1,(total+data.page_size-1)//data.page_size)}
 except VrCatalogError as exc:raise HTTPException(502,str(exc)) from exc

def _sheet(book,title,headers,rows):
 sheet=book.create_sheet(title);sheet.append(headers)
 for row in rows:sheet.append(list(row))
 sheet.freeze_panes="A2";sheet.auto_filter.ref=sheet.dimensions
 for index,column in enumerate(sheet.columns,1):sheet.column_dimensions[get_column_letter(index)].width=min(40,max(12,max(len(str(cell.value or "")) for cell in column)+2))
@router.post("/export")
async def export(data:ReportRequest,db:AsyncSession=Depends(get_report_db)):
 summary_data=await _summary(data,db);product_data=await _products(data,db);department_data=await departments(data,db);manager_data=await managers(data,db);c=await _conditions(data);detail_q=select(Sale.sale_date,Sale.document_number,Sale.client,Sale.department,SaleItem.quantity,(SaleItem.quantity*SaleItem.actual_price).label("amount"),SaleItem.actual_price,((SaleItem.base_price-SaleItem.actual_price)/func.nullif(SaleItem.base_price,0)*100).label("discount")).join(Sale,Sale.id==SaleItem.sale_id).where(*c).order_by(Sale.sale_date.desc());detail_source=(await db.execute(detail_q)).all()
 try:client_managers=await get_client_managers()
 except ClientsVrError:client_managers={}  # менеджеры в детализации необязательны для формирования Excel
 details_rows=[{**dict(x._mapping),"manager":client_managers.get(_norm(x.client),"Нет менеджера"),"quantity":float(x.quantity),"amount":float(x.amount or 0),"actual_price":float(x.actual_price or 0),"discount":float(x.discount or 0)} for x in detail_source]

 book=Workbook();book.remove(book.active);_sheet(book,"Итоги",["Показатель","Значение"],localized_summary_rows(summary_data));_sheet(book,"Товары",["Артикул","Код","Наименование","Продано","Продажи","Чеков","Клиентов","Средняя цена","Скидка","Средняя скидка","Последняя продажа","Доля"],[(x["article"],x["code"],x["name"],x["units"],x["revenue"],x["checks"],x["clients"],x["average_price"],x["discount_amount"],x["average_discount"],x["last_sale"],x["revenue_share"]) for x in product_data]);_sheet(book,"Менеджеры",["Менеджер","Продажи","Продано","Чеков","Клиентов"],[(x["manager"],x["revenue"],x["units"],x["checks"],x["clients"]) for x in manager_data]);_sheet(book,"Подразделения",["Подразделение","Продажи","Продано","Чеков","Клиентов"],[(x["department"],x["revenue"],x["units"],x["checks"],x["clients"]) for x in department_data]);_sheet(book,"Детализация продаж",["Дата","Документ","Клиент","Менеджер","Подразделение","Количество","Сумма","Цена","Скидка"],[(x["sale_date"],x["document_number"],x["client"],x["manager"],x["department"],x["quantity"],x["amount"],x["actual_price"],x["discount"]) for x in details_rows]);output=BytesIO();book.save(output)
 return Response(output.getvalue(),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":"attachment; filename=product-sales.xlsx"})


@router.get("/catalog/folders")
async def catalog_folders():
 from app.services.report_folders import folder_paths
 return await folder_paths()
