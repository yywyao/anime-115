import importlib.util
import json
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from anime115 import net as server_net


def _load_collector_net():
    path = Path(__file__).resolve().parents[2] / "collector" / "net.py"
    spec = importlib.util.spec_from_file_location("collector_net_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_collector_net_fixed_ua_cache_revalidate_negative_and_retry(tmp_path):
    cnet = _load_collector_net()
    calls = {"json": 0, "rate": 0, "404": 0, "ua": set()}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls["ua"].add(self.headers.get("User-Agent"))
            if self.path == "/json":
                calls["json"] += 1
                if self.headers.get("If-None-Match") == '"c1"':
                    self.send_response(304)
                    self.send_header("ETag", '"c1"')
                    self.end_headers()
                    return
                body = json.dumps({"ok": True}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("ETag", '"c1"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/rate":
                calls["rate"] += 1
                if calls["rate"] == 1:
                    self.send_response(429)
                    self.send_header("Retry-After", "0")
                    self.end_headers()
                    return
                body = b'{"yes": 1}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                calls["404"] += 1
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        cnet.configure(ua="anime115-collector/test (+https://github.com/yywyao/anime-115)",
                       cache_path=tmp_path / "collector-http.sqlite",
                       snapshot_path=tmp_path / "obs" / "collector.json")
        # 给 other 来源开启测试缓存 TTL
        base = cnet.POLICIES["other"]
        cnet.POLICIES["other"] = cnet.Policy(**{**base.__dict__, "cache_ttl": 60, "negative_ttl": 60,
                                               "stale_ttl": 120, "qps": 100, "max_retries": 2,
                                               "backoff_base": 0.001, "circuit_threshold": 50})
        cnet._CLIENTS.clear()
        url = f"http://127.0.0.1:{port}/json"
        r1 = cnet.get_client("other").request("GET", url)
        r2 = cnet.get_client("other").request("GET", url)
        assert r1.status == 200 and r1.json() == {"ok": True}
        assert r2.headers.get("X-Anime115-Cache") == "hit" and calls["json"] == 1
        # 过期后发 If-None-Match，304 续期不重写正文
        with sqlite3.connect(tmp_path / "collector-http.sqlite") as conn:
            conn.execute("UPDATE http_cache SET expires_at=0, stale_until=0")
            conn.commit()
        r3 = cnet.get_client("other").request("GET", url)
        assert r3.status == 200 and r3.json() == {"ok": True}
        assert r3.headers.get("X-Anime115-Cache") == "revalidated" and calls["json"] == 2
        # 404 负缓存
        miss = f"http://127.0.0.1:{port}/missing"
        assert cnet.get_client("other").request("GET", miss).status == 404
        assert cnet.get_client("other").request("GET", miss).status == 404
        assert calls["404"] == 1
        # 429 Retry-After 退避重试
        rr = cnet.get_client("other").request("GET", f"http://127.0.0.1:{port}/rate", use_cache=False)
        assert rr.status == 200 and calls["rate"] == 2
        assert calls["ua"] == {"anime115-collector/test (+https://github.com/yywyao/anime-115)"}
        snap = cnet.snapshot()
        assert snap["sources"]["other"]["rate_429"] == 1
        assert snap["sources"]["other"]["cache_hits"] >= 1
        cnet.write_snapshot()
        assert (tmp_path / "obs" / "collector.json").is_file()
    finally:
        srv.shutdown()
        srv.server_close()
        cnet.POLICIES["other"] = base
        cnet._CLIENTS.clear()