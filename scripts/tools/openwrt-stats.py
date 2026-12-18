"""One-shot OpenWrt-AP stats & logs collector via VirtualBox serial console (127.0.0.1:2323)."""
from __future__ import annotations

import argparse
import re
import socket
import sys
import time

OPENWRT_SERIAL = ("127.0.0.1", 2323)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def query_openwrt(cmd: str, timeout: float = 8.0) -> str:
    try:
        sock = socket.create_connection(OPENWRT_SERIAL, timeout=3.0)
    except OSError as exc:
        return f"<cannot connect to {OPENWRT_SERIAL[0]}:{OPENWRT_SERIAL[1]}: {exc}>"

    with sock:
        sock.settimeout(0.25)
        # Wake console cleanly even if /sbin/askfirst is waiting after a guest reboot.
        sock.sendall(b"\n")
        wake_buf = b""
        wake_deadline = time.monotonic() + 1.8
        while time.monotonic() < wake_deadline:
            try:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                wake_buf += chunk
                if b"Please press Enter" in wake_buf:
                    wake_buf = b""
                    sock.sendall(b"\n")
                elif b"# " in wake_buf:
                    break
            except socket.timeout:
                if wake_buf and b"# " in wake_buf:
                    break
                sock.sendall(b"\n")

        sock.sendall(b"\x03\n")
        time.sleep(0.2)
        while True:
            try:
                if not sock.recv(4096):
                    break
            except socket.timeout:
                break
        sock.settimeout(0.5)

        sentinel = "__OPENWRT_STATS_DONE__"
        # Split sentinel in the sent command so the echo does not match prematurely.
        safe_sentinel = sentinel[:10] + '""' + sentinel[10:]
        # Wrap the script in a quoted heredoc: the shell reads all of it before running
        # anything, so the serial echo of the input comes first and no longer interleaves
        # with the command output (the echo is cut off below at the first section header).
        full_cmd = f"sh <<'__OWRT_EOF__'\n{cmd}\n__OWRT_EOF__\necho {safe_sentinel}\n".encode("utf-8")
        # Pace writes in small bursts so VirtualBox 16550A UART FIFO never drops bytes.
        for i in range(0, len(full_cmd), 32):
            sock.sendall(full_cmd[i : i + 32])
            time.sleep(0.005)

        buf = b""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                chunk = sock.recv(8192)
                if not chunk:
                    break
                buf += chunk
                if f"\n{sentinel}".encode("utf-8") in buf or f"\r\n{sentinel}".encode("utf-8") in buf:
                    break
            except socket.timeout:
                pass

    text = ANSI_RE.sub("", buf.decode("utf-8", errors="replace"))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    idx = text.rfind(sentinel)
    if idx != -1:
        text = text[:idx]
    # Drop the shell's echo of the sentinel command. Depending on timing ash prints it
    # before or after the output, so remove that line wherever it is.
    text = "\n".join(line for line in text.split("\n") if f"echo {safe_sentinel}" not in line)
    sec_idx = text.find("\n=== SYSTEM & SERVICES ===\n")
    if sec_idx != -1:
        text = text[sec_idx + 1 :]
    return text.strip()


def build_command(lines: int, deep: bool) -> str:
    parts = [
        'echo "=== SYSTEM & SERVICES ==="',
        "date -u; uptime",
        "lsusb",
        "ps w | grep -E 'hostapd|dnsmasq|ap-watchdog|socat' | grep -v grep",
        'echo "=== WIFI INTERFACE & STATIONS ==="',
        'iface=$(ls /sys/class/net | grep -E "^phy[0-9]+-ap0$" | head -n 1)',
        'echo "Active AP iface: ${iface:-<none>}"',
        '[ -n "$iface" ] && { iw dev "$iface" info; iw dev "$iface" station dump; }',
        'echo "=== DHCP LEASES & ARP ==="',
        "cat /tmp/dhcp.leases 2>/dev/null || echo '<no leases>'",
        "ip neigh show dev br-lan 2>/dev/null",
        f'echo "=== WATCHDOG LOG (last {lines}) ==="',
        f"tail -n {lines} /root/ap-watchdog.log 2>/dev/null || echo '<no watchdog log>'",
        f'echo "=== HOSTAPD & DHCP LOG (last {lines}) ==="',
        f"logread | grep -iE 'hostapd|dnsmasq-dhcp' | tail -n {lines}",
        f'echo "=== KERNEL RTW88 / USB DMESG (last {lines}) ==="',
        f"dmesg | grep -iE 'rtw88|usb 1-1|error beacon|rsvd page|tx report|forwarding|disabled' | tail -n {lines}",
    ]
    if deep:
        parts.extend(
            [
                'echo "=== WIRELESS & DHCP CONFIG ==="',
                "cat /etc/config/wireless",
                "echo '---'",
                "cat /etc/config/dhcp",
                'echo "=== RTW88 PARAMS & WAN ==="',
                "grep . /sys/module/rtw88_core/parameters/* /sys/module/rtw88_usb/parameters/* /sys/bus/usb/devices/*/power/control 2>/dev/null",
                "ping -c 1 -W 2 1.1.1.1 2>&1",
            ]
        )
    return "\n".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenWrt-AP stats and logs")
    parser.add_argument("--lines", type=int, default=25, help="Tail lines per log section")
    parser.add_argument("--deep", action="store_true", help="Include configs and WAN ping")
    args = parser.parse_args()

    output = query_openwrt(build_command(max(5, args.lines), args.deep), timeout=10.0)
    print(output)
    return 0 if output.startswith("=== SYSTEM & SERVICES ===") else 1


if __name__ == "__main__":
    sys.exit(main())
