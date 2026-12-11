"""``/rest/{method}``: the OpenSubsonic API's single route.

GET, POST (a urlencoded or multipart form body, merged with the query string; the body wins), HEAD and OPTIONS. A
trailing ``.view`` is stripped; the name is looked up exactly, then case-insensitively; an unknown name answers HTTP
404 with a Subsonic error document. Cookies are never read here: only Subsonic credentials sign a request in.

Each request gets its own database session, committed when the handler returns and rolled back when it raises (like
``get_db``). Errors become Subsonic error documents (HTTP 200) in the format the app asked for. Parameters are never
logged (they carry credentials).
"""

from __future__ import annotations

import logging
import re
from urllib.parse import parse_qsl

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, Response, StreamingResponse

from sonara.api.subsonic import registry
from sonara.core.errors import SonaraError
from sonara.core.net import client_ip
from sonara.db.session import get_sessionmaker
from sonara.services.subsonic import auth, envelope
from sonara.services.subsonic.context import Ctx, PublicCtx
from sonara.services.subsonic.errors import GENERIC, SubsonicError, from_sonara
from sonara.services.subsonic.params import Params

logger = logging.getLogger("sonara.subsonic")

router = APIRouter(prefix="/rest", include_in_schema=False)

MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_FIELDS = 20000
UNKNOWN_CLIENT = "Unknown client"
_NAME = re.compile(r"^[A-Za-z0-9]{1,64}$")
_DATA_TYPES = ("text/xml", "application/json", "text/javascript")
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Expose-Headers": "Content-Length, Content-Range, Accept-Ranges",
}
PREFLIGHT_HEADERS = {
    **CORS_HEADERS,
    "Access-Control-Allow-Methods": "GET, POST, HEAD, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Range",
    "Access-Control-Max-Age": "86400",
}


class _BodyProblem(Exception):
    pass


async def _read_capped(request: Request) -> bytes:
    length = request.headers.get("content-length")
    if length is not None and length.isdigit() and int(length) > MAX_BODY_BYTES:
        raise _BodyProblem("The request body is too large.")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise _BodyProblem("The request body is too large.")
        chunks.append(chunk)
    return b"".join(chunks)


async def _form(request: Request) -> list[tuple[str, str]]:
    """The POST body's fields (``formPost``): urlencoded, or multipart without files. Other bodies are ignored."""
    if request.method != "POST":
        return []
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type == "application/x-www-form-urlencoded":
        body = await _read_capped(request)
        try:
            return parse_qsl(
                body.decode("utf-8", "replace"), keep_blank_values=True, max_num_fields=MAX_FIELDS
            )
        except ValueError as exc:
            raise _BodyProblem("The request body has too many fields.") from exc
    if content_type == "multipart/form-data":
        length = request.headers.get("content-length")
        if length is None or not length.isdigit() or int(length) > MAX_BODY_BYTES:
            raise _BodyProblem("The request body is too large.")
        try:
            form = await request.form(max_files=0, max_fields=MAX_FIELDS)
        except Exception as exc:
            raise _BodyProblem("The request body couldn't be read.") from exc
        return [(key, value) for key, value in form.multi_items() if isinstance(value, str)]
    return []


def _finish(request: Request, response: Response) -> Response:
    for key, value in CORS_HEADERS.items():
        response.headers[key] = value
    media = response.headers.get("content-type", "")
    if media.startswith(_DATA_TYPES) and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
    if request.method == "HEAD" and not isinstance(response, FileResponse | StreamingResponse):
        response.body = b""  # the headers (Content-Length included) stay those of the GET answer
    return response


def _run(
    found: registry.Method, params: Params, request: Request, fmt: str, callback: str | None
) -> Response:
    client = (params.str("c") or "").strip()[:64] or UNKNOWN_CLIENT
    ip = client_ip(request)
    session = get_sessionmaker()()
    try:
        try:
            ctx: PublicCtx
            if found.public:
                auth.check_enabled(session)
                ctx = PublicCtx(db=session, params=params, request=request, client=client, fmt=fmt,
                                method=found.name, ip=ip)  # fmt: skip
            else:
                signed_in = auth.authenticate(session, params, request, client=client, ip=ip)
                ctx = Ctx(db=session, params=params, request=request, client=client, fmt=fmt, method=found.name,
                          ip=ip, user=signed_in.user, credential=signed_in.credential)  # fmt: skip
            result = found.handler(ctx)
            response = (
                result
                if isinstance(result, Response)
                else envelope.render(fmt, result, callback=callback, legacy=envelope.is_legacy_client(client))
            )
            session.commit()
            return response
        except SubsonicError as exc:
            session.rollback()
            return envelope.render(fmt, error=exc, callback=callback, status_code=exc.http_status)
        except SonaraError as exc:
            session.rollback()
            return envelope.render(fmt, error=from_sonara(exc), callback=callback)
        except Exception:
            session.rollback()
            logger.exception("Subsonic request failed", extra={"subsonic_method": found.name})
            error = SubsonicError(GENERIC, "Something went wrong on the server.")
            return envelope.render(fmt, error=error, callback=callback)
    finally:
        session.close()


@router.api_route("/{name}", methods=["GET", "POST", "HEAD", "OPTIONS"])
async def subsonic(name: str, request: Request) -> Response:
    if request.method == "OPTIONS":
        return Response(status_code=204, headers=PREFLIGHT_HEADERS)
    query = request.query_params.multi_items()
    try:
        body = await _form(request)
    except _BodyProblem as exc:
        params = Params(query)
        fmt = (params.str("f") or "xml").lower()
        fmt = fmt if fmt in ("xml", "json") else "json" if fmt == "jsonp" else "xml"
        return _finish(request, envelope.render(fmt, error=SubsonicError(GENERIC, str(exc))))
    params = Params(query, body)
    callback = params.str("callback")
    try:
        fmt = envelope.check_format(params.str("f"), callback)
    except SubsonicError as exc:
        return _finish(request, envelope.render("json", error=exc))
    method_name = name.removesuffix(".view")
    found = registry.lookup(method_name) if _NAME.match(method_name) else None
    if found is None:
        error = SubsonicError(GENERIC, "Unknown method", http_status=404)
        return _finish(request, envelope.render(fmt, error=error, callback=callback, status_code=404))
    response = await run_in_threadpool(_run, found, params, request, fmt, callback)
    return _finish(request, response)
