"""Start the Drawing Transmittal server for the office network.

Engineers open  http://<this-computer-ip>:8080  in their browser.
Change PORT below if 8080 is already used on this computer.
"""
import os
import socket

from waitress import serve

from app import app

HOST = os.environ.get("TRANSMITTAL_HOST", "0.0.0.0")
PORT = int(os.environ.get("TRANSMITTAL_PORT", "8080"))

def lan_ip():
    """IP of the network card used for the office LAN (not VPN / virtual adapters)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))      # no packet is sent; only picks the route
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "this-computer-ip"


if __name__ == "__main__":
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("0.0.0.0", PORT))
    except OSError:
        print(f"[ERROR] Port {PORT} is already used on this PC (maybe the app is already running in another window).")
        print("Close the other window, or set another port: set TRANSMITTAL_PORT=8090 before starting.")
        raise SystemExit(1)
    finally:
        probe.close()
    print(f"Drawing Transmittal server running.")
    if os.environ.get("TRANSMITTAL_IN_DOCKER"):
        print("  Running in a container. Open http://<NAS-IP>:<port set in docker-compose.yml, default 8085>")
    else:
        print(f"  On this PC      : http://localhost:{PORT}")
        print(f"  From other PCs  : http://{lan_ip()}:{PORT}")
    print("Keep this window open. Press Ctrl+C to stop.")
    serve(app, host=HOST, port=PORT, threads=8, max_request_body_size=1024 * 1024 * 1024)
