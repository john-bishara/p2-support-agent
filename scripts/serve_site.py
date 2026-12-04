"""Serve the built static demo locally, with the right content types for JavaScript modules and WebAssembly.

    uv run --project api python scripts/serve_site.py [site_dir] [port]     # default: _site, 8000

`python -m http.server` takes types from the operating system; on Windows it can send .mjs as text/plain, and the
browser then refuses to run Pyodide. This server listens on 127.0.0.1 only.
"""

from __future__ import annotations

import functools
import http.server
import sys
from pathlib import Path
from typing import ClassVar

ROOT = Path(__file__).resolve().parent.parent
HOST = "127.0.0.1"


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map: ClassVar[dict[str, str]] = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".html": "text/html", ".css": "text/css", ".js": "text/javascript",
                      ".mjs": "text/javascript", ".json": "application/json", ".wasm": "application/wasm",
                      ".zip": "application/zip", ".txt": "text/plain; charset=utf-8"}


def main(site: Path, port: int) -> None:
    if not (site / "index.html").is_file():
        raise SystemExit(f"{site} has no index.html: build it first (uv run --project api python "
                         "scripts/build_site.py)")
    server = http.server.ThreadingHTTPServer((HOST, port), functools.partial(Handler, directory=str(site)))
    print(f"serving {site} at http://{HOST}:{port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "_site", int(sys.argv[2]) if len(sys.argv) > 2 else 8000)
