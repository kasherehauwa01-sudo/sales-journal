from app.services.report_folders import FolderPairs, FolderRequest, folder_selection, resolve_folders
from app.services.product_search import identifier_condition, identifier_tokens
from datetime import date, datetime
from zoneinfo import ZoneInfo
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import Sale, SaleItem
from app.services.report_filters import report_sale_conditions, report_item_condition, report_sale_amount, client_names_condition
from app.services.clients_vr import ClientsVrError
from app.services.sales_client_filters import get_sales_filter_clients
from app.services.sales_dynamics_report import dynamics_comparison_period
from app.services.sales_dynamics_report import (
    align_chart_points,
    chart_groupings,
    calculated_metrics,
    default_grouping,
    effective_period,
    metric_comparison,
)

router = APIRouter(prefix="/reports/sales-dynamics", tags=["Отчеты"])


async def _client_filter(
    db: AsyncSession, manager: str | None, buyer_type: str | None
) -> list[str] | None:
    """Ограничивает ClientsVR клиентами, реально существующими в журнале."""
    try:
        return await get_sales_filter_clients(db, manager, buyer_type)
    except ClientsVrError as exc:
        raise HTTPException(502, str(exc)) from exc


def _conditions(
    start: date,
    end: date,
    department: str | list[str] | None,
    clients: list[str] | None,
    client: str | None = None,
    brands: list[str] | None = None, categories: list[str] | None = None, folders: FolderPairs = None):
    result = [Sale.sale_date >= start, Sale.sale_date <= end]
    if department:
        result.append(Sale.department.in_(department) if isinstance(department, list) else Sale.department == department)
    if clients is not None:
        normalized = [value.strip().lower() for value in clients]
        result.append(
            client_names_condition(Sale.client, normalized) if normalized else False
        )
    if client:
        result.append(func.lower(func.trim(Sale.client)) == client.strip().casefold())
    result.extend(report_sale_conditions(brands, categories, folders=folders))
    return result


def _sales_rows(
    start: date,
    end: date,
    department: str | list[str] | None,
    clients: list[str] | None,
    client: str | None = None,
    brands: list[str] | None = None, categories: list[str] | None = None, folders: FolderPairs = None, article: str | None = None):
    """Сначала агрегирует позиции только для отфильтрованных продаж, сохраняя одну строку на чек."""
    return (
        select(
            Sale.id,
            Sale.sale_date,
            (
                func.coalesce(func.sum(SaleItem.quantity * SaleItem.actual_price), 0)
                if identifier_tokens(article)
                else report_sale_amount(brands, categories, folders=folders)
            ).label("total_amount"),
            func.coalesce(func.sum(SaleItem.quantity), 0).label("items_count"),
        )
        .outerjoin(SaleItem, SaleItem.sale_id == Sale.id)
        .where(*_conditions(start, end, department, clients, client, **({"brands": brands} if brands else {}), **({"folders": folders} if folders is not None else {}), **({"categories": categories} if categories else {})), report_item_condition(brands, categories, folders=folders), identifier_condition(article))
        .group_by(
            Sale.id, Sale.sale_date,
            *([] if identifier_tokens(article) else [
                report_sale_amount(brands, categories, folders=folders)
            ]),
        )
        .subquery()
    )


async def _metrics(
    db: AsyncSession,
    start: date,
    end: date,
    department: str | list[str] | None,
    clients: list[str] | None,
    client: str | None = None,
    brands: list[str] | None = None, categories: list[str] | None = None, folders: FolderPairs = None, article: str | None = None):
    sales = _sales_rows(start, end, department, clients, client, brands, categories, folders, article)
    row = (
        await db.execute(
            select(
                func.coalesce(func.sum(sales.c.total_amount), 0),
                func.count(sales.c.id),
                func.coalesce(func.sum(sales.c.items_count), 0),
            )
        )
    ).one()
    return calculated_metrics(float(row[0] or 0), int(row[1] or 0), float(row[2] or 0))


async def _chart(
    db: AsyncSession,
    start: date,
    end: date,
    group_by: str,
    department: str | list[str] | None,
    clients: list[str] | None,
    client: str | None = None,
    all_groupings: bool = False,
    brands: list[str] | None = None, categories: list[str] | None = None, folders: FolderPairs = None, article: str | None = None):
    sales = _sales_rows(start, end, department, clients, client, brands, categories, folders, article)
    bucket = func.date_trunc(
        "day" if all_groupings else group_by, sales.c.sale_date
    ).label("period")
    rows = (
        await db.execute(
            select(
                bucket,
                func.coalesce(func.sum(sales.c.total_amount), 0).label("revenue"),
                func.count(sales.c.id).label("sales_count"),
                func.coalesce(func.sum(sales.c.items_count), 0).label("items_count"),
            )
            .group_by(bucket)
            .order_by(bucket)
        )
    ).all()
    if all_groupings:
        return chart_groupings(rows)
    return [
        {
            "period": row.period.date(),
            **calculated_metrics(
                float(row.revenue or 0),
                int(row.sales_count or 0),
                float(row.items_count or 0),
            ),
        }
        for row in rows
    ]


