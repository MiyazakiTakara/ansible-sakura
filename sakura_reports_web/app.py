"""Sakura Reports viewer: the FastAPI application (issue #41, stages 3 and 5).

Server-rendered HTML only (Jinja2, autoescaped). No route returns report JSON;
the OpenAPI schema and the interactive docs are switched off. Every report
route requires a signed-in principal, and the factory refuses to build an
application without an authenticator.

Sign-in and sign-out (stage 5) are form posts protected three ways: the
``Sec-Fetch-Site`` and ``Origin`` headers must show this site, the form must carry a
token bound to a ``__Host-`` cookie (sign-in) or to the session (sign-out), and
the body is a small URL-encoded form parsed here, with a size limit and no
repeated fields (see ``same_site`` for the headers). Malformed tokens are
refused before any comparison. A successful sign-in always issues a new session cookie.
"""
import contextlib
import logging
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import StrictUndefined
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

import sakura_reports_view as view
from . import __version__
from . import listing
from . import renderers
from .auth import LOGIN_COOKIE, OIDC_COOKIE, SESSION_COOKIE, SessionAuthenticator, login_url, safe_next
from .sso import CALLBACK_PATH, REQUEST_LIFETIME, OidcError
from .sessions import Unavailable, form_token, form_token_matches, new_token, valid_token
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
SIGN_IN_UNAVAILABLE = ("Sign-in unavailable", "Accounts and sessions cannot be checked safely right now, "
                                              "so nothing is shown. Try again later, and tell the "
                                              "administrator if it keeps happening.")
FORBIDDEN = ("Request refused", "This form did not come from this site, or it has expired. Open the page again "
                                "and repeat the action.")
# Sign-in messages (DESIGN.md section 6). One message for a wrong password, an
# unknown account and a disabled account.
LOGIN_NOTICES = {
    "invalid": ("err", "Sign-in failed", "The username or password is incorrect, or the account is disabled. "
                                         "Check the details and try again."),
    "rate_limited": ("warn", "Too many sign-in attempts", "Sign-in is paused for a few minutes. Wait, then try "
                                                          "again."),
    "busy": ("warn", "Sign-in is busy", "Too many sign-ins are being checked right now. Wait a moment, then try "
                                        "again."),
    "form": ("info", "The sign-in form expired", "Enter your details again to sign in."),
    "expired": ("info", "Your session has ended", "Sessions end after a period of inactivity or when access "
                                                  "changes. Sign in again to continue."),
    "signed_out": ("info", "You have signed out", "Your session has ended on this device."),
    "revoked": ("info", "Your access has changed", "Your session was ended because the account was disabled, "
                                                   "deleted or its password was changed, or its SSO access "
                                                   "ended."),
    # Keycloak (DESIGN.md section 6, prototype texts).
    "no_role": ("err", "Your SSO account has no access to Sakura Reports",
                "You signed in successfully, but your account lacks the sakura-reports-viewer role. Ask the "
                "Keycloak administrator to grant it, then sign in again."),
    "sso_failed": ("err", "SSO sign-in could not be completed",
                   "The identity provider response could not be verified, so no session was created. Try again; "
                   "if it keeps failing, use a local account or contact the administrator."),
}
MAX_FORM_BYTES = 8 * 1024
COOKIE_FLAGS = "Path=/; Secure; HttpOnly; SameSite=Lax"

GENERIC = {
    400: ("Bad request", "The request could not be understood."),
    404: ("Page not found", "There is no page at this address. Open the report list."),
    405: ("Method not allowed", "This page does not accept that kind of request."),
    503: PAGES[503],
    403: FORBIDDEN,
    500: ("Something went wrong", "The page could not be produced. Try again, and tell the administrator "
                                  "if it keeps happening."),
}


