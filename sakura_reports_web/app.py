"""Sakura Reports viewer: the FastAPI application (issue #41, stage 3 skeleton).

Server-rendered HTML only (Jinja2, autoescaped). No route returns report JSON;
the OpenAPI schema and the interactive docs are switched off. Every report
route requires a signed-in principal, and the factory refuses to build an
application without an authenticator.
"""
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import StrictUndefined
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

import sakura_reports_view as view
from . import __version__
from .auth import login_url, safe_next
from .security import SecurityHeaders, json_script
from .store import INVALID, MISSING, OK, REMOVED, UNAVAILABLE, ReportStore, valid_id

HERE = Path(__file__).resolve().parent
LOG = logging.getLogger("sakura.reports.web")
LOG.addHandler(logging.NullHandler())

PAGES = {
    404: ("Report not found", "There is no report with this ID. Check the link, or open the report list."),
    410: ("Report removed", "This report was removed by the retention policy. The e-mail you received "
                            "still holds its summary."),
    503: ("Reports unavailable", "The published reports cannot be read safely right now, so none are "
                                 "shown. Tell the administrator."),
    500: ("Report cannot be shown", "The published file for this report failed validation, so it is not "
                                    "shown. The stored report on the controller is unchanged. Ask the "
                                    "administrator to publish it again."),
}
GENERIC = {
    400: ("Bad request", "The request could not be understood."),
    404: ("Page not found", "There is no page at this address. Open the report list."),
    405: ("Method not allowed", "This page does not accept that kind of request."),
    503: PAGES[503],
    500: ("Something went wrong", "The page could not be produced. Try again, and tell the administrator "
                                  "if it keeps happening."),
}


class FailClosed(Exception):
    """The application must not be built."""


def _templates():
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    env = templates.env
    env.undefined = StrictUndefined
    env.globals.update(version=__version__, json_script=json_script, LEVEL_LABEL=view.LEVEL_LABEL,
                       STATUS={**view.STATUS, "UNKNOWN": "Unknown"})
    if not env.autoescape:  # pragma: no cover - Jinja2Templates enables it for .html
        raise FailClosed("template autoescaping is off")
    return templates


def create_app(config, authenticator, store=None):
    """Build the viewer. ``authenticator`` is required: there is no anonymous mode."""
    if authenticator is None or not callable(getattr(authenticator, "authenticate", None)):
        raise FailClosed("no authenticator configured; the viewer does not serve reports anonymously")
    if store is None:
        raise FailClosed("no report store")
    templates = _templates()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, swagger_ui_oauth2_redirect_url=None,
                  title="Sakura Reports", version=__version__)
    app.state.config = config
    app.state.store = store

    def page(request, template, status=200, **context):
        return templates.TemplateResponse(request, template, {"principal": context.pop("principal", None),
                                                              **context}, status_code=status)

    def error_page(request, status, texts=GENERIC, principal=None):
        title, text = texts.get(status, GENERIC.get(status, GENERIC[500]))
        return page(request, "error.html", status, title=title, text=text, code=status, principal=principal)

    def principal_of(request):
        try:
            return authenticator.authenticate(request)
        except Exception:  # an authenticator failure is a sign-out, never an open door
            LOG.warning("Authenticator failed; request treated as signed out")
            return None

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return PlainTextResponse("ok")

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/reports", status_code=303)

    @app.get("/login", response_class=HTMLResponse, include_in_schema=False)
    def login(request: Request, next: str = "/reports"):
        return page(request, "login.html", next=safe_next(next), methods=config.auth_methods)

    @app.get("/reports", response_class=HTMLResponse, include_in_schema=False)
    def reports(request: Request):
        principal = principal_of(request)
        if principal is None:
            return RedirectResponse(login_url("/reports"), status_code=303)
        return page(request, "reports.html", principal=principal)

    @app.get("/reports/{report_id}", response_class=HTMLResponse, include_in_schema=False)
    def report(request: Request, report_id: str):
        # Authentication first: a signed-out visitor learns nothing about which IDs exist.
        principal = principal_of(request)
        if principal is None:
            return RedirectResponse(login_url(request.url.path), status_code=303)
        if not valid_id(report_id):
            return error_page(request, 404, PAGES, principal)
        state, projection = store.get(report_id)
        if state == MISSING:
            return error_page(request, 404, PAGES, principal)
        if state == REMOVED:
            return error_page(request, 410, PAGES, principal)
        if state == UNAVAILABLE:
            return error_page(request, 503, PAGES, principal)
        if state == INVALID or state != OK:
            return error_page(request, 500, PAGES, principal)
        try:
            model = view.build(projection)
        except Exception as error:  # noqa: BLE001 - its text could quote report data
            LOG.error("View model failed for report %s: %s", report_id, type(error).__name__)
            return error_page(request, 500, PAGES, principal)
        return page(request, "report.html", principal=principal, report_id=report_id, model=model,
                    finished=view.when(projection["finished"]))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        return error_page(request, exc.status_code if exc.status_code in GENERIC else 500)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request, exc):
        return error_page(request, 400)

    # Any other exception reaches SecurityHeaders, which answers with a fixed
    # 500 page and logs the exception type only.

    app.mount("/static", StaticFiles(directory=str(HERE / "static"), follow_symlink=False), name="static")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(config.allowed_hosts))
    # Outermost, so error responses and host rejections carry the headers too.
    app.add_middleware(SecurityHeaders, hsts=config.hsts)
    return app


def create_from_config(path=None):
    """ASGI factory used by the launcher. Fail-closed on every configuration problem."""
    from .auth import from_config
    from .config import account_ids, load
    config = load(path)
    owner, group = account_ids(config)
    store = ReportStore(config.publication_dir, owner, group)
    authenticator = from_config(config)  # raises until a sign-in method exists
    return create_app(config, authenticator, store)  # pragma: no cover
