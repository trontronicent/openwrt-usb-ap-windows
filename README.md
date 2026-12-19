# OpenWrt-AP: Dedicated Headless USB Wi-Fi Access Point on Windows (VirtualBox + RTL8822BU)

Turn a spare USB Wi-Fi adapter (NETGEAR A6150 / Realtek RTL8822BU) and a Windows 11 host into a dedicated, self-healing **OpenWrt 25.12.6** 5 GHz Access Point running headless inside VirtualBox before Windows login, complete with upstream Linux `rtw88_usb` AP-mode stability patches.

---

## Why This Exists

Running local streaming boxes (Android TV, Plex/IPTV clients, mobile dev devices) on a shared household router often introduces unpredictable latency, multicast storms, client isolation issues, or extra wireless hops when the media/API server runs on a Windows workstation.

This setup solves that by giving those devices their own **dedicated 5 GHz Access Point** hosted directly on the Windows machine:

- **Direct low-latency path to host services:** `socat` proxies inside OpenWrt forward LAN ports directly to the Windows host over VirtualBox NAT (`10.0.3.2`), with zero extra router hops.
- **Direct host-to-client access (ADB, SSH, LuCI):** A static Windows route via the VirtualBox Host-Only adapter lets the Windows host reach every Wi-Fi client (`192.168.1.x`) directly.
- **Zero-touch pre-login startup:** A Windows Scheduled Task (`NT AUTHORITY\SYSTEM`) boots the headless VM automatically at system startup before any user logs in.
- **Production-hardened RTL8822BU (`rtw88_usb`) driver:** Ships with all four kernel patches required to eliminate the infamous Realtek USB AP-mode silent TX stalls and beacon reserved-page timeouts (`CVE-2026-99578`, `CVE-2026-99577`, synchronous reserved-page download, and extended TX report timeout).
- **Self-healing watchdog & headless diagnostics:** Monitors the AP interface, `dmesg`, and active clients; recovers automatically from stalls; exposes a zero-auth local serial console (`127.0.0.1:2323`) for instant one-shot diagnostics.

---

## Architecture

```mermaid
flowchart LR
    subgraph WIN["Windows 11 Host"]
        SVC["Host Services (Media / API / Gateway)"]
        TASK["Scheduled Task (SYSTEM)\nstart-ap.ps1"]
        HO["Host-Only Adapter\n192.168.56.1/24"]
        USB["Physical USB Port\nNETGEAR A6150 (0846:9055)"]
    end

    subgraph VM["VirtualBox 7.2 Headless VM (OpenWrt 25.12.6, Linux 6.12.112)"]
        ETH0["eth0 (mgmt)\n192.168.56.2"]
        ETH1["eth1 (wan / NAT)\n10.0.3.15 -> 10.0.3.2"]
        SOCAT["socat TCP Proxies\n192.168.1.1 -> 10.0.3.2"]
        WD["ap-watchdog.sh\nSelf-Healing Monitor"]
        AP["br-lan (192.168.1.1/24)\nphy0-ap0 (5 GHz Ch 36, HT20)\nrtw88_8822bu + patched rtw88_usb.ko"]
        SER["COM1 Serial Console\n127.0.0.1:2323"]
    end

    subgraph CLIENTS["Wi-Fi Clients (192.168.1.x)"]
        TV["Streaming / TV Box"]
        PHONE["Mobile / Dev Device"]
    end

    TASK -->|starts headless| VM
    USB -->|xHCI USB Passthrough| AP
    HO <-->|static route 192.168.1.0/24| ETH0
    ETH1 <-->|NAT Internet + 10.0.3.2| SVC
    SOCAT <--> ETH1
    AP <-->|5 GHz WPA2-PSK| TV
    AP <-->|5 GHz WPA2-PSK| PHONE
```

---

## Repository Layout

| Path | Description |
| :--- | :--- |
| `patches/rtl/` | Upstream and OpenWrt `rtw88` kernel patches (`001` through `004`) for OpenWrt `25.12.6` (`backports-6.18.55`). |
| `binaries/kmod-rtw88-usb/6.12.112/` | Pre-built stripped `rtw88_usb.ko` builds (`orig`, `patched`, `patched2`, `patched3`) for `x86_64` kernel `6.12.112` + `SHA256SUMS.txt`. |
| `scripts/windows/` | Windows host automation: `start-ap.ps1`, `install-autostart.ps1`, `disable-all-usb-suspend.ps1`, and `corsair-diag.ps1`. |
| `scripts/openwrt/` | Guest scripts installed on OpenWrt: `ap-watchdog.sh` (`/usr/sbin/`) and `rc.local` (`/etc/`). Diagnostics: `ap-qlog.sh` (`/usr/sbin/`, started by the watchdog) samples WiFi queue lengths every 3 s into `/tmp/ap-qlog.txt`; `ap-diag.sh` (`/usr/sbin/`) is called on every failed client ping and writes a station and queue snapshot plus the recent queue history to `/root/ap-diag.log`. |
| `scripts/tools/` | Host-side utilities: `openwrt-stats.py` (one-shot serial console telemetry) and `deploy-rtw88-ko.py` (HTTP + SHA-256 kernel module deployer). |

