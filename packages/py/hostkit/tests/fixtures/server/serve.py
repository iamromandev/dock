"""A stand-in plugin server for the tests: `serve.py <port> <mode>`.

Modes: ok (200 on /health), never (listens, never answers 200), silent (sleeps before it listens),
redirect (302), big (200 with a body over 4 KB), exit (exits at once), stubborn (ok, with a child that ignores
SIGTERM). It prints a line first, with its cwd and the names and values of its environment (only those it was given),
so a test can read them from the log.
"""

import json
import os
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

port, mode = int(sys.argv[1]), sys.argv[2]
print(f"serve.py {mode} cwd={os.getcwd()} env={json.dumps(dict(os.environ), sort_keys=True)}", flush=True)
if mode == "stubborn":
    code = "import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);print('up',flush=True);time.sleep(600)"
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
    child.stdout.readline()  # it ignores SIGTERM from here on
    print(f"child={child.pid}", flush=True)
if mode == "exit":
    sys.exit(3)
if mode == "silent":
    time.sleep(600)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b"x" * 5000 if mode == "big" else b"ok"
        self.send_response(404 if mode == "never" else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


HTTPServer(("127.0.0.1", port), Handler).serve_forever()
