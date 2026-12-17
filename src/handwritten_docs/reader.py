"""The side-by-side reader: a local page with the scan and its typed copy, scrolling together.

Serves the document folders `document.py` builds, to this computer only. Read only, and offline:
no service is called. A link opens an exact spot without reloading the page:
`/documents/<id>#page=57&lines=<line id>,<line id>`. The spot is in the fragment, which a browser
never sends to the server.

Document text is data: it leaves as JSON, the script only ever puts it in as text, and the content
security policy allows no inline or outside script. Logs hold no text, title or folder name.
"""

import argparse
import hashlib
import logging
import socket
from collections.abc import Callable
from contextlib import suppress
from functools import wraps
from html import escape
from importlib.resources import files
from pathlib import Path
from typing import Any

import uvicorn
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .config import ReaderSettings, Settings, load_settings
from .controls import CONTROLS_CSS, CONTROLS_SCRIPT, multi_select
from .models import Box
from .pages import (
    REVIEWED,
    SHORT_ID,
    UNREVIEWED,
    Document,
    DocumentError,
    Line,
    PageText,
    image_file,
    load_document,
    load_repeats,
    page_file,
)
from .report import CSS, THEME_SCRIPT
from .saves import load_page

LOGGER = logging.getLogger(__name__)

# Never an option: the pages hold document text, and nothing here signs anyone in.
HOST = "127.0.0.1"
# Another name is another site pointed at this computer (DNS rebinding).
ALLOWED_HOSTS = [HOST, "localhost"]
DOCUMENT_ID = 12  # characters of the PDF's SHA-256 that name a document in a link

UNREAD = "unread"
STATES = {
    UNREVIEWED: "Not reviewed",
    REVIEWED: "Reviewed",
    UNREAD: "Ink not read",
}
# Shown as a picture beside their text: typed letters do not stand for them.
PICTURE_KINDS = frozenset({"drawing", "signature"})

HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self' blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    # The scans and their text stay out of the browser's disk cache.
    "Cache-Control": "no-store",
}


