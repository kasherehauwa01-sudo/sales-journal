import asyncio, logging
from contextlib import asynccontextmanager
from contextlib import suppress
from fastapi import FastAPI, Depends
from fastapi.middleware.cors import CORSMiddleware
from app.config import settings
from app.database import engine, get_db
from app.routers.analytics_signals import router as analytics_signals_router
from app.routers import catalog_sync,access,analytics,calltrack_integration,category_analytics_report,ftp,horeca_reports,imports,integrations,meta,product_analytics,product_reports,promotion_candidates_report,rfm_report,sales,sales_dynamics_report,store_analytics_report,settings as settings_router,settings_auth
from app.services.background_workers import run as background_workers
from app.services.mtls_usage import record_mtls_usage
logging.basicConfig(level=settings.log_level,format="%(asctime)s %(levelname)s %(name)s %(message)s")
log=logging.getLogger(__name__)
@asynccontextmanager
async def lifespan(app):
 # Session ownership spans the entire runtime, not just startup preflight.
 # A schema job fails closed while any new-version backend is alive.
 from app.services.source_control import advisory
 from start_backend import DEFAULT_REVISION, SCHEMA_LOCK, StartupBlocked, revision
 try:
  async with advisory(engine, key=SCHEMA_LOCK, shared=True, wait=False) as connection:
   if connection is not None:
    current = await connection.run_sync(revision)
    await connection.commit()
    if current != DEFAULT_REVISION:
     raise StartupBlocked(f"Runtime schema revision differs: {current} != {DEFAULT_REVISION}")
   task=asyncio.create_task(background_workers())
   log.info("Запуск приложения")
   try:
    yield
   finally:
    task.cancel()
    with suppress(asyncio.CancelledError):await task
 finally:
  await engine.dispose()

app=FastAPI(title=settings.app_name,root_path=settings.base_path,docs_url="/api/docs",openapi_url="/api/openapi.json",lifespan=lifespan)
app.include_router(analytics_signals_router, prefix="/api")
app.add_middleware(CORSMiddleware,allow_origins=settings.origins,allow_credentials=True,allow_methods=["*"],allow_headers=["*"])
@app.middleware("http")
async def mtls_usage(request,call_next):
 try:await record_mtls_usage(request.headers)
 except Exception:log.exception("Не удалось обновить last_used_at mTLS-устройства")
 return await call_next(request)
for router in (catalog_sync.router,sales.router,imports.router,analytics.router,meta.router,ftp.router,integrations.router,calltrack_integration.router,product_reports.router,product_analytics.router,promotion_candidates_report.router,rfm_report.router,sales_dynamics_report.router,store_analytics_report.router,category_analytics_report.router,horeca_reports.router,settings_router.router,settings_auth.router,access.router):app.include_router(router,prefix="/api")
@app.get("/api/health")
async def health():return {"status":"ok"}

from app.routers.analytics_delivery import router as analytics_delivery_router
app.include_router(analytics_delivery_router, prefix="/api")

from app.routers.churn_scenario import router as churn_scenario_router
app.include_router(churn_scenario_router, prefix="/api")
from app.routers.sales_control import router as sales_control_router
app.include_router(sales_control_router,prefix='/api')

from app.routers.category_seasonality_report import router as category_seasonality_router
app.include_router(category_seasonality_router, prefix="/api")


@app.get("/api/health/rfm")
async def rfm_health(db=Depends(get_db)):
 from fastapi.responses import JSONResponse
 from fastapi.encoders import jsonable_encoder
 from app.services.rfm_snapshot import refresh_status
 try:
  async with asyncio.timeout(5):
   status = await refresh_status(db)
  # A connection/permission failure can prevent persisting the error itself.
  # Expose local worker failure too; never fabricate durable attempt counters.
  from app.services.background_workers import observations
  worker = observations.get("rfm_cleanup", {})
  worker_error = worker.get("state") == "error" and status["cleanup"]["cleanup_pending"]
  if worker_error:
   status["cleanup_status"] = "error"
   status["cleanup_worker_error"] = worker.get("error_code") or "cleanup_unavailable"
  degraded = status["cleanup_status"] == "error" or status["calculated_at"] is None
  return JSONResponse(jsonable_encoder({"status": "degraded" if degraded else "ok", **status}),
                      status_code=503 if degraded else 200)
 except Exception:
  log.exception("RFM health unavailable")
  return JSONResponse({"status":"unavailable", "publication_status":"unknown", "cleanup_status":"unknown"},status_code=503)
