"""Shared fixtures and controlled local HTTP test server for research engine tests."""

from __future__ import annotations

import threading
import time
from collections.abc import Generator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest


@dataclass
class LocalServerState:
    """Tracks requests and concurrency against the local test HTTP server."""

    active_requests: int = 0
    max_concurrent_requests: int = 0
    requested_paths: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


def _rich_article_html(
    *,
    title: str,
    heading: str,
    paragraphs: list[str],
) -> str:
    body_paras = "\n".join(f"<p>{p}</p>" for p in paragraphs)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>{title}</title>
</head>
<body>
  <header><nav><a href="/">Home</a> | <a href="/about">About</a></nav></header>
  <main>
    <article>
      <h1>{heading}</h1>
      {body_paras}
    </article>
  </main>
  <footer><p>Copyright Example Research Corpus</p></footer>
</body>
</html>
"""


@pytest.fixture
def local_research_server() -> Generator[tuple[str, LocalServerState], None, None]:
    """Start a local ThreadingHTTPServer serving controlled test pages."""
    state = LocalServerState()

    routes: dict[str, tuple[int, str, str]] = {
        "/article-1": (
            200,
            "text/html; charset=utf-8",
            _rich_article_html(
                title="Quantum Error Correction Advances",
                heading="Surface Codes and Logical Qubits",
                paragraphs=[
                    (
                        "Early experimental setups focused on small-scale superconducting circuits "
                        "operating at millikelvin temperatures inside dilution refrigerators."
                    ),
                    (
                        "Recent milestones in quantum error correction demonstrate that surface code "
                        "implementations can suppress logical error rates below physical qubit thresholds "
                        "as code distance increases from three to seven."
                    ),
                    (
                        "Fault-tolerant quantum computing relies on real-time syndrome decoding and "
                        "low-latency classical control electronics to correct bit-flip and phase-flip errors."
                    ),
                ],
            ),
        ),
        "/article-2": (
            200,
            "text/html; charset=utf-8",
            _rich_article_html(
                title="Neutral Atom Quantum Processors",
                heading="Reconfigurable Optical Tweezers",
                paragraphs=[
                    (
                        "Optical tweezer arrays trap hundreds of neutral rubidium atoms in vacuum "
                        "chambers using precisely modulated laser beams."
                    ),
                    (
                        "Quantum error correction with neutral atom arrays enables transversal CNOT gates "
                        "and dynamical qubit shuttling across zoned architectures, reducing overhead."
                    ),
                    (
                        "Researchers observed sustained coherence times exceeding one second during "
                        "mid-circuit measurement and feed-forward operations."
                    ),
                ],
            ),
        ),
        "/ranked-order": (
            200,
            "text/html; charset=utf-8",
            _rich_article_html(
                title="Passage Ranking Test Article",
                heading="Evaluating Passage Relevance",
                paragraphs=[
                    (
                        "Culinary traditions across coastal Mediterranean towns emphasize olive oil, "
                        "seasonal vegetables, and slow-simmered sauces prepared in clay pots."
                    ),
                    (
                        "Historic stone bridges in northern valleys were engineered with interlocking "
                        "granite arches to withstand spring snowmelt floods."
                    ),
                    (
                        "Quantum error correction protocols use stabilizer measurements and syndrome "
                        "extraction to protect logical qubits against decoherence noise."
                    ),
                ],
            ),
        ),
        "/captcha": (
            200,
            "text/html; charset=utf-8",
            """<!DOCTYPE html>
<html>
<head><title>Just a moment...</title></head>
<body>
  <div id="cf-browser-verification">Checking your browser before accessing the site.</div>
</body>
</html>""",
        ),
        "/login": (
            200,
            "text/html; charset=utf-8",
            """<!DOCTYPE html>
<html>
<head><title>Member Portal</title></head>
<body>
  <h1>Please sign in</h1>
  <form><input type="text" name="user" /><input type="password" name="pw" /></form>
</body>
</html>""",
        ),
        "/non-html": (
            200,
            "application/pdf",
            "%PDF-1.4\n%Fake PDF payload for testing NON_HTML handling.\n",
        ),
        "/empty": (
            200,
            "text/html; charset=utf-8",
            "<!DOCTYPE html><html><head><title>Empty</title></head><body><p>Hi</p></body></html>",
        ),
        "/blocked/secret-doc": (
            200,
            "text/html; charset=utf-8",
            _rich_article_html(
                title="Blocked Document",
                heading="Should Not Be Fetched",
                paragraphs=[
                    "This document is disallowed by robots.txt and should never be fetched by the browser."
                    * 3
                ],
            ),
        ),
        "/robots.txt": (
            200,
            "text/plain; charset=utf-8",
            "User-agent: *\nDisallow: /blocked/\n",
        ),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            with state.lock:
                state.requested_paths.append(path)
                if path != "/robots.txt":
                    state.active_requests += 1
                    if state.active_requests > state.max_concurrent_requests:
                        state.max_concurrent_requests = state.active_requests

            try:
                if path == "/slow":
                    time.sleep(2.5)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(b"<html><body><p>Too slow</p></body></html>")
                    return

                if path == "/redirect-to-article":
                    self.send_response(302)
                    self.send_header("Location", "/article-1")
                    self.end_headers()
                    return

                if path in routes:
                    status, content_type, body = routes[path]
                    payload = body.encode("utf-8")
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Not Found")
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                if path != "/robots.txt":
                    with state.lock:
                        state.active_requests -= 1

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)
