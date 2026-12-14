"""A 127.0.0.1 chat-completions server for the tests of the HTTP brain (tests/test_brains.py, tests/test_conversation.py, tests/test_brain_stream.py)."""
import http.server
import json
import threading
import time


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False


def serve():
    """Set s.reply = (status, body) or s.hold = seconds; s.seen holds each request. s.reply may be a function of the request's JSON body that gives
    (status, body); a body that is a list is sent as a stream (`text/event-stream`, no length, the connection closed at the end): its items are bytes
    to write (a flush each) or a number of seconds to wait. `sse` makes such a list from the chat-completion chunks it is given."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            s.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            time.sleep(s.hold)
            status, out = (s.reply(body) if callable(s.reply) else s.reply) or (200, {"choices": [{"message": {"content": "pong"}}]})
            if isinstance(out, list):
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for piece in out:
                    try:
                        time.sleep(piece) if isinstance(piece, (int, float)) else (self.wfile.write(piece), self.wfile.flush())
                    except OSError:
                        return
                return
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


def sse(*chunks, done=True):
    """The pieces of a stream for `s.reply`: each chunk (a dict, or text for a delta of the content) is one `data:` event; then `[DONE]`."""
    out = [b"data: " + json.dumps({"choices": [{"delta": {"content": c}}]} if isinstance(c, str) else c).encode() + b"\n\n" for c in chunks]
    return out + ([b"data: [DONE]\n\n"] if done else [])
