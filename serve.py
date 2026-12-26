# -*- coding: utf-8 -*-
"""自动挑选可用端口并启动【岐黄遗珍 · 3D 数字文物沉浸特展】本地服务，规避 Windows 保留端口 WinError 10013"""
import os
import sys
import socket
import webbrowser
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)


def bind_available_server(preferred_ports=(18088, 28088, 38088, 48088, 0)):
    last_err = None
    for port in preferred_ports:
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), SimpleHTTPRequestHandler)
            return server, server.server_address[1]
        except OSError as e:
            last_err = e
    raise last_err


def main():
    ports = (int(sys.argv[1]), 18088, 28088, 0) if len(sys.argv) > 1 else (18088, 28088, 38088, 48088, 0)
    server, port = bind_available_server(ports)
    url = f"http://127.0.0.1:{port}/index.html"
    print("============================================================")
    print("  岐黄遗珍 · 3D 数字文物沉浸特展 已启动")
    print(f"  访问地址: {url}")
    print("  按 Ctrl+C 停止本地服务")
    print("============================================================")
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止服务。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