# Host and check matrix: state -> (css class, glyph, label, short text). None is "not in scope".
MATRIX = {
    "OK": ("ok", "ok", "OK", "OK"), "WARNING": ("warn", "warn", "Warning", "Warn"),
    "ERROR": ("err", "err", "Error", "Error"), "FAILED": ("err", "err", "Host failed or unreachable", "Failed"),
    "UNKNOWN": ("unk", "unk", "Unknown", "Unknown"), "NA": ("na", "na", "Not applicable", "N/A"),
    "SKIPPED": ("skip", "skip", "Skipped by the profile", "Skipped"), "NOT_RUN": ("notrun", "notrun", "Not run",
                                                                                 "Not run"),
    "NOT_RECORDED": ("notrec", "notrec", "Recorded, no producer status", "No status"),
    "NOT_ASSESSED": ("notrec", "notrec", "Recorded, not assessed", "Recorded"),
    None: ("out", "", "Not in scope", ""),
}
MATRIX_LEGEND = ("OK", "WARNING", "ERROR", "FAILED", "UNKNOWN", "NA", "SKIPPED", "NOT_RUN", "NOT_RECORDED",
                 "NOT_ASSESSED")


class FailClosed(Exception):
    """The application must not be built."""


def _templates():
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    env = templates.env
    env.undefined = StrictUndefined
    env.globals.update(version=__version__, json_script=json_script, LEVEL_LABEL=view.LEVEL_LABEL, LEVELS=view.LEVELS,
                       STATUS={**view.STATUS, "UNKNOWN": "Unknown"}, plural=plural, short_id=short_id,
                       STATUS_FILTER=listing.STATUS_FILTER, SEVERITY_FILTER=listing.SEVERITY_FILTER,
                       KINDS=listing.KINDS, KIND_LABEL=listing.KIND_LABEL, ORDERS=listing.ORDERS,
                       ORDER_CAPTION={"newest": "newest first", "oldest": "oldest first",
                                      "severity": "highest finding first, then newest"},
                       MATRIX=MATRIX, MATRIX_LEGEND=MATRIX_LEGEND, rtag=renderers.tag, CATEGORY=view.CATEGORY,
                       STATE_WORD={**view.STATUS, "FAILED": "Failed or unreachable"})
    if not env.autoescape:  # pragma: no cover - Jinja2Templates enables it for .html
        raise FailClosed("template autoescaping is off")
    return templates


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def short_id(report_id):
    """The 8 characters after the date part of a report ID, as in the prototype."""
    parts = report_id.split("-")
    return (parts[1] if len(parts) > 1 else report_id)[:8]