class ProtectiveHeaders:
    """Adds `HEADERS` to every answer, refusals included."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(HEADERS)
            await send(message)

        await self.app(scope, receive, with_headers)


# Where each typed line goes

Rectangle = tuple[float, float, float, float]  # x0, y0, x1, y1


def _area(r: Rectangle) -> float:
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _split(a: Rectangle, b: Rectangle) -> tuple[Rectangle, Rectangle]:
    """Two overlapping boxes cut apart on one straight line, where the one that loses most keeps
    the largest share of itself."""
    best: tuple[float, Rectangle, Rectangle] | None = None
    for low in (0, 1):  # x, then y
        high = low + 2
        start, end = max(a[low], b[low]), min(a[high], b[high])
        for cut in (start, (start + end) / 2, end):
            for first_is_a in (True, False):
                first, second = list(a if first_is_a else b), list(b if first_is_a else a)
                first[high] = min(first[high], cut)
                second[low] = max(second[low], cut)
                kept_a, kept_b = (first, second) if first_is_a else (second, first)
                share = min(_area(tuple(kept_a)) / _area(a), _area(tuple(kept_b)) / _area(b))
                if best is None or share > best[0]:
                    best = (share, tuple(kept_a), tuple(kept_b))
    assert best is not None
    return best[1], best[2]


def places(boxes: list[Box]) -> list[Rectangle]:
    """A place for each line's typed text: its box, cut back where it overlaps another.

    Boxes only ever shrink, so two that were cut apart stay apart: no typed line hides another.
    """
    result: list[Rectangle] = [(b.x0, b.y0, b.x1, b.y1) for b in boxes]
    for i in range(len(result)):
        for j in range(i + 1, len(result)):
            a, b = result[i], result[j]
            if min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]):
                result[i], result[j] = _split(a, b)
    return result


# The documents


def line_state(line: Line) -> str:
    """Reviewed, not reviewed, or ink nobody could read and nobody has reviewed."""
    if line.status == REVIEWED:
        return REVIEWED
    return UNREVIEWED if line.text.strip() else UNREAD


class Library:
    """The document folders being served, read again from disk when they change."""

    def __init__(self, folders: list[Path], limit: int) -> None:
        self.limit = limit
        self.folders: dict[str, Path] = {}
        # Page file to its time, size and content, so the page list of a long document stays quick.
        self._pages: dict[Path, tuple[tuple[int, int], PageText]] = {}
        for folder in folders:
            key = load_document(folder, limit).source_sha256[:DOCUMENT_ID]
            if key in self.folders:
                raise DocumentError("two folders hold the document of the same PDF")
            self.folders[key] = folder

    def document(self, key: str) -> tuple[Path, Document]:
        folder = self.folders[key]
        document = load_document(folder, self.limit)
        if document.source_sha256[:DOCUMENT_ID] != key:
            raise DocumentError("the folder now holds another PDF; start the reader again")
        return folder, document

    def page(self, folder: Path, document: Document, number: int) -> PageText | None:
        if not document.pages[number - 1].read:
            return None
        path = page_file(folder, number)
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        known = self._pages.get(path)
        if known and known[0] == stamp:
            return known[1]
        text = load_page(folder, document, number, self.limit)
        assert text is not None
        self._pages[path] = (stamp, text)
        return text

    def listing(self, key: str, options: ReaderSettings) -> dict[str, Any]:
        """Every page with its size. No page file is opened, so a long document opens at once."""
        _, document = self.document(key)
        pages = [
            {
                "page": entry.page,
                "width": entry.width,
                "height": entry.height,
                "read": entry.read,
            }
            for entry in document.pages
        ]
        return {"title": document.title, "pages": pages, "display": options.model_dump()}

    def counts(self, key: str) -> list[dict[str, int]]:
        """How many lines each page has in each state, page 1 first. Opens every page file: some
        seconds for hundreds of pages, the first time."""
        folder, document = self.document(key)
        result = []
        for entry in document.pages:
            text = self.page(folder, document, entry.page)
            states = dict.fromkeys(STATES, 0)
            for line in text.lines if text else []:
                states[line_state(line)] += 1
            result.append(states)
        return result

    def lines(self, key: str, number: int) -> dict[str, Any]:
        """The lines of a page in reading order, each with its box and its typed place."""
        folder, document = self.document(key)
        text = self.page(folder, document, number)
        if text is None:
            return {"page": number, "version": 0, "lines": []}
        repeats = load_repeats(folder, document, self.limit)
        spots = places([line.box for line in text.lines])
        return {
            "page": number,
            "version": text.version,
            "run": text.run.run_id[:SHORT_ID],
            "model": text.run.vision_model,
            "lines": [
                {
                    "id": line.id,
                    "box": [line.box.x0, line.box.y0, line.box.x1, line.box.y1],
                    "place": place,
                    "kind": line.kind,
                    "picture": line.kind in PICTURE_KINDS or not line.text.strip(),
                    "state": line_state(line),
                    "text": line.text,
                    "di": line.di_text,
                    "vision": line.vision_text,
                    "reasons": line.reasons,
                    # The document-wide check comes last; a spelling it repeats is shown once.
                    "spellings": list(
                        dict.fromkeys([*line.alternatives, *repeats.get(line.id, [])])
                    ),
                    "reviewer": line.reviewer,
                    "reviewed_at": line.reviewed_at,
                }
                for line, place in zip(text.lines, spots, strict=True)
            ],
        }

    def image(self, key: str, number: int) -> bytes:
        folder, document = self.document(key)
        content = image_file(folder, number).read_bytes()
        if hashlib.sha256(content).hexdigest() != document.pages[number - 1].image_sha256:
            raise DocumentError(
                f"the image of page {number} is not the document's; build it again"
            )
        return content


# The pages sent to the browser


def _html(title: str, body: str, scripts: tuple[str, ...] = (), attributes: str = "") -> str:
    tags = "".join(f'<script src="/static/{name}" defer></script>' for name in scripts)
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<script src="/static/theme.js"></script>'
        '<link rel="stylesheet" href="/static/base.css">'
        '<link rel="stylesheet" href="/static/controls.css">'
        '<link rel="stylesheet" href="/static/reader.css">'
        f"<title>{escape(title)}</title>{tags}</head><body{attributes}>{body}</body></html>"
    )


def document_list(entries: list[tuple[str, Document]]) -> str:
    items = "".join(
        f'<li><a href="/documents/{key}">{escape(document.title)}</a> '
        f"<small>{sum(entry.read for entry in document.pages)} of {len(document.pages)} pages "
        "read</small></li>"
        for key, document in entries
    )
    return _html("Documents", f"<main><h1>Documents</h1><ul>{items}</ul></main>")


def reader_page(key: str, document: Document) -> str:
    legend = "".join(
        f'<span class="key" data-state="{state}">{escape(label)}</span>'
        for state, label in STATES.items()
    )
    body = (
        f'<header><div class="top"><h1>{escape(document.title)}</h1>'
        '<p id="message" role="status"></p></div><div class="tools">'
        '<form id="goto"><label>Page <input id="page" type="number" inputmode="numeric" min="1" '
        f'max="{len(document.pages)}" value="1" required></label> of {len(document.pages)} '
        '<button type="submit">Go</button></form>'
        '<div class="group" role="group" aria-label="Zoom">'
        '<button id="zoom-out" type="button" aria-label="Zoom out">−</button>'
        '<output id="zoom">100%</output>'
        '<button id="zoom-in" type="button" aria-label="Zoom in">+</button>'
        '<button id="fit" type="button">Fit width</button></div>'
        '<div class="group" role="group" aria-label="Lines not reviewed">'
        '<button id="previous" type="button">↑ Previous</button>'
        '<button id="next" type="button">↓ Next not reviewed</button></div>'
        + multi_select("state", "Status", STATES)
        + f'<span id="count"></span><span class="legend">{legend}</span></div></header>'
        '<div class="heads" aria-hidden="true"><span>Original scan</span>'
        "<span>Typed copy</span></div>"
        '<main id="pages" aria-label="Pages"><noscript>This page needs JavaScript.</noscript>'
        "</main>"
        '<div id="sideways" tabindex="0" role="region" aria-label="Move both sides sideways" '
        "hidden><div></div></div>"
        '<section id="panel" aria-label="Line details"></section>'
    )
    return _html(
        document.title,
        body,
        ("controls.js", "reader.js"),
        f' class="reader" data-document="{key}"',
    )


def static_files() -> dict[str, tuple[str, str]]:
    """File name to media type and content: fixed at startup, never a folder on disk."""
    web = files(__package__) / "web"
    css, script = "text/css", "text/javascript"
    return {
        "theme.js": (script, THEME_SCRIPT),
        "base.css": (css, CSS),
        "controls.css": (css, CONTROLS_CSS),
        "controls.js": (script, CONTROLS_SCRIPT),
        "reader.css": (css, (web / "reader.css").read_text("utf-8")),
        "reader.js": (script, (web / "reader.js").read_text("utf-8")),
    }


def problem(status: int, message: str) -> Response:
    return JSONResponse({"message": message}, status_code=status)


Endpoint = Callable[[Request], Response]


def guarded(endpoint: Endpoint) -> Endpoint:
    """Answers a failure in fixed words and logs its type only: a validation error quotes the
    document's text. The endpoints are not `async`, so reading files never blocks the others."""

    @wraps(endpoint)
    def call(request: Request) -> Response:
        try:
            return endpoint(request)
        except DocumentError as error:  # safe to show: page numbers and fixed wording
            LOGGER.error("%s", error)
            return problem(409, str(error))
        except (OSError, ValueError, KeyError, TypeError) as error:
            LOGGER.error("A document file could not be read (%s)", type(error).__name__)
            return problem(500, "A file of this document could not be read.")

    return call


