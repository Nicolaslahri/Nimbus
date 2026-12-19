"""A tiny fake OpenAI-compatible server for tests and benchmarks: HTTP/1.1 keep-alive, SSE streaming with a delay
per token, optional simulated connection-setup latency, optional refusal of images. Counts connections and
requests so tests can prove connections are reused."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPLY = {"see": "a desktop", "actions": [{"do": "click", "x": 1, "y": 2}, {"do": "type", "text": "hi"},
                                         {"do": "press", "key": "Enter"}], "say": "ok", "done": True}


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, reply=None, token_ms=15, accept_ms=0, ttft_ms=0, refuse_images=False, keepalive=True,
                 chunk=4, refuse_fields=()):
        self.reply = json.dumps(reply or REPLY)
        self.token_ms, self.accept_ms, self.ttft_ms = token_ms, accept_ms, ttft_ms
        self.refuse_images, self.keepalive, self.chunk = refuse_images, keepalive, chunk
        self.refuse_fields = refuse_fields
        self.connections = 0
        self.requests: list[dict] = []
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}/v1"

    def get_request(self):
        sock, addr = super().get_request()
        self.connections += 1
        if self.accept_ms:
            time.sleep(self.accept_ms / 1000)  # stands in for the TCP+TLS round trips of a remote API
        return sock, addr

    def handle_error(self, request, client_address):
        pass  # clients that hang up mid-stream are part of the tests

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.shutdown()
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body: bytes, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        srv = self.server
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        srv.requests.append(body)
        has_img = "image_url" in json.dumps(body.get("messages", []))
        if srv.refuse_images and has_img:
            return self._send(400, b'{"error":"image input is not supported by this model"}')
        for f in srv.refuse_fields:
            if f in body:
                return self._send(400, json.dumps({"error": f"unknown field {f}"}).encode())
        if not body.get("stream"):
            return self._send(200, json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode())
        time.sleep(srv.ttft_ms / 1000)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        if not srv.keepalive:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()

        def chunk(b: bytes):
            self.wfile.write(f"{len(b):x}\r\n".encode() + b + b"\r\n")
            self.wfile.flush()

        t = srv.reply
        for i in range(0, len(t), srv.chunk):
            time.sleep(srv.token_ms / 1000)
            chunk(("data: " + json.dumps({"choices": [{"delta": {"content": t[i:i + srv.chunk]}}]}) + "\n\n").encode())
        chunk(b"data: [DONE]\n\n")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()
