#!/usr/bin/env python3
"""
Hostname-routing reverse proxy for the geocodes stack on nrp.

The chart bakes ONE `global.port` into every URL it writes into the client's
facets config (e.g. http://qlever.localhost:4000/graphspace/facetsearch,
http://oss.localhost:4000/..., http://geocodes.localhost:4000/ec/api ...).
Because kubectl port-forward binds each service to its OWN local port, a single
consumed port can't map to all of them directly. This proxy solves that: it
listens on ONE local port and dispatches to the right forwarded upstream by the
HTTP Host header.

Design:
  /etc/hosts         127.0.0.1 qlever.localhost oss.localhost geocodes.localhost \
                             sparqlui.localhost qlever-ui.localhost qlever-petrimaps.localhost
  values-nrp.yaml    global.port: "4000"   global.scheme: http
  port-forward.sh    forwards each service to a DISTINCT high local port below
  this proxy         listens on 127.0.0.1:4000 and routes by Host

Usage:
  proxy.py            # foreground; Ctrl-C to stop
  proxy.py --no-wait  # background daemon (writes .pf.proxy.pid, survives shell exit)
  proxy.py --stop     # stop the background daemon
"""

import http.server
import socketserver
import urllib.request
import os
import signal
import sys

LISTEN_HOST = "127.0.0.1"
# The single port baked into all config URLs (must match values global.port).
LISTEN_PORT = int(os.environ.get("GEODES_PROXY_PORT", "4000"))

# Host -> upstream local:port that kubectl port-forwards each service onto.
ROUTES = {
    "qlever.localhost":          ("127.0.0.1", int(os.environ.get("PF_QLEVER", "17001"))),
    "qlever-ui.localhost":       ("127.0.0.1", int(os.environ.get("PF_QLEVER_UI", "17005"))),
    "qlever-petrimaps.localhost":("127.0.0.1", int(os.environ.get("PF_PETRIMAPS", "17007"))),
    "oss.localhost":             ("127.0.0.1", int(os.environ.get("PF_S3", "17002"))),
    "geocodes.localhost":        ("127.0.0.1", int(os.environ.get("PF_GEOCODES", "17004"))),
    "sparqlui.localhost":        ("127.0.0.1", int(os.environ.get("PF_SPARQLUI", "17006"))),
    "sched.localhost":           ("127.0.0.1", int(os.environ.get("PF_DAGSTER", "17009"))),
}

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _cors_headers(self):
        # Reverse-proxy edge: allow any cross-origin caller (the client UI is on
        # a different *.localhost:4000 origin than the services it calls).
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept, Authorization, X-Requested-With")
        # Allow the browser to read QLever's query-time meta / result headers.
        self.send_header("Access-Control-Expose-Headers", "Content-Length")

    def _preflight(self):
        # CORS preflight: respond immediately, do not forward upstream.
        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _forward(self):
        # Handle CORS preflight (OPTIONS with Access-Control-Request-*).
        if self.command == "OPTIONS" and self.headers.get("Access-Control-Request-Method"):
            self._preflight()
            return
        host = self.headers.get("Host") or ""
        host = host.split(":")[0].lower()
        upstream = ROUTES.get(host)
        if upstream is None:
            self.send_error(502, f"No upstream for host {host!r}")
            return
        uhost, uport = upstream
        body = None
        if self.command in ("POST", "PUT", "PATCH"):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""

        url = f"http://{uhost}:{uport}{self.path}"
        req = urllib.request.Request(url, data=body, method=self.command)
        # Copy through request headers except Host (rewritten) and hop-by-hop ones.
        for k, v in self.headers.items():
            if k.lower() in ("host", "connection", "keep-alive", "proxy-connection", "transfer-encoding"):
                continue
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
                self.send_response(resp.status)
                self._cors_headers()
                ctype = resp.headers.get("Content-Type")
                if ctype:
                    self.send_header("Content-Type", ctype)
                # Always frame with Content-Length so the browser knows the body
                # is complete (some upstreams omit it, which makes clients wait
                # for connection close).
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as e:
            data = e.read()
            self.send_response(e.code)
            self._cors_headers()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            self.send_error(502, f"Upstream error: {e}")

    do_GET = _forward
    do_POST = _forward
    do_PUT = _forward
    do_PATCH = _forward
    do_DELETE = _forward
    do_HEAD = _forward
    do_OPTIONS = _forward

    def log_message(self, fmt, *args):
        sys.stderr.write(fmt % args + "\n")


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def main():
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(f"GeoCodes proxy listening on http://{LISTEN_HOST}:{LISTEN_PORT}")
    print("Routes:", ", ".join(f"{h}->{a[0]}:{a[1]}" for h, a in ROUTES.items()))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    if "--stop" in sys.argv:
        pf = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".pf.proxy.pid")
        if os.path.exists(pf):
            pid = open(pf).read().strip()
            try:
                os.kill(int(pid), signal.SIGTERM)
                print(f"Stopped proxy pid {pid}")
            except ProcessLookupError:
                print(f"pid {pid} already gone")
            os.remove(pf)
        else:
            print("No proxy pidfile; nothing to stop.")
        sys.exit(0)
    if "--no-wait" in sys.argv:
        pf = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".pf.proxy.pid")
        pid = os.fork()
        if pid == 0:
            os.setsid()
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".pf.proxy.log"), "w") as lf:
                os.dup2(lf.fileno(), 1)
                os.dup2(lf.fileno(), 2)
            main()
        else:
            open(pf, "w").write(str(pid))
            print(f"Proxy running in background (pid {pid}); stop with: {sys.argv[0]} --stop")
        sys.exit(0)
    main()