"""Local website (+ optional tracker).
  python serve.py            website only  -> http://localhost:8000
  python serve.py --track    website + tracker running together
"""
import argparse
import functools
import http.server
import subprocess
import sys

ap = argparse.ArgumentParser()
ap.add_argument("--track", action="store_true", help="also run worker.py --loop")
ap.add_argument("--port", type=int, default=8000)
a = ap.parse_args()

worker = subprocess.Popen([sys.executable, "worker.py", "--loop"]) if a.track else None
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory="docs")
srv = http.server.ThreadingHTTPServer(("127.0.0.1", a.port), handler)
print(f"Website: http://localhost:{a.port}   (Ctrl+C to stop)", flush=True)
try:
    srv.serve_forever()
except KeyboardInterrupt:
    pass
finally:
    srv.server_close()
    if worker:
        worker.terminate()