@router.get("")
async def report(
    date_from: date,
    date_to: date,
    period_kind: str = Query(
        "custom",
        pattern="^(today|yesterday|current_week|previous_week|current_month|previous_month|year|custom)$",
    ),
    group_by: str | None = Query(None, pattern="^(day|week|month)$"),
    department: str | None = None,
    manager: Annotated[list[str] | None, Query()] = None,
    buyer_type: Annotated[list[str] | None, Query()] = None,
    client: str | None = None,
    comparison_mode: str = Query(
        "previous_period", pattern="^(previous_period|previous_year)$"
    ),
    db: AsyncSession = Depends(get_db),
    include_both: Annotated[bool, Query()] = False,
    include_groupings: Annotated[bool, Query()] = False,
    selected_clients: Annotated[
        list[str] | None, Query(alias="clients", max_length=500)
    ] = None,
    brands: Annotated[list[str] | None, Query()] = None, folders: Annotated[FolderPairs, Depends(folder_selection)] = None, categories: Annotated[list[str] | None, Query()] = None,
    departments: Annotated[list[str] | None, Query()] = None,
    article: str | None = None,
):
    # Legacy singular department remains supported for existing callers.
    department_scope = departments if departments is not None else department
    if date_from > date_to:
        raise HTTPException(422, "Дата начала не может быть позже даты окончания")
    today = datetime.now(ZoneInfo(settings.autoload_timezone)).date()
    effective_from, effective_to, warning = effective_period(
        date_from, date_to, period_kind, today
    )
    if effective_from > effective_to:
        raise HTTPException(
            422, warning or "В выбранном периоде пока нет загруженных данных"
        )
    previous_from, previous_to = dynamics_comparison_period(
        effective_from, effective_to, comparison_mode, period_kind
    )
    grouping = group_by or default_grouping(effective_from, effective_to)
    clients = await _client_filter(db, manager, buyer_type)
    if selected_clients:
        chosen = {value.strip().lower() for value in selected_clients if value.strip()}
        allowed = (
            None if clients is None else {value.strip().lower() for value in clients}
        )
        clients = sorted(chosen if allowed is None else chosen & allowed)
    current = await _metrics(
        db, effective_from, effective_to, department_scope, clients, client,
        **({"brands": brands} if brands else {}), **({"folders": folders} if folders is not None else {}), **({"categories": categories} if categories else {}), **({"article": article} if article else {}),
    )
    current_points = await _chart(
        db,
        effective_from,
        effective_to,
        grouping,
        department_scope,
        clients,
        client,
        **({"all_groupings": True} if include_groupings else {}),
     **({"brands": brands} if brands else {}), **({"folders": folders} if folders is not None else {}), **({"categories": categories} if categories else {}), **({"article": article} if article else {}))
    comparisons = {}
    for mode in (
        ("previous_period", "previous_year") if include_both else (comparison_mode,)
    ):
        start, end = dynamics_comparison_period(
            effective_from, effective_to, mode, period_kind
        )
        previous = await _metrics(db, start, end, department_scope, clients, client, **({"brands": brands} if brands else {}), **({"folders": folders} if folders is not None else {}), **({"categories": categories} if categories else {}), **({"article": article} if article else {}))
        previous_points = await _chart(
            db,
            start,
            end,
            grouping,
            department_scope,
            clients,
            client,
            **({"all_groupings": True} if include_groupings else {}),
         **({"brands": brands} if brands else {}), **({"folders": folders} if folders is not None else {}), **({"categories": categories} if categories else {}), **({"article": article} if article else {}))
        comparisons[mode] = {
            "period": {"start": start, "end": end},
            "metrics": {
                key: metric_comparison(current[key], previous[key]) for key in current
            },
            "chart": {
                "group_by": grouping,
                "points": align_chart_points(
                    current_points[grouping] if include_groupings else current_points,
                    previous_points[grouping] if include_groupings else previous_points,
                ),
            },
        }
        if include_groupings:
            comparisons[mode]["chart_groupings"] = {
                key: {
                    "group_by": key,
                    "points": align_chart_points(
                        current_points[key], previous_points[key]
                    ),
                }
                for key in ("day", "week", "month")
            }
    primary = comparisons[comparison_mode]
    result = {
        "period": {"start": effective_from, "end": effective_to},
        "requested_period": {"start": date_from, "end": date_to},
        "warning": warning,
        "previous_period": primary["period"],
        "metrics": primary["metrics"],
        "chart": primary["chart"],
    }
    if include_groupings:
        result["chart_groupings"] = primary["chart_groupings"]
    if include_both:
        result["comparisons"] = comparisons
    return result


@router.get("/client-options")
async def client_options(
    search: str = Query(min_length=2, max_length=200),
    limit: int = Query(20, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
):
    value = f"%{search.strip()}%"
    query = (
        select(Sale.client)
        .where(
            Sale.client.is_not(None),
            func.length(func.trim(Sale.client)) > 0,
            Sale.client.ilike(value),
        )
        .distinct()
        .order_by(Sale.client)
        .limit(limit)
    )
    return list((await db.scalars(query)).all())


@router.get("/client-directory")
async def client_directory(
    search: Annotated[str, Query(max_length=200)] = "",
    after: Annotated[str | None, Query(max_length=500)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    db: AsyncSession = Depends(get_db),
):
    key = func.lower(func.trim(Sale.client))
    query = select(
        key.label("key"), func.min(func.trim(Sale.client)).label("name")
    ).where(Sale.client.is_not(None), func.trim(Sale.client) != "")
    if search.strip():
        query = query.where(key.contains(search.strip().lower(), autoescape=True))
    if after:
        query = query.where(key > after)
    rows = (await db.execute(query.group_by(key).order_by(key).limit(limit + 1))).all()
    page = rows[:limit]
    return {
        "items": [row.name for row in page],
        "next_cursor": page[-1].key if len(rows) > limit else None,
    }
