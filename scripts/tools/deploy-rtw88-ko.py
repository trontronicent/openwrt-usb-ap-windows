import argparse
import hashlib
import http.server
import socket
import sys
import threading
import time
from pathlib import Path

DEFAULT_KO = Path(__file__).resolve().parents[2] / "binaries" / "kmod-rtw88-usb" / "6.12.112" / "rtw88_usb.ko.patched3"


def send_cmd(sock: socket.socket, cmd: str, timeout: float = 45.0) -> str:
    sentinel = "__DEPLOY_DONE__"
    safe_sentinel = sentinel[:7] + '""' + sentinel[7:]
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
            if f"\n{sentinel}".encode() in buf or f"\r\n{sentinel}".encode() in buf:
                break
        except socket.timeout:
            pass
    text = buf.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    idx = text.rfind(sentinel)
    if idx != -1:
        text = text[:idx]
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploy rtw88_usb.ko to OpenWrt-AP over VirtualBox NAT + serial console")
    parser.add_argument("ko_path", nargs="?", type=Path, default=DEFAULT_KO, help="Path to compiled rtw88_usb.ko")
    parser.add_argument("--serial-host", default="127.0.0.1", help="VirtualBox serial TCP host")
    parser.add_argument("--serial-port", type=int, default=2323, help="VirtualBox serial TCP port")
    parser.add_argument("--nat-host-ip", default="10.0.3.2", help="Host IP as seen from OpenWrt NAT interface")
    args = parser.parse_args()

    ko_path: Path = args.ko_path
    data = ko_path.read_bytes()
    expected_sha = hashlib.sha256(data).hexdigest()
    print(f"Local file: {ko_path} ({len(data)} bytes), sha256={expected_sha}")

    class SingleFileHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/rtw88_usb.ko.patched3":
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_error(404)

        def log_message(self, fmt, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SingleFileHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    print(f"Serving file temporarily on http://127.0.0.1:{port}/rtw88_usb.ko.patched3")

    try:
        with socket.create_connection((args.serial_host, args.serial_port), timeout=5.0) as sock:
            sock.settimeout(0.3)
            sock.sendall(b"\x03\n")
            time.sleep(0.3)
            while True:
                try:
                    if not sock.recv(4096):
                        break
                except socket.timeout:
                    break
            sock.settimeout(0.5)

            dl_out = send_cmd(
                sock,
                f"rm -f /tmp/rtw88_usb.ko.b64 /tmp/rtw88_usb.ko.new && "
                f"wget -qO /tmp/rtw88_usb.ko.new http://{args.nat_host_ip}:{port}/rtw88_usb.ko.patched3 && "
                f"ls -la /tmp/rtw88_usb.ko.new && "
                f"sha256sum /tmp/rtw88_usb.ko.new",
                timeout=15.0,
            )
            print("=== DOWNLOAD & VERIFY ===")
            print(dl_out[-600:])
            if expected_sha not in dl_out:
                print("ERROR: SHA256 mismatch! Aborting.")
                return 1

            deploy_script = """
set -e
if ! uci -q get network.eth0_dev >/dev/null; then
    uci set network.eth0_dev=device
    uci set network.eth0_dev.name='eth0'
    uci set network.eth0_dev.ipv6='0'
    uci commit network
fi

[ -f /lib/modules/6.12.112/rtw88_usb.ko.patched2 ] || cp /lib/modules/6.12.112/rtw88_usb.ko /lib/modules/6.12.112/rtw88_usb.ko.patched2
cp /tmp/rtw88_usb.ko.new /lib/modules/6.12.112/rtw88_usb.ko
rm -f /tmp/rtw88_usb.ko.new
sync

WD_PID=$(ps w | awk '/ap-watchdog.sh/ && !/awk/ {print $1; exit}')
echo "Watchdog PID: $WD_PID"
[ -n "$WD_PID" ] && kill -STOP "$WD_PID" 2>/dev/null || true

wifi down
sleep 2
rmmod rtw88_8822bu 2>/dev/null || true
rmmod rtw88_usb 2>/dev/null || true
sleep 1
# Pass the options explicitly: modprobe here does not apply /etc/modules.d, and without
# switch_usb_mode=0 the driver switches the stick to USB 3 mode, after which it no longer
# enumerates behind the VirtualBox passthrough.
insmod /lib/modules/6.12.112/rtw88_usb.ko switch_usb_mode=0
insmod /lib/modules/6.12.112/rtw88_8822bu.ko
sleep 2
wifi up
sleep 5

[ -n "$WD_PID" ] && kill -CONT "$WD_PID" 2>/dev/null || true

echo "=== ACTIVE MODULE CHECK ==="
sha256sum /lib/modules/6.12.112/rtw88_usb.ko
lsmod | grep rtw88
echo "=== DMESG TAIL ==="
dmesg | tail -n 20
"""
            print("Installing module and reloading rtw88_usb + wifi ...")
            out = send_cmd(sock, deploy_script, timeout=45.0)
            print(out[-2500:])
    finally:
        srv.shutdown()
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
