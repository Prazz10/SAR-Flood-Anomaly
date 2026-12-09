"""
Start FloodTwin:   python -m floodtwin            (opens http://127.0.0.1:8000)
Options:           python -m floodtwin --port 8080 --no-browser
"""

import argparse
import socket
import threading
import webbrowser

import uvicorn


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((host, port)) != 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m floodtwin")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    port = args.port
    while not _port_free(args.host, port):  # e.g. an old server still running on 8000
        print(f"Port {port} is busy, trying {port + 1}")
        port += 1
    url = f"http://{args.host}:{port}"
    print(f"FloodTwin running at {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("floodtwin.server:app", host=args.host, port=port)


if __name__ == "__main__":
    main()
