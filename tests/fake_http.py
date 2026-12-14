"""A 127.0.0.1 chat-completions server for the tests of the HTTP brain (tests/test_brains.py, tests/test_conversation.py, tests/test_brain_stream.py)."""
import http.server
import json
import threading
import time


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False


CUT = object()      # a piece: wait until the client has cut the connection (s.cut is set then), and end the response
BREAK = object()    # a piece (chunked): announce a chunk, send none of it and drop the connection


PING = [b": ping\n", 0.2] * 40     # eight seconds of comments: a stream that never goes quiet, so only the client's own deadline ends it


def serve():
    """Set s.reply = (status, body) or s.hold = seconds; s.seen holds each request. s.reply may be a function of the request's JSON body that gives
    (status, body); a body that is a list is sent as a stream (`text/event-stream`, no length, the connection closed at the end): its items are bytes
    to write (a flush each), a number of seconds to wait, CUT or BREAK. `s.chunked`: the stream is HTTP/1.1 with chunked encoding (else HTTP/1.0, which
    ends with the connection); `s.cut` is set when the client has cut the connection (at CUT, or when a write fails). `PING` is a list of pieces that
    keeps a stream alive without a word of answer. `sse` makes such a list from the chat-completion chunks it is given."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            s.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            time.sleep(s.hold)
            status, out = (s.reply(body) if callable(s.reply) else s.reply) or (200, {"choices": [{"message": {"content": "pong"}}]})
            if isinstance(out, list):
                if s.chunked:
                    self.protocol_version = "HTTP/1.1"
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream")
                if s.chunked:
                    self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for piece in out:
                        if piece is CUT:
                            self.connection.settimeout(10)
                            while self.connection.recv(1):      # the client sends nothing more: the end of its side is the cut
                                pass
                            s.cut.set()
                            break
                        if piece is BREAK:
                            self.wfile.write(b"1000\r\nx")
                            self.wfile.flush()
                            break
                        if isinstance(piece, (int, float)):
                            time.sleep(piece)
                            continue
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece) if s.chunked else piece)
                        self.wfile.flush()
                    else:
                        if s.chunked:
                            self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    s.cut.set()     # a write that fails: the client has gone
                self.close_connection = True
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
    s.seen, s.reply, s.hold, s.chunked, s.cut, s.url = [], None, 0, False, threading.Event(), f"http://127.0.0.1:{s.server_address[1]}"
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def sse(*chunks, done=True):
    """The pieces of a stream for `s.reply`: each chunk (a dict, or text for a delta of the content) is one `data:` event; then `[DONE]`."""
    out = [b"data: " + json.dumps({"choices": [{"delta": {"content": c}}]} if isinstance(c, str) else c).encode() + b"\n\n" for c in chunks]
    return out + ([b"data: [DONE]\n\n"] if done else [])
