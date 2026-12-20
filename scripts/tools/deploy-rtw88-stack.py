"""Deploy a matching set of rtw88 modules (core, usb, 8822b, 8822bu) to OpenWrt-AP.

All four must come from the same build once a patch changes struct rtw_dev (patch 007 does).
The modules are served over a temporary HTTP server on the host and fetched by the guest via
the VirtualBox NAT host address. The modules found on the AP before the first stack deploy are
kept once as *.ko.stock; the set replaced by this run is kept as *.ko.prev. If the new core
does not load, the previous set is restored and loaded instead.

All options are passed to insmod explicitly. Never load rtw88_usb without switch_usb_mode=0:
the driver then switches the stick to USB 3 mode and it stops enumerating behind the
VirtualBox passthrough.
"""
import argparse
import hashlib
import http.server
import socket
import sys
import threading
import time
from pathlib import Path

KDIR = "/lib/modules/6.12.112"
MODULES = ["rtw88_core", "rtw88_usb", "rtw88_8822b", "rtw88_8822bu"]
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "binaries" / "kmod-rtw88-usb" / "6.12.112" / "p011"


def send_cmd(sock: socket.socket, cmd: str, timeout: float = 45.0) -> str:
    sentinel = "__STACK_DONE__"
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
            if f"\n{sentinel}".encode() in buf:
                break
        except socket.timeout:
            pass
    return buf.decode("utf-8", errors="replace").replace("\r\n", "\n")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("module_dir", nargs="?", type=Path, default=DEFAULT_DIR)
    p.add_argument("--disable-tx-ampdu", choices=["0", "1"], default="0")
    p.add_argument("--beacon-update-delay-ms", type=int, default=100)
    p.add_argument("--beacon-update-tim-only", choices=["0", "1"], default="1")
    p.add_argument("--stall-ms", type=int, default=2000)
    p.add_argument("--stall-recover-ms", type=int, default=1000,
                   help="patch 008: recover a bulk OUT pipe whose oldest URB is older than this, 0 = off")
    p.add_argument("--ps-guard-ms", type=int, default=60000,
                   help="p009+: watch the TX pipes closely this long after a client enters power save (0 = off)")
    p.add_argument("--ps-guard-recover-ms", type=int, default=400,
                   help="p009+: inside that window recover a pipe whose oldest URB is older than this")
    p.add_argument("--serial-host", default="127.0.0.1")
    p.add_argument("--serial-port", type=int, default=2323)
    p.add_argument("--nat-host-ip", default="10.0.3.2")
    a = p.parse_args()

    blobs = {m: (a.module_dir / f"{m}.ko").read_bytes() for m in MODULES}
    for m, data in blobs.items():
        print(f"{m}.ko {len(data)} bytes sha256={hashlib.sha256(data).hexdigest()}")

    core_opts = (f"disable_lps_deep=1 support_bf=0 disable_tx_ampdu={a.disable_tx_ampdu} "
                 f"beacon_update_delay_ms={a.beacon_update_delay_ms} "
                 f"beacon_update_tim_only={a.beacon_update_tim_only}")
    usb_opts = f"switch_usb_mode=0 stall_ms={a.stall_ms}"
    if a.stall_recover_ms:
        usb_opts += f" stall_recover_ms={a.stall_recover_ms}"
    if a.ps_guard_ms:
        usb_opts += f" ps_guard_ms={a.ps_guard_ms} ps_guard_recover_ms={a.ps_guard_recover_ms}"

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            data = blobs.get(self.path.lstrip("/").removesuffix(".ko"))
            if data is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with socket.create_connection((a.serial_host, a.serial_port), timeout=5.0) as sock:
            sock.settimeout(0.3)
            sock.sendall(b"\x03\n")
            time.sleep(0.3)
            try:
                while sock.recv(4096):
                    pass
            except socket.timeout:
                pass
            sock.settimeout(0.5)

            fetch = ["rm -rf /tmp/rtw88new && mkdir /tmp/rtw88new"]
            fetch += [f"wget -qO /tmp/rtw88new/{m}.ko http://{a.nat_host_ip}:{port}/{m}.ko" for m in MODULES]
            fetch.append("sha256sum /tmp/rtw88new/*.ko")
            out = send_cmd(sock, "\n".join(fetch), timeout=30.0)
            for m, data in blobs.items():
                if hashlib.sha256(data).hexdigest() not in out:
                    print(f"ERROR: {m}.ko did not arrive intact, aborting.\n{out[-800:]}")
                    return 1
            print("All four modules downloaded and verified.")

            mods = " ".join(MODULES)
            script = f"""
for m in {mods}; do
  [ -f {KDIR}/$m.ko.stock ] || cp {KDIR}/$m.ko {KDIR}/$m.ko.stock
  cp {KDIR}/$m.ko {KDIR}/$m.ko.prev
  cp /tmp/rtw88new/$m.ko {KDIR}/$m.ko
done
rm -rf /tmp/rtw88new
sed -i 's/^rtw88_core .*/rtw88_core {core_opts}/; s/^rtw88_usb .*/rtw88_usb {usb_opts}/' /etc/modules.d/99-rtw88-ap
sed -i 's/^options rtw88_core .*/options rtw88_core {core_opts}/; s/^options rtw88_usb .*/options rtw88_usb {usb_opts}/' /etc/modprobe.d/rtw88.conf
sync

WD_PID=$(pgrep -f ap-watchdog.sh)
[ -n "$WD_PID" ] && kill -STOP $WD_PID
wifi down
sleep 3
rmmod rtw88_8822bu; rmmod rtw88_8822b; rmmod rtw88_usb; rmmod rtw88_core
sleep 1
if ! insmod {KDIR}/rtw88_core.ko {core_opts}; then
  echo "LOAD FAILED: restoring previous module set"
  for m in {mods}; do cp {KDIR}/$m.ko.prev {KDIR}/$m.ko; done
  insmod {KDIR}/rtw88_core.ko disable_lps_deep=1 support_bf=0
fi
insmod {KDIR}/rtw88_usb.ko {usb_opts} || insmod {KDIR}/rtw88_usb.ko switch_usb_mode=0
insmod {KDIR}/rtw88_8822b.ko
insmod {KDIR}/rtw88_8822bu.ko
sleep 3
wifi up
sleep 8
[ -n "$WD_PID" ] && kill -CONT $WD_PID

echo "=== ACTIVE MODULE CHECK ==="
sha256sum {KDIR}/rtw88_*.ko
grep -H . /sys/module/rtw88_core/parameters/* /sys/module/rtw88_usb/parameters/*
cat /etc/modules.d/99-rtw88-ap
iw dev | grep -E "Interface|channel"
cat /sys/kernel/debug/rtw88_usb/stats
dmesg | grep -iE "rtw88|usb [0-9]-1" | tail -n 8
"""
            print("Installing modules and reloading the rtw88 stack ...")
            print(send_cmd(sock, script, timeout=75.0)[-3000:])
    finally:
        srv.shutdown()
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
