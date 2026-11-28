"""Interruptible streaming reads; cancellation closes the underlying connection."""
import http.client
import queue
import socket
import threading
import time
import urllib.request


def lines(request, timeout, checkpoint, handlers=()):
    messages = queue.Queue()
    lock = threading.Lock()
    sockets = []
    cancelled = threading.Event()

    def shutdown(sock):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()

    class TrackedConnection:
        def connect(self):
            super().connect()
            # Connecting has a network deadline; model response headers and
            # tokens use the caller's optional deadline, including first token.
            self.sock.settimeout(None)
            with lock:
                sockets.append(self.sock)
                if cancelled.is_set():
                    shutdown(self.sock)

    class HTTPConnection(TrackedConnection, http.client.HTTPConnection):
        pass

    class HTTPSConnection(TrackedConnection, http.client.HTTPSConnection):
        pass

    class HTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(HTTPConnection, req)

    class HTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(HTTPSConnection, req, context=self._context)

    def read():
        try:
            opener = urllib.request.build_opener(HTTPHandler(), HTTPSHandler(), *handlers)
            with opener.open(request, timeout=30) as response:
                for raw in response:
                    if cancelled.is_set():
                        return
                    messages.put(("line", raw))
            messages.put(("done", None))
        except Exception as ex:
            messages.put(("error", ex))

    worker = threading.Thread(target=read, name="model-stream", daemon=True)
    worker.start()
    elapsed = 0.0
    previous = time.monotonic()
    try:
        while True:
            elapsed += time.monotonic() - previous
            checkpoint()  # Runs on the match thread, even before first token.
            previous = time.monotonic()  # Paused time does not consume the limit.
            if timeout is not None and elapsed >= timeout:
                raise TimeoutError()
            try:
                kind, value = messages.get(timeout=min(.2, max(.001, timeout - elapsed)) if timeout is not None else .2)
            except queue.Empty:
                continue
            if kind == "done":
                return
            if kind == "error":
                raise value
            yield value
    finally:
        cancelled.set()
        with lock:
            for sock in sockets:
                shutdown(sock)
        worker.join(timeout=.5)
