"""Security headers on every response, including errors and static files.

The CSP allows only same-origin scripts, styles, fonts and images, no inline
script or style, no framing and no plug-ins. Chart data (stage 8) travels as
``<script type="application/json">``, which is data, not script, and is
encoded by ``json_script``.

The middleware is also the last line for errors: an exception that escapes
the application becomes a fixed 500 page with the same headers, and only the
exception's type is logged. Its message and traceback are never written,
because they could quote report data.
"""
import json
import logging

from markupsafe import Markup, escape

CSP = "; ".join((
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self' data:",
    "font-src 'self'",
    "connect-src 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "base-uri 'none'",
    "object-src 'none'",
    "manifest-src 'self'",
))

HEADERS = (
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"permissions-policy", b"accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), "
                            b"microphone=(), payment=(), usb=()"),  # no interest-cohort: retired, browsers log an error
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"cross-origin-embedder-policy", b"require-corp"),
)
HSTS = (b"strict-transport-security", b"max-age=31536000; includeSubDomains")
# Pages may hold report data: never stored by browsers or proxies. Static
# assets are public, versioned with the release, and may be cached.
NO_STORE = (b"cache-control", b"no-store")
STATIC_CACHE = (b"cache-control", b"public, max-age=3600")
DROP = frozenset((b"server", b"x-powered-by", b"cache-control", b"pragma", b"expires"))


LOG = logging.getLogger("sakura.reports.web")
LOG.addHandler(logging.NullHandler())

FALLBACK = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<link rel="icon" href="data:,">
<title>Something went wrong - Sakura Reports</title>
<link rel="stylesheet" href="/static/css/tokens.css">
<link rel="stylesheet" href="/static/css/app.css">
</head>
<body>
<header class="bar"><a class="brand" href="/reports">Sakura Reports</a></header>
<main id="main">
<section class="panel notice">
  <p class="code">Error 500</p>
  <h1>Something went wrong</h1>
  <p>The page could not be produced. Try again, and tell the administrator if it keeps happening.</p>
  <p><a href="/reports">Open the report list</a></p>
</section>
</main>
</body>
</html>
""".encode()


class SecurityHeaders:
    """Pure ASGI middleware around everything else, error responses included."""

    def __init__(self, app, hsts=False):
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        static = scope.get("path", "").startswith("/static/")
        started = False

        async def wrapped(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in DROP]
                headers += list(HEADERS)
                headers.append(STATIC_CACHE if static and message.get("status") == 200 else NO_STORE)
                if self.hsts:
                    headers.append(HSTS)
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, wrapped)
        except Exception as error:  # noqa: BLE001 - the type is all that is logged
            LOG.error("Unhandled %s while serving a request", type(error).__name__)
            if started:
                return  # the server closes the connection; nothing more can be sent
            static = False
            await wrapped({"type": "http.response.start", "status": 500, "headers": [
                (b"content-type", b"text/html; charset=utf-8"), (b"content-length", str(len(FALLBACK)).encode())]})
            await send({"type": "http.response.body", "body": FALLBACK})


_ESCAPES = {ord("<"): "\\u003c", ord(">"): "\\u003e", ord("&"): "\\u0026",
            0x2028: "\\u2028", 0x2029: "\\u2029"}


def json_script(data, element_id=None, marker=None):
    """A ``<script type="application/json">`` block that cannot end early or run as script.

    It is named by ``element_id``, or by a ``data-<marker>`` attribute when a page holds many.
    """
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False).translate(_ESCAPES)
    if marker is not None:
        if not marker.replace("-", "").isalnum():
            raise ValueError("marker must be letters, digits and hyphens")
        return Markup('<script type="application/json" data-{}>{}</script>').format(Markup(marker), Markup(text))
    return Markup('<script type="application/json" id="{}">{}</script>').format(escape(element_id), Markup(text))
