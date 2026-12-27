#!/usr/bin/env python3
"""Loopback fixture API for Kirim slice 0 acceptance (Clubs API domain).

Endpoints (all GET):
  /v1/clubs/42            200 {"id":42,"name":"Garuda","memberCount":18}
  /v1/clubs/string-count  200 memberCount as string (type drift)
  /v1/clubs/missing-count 200 without memberCount
  /v1/clubs/null-count    200 memberCount null
  /v1/clubs/500           500 {"error":"boom"}
  /v1/clubs/bad-json      200 malformed JSON body
  /v1/clubs/big           200 JSON body > 2 MiB (over processing limit)
  /v1/clubs/auth          200 only with Authorization: Bearer <KIRIM_FIXTURE_TOKEN>
  /v1/clubs/binary        200 non-UTF-8 body
  /v1/clubs/deep          200 JSON nested 70 arrays deep
  /v1/clubs/dup-keys      200 duplicate decoded keys memberCount/member\\u0043ount
  /v1/clubs/unicode       200 unicode keys for pointer checks
  anything else           404 {"error":"not found"}
"""
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = os.environ.get("KIRIM_FIXTURE_TOKEN", "fixture-secret-token")
HITS = {"n": 0}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body: bytes, ctype="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path
        if p == "/__hits":
            self._send(200, ('{"hits":%d}' % HITS["n"]).encode())
            return
        HITS["n"] += 1
        if p == "/v1/clubs/42":
            self._send(200, b'{"id":42,"name":"Garuda","memberCount":18}')
        elif p == "/v1/clubs/string-count":
            self._send(200, b'{"id":42,"name":"Garuda","memberCount":"18"}')
        elif p == "/v1/clubs/missing-count":
            self._send(200, b'{"id":42,"name":"Garuda"}')
        elif p == "/v1/clubs/null-count":
            self._send(200, b'{"id":42,"name":"Garuda","memberCount":null}')
        elif p == "/v1/clubs/500":
            self._send(500, b'{"error":"boom"}')
        elif p == "/v1/clubs/bad-json":
            self._send(200, b'{"id":42,"memberCount":')
        elif p == "/v1/clubs/big":
            pad = "x" * (2 * 1024 * 1024 + 1024)
            body = ('{"id":42,"memberCount":18,"pad":"%s"}' % pad).encode()
            self._send(200, body)
        elif p == "/v1/clubs/dup-keys":
            self._send(200, b'{"id":42,"memberCount":18,"member\u0043ount":"18"}')
        elif p == "/v1/clubs/unicode":
            self._send(200, '{"é":{"🙂":7},"memberCount":18}'.encode())
        elif p == "/v1/clubs/many-keys":
            body = ("{" + ",".join('"k%d":%d' % (i, i) for i in range(100000)) + "}").encode()
            self._send(200, body)
        elif p == "/v1/clubs/many-empty":
            body = ('{"clubs":[' + ",".join("{}" for _ in range(10000)) + "]}").encode()
            self._send(200, body)
        elif p == "/v1/clubs/many-empty-32k":
            body = ('{"clubs":[' + ",".join("{}" for _ in range(32000)) + "]}").encode()
            self._send(200, body)
        elif p == "/v1/clubs/list":
            self._send(200, b'{"clubs":[{"name":"Garuda","memberCount":18}]}')
        elif p == "/v1/clubs/binary":
            self._send(200, b"\xff\xfe\x00binary", ctype="application/octet-stream")
        elif p == "/v1/clubs/deep":
            self._send(200, ("[" * 70 + "1" + "]" * 70).encode())
        elif p == "/v1/clubs/auth":
            if self.headers.get("Authorization") == "Bearer " + TOKEN:
                self._send(200, b'{"id":42,"name":"Garuda","memberCount":18}')
            else:
                self._send(401, b'{"error":"unauthorized"}')
        else:
            self._send(404, b'{"error":"not found"}')

    do_POST = do_GET

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18231
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
