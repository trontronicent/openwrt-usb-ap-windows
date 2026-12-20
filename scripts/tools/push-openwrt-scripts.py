"""Copy the guest scripts from scripts/openwrt/ to /usr/sbin on OpenWrt-AP and verify them by SHA-256.

Line endings are normalised to LF first (the Windows checkout may hold CRLF). The files are served
over a temporary HTTP server and fetched by the guest via the VirtualBox NAT host address. A
running ap-qlog.sh is restarted so it picks up the new version; the watchdog itself is left alone.
"""
import argparse
import hashlib
import http.server
import re
import socket
import sys
import threading
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "openwrt"
DEFAULT_FILES = ["ap-qlog.sh", "ap-diag.sh"]


def send_cmd(sock: socket.socket, cmd: str, timeout: float = 30.0) -> str:
    sentinel = "__PUSH_DONE__"
    safe_sentinel = sentinel[:6] + '""' + sentinel[6:]
    full_cmd = f"sh <<'__OWRT_EOF__'\n{cmd}\n__OWRT_EOF__\necho {safe_sentinel}\n".encode("utf-8")
    for i in range(0, len(full_cmd), 24):
        sock.sendall(full_cmd[i : i + 24])
        time.sleep(0.006)
    buf = b""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            chunk = sock.recv(8192)
            if not chunk:
                break
            buf += chunk
            if f"\n{sentinel}".encode() in buf:
                break
        except socket.timeout:
            pass
    return buf.decode("utf-8", errors="replace").replace("\r\n", "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", default=DEFAULT_FILES, help="Script names in scripts/openwrt/")
    parser.add_argument("--serial-host", default="127.0.0.1")
    parser.add_argument("--serial-port", type=int, default=2323)
    parser.add_argument("--nat-host-ip", default="10.0.3.2")
    args = parser.parse_args()

    blobs = {name: (SCRIPT_DIR / name).read_bytes().replace(b"\r\n", b"\n") for name in args.files}
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in blobs.items()}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            data = blobs.get(self.path.lstrip("/"))
            if data is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with socket.create_connection((args.serial_host, args.serial_port), timeout=5.0) as sock:
            sock.settimeout(0.3)
            sock.sendall(b"\x03\n")
            time.sleep(0.3)
            try:
                while sock.recv(4096):
                    pass
            except socket.timeout:
                pass
            sock.settimeout(0.5)

            lines = []
            for name in blobs:
                lines.append(f"wget -qO /tmp/{name}.new http://{args.nat_host_ip}:{port}/{name} && "
                             f"sh -n /tmp/{name}.new && chmod +x /tmp/{name}.new && mv /tmp/{name}.new /usr/sbin/{name}")
            lines.append("sha256sum " + " ".join(f"/usr/sbin/{n}" for n in blobs))
            if "ap-qlog.sh" in blobs:
                lines.append("kill $(pgrep -f ap-qlog.sh) 2>/dev/null; "
                             "setsid /usr/sbin/ap-qlog.sh >/dev/null 2>&1 </dev/null & sleep 1; pgrep -f ap-qlog.sh")
            out = send_cmd(sock, "\n".join(lines))
    finally:
        srv.shutdown()
        srv.server_close()

    remote = {p.split("/")[-1]: h for h, p in re.findall(r"^([0-9a-f]{64})\s+(/usr/sbin/\S+)$", out, re.M)}
    ok = True
    for name, h in hashes.items():
        state = "OK" if remote.get(name) == h else "MISMATCH"
        ok &= state == "OK"
        print(f"{name}: {state}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
