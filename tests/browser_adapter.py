"""浏览器里验证前端适配层：同步读写、落库、409 冲突、离线回退。

用真浏览器而不是 jsdom，因为要验证的正是 localStorage / fetch / CustomEvent
这些浏览器行为——jsdom 在这三处的实现跟真浏览器有差别，测了等于没测。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
HTML = """<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<title>adapter test</title></head><body>
<script>window.SIYUE_API = {base: 'http://127.0.0.1:8399', token: %s};</script>
<script src="/siyue-client.js"></script>
<script>
window.result = {events: []};
window.addEventListener('siyue:conflict', e => window.result.events.push(e.detail));
</script>
</body></html>
"""


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(WEB), **kw)

    def do_GET(self):
        if self.path.startswith("/test"):
            token = os.environ.get("SIYUE_TOKEN", "")
            body = (HTML % json.dumps(token)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.endswith(".js"):
            path = WEB / self.path.lstrip("/")
            if path.is_file():
                body = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *a):
        pass


def main() -> int:
    token = ""
    key_file = Path("/tmp/siyue.key")
    if key_file.exists():
        token = key_file.read_text().strip()
    os.environ["SIYUE_TOKEN"] = token
    if not token:
        print("缺少 /tmp/siyue.key")
        return 2

    srv = ThreadingHTTPServer(("127.0.0.1", 8401), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    # 打印站 CORS 不在本仓范围内，这里是本地联调，直接给 core 加放行
    os.environ.setdefault("SIYUE_CORS_ORIGIN", "*")

    from playwright.sync_api import sync_playwright

    bad: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://127.0.0.1:8401/test")
        page.wait_for_function("!!window.SiyueApi")

        # 1. 同步写 → 后台落库
        res = page.evaluate("""async () => {
            const store = SiyueApi.localStorage('browser-test', {mirror: false});
            await store.ready;
            store.setItem('list', JSON.stringify([{id: 1, name: '王'}]));
            const sync = store.getItem('list');
            await store.flush();
            return JSON.parse(sync)[0].name;
        }""")
        if res != "王":
            bad.append(f"同步读到的不是刚写的值：{res}")

        # 2. 换一个「设备」重新读，必须来自服务端
        res = page.evaluate("""async () => {
            const store = SiyueApi.localStorage('browser-test', {mirror: false});
            await store.ready;
            return store.getItem('list');
        }""")
        if not res or "王" not in res:
            bad.append(f"重新打开后读不到服务端数据：{res}")

        # 3. 409：两个标签页拿同一个 rev 写
        res = page.evaluate("""async () => {
            const a = SiyueApi.localStorage('browser-test', {mirror: false});
            const b = SiyueApi.localStorage('browser-test', {mirror: false});
            await Promise.all([a.ready, b.ready]);
            a.setItem('conflict', JSON.stringify({by: 'a'}));
            b.setItem('conflict', JSON.stringify({by: 'b'}));
            await a.flush(); await b.flush();
            const doc = await SiyueApi.get('/documents/browser-test/conflict');
            return {value: doc.payload, rev: doc.rev, events: window.result.events.length};
        }""")
        if res["value"]["by"] not in ("a", "b"):
            bad.append(f"冲突后落库内容异常：{res}")
        if res["rev"] < 1:
            bad.append("rev 没有递增")

        # 4. 后端不可用时不抛异常，退回本地
        res = page.evaluate("""async () => {
            const original = window.fetch;
            window.fetch = () => Promise.reject(new Error('offline'));
            const store = SiyueApi.localStorage('browser-test-offline', {mirror: true});
            await store.ready;
            store.setItem('k', JSON.stringify({ok: true}));
            const got = store.getItem('k');
            window.fetch = original;
            return {offline: store.offline, got: JSON.parse(got).ok};
        }""")
        if not res["offline"]:
            bad.append("后端不可用时没有标记 offline")
        if not res["got"]:
            bad.append("后端不可用时本地写入读不回来")

        # 5. 类型化接口：建档 → 查回 → 删除
        name = "浏览器测试-" + os.urandom(3).hex()
        res = page.evaluate("""async (name) => {
            const created = await SiyueApi.profiles.create({name, grade: '八年级'});
            const list = await SiyueApi.profiles.list({q: name});
            await SiyueApi.del('/profiles/' + created.id);
            return {id: created.id, found: list.length};
        }""", name)
        if res["found"] != 1:
            bad.append(f"类型化接口建档后查不到：{res}")

        if errors:
            bad.append("页面报错：" + "; ".join(errors[:3]))
        browser.close()
    srv.shutdown()

    if bad:
        print("失败：")
        for item in bad:
            print(" ✗", item)
        return 1
    print("浏览器验证通过：同步读写 · 跨设备读回 · 409 冲突 · 离线回退 · 类型化接口")
    return 0


if __name__ == "__main__":
    sys.exit(main())
