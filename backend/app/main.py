import asyncio, logging
from contextlib import asynccontextmanager
from contextlib import suppress
from fastapi import FastAPI, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.config import settings
from app.database import engine, get_db
from app.routers.analytics_signals import router as analytics_signals_router
from app.routers import catalog_sync,access,analytics,calltrack_integration,category_analytics_report,ftp,horeca_reports,imports,integrations,meta,product_analytics,product_reports,promotion_candidates_report,rfm_report,sales,sales_dynamics_report,store_analytics_report,settings as settings_router,settings_auth
from app.services.background_workers import run as background_workers
from app.services.mtls_usage import record_mtls_usage
from app.services.runtime_lock import RuntimeLock, RuntimeLockLost
logging.basicConfig(level=settings.log_level,format="%(asctime)s %(levelname)s %(name)s %(message)s")
log=logging.getLogger(__name__)
@asynccontextmanager
async def lifespan(app):
 # The dedicated session is never replaced during the lifetime of this process.
 from app.services.source_control import advisory, finish_cleanup
 from start_backend import DEFAULT_REVISION, SCHEMA_LOCK, StartupBlocked, revision
 app.state.runtime_lock = None
 try:
  async with advisory(engine, key=SCHEMA_LOCK, shared=True, wait=False) as connection:
   lease = None
   if connection is not None:
    current = await connection.run_sync(revision)
    await connection.commit()
    if current != DEFAULT_REVISION:
     raise StartupBlocked(f"Runtime schema revision differs: {current} != {DEFAULT_REVISION}")
    lease = RuntimeLock(engine, connection, SCHEMA_LOCK)
    await lease.identify()
    app.state.runtime_lock = lease
    lease.install()
   worker = asyncio.create_task(background_workers())
   monitor = asyncio.create_task(lease.monitor(worker)) if lease else None
   log.info("Запуск приложения")
   try:
    yield
   finally:
    async def stop_runtime():
     try:
      if monitor:
       monitor.cancel()
       with suppress(asyncio.CancelledError):
        await monitor
     finally:
      worker.cancel()
      try:
       with suppress(asyncio.CancelledError):
        await worker
      finally:
       if lease:
        lease.remove()
        if lease.lost.is_set():
         await connection.invalidate()
       app.state.runtime_lock = None

    await finish_cleanup(stop_runtime())
 finally:
  await engine.dispose()


def runtime_unavailable():
 return JSONResponse({
  "status": "unavailable",
  "runtime_lock": "lost",
  "publication_status": "unknown",
  "cleanup_status": "unknown",
 }, status_code=503)

app=FastAPI(title=settings.app_name,root_path=settings.base_path,docs_url="/api/docs",openapi_url="/api/openapi.json",lifespan=lifespan)
app.include_router(analytics_signals_router, prefix="/api")
app.add_middleware(CORSMiddleware,allow_origins=settings.origins,allow_credentials=True,allow_methods=["*"],allow_headers=["*"])
@app.middleware("http")
async def mtls_usage(request,call_next):
 lease = getattr(request.app.state, "runtime_lock", None)
 if lease is not None and lease.lost.is_set():
  return runtime_unavailable()
 try:
  try:
   await record_mtls_usage(request.headers)
  except RuntimeLockLost:
   raise
  except Exception:
   log.exception("Не удалось обновить last_used_at mTLS-устройства")
  return await call_next(request)
 except RuntimeLockLost:
  return runtime_unavailable()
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
  lease = getattr(app.state, "runtime_lock", None)
  status["runtime_lock"] = "held" if lease is not None else "not_monitored"
  degraded = status["cleanup_status"] == "error" or status["calculated_at"] is None
  return JSONResponse(jsonable_encoder({"status": "degraded" if degraded else "ok", **status}),
                      status_code=503 if degraded else 200)
 except RuntimeLockLost:
  return runtime_unavailable()
 except Exception:
  log.exception("RFM health unavailable")
  return JSONResponse({"status":"unavailable", "publication_status":"unknown", "cleanup_status":"unknown"},status_code=503)
