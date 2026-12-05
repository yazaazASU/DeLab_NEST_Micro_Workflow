"""Loopback-only browser controls for the NEST plot workflow."""
import argparse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http import HTTPStatus
import json
import mimetypes
from pathlib import Path
import subprocess
import sys
from threading import Lock, Thread
from urllib.parse import parse_qs, unquote, urlsplit

from nest_workflow import PORTABLE_ROOT, ROOT, list_models, plot_id

OUTPUTS = ROOT / "Outputs"
INTERFACE = ROOT / "nest_workflow.html"


class WorkflowServer(ThreadingHTTPServer):
    def __init__(self, port, portable_root):
        super().__init__(("127.0.0.1", port), Handler)
        self.portable_root = portable_root
        self.guard = Lock()
        self.job = {"state": "idle", "plot": "", "lines": deque(maxlen=300)}

    def run_job(self, command):
        try:
            with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                  errors="replace") as process:
                for line in process.stdout:
                    with self.guard:
                        self.job["lines"].append(line.rstrip()[:2000])
                status = process.wait()
            with self.guard:
                self.job["state"] = "complete" if status == 0 else "failed"
        except OSError as exc:
            with self.guard:
                self.job["lines"].append(str(exc))
                self.job["state"] = "failed"


class Handler(BaseHTTPRequestHandler):
    def valid_host(self):
        port = self.server.server_port
        return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def respond(self, data, mime, status=HTTPStatus.OK):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, value, status=HTTPStatus.OK):
        self.respond(json.dumps(value).encode(), "application/json; charset=utf-8", status)

    def do_GET(self):
        if not self.valid_host():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        url = urlsplit(self.path)
        if url.path == "/":
            self.respond(INTERFACE.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/models":
            try:
                port = int(parse_qs(url.query).get("port", ["11434"])[0])
                self.send_json({"models": list_models(port)})
            except (OSError, ValueError) as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.BAD_GATEWAY)
        elif url.path == "/api/status":
            try:
                plot = plot_id(parse_qs(url.query)["plot"][0])
            except (KeyError, ValueError):
                self.send_json({"error": "Provide a valid NEST grid ID."}, HTTPStatus.BAD_REQUEST)
                return
            with self.server.guard:
                job = self.server.job
                payload = {"state": job["state"], "plot": job["plot"], "lines": list(job["lines"])}
            root = OUTPUTS / plot
            files = {
                "stageA": "intermediates/3engines_base_dashboard.html",
                "stageBC": "nest_dashboard.html",
                "report": "NEST_Executive_Report.md",
            }
            payload["outputs"] = {key: f"/output/{plot}/{relative}" for key, relative in files.items()
                                  if (root / relative).is_file()}
            self.send_json(payload)
        elif url.path.startswith("/output/"):
            try:
                _, _, requested, relative = unquote(url.path).split("/", 3)
                root = (OUTPUTS / plot_id(requested)).resolve()
                path = (root / relative).resolve()
                if not path.is_relative_to(root) or not path.is_file() or path.suffix.lower() not in {
                    ".html", ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".geojson",
                    ".json", ".csv", ".md", ".js", ".css", ".svg", ".glb",
                }:
                    raise ValueError("Output not found.")
                mime = "text/plain; charset=utf-8" if path.suffix == ".md" else mimetypes.guess_type(path)[0]
                self.respond(path.read_bytes(), mime or "application/octet-stream")
            except (OSError, ValueError):
                self.send_error(HTTPStatus.NOT_FOUND)
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        origin = f"http://{self.headers.get('Host')}"
        if (not self.valid_host() or self.headers.get("Origin") != origin
                or self.headers.get_content_type() != "application/json"):
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        if self.path != "/api/run":
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16000:
                raise ValueError("Invalid request size.")
            fields = json.loads(self.rfile.read(size))
            plot = plot_id(fields["plot"])
            phase = fields["phase"]
            model, title, brief = (fields.get(name, "").strip() for name in ("model", "title", "brief"))
            port = int(fields.get("ollamaPort", 11434))
            if phase not in ("a", "bc", "all") or not 1 <= port <= 65535:
                raise ValueError("Invalid phase or Ollama port.")
            if any(len(value) > limit for value, limit in ((model, 200), (title, 160), (brief, 8000))):
                raise ValueError("One of the fields is too long.")
            if any(character in title for character in "<>"):
                raise ValueError("Use a plain-text plot title.")
        except (AttributeError, ValueError, KeyError, TypeError) as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        command = [sys.executable, "-u", "nest_workflow.py", plot, "--phase", phase,
                   "--portable-root", str(self.server.portable_root), "--ollama-port", str(port)]
        for flag, value in (("--model", model), ("--title", title), ("--brief", brief)):
            if value:
                command.append(f"{flag}={value}")
        with self.server.guard:
            if self.server.job["state"] == "running":
                self.send_json({"error": "A workflow is already running."}, HTTPStatus.CONFLICT)
                return
            self.server.job = {"state": "running", "plot": plot, "lines": deque(maxlen=300)}
            Thread(target=self.server.run_job, args=(command,), daemon=True).start()
        self.send_json({"state": "running", "plot": plot}, HTTPStatus.ACCEPTED)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8876)
    parser.add_argument("--portable-root", type=Path, default=PORTABLE_ROOT)
    args = parser.parse_args()
    with WorkflowServer(args.port, args.portable_root) as server:
        print(f"NEST Workflow at http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
