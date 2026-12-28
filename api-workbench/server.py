# -*- coding: utf-8 -*-
"""
接口速查台 本地服务
- 托管 接口速查台.html
- 提供 POST /api/refresh 一键更新接口（重新扫描 md + 重新烧录）

启动方式：python server.py  （会自动打开浏览器）
"""
import http.server
import json
import os
import subprocess
import sys
import threading
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(HERE, "接口速查台.html")
INDEX = os.path.join(HERE, "api_index.json")
PORT = 8765


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/index.html", "/接口速查台.html"):
            try:
                with open(HTML, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except FileNotFoundError:
                self._json({"ok": False, "message": "接口速查台.html 不存在，请先运行 build.py"})
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path == "/api/refresh":
            self._json(self._refresh())
        else:
            self.send_error(404)

    def _refresh(self):
        try:
            py = sys.executable
            for script in ("parse.py", "build.py"):
                r = subprocess.run(
                    [py, script], cwd=HERE,
                    capture_output=True, text=True, timeout=300,
                )
                if r.returncode != 0:
                    detail = (r.stderr or r.stdout or "").strip()[-500:]
                    return {"ok": False, "message": "执行 %s 失败：%s" % (script, detail)}
            with open(INDEX, encoding="utf-8") as f:
                stats = json.load(f).get("stats", {})
            return {
                "ok": True,
                "stats": stats,
                "message": "刷新成功，共 %s 个接口" % stats.get("apis", "?"),
            }
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "message": str(e)}

    def _json(self, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # 静默访问日志
        pass


def main():
    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        print("启动失败（端口 %s 可能被占用）：%s" % (PORT, e))
        sys.exit(1)

    url = "http://127.0.0.1:%s/" % PORT
    print("接口速查台已启动：%s" % url)
    print("关闭窗口或按 Ctrl+C 停止服务")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        server.shutdown()


if __name__ == "__main__":
    main()
