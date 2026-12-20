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

if __name__ == "__main__":
    try:
        ip = socket.gethostbyname(socket.gethostname())
    except OSError:
        ip = "this-computer-ip"
    print(f"Drawing Transmittal server running. Open http://{ip}:{PORT} from office computers.")
    print("Press Ctrl+C to stop.")
    serve(app, host=HOST, port=PORT, threads=8, max_request_body_size=1024 * 1024 * 1024)