---

## Complete Infrastructure Setup Guide

### 1. Prerequisites

- **Windows 11 host** with **Oracle VirtualBox 7.2+** and the matching **VirtualBox Extension Pack** (required for xHCI USB 2.0/3.0 passthrough).
- **USB Wi-Fi adapter:** NETGEAR A6150 (`0846:9055`, Realtek RTL8822BU) or another `rtw88`-supported USB adapter.
- **OpenWrt `25.12.6` x86/64** (`generic-ext4-combined.img.gz`) converted to `.vdi` (`VBoxManage convertfromraw`).
- Optional: **WSL2** with the OpenWrt `25.12.6` x86/64 SDK if you want to compile `rtw88_usb.ko` yourself.

### 2. VirtualBox VM Configuration

Create a lightweight Linux 64-bit VM (`OpenWrt-AP`, 1 vCPU, 512 MB RAM, SATA controller with `openwrt.vdi`):

1. **Networking:**
   - **Adapter 1 (`eth0`):** Host-Only Adapter (e.g. `192.168.56.1/24` on Windows, `192.168.56.2` on OpenWrt) for direct host-to-client routing and LuCI access.
   - **Adapter 2 (`eth1`):** NAT (gives OpenWrt and Wi-Fi clients internet access, and exposes the Windows host at `10.0.3.2`).
2. **USB Passthrough:**
   - Enable **xHCI (USB 3.0)** controller.
   - Add a USB Device Filter for Vendor ID `0846`, Product ID `9055` (NETGEAR A6150).
3. **Serial Console (Headless Management):**
   - Enable **COM1** in **TCP Server** mode on `127.0.0.1:2323` (`--uart1 0x3F8 4 --uartmode1 tcpserver 2323`).
4. **Fast Boot Tuning:**
   - Disable the VirtualBox BIOS boot menu: `VBoxManage modifyvm OpenWrt-AP --bios-boot-menu disabled`.
   - Inside OpenWrt, set `timeout="0"` in `/boot/grub/grub.cfg` (reduces VM boot time to ~15 seconds).

### 3. OpenWrt Packages & Hardened AP Configuration

Install the required packages inside OpenWrt:
```sh
apk update
apk add kmod-rtw88-8822bu hostapd-openssl iw-full usbutils socat
```

Configure the 5 GHz AP (`/etc/config/wireless`) for maximum stability on RTL8822BU:
```sh
uci set wireless.radio0.band='5g'
uci set wireless.radio0.channel='36'
uci set wireless.radio0.htmode='HT20'
uci set wireless.radio0.country='DE'
uci set wireless.radio0.txpower='17'
uci set wireless.radio0.disabled='0'

uci set wireless.default_radio0.mode='ap'
uci set wireless.default_radio0.ssid='<YOUR_SSID>'
uci set wireless.default_radio0.encryption='psk2'
uci set wireless.default_radio0.key='<YOUR_WPA2_KEY>'
uci set wireless.default_radio0.uapsd='0'
uci set wireless.default_radio0.ieee80211w='0'
uci set wireless.default_radio0.disassoc_low_ack='0'
uci set wireless.default_radio0.skip_inactivity_poll='0'
uci set wireless.default_radio0.max_inactivity='3600'
uci set wireless.default_radio0.wpa_group_rekey='86400'
uci set wireless.default_radio0.multicast_to_unicast_all='1'
uci set wireless.default_radio0.dtim_period='1'
uci commit wireless
```

Eliminate unnecessary broadcast/multicast chatter (critical for keeping the RTL8822BU hardware TX page pool healthy when clients enter power save):
```sh
# Stop mDNS chatter if avahi-daemon is installed
/etc/init.d/avahi-daemon stop && /etc/init.d/avahi-daemon disable

# Disable IPv6 on AP/bridge/WAN interfaces to stop RA/MLD/NS multicast floods
uci set network.wan.ipv6='0'
uci set network.lan.ipv6='0'
uci set network.mgmt.ipv6='0'
uci set network.@device[0].ipv6='0'
uci commit network

# Allow Plex local DNS rebinding if using Plex Media Server
uci add_list dhcp.@dnsmasq[0].rebind_domain='plex.direct'
uci commit dhcp
```

### 4. Host-to-Client Routing & Local Service Proxies

On Windows (Administrator PowerShell), add a persistent route so the host can reach Wi-Fi clients directly:
```powershell
route -p add 192.168.1.0 mask 255.255.255.0 192.168.56.2
```

