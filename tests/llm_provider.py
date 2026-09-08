"""Stand-ins for Bedrock and Gemini, as HTTP servers rather than mocks.

The same reasoning as ``oidc_provider``: the interesting part of these adapters
is the wire — the tool config Bedrock is sent, where the Gemini key travels, what
happens when a provider answers 400 to one shape of request and 200 to another.
Patching ``httpx.post`` would test that the code calls a function, which is not
the part that has ever been wrong.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import urlparse

POLL_INTERVAL = 0.02


@dataclass
class Recording:
    """What the last request carried, so a test can assert on the wire."""

    path: str = ''
    headers: dict[str, str] = field(default_factory=dict)
    body: dict[str, Any] = field(default_factory=dict)
    query: str = ''
    count: int = 0


class FakeLlmServer:
    """Answers like Bedrock's Converse API and Gemini's generateContent."""

    def __init__(self) -> None:
        self.recording = Recording()

        #: Status codes to answer with, in order. A 400 first is how a family
        #: that refuses forced tool choice behaves.
        self.statuses: list[int] = []

        #: What to hand back on success. Set by the test.
        self.payload: dict[str, Any] = {}

        self._server = HTTPServer(('127.0.0.1', 0), self._handler())
        self.url = f'http://127.0.0.1:{self._server.server_port}'
        threading.Thread(
            target=self._server.serve_forever,
            kwargs={'poll_interval': POLL_INTERVAL},
            daemon=True,
        ).start()

    def stop(self) -> None:
        self._server.shutdown()

    def bedrock_answer(self, arguments: dict[str, Any]) -> None:
        """A Converse response where the model called the tool."""
        self.payload = {
            'output': {'message': {'content': [
                {'toolUse': {'toolUseId': 't1', 'name': 'build_resume', 'input': arguments}},
            ]}},
            'stopReason': 'tool_use',
        }

    def bedrock_text(self, text: str, stop_reason: str = 'end_turn') -> None:
        """A Converse response where the model wrote text instead."""
        self.payload = {
            'output': {'message': {'content': [{'text': text}]}},
            'stopReason': stop_reason,
        }

    def gemini_answer(self, text: str, finish_reason: str = 'STOP') -> None:
        self.payload = {
            'candidates': [{'content': {'parts': [{'text': text}]}, 'finishReason': finish_reason}],
        }

    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                """Quiet."""

            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's contract
                length = int(self.headers.get('Content-Length', 0))
                raw = self.rfile.read(length)

                server.recording.count += 1
                server.recording.path = urlparse(self.path).path
                server.recording.query = urlparse(self.path).query
                server.recording.headers = dict(self.headers)
                server.recording.body = json.loads(raw) if raw else {}

                status = server.statuses.pop(0) if server.statuses else 200
                body = json.dumps(server.payload if status == 200 else {'message': 'refused'}).encode()

                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler
