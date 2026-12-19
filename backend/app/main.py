"""FastAPI application entry point for the RDC Accounts Suite."""

import logging
import os
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles

from app import audit_middleware, client_context, config, console_logging, database, http_middleware
from app.public_messages import PUBLIC_ISSUE_MESSAGE
from app.routers import (
    admin_routes,
    branding,
    auth_routes,
    closing_period,
    creditors_ageing,
    creditors_mailer,
    debtors_mailer,
    erp_converter,
    gst_invoice_adder,
    iocl_balance,
    invoice_booking_tracker,
    gstr2b,
    hsbc_tradepay,
    sales_invoices,
    dms_downloader,
    hundi_separator,
    iocl_reco,
    bank_reco,
    rdc_balance_reminder,
    lc_stamper,
    job_control,
    rdc_payables,
    rdc_sales_register,
    settings_routes,
    system_admin_routes,
    trial_balance,
    trial_balance_formatter,
    unaccounted_txn,
    unapplied_receipts,
    unidentified_entries,
    untagged_invoices_report,
    ultrafine_balance_confirmation,
    ultrafine_fse_reminder,
    ultrafine_cashflow,
    ultrafine_payment_reminder,
)

# Every application log line - startup/shutdown, uvicorn's own request/error
# logs, scheduler ticks, unhandled tracebacks - goes to both the console and
# a rotating file under logs/app.log, so a run that only shows a console
# briefly (double-click, Task Scheduler, a crash before anyone can read it)
# still leaves a durable trail on disk. This is separate from the granular
# per-action MySQL audit_log table (see app/audit_middleware.py), which now
# also mirrors to logs/audit.log.
_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
_file_handler = RotatingFileHandler(
    config.LOGS_DIR / f"app-api-{os.getpid()}.log",
    maxBytes=10_000_000,
    backupCount=10,
    encoding="utf-8",
)
_file_handler.setFormatter(logging.Formatter(_LOG_FORMAT))

_console_handler = logging.StreamHandler()
_console_handler.setFormatter(logging.Formatter(_LOG_FORMAT))
# The console copy is written by a background thread (see app/console_logging.py): a paused console window must
# never be able to freeze the API.
logging.basicConfig(
    level=logging.INFO, format=_LOG_FORMAT, handlers=[console_logging.non_blocking(_console_handler), _file_handler],
)
logger = logging.getLogger(__name__)


def _attach_file_logging_to_uvicorn() -> None:
    """uvicorn applies its own dictConfig for the "uvicorn"/"uvicorn.error"/
    "uvicorn.access" loggers during startup - AFTER this module is imported -
    which resets their handlers and sets propagate=False, silently dropping
    whatever was attached at import time. Attaching here instead, from the
    lifespan startup hook (which runs after uvicorn's own logging setup),
    is what actually sticks."""
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        target_logger = logging.getLogger(name)
        if _file_handler not in target_logger.handlers:
            target_logger.addHandler(_file_handler)
    # uvicorn writes its startup and access lines to the console itself; make those non-blocking too
    console_logging.make_loggers_non_blocking("uvicorn", "uvicorn.error", "uvicorn.access")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _attach_file_logging_to_uvicorn()
    database.init_db()
    audit_middleware.log_event("server.start")
    try:
        yield
    finally:
        audit_middleware.log_event("server.stop")


app = FastAPI(
    title="RDC Accounts Suite",
    docs_url="/api/docs" if config.ENABLE_API_DOCS else None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if config.ENABLE_API_DOCS else None,
    lifespan=lifespan,
)

# No CORS middleware: the built frontend is served same-origin from this
# same FastAPI process (StaticFiles mount below), and local dev proxies
# /api through Vite to this server too - so every real request is
# same-origin and a permissive CORS policy would just be unused attack
# surface for a cookie-session app.

app.middleware("http")(audit_middleware.audit_middleware)
app.middleware("http")(http_middleware.security_and_performance_middleware)
app.middleware("http")(client_context.client_tab_context_middleware)
app.add_middleware(GZipMiddleware, minimum_size=1_024, compresslevel=5)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Last-resort safety net for anything a route/job didn't already turn
    into a proper HTTPException. Without this, an unexpected bug (a bare
    KeyError, an AttributeError, etc.) would leak Starlette's raw default
    500 page - including, on /api/* routes, whatever the exception's own
    str() happens to say - straight to the user. This only ever runs for
    exceptions that AREN'T already an HTTPException: FastAPI's own
    HTTPException handler is more specific and always wins for those, so
    every existing `raise HTTPException(...)` across the app keeps behaving
    exactly as before."""
    logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            status_code=500,
            content={"detail": PUBLIC_ISSUE_MESSAGE},
        )
    raise exc


@app.get("/api/health", include_in_schema=False)
def health():
    """Trivial liveness probe - deliberately does not touch the database or
    any external service, so it still reports honestly even if MySQL/Oracle
    is down, rather than hanging on a dependency this endpoint isn't meant
    to check."""
    return {"status": "ok"}


app.include_router(auth_routes.router)
app.include_router(admin_routes.router)
app.include_router(branding.router)
app.include_router(system_admin_routes.router)
app.include_router(system_admin_routes.appearance_router)
app.include_router(settings_routes.router)
app.include_router(job_control.router)
app.include_router(erp_converter.router)
app.include_router(rdc_payables.router)
app.include_router(unaccounted_txn.router)
app.include_router(trial_balance.router)
app.include_router(gstr2b.router)
app.include_router(unapplied_receipts.router)
app.include_router(ultrafine_balance_confirmation.router)
app.include_router(gst_invoice_adder.router)
app.include_router(ultrafine_payment_reminder.router)
app.include_router(ultrafine_fse_reminder.router)
app.include_router(ultrafine_cashflow.router)
app.include_router(closing_period.router)
app.include_router(iocl_balance.router)
app.include_router(invoice_booking_tracker.router)
app.include_router(creditors_ageing.router)
app.include_router(trial_balance_formatter.router)
app.include_router(untagged_invoices_report.router)
app.include_router(debtors_mailer.router)
app.include_router(creditors_mailer.router)
app.include_router(rdc_sales_register.router)
app.include_router(unidentified_entries.router)
app.include_router(lc_stamper.router)
app.include_router(hsbc_tradepay.router)
app.include_router(sales_invoices.router)
app.include_router(dms_downloader.router)
app.include_router(hundi_separator.router)
app.include_router(iocl_reco.router)
app.include_router(bank_reco.router)
app.include_router(rdc_balance_reminder.router)

# Serve the built React app's JS/CSS bundles directly.
app.mount("/assets", StaticFiles(directory=str(config.STATIC_DIR / "assets")), name="static-assets")

_INDEX_HTML = config.STATIC_DIR / "index.html"
_FAVICON_SVG = config.STATIC_DIR / "favicon.svg"


@app.get("/favicon.svg", include_in_schema=False)
def favicon():
    """Serve the suite icon outside the SPA fallback."""
    return FileResponse(_FAVICON_SVG, media_type="image/svg+xml")


# Catch-all SPA fallback, registered LAST so every /api/* route above (and
# the /assets mount) takes precedence. React Router does its own client-side
# routing, so any path that isn't an API call or a built asset - including a
# hard refresh or a shared link to e.g. /tools/rdc-payables - must still
# return index.html and let the SPA take over, not a raw 404.
@app.get("/{full_path:path}")
def spa_fallback(full_path: str):
    if full_path == "api" or full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API route not found")
    return FileResponse(_INDEX_HTML)
