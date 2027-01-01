"""Read-only local demo of the task-level audit. Only sanitized reports, no application or model."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import time

from evaluation.harness import service_report, service_walkthrough

ROOT = Path(__file__).resolve().parents[2] / "reports" / "archive"


def preview_data(root):
    def load(name):
        return json.loads((root / (name + ".json")).read_text("utf8"))

    rows, sample = load("service-walkthrough"), load("service-flow")
    release = next(row for row in rows if row["batch"] == "service-release")
    trial = release["paired"]
    summary = (
        '<article><h2>本机演示　·　第三版验收</h2>'
        f'<p>原 14 题通过 <b>{int(release["success"])}/{int(release["planned"])}</b>　'
        f'触及轮数上限 <b>{int(release["terminations"].get("DIALOGUE_LIMIT", 0))}</b>　'
        f'可比的 {len(trial["trials"])} 题中，目标记录办对 '
        f'<b>{int(trial["control"]["fulfilled"])} → {int(trial["candidate"]["fulfilled"])}</b></p>'
        '<p>先切换 T4 和 T5 看谁改了订单，再到「业务终态」展开 14 题明细。'
        '第一、二版在各自的新题组上仍是 0/12 和 1/10。演示只读取本地脱敏统计，不调用模型。</p></article>')
    main = service_walkthrough.render(rows, sample["lanes"], sample["scoped"])
    pages = {"/": main.replace("<main>", "<main>" + summary, 1).replace(
        "CartPact · 从取消订单到评测", "CartPact · 本地验收台", 1)}
    for name in ("service-first", "service-report", "service-release"):
        page = service_report.render(load(name))
        pages[f"/{name}.html"] = page.replace('<a href="#dev">', '<a href="/">返回验收台</a><a href="#dev">', 1)
    return {route: value.encode("utf8") for route, value in pages.items()}


def make_server(pages, port):
    class View(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(4)

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.send_error(403)
                return
            body = pages.get(self.path)
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer(("127.0.0.1", port), View)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, default=8416)
    args = cli.parse_args()
    with make_server(preview_data(ROOT), args.port) as server:
        print(f"CartPact http://127.0.0.1:{server.server_port}/  (60 min, Ctrl+C to stop)", flush=True)
        server.timeout = 1
        end = time.monotonic() + 3600
        try:
            while time.monotonic() < end:
                server.handle_request()
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
