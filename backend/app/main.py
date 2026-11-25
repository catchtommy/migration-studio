import logging
from contextlib import asynccontextmanager

import truststore
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from app.api import (
    account_api, agents_api, auth_api, code_graph_api, contracts_api, copilot_api, data_folder_api, database_api, discovery_api, domains_api, projects_api, runs,
    guardrails_api, settings_api, shared_texts_api, users_api, workflows_api,
)
from app import maintenance
from app.auth import current_user, project_context
from app.config import settings
from app.copilot_service import get_service
from app.db import config as db_config
from app.db.session import NotConfigured, flush_logs, is_configured
from app.orchestrator.runner import get_runner
from app.request_timing import TimingMiddleware
from app.startup import open_database

# Trust the operating system's certificate store (which holds corporate root CAs) for all HTTPS from this process.
truststore.inject_into_ssl()
logging.basicConfig(level=logging.INFO)
SETUP_REQUIRED = {"setup_required": True, "message": "Choose a database on the setup screen first"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    url = db_config.current_url()
    if url is None:
        logging.getLogger(__name__).info("No database configured yet: waiting for setup at /api/database")
    else:
        open_database(url)
    yield
    get_runner().shutdown()
    get_service().shutdown()
    if is_configured():
        flush_logs()  # agents' last log lines, still queued (app/db/session.py)


def require_database() -> None:
    if not is_configured():
        raise HTTPException(503, SETUP_REQUIRED)


app = FastAPI(title="Migration Studio", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"], allow_headers=["*"])
# JSON responses (agents with their instructions, run pages) compressed; event streams are left as they are
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(TimingMiddleware)  # outermost: Server-Timing header and slow-request log (app/request_timing.py)
app.include_router(database_api.router)  # used by the setup screen, before anyone can sign in
app.include_router(auth_api.router, dependencies=[Depends(require_database)])
# Everything else needs a signed-in user; routes that change things also check a permission (app/auth.py).
for router in (settings_api.router, data_folder_api.router, copilot_api.router, users_api.router, account_api.router):
    app.include_router(router, dependencies=[Depends(require_database), Depends(current_user)])
app.include_router(projects_api.router, dependencies=[Depends(require_database), Depends(current_user),
                                                      Depends(maintenance.guard)])
# Project data: the request names its project (X-Project), which the user must be able to open.
for router in (runs.router, agents_api.router, domains_api.router, workflows_api.router, contracts_api.router,
               discovery_api.router, shared_texts_api.router, guardrails_api.router, code_graph_api.router):
    app.include_router(router, dependencies=[Depends(require_database), Depends(project_context),
                                             Depends(maintenance.guard)])


@app.exception_handler(NotConfigured)
async def not_configured(_: Request, __: NotConfigured):
    return JSONResponse({"detail": SETUP_REQUIRED}, status_code=503)


@app.get("/api/health")
def health():
    return {"status": "ok", "database": is_configured()}