def create_app(folders: list[Path], settings: Settings, options: ReaderSettings) -> Starlette:
    library = Library(folders, settings.max_json_bytes)
    static = static_files()

    def known(endpoint: Endpoint) -> Endpoint:
        """404 for a document or page that does not exist."""

        @wraps(endpoint)
        def call(request: Request) -> Response:
            key = request.path_params["key"]
            if key not in library.folders:
                return problem(404, "There is no such document.")
            number = request.path_params.get("page")
            if number is not None and not 1 <= number <= len(library.document(key)[1].pages):
                return problem(404, "The document has no such page.")
            return endpoint(request)

        return guarded(call)

    def index(request: Request) -> Response:
        if len(library.folders) == 1:
            return RedirectResponse(f"/documents/{next(iter(library.folders))}")
        entries = [(key, library.document(key)[1]) for key in library.folders]
        return HTMLResponse(document_list(entries))

    def read(request: Request) -> Response:
        key = request.path_params["key"]
        return HTMLResponse(reader_page(key, library.document(key)[1]))

    def listing(request: Request) -> Response:
        return JSONResponse(library.listing(request.path_params["key"], options))

    def counts(request: Request) -> Response:
        return JSONResponse(library.counts(request.path_params["key"]))

    def lines(request: Request) -> Response:
        return JSONResponse(library.lines(request.path_params["key"], request.path_params["page"]))

    def image(request: Request) -> Response:
        content = library.image(request.path_params["key"], request.path_params["page"])
        return Response(content, media_type="image/png")

    def asset(request: Request) -> Response:
        found = static.get(request.path_params["name"])
        return Response(found[1], media_type=found[0]) if found else problem(404, "No such file.")

    return Starlette(
        routes=[
            Route("/", guarded(index)),
            Route("/documents/{key}", known(read)),
            Route("/api/documents/{key}", known(listing)),
            Route("/api/documents/{key}/counts", known(counts)),
            Route("/api/documents/{key}/pages/{page:int}", known(lines)),
            Route("/api/documents/{key}/pages/{page:int}/image", known(image)),
            Route("/static/{name}", asset),
        ],
        middleware=[
            Middleware(ProtectiveHeaders),
            Middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS, www_redirect=False),
        ],
    )


