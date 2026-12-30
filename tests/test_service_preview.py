from http.client import HTTPConnection
from threading import Thread

from evaluation.harness.service_preview import make_server


def test_preview_only_serves_registered_memory_views():
    with make_server({"/": b"ok"}, 0) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            for url, headers, status in [("/", {}, 200), ("/.env", {}, 404), ("/?anything", {}, 404),
                                         ("/../README.md", {}, 404), ("/", {"Host": "foreign.invalid"}, 403)]:
                client = HTTPConnection(*server.server_address, timeout=5)
                try:
                    client.request("GET", url, headers=headers)
                    r = client.getresponse()
                    assert r.status == status
                    if status == 200:
                        assert r.read() == b"ok"
                        assert "frame-ancestors 'none'" in r.getheader("Content-Security-Policy")
                finally:
                    client.close()
        finally:
            server.shutdown()
            worker.join(5)
