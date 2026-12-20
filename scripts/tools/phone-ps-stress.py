"""Drive a USB connected Android phone through standby / wake / load cycles over adb
and log every WiFi outage it sees, so AP stall tests run unattended.

Why these steps:
  * The AP stalls showed up while the phone kept flipping between power save and
    awake, with downlink bursts right after waking. This script reproduces that:
    screen off (power save), optional forced Doze, then wake + load, with random
    durations so many different timings get hit.
  * USB charging blocks Doze and can change WiFi power save, so the battery is
    reported as unplugged for the run (`dumpsys battery unplug`) and restored at
    the end (`dumpsys battery reset`).
  * Use adb over USB, not wireless debugging: wireless adb traffic itself would
    keep the phone's WiFi awake.

Load: the script runs a small HTTP server on the PC (127.0.0.1, free port) and the
phone downloads from it with `nc` via 10.0.3.2, the VirtualBox NAT address of the
host, so the data crosses the AP downlink without internet and without unlocking
the phone. The server sends in bursts like a video player filling its buffer
(`--load-pattern burst`) or continuously (`steady`). Bytes received per load phase
are logged. `--video` additionally opens a YouTube URL, which only works when the
phone has no PIN/pattern lock (otherwise the lock screen stays in front).

Reachability is probed from the phone (`ping` to the AP and optional extra IPs).
`--outage-probes` failed probes in a row count as an outage; with `--ap-snapshot`
the AP's driver stats, dmesg tail and watchdog tail are read over the VM serial
console at the start of each outage and stored in the log as well.

Output: CSV event log plus a summary at the end (Ctrl+C stops cleanly).
"""
import argparse
import csv
import datetime as dt
import http.server
import random
import threading
import urllib.parse
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_URLS = [
    # YouTube in the app gives a realistic streaming load (bursty downlink).
    "https://www.youtube.com/watch?v=aqz-KE-bpKQ",
    "https://www.youtube.com/watch?v=LXb3EKWsInQ",
]
VIDEO_PACKAGES = ["com.google.android.youtube", "com.sec.android.app.sbrowser", "com.android.chrome"]


class LoadHandler(http.server.BaseHTTPRequestHandler):
    """GET /load?s=<seconds>&pattern=burst|steady streams zero bytes for that long."""
    protocol_version = "HTTP/1.0"

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(url.query)
        if url.path == "/obj":
            # one web page object of the requested size, sent as fast as possible
            size = int(float(q.get("kb", ["20"])[0]) * 1024)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            try:
                self.wfile.write(b"\0" * size)
            except OSError:
                pass
            return
        secs = float(q.get("s", ["30"])[0])
        pattern = q.get("pattern", ["burst"])[0]
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        chunk = b"\0" * 32768
        end = time.monotonic() + secs
        try:
            while time.monotonic() < end:
                burst_end = time.monotonic() + (random.uniform(1, 4) if pattern == "burst" else secs)
                while time.monotonic() < min(burst_end, end):
                    self.wfile.write(chunk)
                if pattern == "burst":
                    time.sleep(min(random.uniform(2, 6), max(0.0, end - time.monotonic())))
                    self.wfile.write(b"\0")  # keep the connection visibly alive
        except OSError:
            pass

    def log_message(self, *args):
        pass


def start_load_server() -> tuple[http.server.ThreadingHTTPServer, int]:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LoadHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


# hosts that answer plain HTTP on port 80 from this network (example.com and httpforever.com did not)
DEFAULT_WEB_SITES = ["neverssl.com", "info.cern.ch", "www.wikipedia.org", "www.google.com", "www.bbc.co.uk",
                     "www.srf.ch", "detectportal.firefox.com", "www.msftconnecttest.com",
                     "connectivitycheck.gstatic.com"]


def web_object_sizes(n: int) -> list[int]:
    """Size mix of a typical page: many small objects, a few large images/scripts (KB)."""
    sizes = []
    for _ in range(n):
        r = random.random()
        sizes.append(random.randint(1, 30) if r < 0.6 else random.randint(30, 200) if r < 0.9
                     else random.randint(200, 1500))
    return sizes


