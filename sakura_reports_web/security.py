"""Security headers on every response, including errors and static files.

The CSP allows only same-origin scripts, styles, fonts and images, no inline
script or style, no framing and no plug-ins. Chart data (stage 8) travels as
``<script type="application/json">``, which is data, not script, and is
encoded by ``json_script``.
"""
import json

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
                            b"microphone=(), payment=(), usb=(), interest-cohort=()"),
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


class SecurityHeaders:
    """Pure ASGI middleware, so it also covers responses of exception handlers."""

    def __init__(self, app, hsts=False):
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        static = scope.get("path", "").startswith("/static/")

        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in DROP]
                headers += list(HEADERS)
                headers.append(STATIC_CACHE if static and message.get("status") == 200 else NO_STORE)
                if self.hsts:
                    headers.append(HSTS)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, wrapped)


_ESCAPES = {ord("<"): "\\u003c", ord(">"): "\\u003e", ord("&"): "\\u0026",
            0x2028: "\\u2028", 0x2029: "\\u2029"}


def json_script(data, element_id):
    """A ``<script type="application/json">`` block that cannot end early or run as script."""
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False).translate(_ESCAPES)
    return Markup('<script type="application/json" id="{}">{}</script>').format(escape(element_id), Markup(text))