def create_app(config, authenticator, store=None, index=None):
    """Build the viewer. ``authenticator`` is required: there is no anonymous mode."""
    if authenticator is None or not callable(getattr(authenticator, "authenticate", None)):
        raise FailClosed("no authenticator configured; the viewer does not serve reports anonymously")
    if store is None:
        raise FailClosed("no report store")
    templates = _templates()
    index = index if index is not None else listing.ReportIndex(store)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        background = getattr(authenticator, "background", None)
        index.build_in_background()
        with background() if callable(background) else contextlib.nullcontext():
            yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, swagger_ui_oauth2_redirect_url=None,
                  title="Sakura Reports", version=__version__, lifespan=lifespan)
    app.state.config = config
    app.state.store = store
    app.state.index = index

    def page(request, template, status=200, **context):
        return templates.TemplateResponse(request, template, {"principal": context.pop("principal", None),
                                                              **context}, status_code=status)

    def error_page(request, status, texts=GENERIC, principal=None):
        title, text = texts.get(status, GENERIC.get(status, GENERIC[500]))
        return page(request, "error.html", status, title=title, text=text, code=status, principal=principal)

    methods = tuple(getattr(authenticator, "methods", ("local",)))
    local = callable(getattr(authenticator, "sign_in", None)) and "local" in methods
    sso = callable(getattr(authenticator, "begin_sso", None)) and "oidc" in methods
    signing = local or sso  # sign-out exists whenever a sign-in method does
    trusted_origin = config.public_origin
    if signing and not trusted_origin:
        raise FailClosed("public_url is needed for sign-in forms")

    def principal_of(request, for_sign_out=False):
        """The principal, or None. Raises Unavailable when sessions cannot be checked (fail-closed)."""
        try:
            if for_sign_out and isinstance(authenticator, SessionAuthenticator):
                return authenticator.authenticate(request, for_sign_out=True)
            return authenticator.authenticate(request)
        except Unavailable:
            raise
        except Exception:  # an authenticator failure is a sign-out, never an open door
            LOG.warning("Authenticator failed; request treated as signed out")
            return None

    def unavailable(request, error):
        """503: the account database could not be used. The log names the step and the error class only."""
        LOG.error("Unavailable (503), account database: %s", error)
        title, text = SIGN_IN_UNAVAILABLE
        return page(request, "error.html", 503, title=title, text=text, code=503, principal=None)

    def to_login(request, path):
        """Signed out: to sign-in, saying why a session ended, and drop a cookie that no longer works."""
        response = RedirectResponse(login_url(path, getattr(request.state, "session_end", None)), status_code=303)
        if SESSION_COOKIE in request.cookies:
            clear(response, SESSION_COOKIE)
        return response

    def protected(request, render):
        try:
            principal = principal_of(request)
        except Unavailable as error:
            return unavailable(request, error)
        if principal is None:
            return to_login(request, request.url.path)
        return render(principal)

    def same_site(request):
        """A form post from a page of this site (the form token is checked as well, always).

        - Neither ``Origin`` nor ``Sec-Fetch-Site``: refused.
        - ``Sec-Fetch-Site``, when sent, must be ``same-origin``.
        - ``Origin: null`` (sent with these forms because of
          ``Referrer-Policy: no-referrer``) only together with
          ``Sec-Fetch-Site: same-origin``.
        - Any other ``Origin`` must equal the configured origin exactly:
          scheme, host and port (``public_url``).
        """
        origin = request.headers.get("origin")
        fetch_site = request.headers.get("sec-fetch-site")
        if origin is None and fetch_site is None:
            return False
        if fetch_site is not None and fetch_site != "same-origin":
            return False
        if origin is None or origin == "null":
            return fetch_site == "same-origin"
        return origin == trusted_origin

    async def form(request, fields):
        """The posted form as {name: value}, or None when it is not a small, plain, well-formed form."""
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/x-www-form-urlencoded":
            return None
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_FORM_BYTES:
                return None
        try:
            parsed = parse_qs(body.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                              max_num_fields=len(fields), encoding="utf-8", errors="strict")
        except (UnicodeDecodeError, ValueError):
            return None
        if set(parsed) - set(fields) or any(len(v) != 1 for v in parsed.values()):
            return None
        return {name: parsed.get(name, [""])[0] for name in fields}

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return PlainTextResponse("ok")

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/reports", status_code=303)

    def login_page(request, next_path, notice=None, status=200, username="", missing=()):
        cookie = request.cookies.get(LOGIN_COOKIE)
        fresh = local and not valid_token(cookie)
        cookie = new_token() if fresh else cookie
        report_id = next_path.split("/")[2] if next_path.startswith("/reports/") else None
        response = page(request, "login.html", status, next=next_path, report_id=report_id,
                        notice=LOGIN_NOTICES.get(notice), csrf=form_token(cookie, b"login form") if local else "",
                        local=local, sso=sso, sso_url="/auth/oidc/start?next=" + quote(next_path, safe="/"),
                        username=username, missing=missing)
        if fresh:
            response.headers.append("set-cookie", f"{LOGIN_COOKIE}={cookie}; {COOKIE_FLAGS}")
        return response

    @app.get("/login", response_class=HTMLResponse, include_in_schema=False)
    def login(request: Request, next: str = "/reports", error: str = ""):
        next_path = safe_next(next)
        try:
            if principal_of(request) is not None:
                return RedirectResponse(next_path, status_code=303)
        except Unavailable as error:
            return unavailable(request, error)
        return login_page(request, next_path, error if error in LOGIN_NOTICES else None)

    @app.post("/login", include_in_schema=False)
    async def login_post(request: Request):
        if not local:
            return error_page(request, 405)
        if not same_site(request):
            return error_page(request, 403)
        posted = await form(request, ("username", "password", "csrf", "next"))
        if posted is None:
            return error_page(request, 400)
        next_path = safe_next(posted["next"])
        cookie = request.cookies.get(LOGIN_COOKIE)
        if not valid_token(cookie) or not form_token_matches(posted["csrf"], form_token(cookie, b"login form")):
            return RedirectResponse(login_url(next_path, "form"), status_code=303)
        username = posted["username"].strip().lower()
        missing = tuple(name for name in ("username", "password") if not (username if name == "username"
                                                                          else posted["password"]))
        if missing:
            return login_page(request, next_path, status=400, username=username, missing=missing)
        try:
            result = await run_in_threadpool(authenticator.sign_in, request, username, posted["password"])
        except Unavailable as error:
            return unavailable(request, error)
        if result.outcome != "signed_in":
            notice = {"failed": "invalid"}.get(result.outcome, result.outcome)
            return RedirectResponse(login_url(next_path, notice), status_code=303)
        response = RedirectResponse(next_path, status_code=303)
        # A new ID at every sign-in; whatever cookie came with the request is replaced.
        response.headers.append("set-cookie", f"{SESSION_COOKIE}={result.token}; {COOKIE_FLAGS}")
        clear(response, LOGIN_COOKIE)
        return response

    @app.post("/logout", include_in_schema=False)
    async def logout(request: Request):
        if not signing:
            return error_page(request, 405)
        if not same_site(request):
            return error_page(request, 403)
        posted = await form(request, ("csrf",))
        try:
            principal = await run_in_threadpool(principal_of, request, True)
        except Unavailable as error:
            return unavailable(request, error)
        if principal is None:
            return to_login(request, "/reports")
        if posted is None or not form_token_matches(posted["csrf"], principal.form_token):
            return error_page(request, 403, principal=principal)
        try:
            await run_in_threadpool(authenticator.sign_out, request)
        except Unavailable as error:
            return unavailable(request, error)
        response = RedirectResponse(login_url("/reports", "signed_out"), status_code=303)
        clear(response, SESSION_COOKIE)
        return response

    if sso:
        @app.get("/auth/oidc/start", include_in_schema=False)
        def sso_start(request: Request, next: str = "/reports"):
            """Start Keycloak sign-in: store state, nonce and PKCE verifier, bind them to this browser."""
            next_path = safe_next(next)
            try:
                url, binding = authenticator.begin_sso(request, next_path)
            except Unavailable as error:
                return unavailable(request, error)
            except OidcError:
                LOG.warning("Keycloak sign-in could not start")
                return RedirectResponse(login_url(next_path, "sso_failed"), status_code=303)
            response = RedirectResponse(url, status_code=303)
            response.headers.append("set-cookie", f"{OIDC_COOKIE}={binding}; Max-Age={REQUEST_LIFETIME}; "
                                                  f"{COOKIE_FLAGS}")
            return response

        @app.get(CALLBACK_PATH, include_in_schema=False)
        def sso_callback(request: Request):
            """Keycloak returns here. Every failure ends at the sign-in page; nothing is shown from the provider."""
            query = request.query_params
            values = {name: query.getlist(name) for name in ("state", "code", "error")}
            if any(len(v) > 1 for v in values.values()):
                state = code = None
                error = "repeated"
            else:
                state, code = query.get("state"), query.get("code")
                error = query.get("error")
            try:
                result = authenticator.complete_sso(request, state, code, error)
            except Unavailable as error:
                return unavailable(request, error)
            next_path = safe_next(result.next or "/reports")
            if result.outcome != "signed_in":
                response = RedirectResponse(login_url(next_path, result.outcome), status_code=303)
            else:
                response = RedirectResponse(next_path, status_code=303)
                response.headers.append("set-cookie", f"{SESSION_COOKIE}={result.token}; {COOKIE_FLAGS}")
                clear(response, LOGIN_COOKIE)
            clear(response, OIDC_COOKIE)
            return response

    @app.get("/reports", response_class=HTMLResponse, include_in_schema=False)
    def reports(request: Request):
        return protected(request, lambda principal: report_list(request, principal))

    def report_list(request, principal):
        query = listing.parse_query(request.query_params)

        def link(**changes):
            params = query.params(**changes)
            return "/reports" + ("?" + urlencode(params) if params else "")

        context = {"principal": principal, "query": query, "link": link}
        try:
            snapshot = index.snapshot()
        except listing.Unavailable as error:
            LOG.error("Unavailable (503), report index: %s", error.reason)
            return page(request, "reports.html", 503, state="error", **context)
        except Exception as error:  # noqa: BLE001 - its text could quote report data
            LOG.error("Report list failed: %s", type(error).__name__)
            return page(request, "reports.html", 500, state="error", **context)
        if snapshot is None:
            return page(request, "reports.html", state="loading", **context)
        rows, pages, page_no, shown = listing.select(snapshot.entries, query)
        flags = []
        if any(r.historical for r in shown):
            flags.append(("Historical format", "saved before report format 2; shown as stored, without a "
                                               "saved assessment"))
        if any(r.partial for r in shown):
            flags.append(("Partial", "a planned check did not run, or a host failed or was unreachable"))
        first = (page_no - 1) * listing.PAGE_SIZE + 1
        return page(request, "reports.html", state="ok", rows=shown, total=len(rows),
                    total_all=len(snapshot.entries), unreadable=snapshot.unreadable, page=page_no, pages=pages,
                    page_links=listing.page_links(page_no, pages), first=first, last=first + len(shown) - 1,
                    flags=flags, **context)

    @app.get("/reports/{report_id}", response_class=HTMLResponse, include_in_schema=False)
    def report(request: Request, report_id: str):
        # Authentication first: a signed-out visitor learns nothing about which IDs exist.
        return protected(request, lambda principal: show_report(request, report_id, principal))

    def show_report(request, report_id, principal):
        if not valid_id(report_id):
            return error_page(request, 404, PAGES, principal)
        state, projection = store.get(report_id)
        if state == MISSING:
            return error_page(request, 404, PAGES, principal)
        if state == REMOVED:
            return error_page(request, 410, PAGES, principal)
        if state == UNAVAILABLE:
            LOG.error("Unavailable (503), report store: publication directory refused")
            return error_page(request, 503, PAGES, principal)
        if state == INVALID or state != OK:
            return error_page(request, 500, PAGES, principal)
        try:
            model = view.build(projection)
            prepared = renderers.prepare(model)
        except Exception as error:  # noqa: BLE001 - its text could quote report data
            LOG.error("View model failed for report %s: %s", report_id, type(error).__name__)
            return error_page(request, 500, PAGES, principal)
        return page(request, "report.html", principal=principal, report_id=report_id, model=model, page=prepared)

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


def clear(response, name):
    response.headers.append("set-cookie", f"{name}=; Max-Age=0; {COOKIE_FLAGS}")


def create_from_config(path=None):
    """ASGI factory used by the launcher. Fail-closed on every configuration problem."""
    from .auth import from_config
    from .config import account_ids, load
    config = load(path)
    owner, group = account_ids(config)
    store = ReportStore(config.publication_dir, owner, group)
    authenticator = from_config(config)  # raises NotAvailable or Unavailable: fail-closed
    return create_app(config, authenticator, store)