class Phone:
    def __init__(self, adb: str, serial: str | None):
        self.base = [adb] + (["-s", serial] if serial else [])

    def sh(self, cmd: str, timeout: float = 20.0) -> tuple[int, str]:
        try:
            r = subprocess.run(self.base + ["shell", cmd], capture_output=True, text=True,
                               timeout=timeout, encoding="utf-8", errors="replace")
            return r.returncode, (r.stdout + r.stderr).strip()
        except subprocess.TimeoutExpired:
            return 124, "adb timeout"

    def key(self, name: str):
        self.sh(f"input keyevent {name}")

    def screen_on(self) -> bool:
        _, out = self.sh("dumpsys power | grep -m1 -E 'mWakefulness='")
        return "Awake" in out


STATE_FIELDS = ["screen", "doze", "light_doze", "wifi", "rssi", "tx_mbps", "rx_mbps", "focus"]
STATE_CMD = ("dumpsys power | grep -m1 mWakefulness=; "
             "dumpsys deviceidle | grep -m2 -E ' mState=| mLightState='; "
             "dumpsys wifi | grep -m1 mWifiInfo; "
             "dumpsys window | grep -m1 mCurrentFocus")


def phone_state(phone: Phone) -> dict:
    """Actual phone state: screen (Awake/Dozing/Asleep), Doze states, WiFi link, focused app."""
    _, out = phone.sh(STATE_CMD, timeout=10)

    def grab(pattern):
        m = re.search(pattern, out)
        return m.group(1) if m else ""

    focus = grab(r"mCurrentFocus=Window\{\S+ \S+ ([^}\s]+)")
    return {
        "screen": grab(r"mWakefulness=(\w+)"),
        "doze": grab(r" mState=(\w+)"),
        "light_doze": grab(r"mLightState=(\w+)"),
        "wifi": grab(r"Supplicant state: (\w+)") or "NO_WIFI_INFO",
        "rssi": grab(r"RSSI: (-?\d+)"),
        "tx_mbps": grab(r"Tx Link speed: (\d+)"),
        "rx_mbps": grab(r"Rx Link speed: (\d+)"),
        "focus": focus.split("/")[0],
    }


def ping(phone: Phone, ip: str) -> tuple[bool, float | None]:
    # -W is the reply timeout in seconds; the shell user may use -c 1 freely.
    rc, out = phone.sh(f"ping -c 1 -W 2 {ip}", timeout=8)
    m = re.search(r"time=([\d.]+)", out)
    return rc == 0 and m is not None, float(m.group(1)) if m else None


def ap_snapshot(host: str, port: int) -> str:
    """Read driver stats, dmesg and watchdog tails from the AP serial console."""
    cmd = ("cat /sys/kernel/debug/rtw88_usb/stats; "
           "dmesg | grep -iE 'stall|recovery|rtw88.*(err|fail)' | tail -n 6; "
           "tail -n 3 /root/ap-watchdog.log")
    sentinel = "__SNAP_DONE__"
    payload = f"{cmd}; echo {sentinel[:6]}\"\"{sentinel[6:]}\n".encode()
    try:
        with socket.create_connection((host, port), timeout=3) as s:
            s.settimeout(0.3)
            s.sendall(b"\x03\n")
            time.sleep(0.3)
            try:
                while s.recv(4096):
                    pass
            except socket.timeout:
                pass
            for i in range(0, len(payload), 24):
                s.sendall(payload[i:i + 24])
                time.sleep(0.006)
            buf, end = b"", time.monotonic() + 8
            while time.monotonic() < end and f"\n{sentinel}".encode() not in buf:
                try:
                    chunk = s.recv(8192)
                    if not chunk:
                        break
                    buf += chunk
                except socket.timeout:
                    pass
        text = buf.decode("utf-8", "replace").replace("\r", "")
        # drop the console's echo of the command (it wraps over several lines)
        lines = [l for l in text.split("\n")
                 if l.strip() and "SNAP" not in l and "tail -n" not in l and "rtw88_usb/stats" not in l
                 and not l.startswith(("root@", "> "))]
        return " || ".join(lines)[-1500:]
    except OSError as e:
        return f"snapshot failed: {e}"


