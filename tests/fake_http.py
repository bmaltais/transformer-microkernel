"""A 127.0.0.1 chat-completions server for the tests of the HTTP brain (tests/test_brains.py, tests/test_conversation.py)."""
import http.server
import json
import threading
import time


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False


def serve():
    """Set s.reply = (status, body) or s.hold = seconds; s.seen holds each request."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            s.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            time.sleep(s.hold)
            status, out = s.reply or (200, {"choices": [{"message": {"content": "pong"}}]})
            data = out if isinstance(out, bytes) else json.dumps(out).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    s = _Server(("127.0.0.1", 0), H)
    s.seen, s.reply, s.hold, s.url = [], None, 0, f"http://127.0.0.1:{s.server_address[1]}"
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()
