import sys
import os

# Make the project root importable so the `backend` package resolves
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.app import app


async def handler(request):
    """
    Vercel Python serverless handler wrapping the FastAPI app.

    Converts the Vercel request into an ASGI scope, runs the FastAPI app,
    and returns a Vercel-compatible response.
    """
    from starlette.requests import Request as StarletteRequest
    from starlette.responses import Response
    from urllib.parse import urlparse, parse_qsl

    # Build ASGI scope from the Vercel request
    url = urlparse(str(request.url))
    headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in dict(request.headers).items()
    ]

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": request.method,
        "scheme": url.scheme or "https",
        "path": url.path,
        "raw_path": url.path.encode(),
        "query_string": url.query.encode(),
        "headers": headers,
        "client": ("127.0.0.1", 0),
        "server": (url.hostname or "vercel", 443),
    }

    # Read body
    body = b""
    if hasattr(request, "body"):
        try:
            body = await request.body()
        except Exception:
            body = b""

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    response_started = {}

    async def send(message):
        if message["type"] == "http.response.start":
            response_started["status"] = message["status"]
            response_started["headers"] = [
                (k.decode("latin-1"), v.decode("latin-1"))
                for k, v in message.get("headers", [])
            ]
        elif message["type"] == "http.response.body":
            response_started["body"] = message.get("body", b"")

    await app(scope, receive, send)

    status = response_started.get("status", 200)
    headers_list = response_started.get("headers", [])
    body = response_started.get("body", b"")

    return Response(
        content=body,
        status_code=status,
        headers=headers_list,
    )