class Run:
    def __init__(self, a, phone: Phone):
        self.a, self.phone = a, phone
        self.ips = [a.gateway] + a.probe_ip
        self.fails = {ip: 0 for ip in self.ips}
        self.outage_since = {ip: None for ip in self.ips}
        self.outages: list[tuple[str, str, float, str]] = []
        self.probes = self.probe_fails = 0
        self.cycle, self.phase = 0, "init"
        log_path = Path(a.log or f"phone-ps-stress-{dt.datetime.now():%Y%m%d-%H%M%S}.csv")
        self.log_path = log_path.resolve()
        self.fh = open(self.log_path, "w", newline="", encoding="utf-8")
        self.w = csv.writer(self.fh)
        self.w.writerow(["time", "cycle", "phase", "event", "target", "ok", "rtt_ms"] + STATE_FIELDS + ["detail"])
        self.state = {k: "" for k in STATE_FIELDS}
        self.lock = threading.Lock()
        self.web_pages = self.web_failed_objs = self.web_failed_sites = 0

    def web_page(self):
        """One simulated page load: many parallel object fetches from the PC plus real
        DNS lookups and HTTP requests to a few internet sites, all through the AP."""
        sizes = web_object_sizes(random.randint(*self.a.web_objects))
        sites = random.sample(self.a.web_site, k=min(len(self.a.web_site), random.randint(1, 3)))
        parts = [f"(echo O$(printf 'GET /obj?kb={kb} HTTP/1.0\\r\\n\\r\\n' "
                 f"| nc -w 10 {self.a.host_ip} {self.load_port} | wc -c)) &" for kb in sizes]
        parts += [f"(echo S$(printf 'GET / HTTP/1.0\\r\\nHost: {s}\\r\\nUser-Agent: Mozilla/5.0\\r\\n\\r\\n' "
                  f"| nc -w 8 {s} 80 | wc -c)) &" for s in sites]
        t0 = time.monotonic()
        _, out = self.phone.sh(" ".join(parts) + " wait", timeout=45)
        secs = time.monotonic() - t0
        objs = [int(x) for x in re.findall(r"^O(\d+)", out, re.M)]
        site_res = [int(x) for x in re.findall(r"^S(\d+)", out, re.M)]
        expected = sum(kb * 1024 for kb in sizes)
        failed_objs = len(sizes) - sum(1 for b in objs if b > 0)
        failed_sites = len(sites) - sum(1 for b in site_res if b > 0)
        self.web_pages += 1
        self.web_failed_objs += failed_objs
        self.web_failed_sites += failed_sites
        self.log("web_page", ok=int(failed_objs == 0 and failed_sites == 0),
                 detail=f"objs={len(sizes)} failed={failed_objs} kb={expected // 1024} got_kb={sum(objs) // 1024} "
                        f"sites={','.join(sites)} site_failed={failed_sites} secs={secs:.1f}")

    def web_loop(self, stop: threading.Event):
        while not stop.is_set():
            try:
                self.web_page()
            except Exception as e:  # never let the helper thread kill the run
                self.log("web_error", detail=repr(e)[:200])
            stop.wait(random.uniform(*self.a.web_pause))

    def refresh_state(self):
        self.state = phone_state(self.phone)

    def log(self, event, target="", ok="", rtt="", detail=""):
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.lock:  # the web page thread logs too
            self.w.writerow([now, self.cycle, self.phase, event, target, ok, rtt]
                            + [self.state[k] for k in STATE_FIELDS] + [detail])
            self.fh.flush()
        if event not in ("probe",) or ok == 0:
            st = self.state
            print(f"{now} c{self.cycle} {self.phase:8} {event} {target} "
                  f"[{st['screen']} {st['doze']}/{st['light_doze']} {st['wifi']} {st['rssi']}dBm {st['focus']}] {detail}"[:240],
                  flush=True)

    def probe_all(self):
        self.refresh_state()
        # the lock screen times out after a few seconds; during load keep it on like a user would
        if self.phase == "load" and self.state["screen"] and self.state["screen"] != "Awake":
            self.phone.key("KEYCODE_WAKEUP")
            self.log("rewake", detail=f"screen was {self.state['screen']}")
        for ip in self.ips:
            ok, rtt = ping(self.phone, ip)
            self.probes += 1
            self.log("probe", ip, int(ok), "" if rtt is None else rtt)
            if ok:
                if self.outage_since[ip] is not None:
                    start = self.outage_since[ip]
                    dur = time.monotonic() - start[0]
                    self.outages.append((ip, start[1], dur, start[2]))
                    self.log("OUTAGE_END", ip, detail=f"duration={dur:.0f}s started={start[1]} phase={start[2]}")
                    self.outage_since[ip] = None
                self.fails[ip] = 0
            else:
                self.probe_fails += 1
                self.fails[ip] += 1
                if self.fails[ip] == self.a.outage_probes and self.outage_since[ip] is None:
                    stamp = dt.datetime.now().strftime("%H:%M:%S")
                    self.outage_since[ip] = (time.monotonic(), stamp, self.phase)
                    detail = ""
                    if self.a.ap_snapshot:
                        detail = ap_snapshot(self.a.serial_host, self.a.serial_port)
                    self.log("OUTAGE_START", ip, detail=detail)

    def hold(self, seconds: float, interval: float):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            t0 = time.monotonic()
            self.probe_all()
            time.sleep(max(0.0, interval - (time.monotonic() - t0)))

    def standby(self):
        self.phase = "standby"
        dur = random.uniform(*self.a.standby_s)
        if self.phone.screen_on():
            self.phone.key("KEYCODE_SLEEP")
        doze = random.random() < self.a.doze_chance
        if doze:
            time.sleep(5)
            self.phone.sh("dumpsys deviceidle force-idle")
        time.sleep(1)
        self.refresh_state()
        self.log("standby", detail=f"{dur:.0f}s doze={int(doze)}")
        self.hold(dur, self.a.standby_probe_s)
        if doze:
            # unforce alone leaves the phone in IDLE; disable/enable returns it to ACTIVE
            self.phone.sh("dumpsys deviceidle unforce; dumpsys deviceidle disable; dumpsys deviceidle enable")

    def wake_load(self):
        self.phase = "load"
        dur = random.uniform(*self.a.load_s)
        self.phone.key("KEYCODE_WAKEUP")
        time.sleep(0.5)
        detail = f"{dur:.0f}s download {self.a.load_pattern}"
        if self.a.video:
            self.phone.sh("wm dismiss-keyguard")
            url = random.choice(self.a.url)
            self.phone.sh(f"am start -a android.intent.action.VIEW -d '{url}'")
            detail += f" + video {url}"
        # the phone pulls the load from the PC through the AP downlink
        dl_cmd = (f"printf 'GET /load?s={dur:.0f}&pattern={self.a.load_pattern} HTTP/1.0\\r\\n\\r\\n' "
                  f"| nc -w 15 {self.a.host_ip} {self.load_port} | wc -c")
        dl = subprocess.Popen(self.phone.base + ["shell", dl_cmd], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
        t0 = time.monotonic()
        time.sleep(2)
        self.refresh_state()
        stop = threading.Event()
        web = None
        if self.a.web:
            web = threading.Thread(target=self.web_loop, args=(stop,), daemon=True)
            web.start()
            detail += " + web pages"
        self.log("wake_load", detail=detail)
        self.hold(dur, self.a.load_probe_s)
        stop.set()
        if web:
            web.join(timeout=50)
        try:
            out, _ = dl.communicate(timeout=25)
        except subprocess.TimeoutExpired:
            dl.kill()
            self.phone.sh("pkill -x nc")
            out = "timeout"
        secs = time.monotonic() - t0
        m = re.search(r"(\d+)\s*$", out or "")
        got = int(m.group(1)) if m else 0
        self.log("load_done", detail=f"bytes={got} avg_mbit={got * 8 / 1e6 / max(secs, 1):.1f} raw={(out or '').strip()[-60:]}")
        if self.a.video:
            for pkg in VIDEO_PACKAGES:
                self.phone.sh(f"am force-stop {pkg}")

    def flap(self):
        self.phase = "flap"
        n = random.randint(3, 8)
        self.log("flap", detail=f"{n} quick on/off")
        for i in range(n):
            self.phone.key("KEYCODE_WAKEUP")
            self.refresh_state()
            self.log("screen_on", detail=f"flap {i + 1}/{n}")
            self.hold(random.uniform(2, 8), self.a.load_probe_s)
            self.phone.key("KEYCODE_SLEEP")
            self.refresh_state()
            self.log("screen_off", detail=f"flap {i + 1}/{n}")
            self.hold(random.uniform(3, 15), self.a.load_probe_s)

    def summary(self):
        for ip, start in self.outage_since.items():
            if start is not None:
                self.outages.append((ip, start[1], time.monotonic() - start[0], start[2] + " (open)"))
        lines = [f"cycles={self.cycle} probes={self.probes} failed={self.probe_fails} outages={len(self.outages)} "
                 f"web_pages={self.web_pages} web_failed_objs={self.web_failed_objs} "
                 f"web_failed_sites={self.web_failed_sites}"]
        lines += [f"  {ip} at {st} for {d:.0f}s in {ph}" for ip, st, d, ph in self.outages]
        for l in lines:
            self.log("summary", detail=l)
        print("\n".join(lines))
        print(f"log: {self.log_path}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--adb", default="adb")
    p.add_argument("--serial", help="adb device serial, needed if more than one device is attached")
    p.add_argument("--gateway", default="192.168.1.1", help="AP address pinged from the phone")
    p.add_argument("--probe-ip", action="append", default=[], help="extra IP to ping from the phone, e.g. the TV box")
    p.add_argument("--hours", type=float, default=4.0, help="run time, 0 = until Ctrl+C")
    p.add_argument("--standby-s", type=float, nargs=2, default=[30, 300], metavar=("MIN", "MAX"))
    p.add_argument("--load-s", type=float, nargs=2, default=[20, 120], metavar=("MIN", "MAX"))
    p.add_argument("--doze-chance", type=float, default=0.3, help="share of standby phases with forced Doze")
    p.add_argument("--flap-chance", type=float, default=0.25, help="share of cycles with quick screen on/off flapping")
    p.add_argument("--standby-probe-s", type=float, default=15, help="probe interval while in standby")
    p.add_argument("--load-probe-s", type=float, default=3, help="probe interval while awake")
    p.add_argument("--outage-probes", type=int, default=3, help="failed probes in a row that count as an outage")
    p.add_argument("--load-pattern", choices=["burst", "steady"], default="burst",
                   help="download from the PC in video like bursts or continuously")
    p.add_argument("--no-web", dest="web", action="store_false",
                   help="disable the simulated browser page loads during load phases")
    p.add_argument("--web-objects", type=int, nargs=2, default=[15, 60], metavar=("MIN", "MAX"),
                   help="objects fetched in parallel per simulated page")
    p.add_argument("--web-pause", type=float, nargs=2, default=[0.5, 4], metavar=("MIN", "MAX"),
                   help="pause between simulated pages in seconds")
    p.add_argument("--web-site", action="append", help="internet host fetched over plain HTTP per page (repeatable)")
    p.add_argument("--host-ip", default="10.0.3.2", help="address of the PC as seen from the AP (VirtualBox NAT)")
    p.add_argument("--video", action="store_true", help="also open a YouTube URL (needs a phone without PIN lock)")
    p.add_argument("--url", action="append", help="URL opened during load phases with --video (repeatable)")
    p.add_argument("--ap-snapshot", action="store_true", help="read AP driver stats over the serial console on each outage")
    p.add_argument("--serial-host", default="127.0.0.1")
    p.add_argument("--serial-port", type=int, default=2323)
    p.add_argument("--log", help="CSV path (default: phone-ps-stress-<time>.csv in the current folder)")
    p.add_argument("--seed", type=int)
    a = p.parse_args()
    a.url = a.url or DEFAULT_URLS
    a.web_site = a.web_site or DEFAULT_WEB_SITES
    if a.seed is not None:
        random.seed(a.seed)

    phone = Phone(a.adb, a.serial)
    rc, out = phone.sh("getprop ro.product.model")
    if rc != 0:
        print(f"adb not ready: {out}\nCheck 'adb devices' (USB debugging allowed on the phone?).")
        return 1
    _, wifi = phone.sh("dumpsys wifi | grep -m1 'mWifiInfo'")
    print(f"phone: {out}\nwifi: {wifi[:200]}")

    run = Run(a, phone)
    srv, run.load_port = start_load_server()
    phone.sh("dumpsys battery unplug")
    run.log("start", detail=f"model={out} hours={a.hours} gateway={a.gateway} extra={a.probe_ip}")
    deadline = time.monotonic() + a.hours * 3600 if a.hours > 0 else float("inf")
    try:
        while time.monotonic() < deadline:
            run.cycle += 1
            run.standby()
            if time.monotonic() >= deadline:
                break
            run.wake_load()
            if random.random() < a.flap_chance and time.monotonic() < deadline:
                run.flap()
    except KeyboardInterrupt:
        run.log("stopped", detail="Ctrl+C")
    finally:
        phone.sh("dumpsys deviceidle unforce; dumpsys deviceidle disable; dumpsys deviceidle enable")
        phone.sh("dumpsys battery reset; pkill -x nc")
        if a.video:
            for pkg in VIDEO_PACKAGES:
                phone.sh(f"am force-stop {pkg}")
        srv.shutdown()
        run.summary()
        run.fh.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
