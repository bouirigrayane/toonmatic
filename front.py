#!/usr/bin/env python3
"""Frontal ToonMatic (prod) : sert le site statique + proxifie le backend (port 5002).
En production : héberge le site et le backend sur le même domaine (les boutons
pointent vers /checkout/fr et /checkout/en), ou mets l'URL complète du backend
dans build_site_leo.py si le site est hébergé ailleurs.
Lancer : python3 front.py  (port sur PORT, défaut 8000)
"""
import os
import socketserver
import http.server
import urllib.request
import urllib.error

BACKEND = os.environ.get("BACKEND_URL", "http://127.0.0.1:5002")

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Ne pas suivre les redirections : les renvoyer telles quelles au navigateur."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

_OPENER = urllib.request.build_opener(_NoRedirect)
PREFIXES = ("/checkout", "/webhook", "/download", "/license", "/admin", "/health")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "site")


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def _is_backend(self):
        return self.path.split("?")[0].startswith(PREFIXES)

    def _proxy(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        req = urllib.request.Request(BACKEND + self.path, data=body, method=self.command)
        for h in ("Content-Type", "x-signature", "Authorization"):
            if self.headers.get(h):
                req.add_header(h, self.headers[h])
        hdrs = {}
        try:
            with _OPENER.open(req, timeout=30) as r:
                data, code = r.read(), r.status
                ctype = r.headers.get("Content-Type", "application/octet-stream")
                hdrs = {k: r.headers.get(k) for k in ("WWW-Authenticate", "Location") if r.headers.get(k)}
        except urllib.error.HTTPError as e:
            data, code = e.read(), e.code
            ctype = e.headers.get("Content-Type", "text/html; charset=utf-8")
            hdrs = {k: e.headers.get(k) for k in ("WWW-Authenticate", "Location") if e.headers.get(k)}
        except Exception as e:
            data, code, ctype = f"Backend ToonMatic injoignable : {e}".encode(), 502, "text/plain; charset=utf-8"
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in hdrs.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self):
        self._proxy() if self._is_backend() else super().do_GET()

    def do_HEAD(self):
        self._proxy() if self._is_backend() else super().do_HEAD()

    def do_POST(self):
        self._proxy() if self._is_backend() else self.send_error(405)

    def log_message(self, fmt, *args):
        pass  # silencieux


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("0.0.0.0", port), Handler) as httpd:
        print(f"Frontal ToonMatic sur http://0.0.0.0:{port} (site + proxy backend 5002)")
        httpd.serve_forever()