def main(argv: list[str] | None = None) -> int:
    options = ReaderSettings()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", type=Path, nargs="+", metavar="folder")
    parser.add_argument("--port", type=int, default=options.port)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        app = create_app(args.folders, load_settings(args.config), options)
    except DocumentError as error:
        LOGGER.error("%s", error)
        return 1
    except (OSError, ValidationError, ValueError, KeyError, TypeError) as error:
        LOGGER.error(
            "A document folder could not be opened (%s); build it with the document stage",
            type(error).__name__,
        )
        return 1
    try:
        listener = socket.create_server((HOST, args.port))
    except (OSError, OverflowError):
        LOGGER.error("Port %d is not free; choose another with --port", args.port)
        return 1
    with listener:
        port = listener.getsockname()[1]
        LOGGER.info(
            "The reader is open on this computer: http://%s:%d/ (Ctrl+C stops it)", HOST, port
        )
        # No access log: nothing is kept about what was read.
        config = uvicorn.Config(
            app, access_log=False, log_level="warning", server_header=False, lifespan="off"
        )
        # uvicorn raises the Ctrl+C that stopped it again, once it has closed everything.
        with suppress(KeyboardInterrupt):
            uvicorn.Server(config).run(sockets=[listener])
        LOGGER.info("The reader is closed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