Inside OpenWrt (`/etc/rc.local`), start `socat` TCP forwarders from `192.168.1.1` to the VirtualBox NAT host IP `10.0.3.2` for any local host services (e.g. Media Server, Plex `:32400`, API Gateway `:3480`), followed by `/usr/sbin/ap-watchdog.sh &`. See `scripts/openwrt/rc.local`.

### 5. Pre-Login Windows Autostart (`NT AUTHORITY\SYSTEM`)

1. Adjust `VBOX_USER_HOME` and VM path inside `scripts/windows/start-ap.ps1`.
2. Register the startup task from an Administrator PowerShell:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\windows\install-autostart.ps1
   ```
   `start-ap.ps1` polls `VBoxManage list usbhost` for `0846:9055` (up to 15 s) before launching the VM headless, ensuring clean USB passthrough even on fast NVMe boots.

### 6. The `rtw88_usb` AP-Mode Kernel Patches (Why They Matter)

Stock OpenWrt `25.12.6` (`backports-6.18.55`) suffers from two severe RTL8822BU USB AP-mode bugs:

1. **Unbounded After-DTIM High-Queue Exhaustion (`CVE-2026-99578` + `CVE-2026-99577`):**
   - Without `002` (`c710c7c2`), every broadcast/multicast frame is forced into `TX_DESC_QSEL_HIGH`, exhausting the chip's shared 1803-page TX buffer pool.
   - Without `004` (`04cc8c59a3d7`), whenever a client (e.g. a sleeping smartphone) enters `PS_STA`, `mac80211` flags broadcast/multicast frames with `IEEE80211_TX_CTL_SEND_AFTER_DTIM` and feeds `TX_DESC_QSEL_HIGH` faster than the firmware can drain it after DTIM beacons. Patch `004` adds a token-bucket budget (`RTW_USB_HIQ_BUDGET_MAX = 16`, refilling 1 unit per 100 ms) so overflow frames spill cleanly into normal AC queues instead of wedging the chip.
2. **Async Beacon Reserved-Page Race (`003`):**
   - `rtw_fw_write_data_rsvd_page()` polls `BCN_VALID` immediately after submitting an async USB URB, causing `error beacon valid` bursts. Patch `003` makes reserved-page downloads synchronous via `rtw_usb_write_port_sync()`.

#### Building `rtw88_usb.ko` from Source (OpenWrt 25.12.6 SDK)

Copy all four patches from `patches/rtl/` into `<SDK>/package/feeds/base/mac80211/patches/rtl/` and run:
```bash
cd <OPENWRT_25.12.6_SDK>
make package/feeds/base/mac80211/clean V=s
make package/feeds/base/mac80211/prepare V=s
make package/feeds/base/mac80211/compile -j$(nproc) V=s
```
Strip debug symbols (`x86_64-openwrt-linux-musl-strip --strip-debug`), verify `vermagic: 6.12.112 SMP mod_unload`, and deploy to `/lib/modules/6.12.112/rtw88_usb.ko` (or use `scripts/tools/deploy-rtw88-ko.py`).

### 7. Windows USB Power Management Hardening

Windows USB Selective Suspend can randomly drop passthrough devices or internal USB hubs. Run the included hardening script as Administrator:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\disable-all-usb-suspend.ps1
```
This disables USB Selective Suspend across four layers: active Windows Power Plan (AC/DC), `Services\USB\DisableSelectiveSuspend`, WMI `MSPower_DeviceEnable` for all USB controllers/hubs/devices, and `Enum\USB\*\*\Device Parameters`.

---

## Day-to-Day Operations & Diagnostics

One-shot status, connected stations, signal/bitrates, watchdog log, `hostapd`, and `dmesg` over the local serial console:
```powershell
python scripts\tools\openwrt-stats.py --lines 25 --deep
```

Check Windows USB / Corsair hardware health and PnP Event `1010` surprise removals:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\corsair-diag.ps1 -Hours 24
```

---

## Known Caveats

- **Do not power off the VM for maintenance while logged into Windows (Hyper-V / WHPX):** On Windows 11 with VirtualBox running under WHPX, powering off a `SYSTEM`-started VM and restarting it during the same Windows session can fail with `WHvSetupPartition failed: E_ACCESSDENIED` until a host reboot. Perform `VBoxManage modifyvm` changes right before a planned Windows reboot instead.
- **Live `rtw88_usb.ko` module swap:** Swapping `rtw88_usb.ko` via `rmmod`/`modprobe` can leave the physical RTL8822BU USB EP0 in stall (`device descriptor read/64, error -32`). If that happens, briefly unplug and replug the USB stick; VirtualBox re-attaches it automatically and the AP comes right back up.
- **OpenWrt `sysupgrade`:** Upgrading OpenWrt overwrites `/lib/modules/.../rtw88_usb.ko` and `/boot/grub/grub.cfg`. Once OpenWrt `25.12.7+` ships all four upstream `rtw88` fixes, the custom `.ko` is no longer needed.
