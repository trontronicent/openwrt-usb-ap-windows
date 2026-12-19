#!/bin/sh
# OpenWrt-AP watchdog: active client/host health checks, rtw88 stall recovery, socat supervisor.

LOGFILE="/root/ap-watchdog.log"

wlog() {
  msg="$(date '+%Y-%m-%d %H:%M:%S') $1"
  logger -t ap-watchdog "$1"
  echo "$msg" >> "$LOGFILE"
  if [ -f "$LOGFILE" ]; then
    lines=$(wc -l < "$LOGFILE")
    if [ "$lines" -gt 150 ]; then
      tail -n 100 "$LOGFILE" > "${LOGFILE}.tmp" && mv "${LOGFILE}.tmp" "$LOGFILE"
    fi
  fi
}

get_ap_iface() {
  for p in /sys/class/net/phy*-ap0; do
    if [ -e "$p" ]; then
      basename "$p"
      return 0
    fi
  done
  return 1
}

ensure_usb_power() {
  for f in /sys/bus/usb/devices/*/power/control; do
    [ -w "$f" ] && echo on > "$f" 2>/dev/null
  done
}

ensure_socat() {
  for p in 8200 32400 3480; do
    if ! ps w | grep -q "[s]ocat TCP-LISTEN:${p},"; then
      socat TCP-LISTEN:${p},bind=192.168.1.1,fork,reuseaddr TCP:10.0.3.2:${p} &
      wlog "started socat proxy on 192.168.1.1:${p}"
    fi
  done
}

# Returns 0 if at least one active client responds OR no active client is present;
# Returns 1 if active (recently heard, <15s) authorized clients exist and NONE respond to ping.
check_clients_tx() {
  iface=$(get_ap_iface) || return 0
  active_ips=$(iw dev "$iface" station dump 2>/dev/null | awk '
    /^Station / { mac=tolower($2); auth=0; inact=999999 }
    /authorized:[[:space:]]+yes/ { auth=1 }
    /inactive time:/ { inact=$3+0 }
    /^$/ { if (auth && inact < 15000) print mac; auth=0; inact=999999 }
    END { if (auth && inact < 15000) print mac }
  ' | while read -r mac; do
    [ -z "$mac" ] && continue
    ip=$(awk -v m="$mac" 'tolower($2)==m {print $3; exit}' /tmp/dhcp.leases 2>/dev/null)
    if [ -z "$ip" ]; then
      ip=$(ip neigh show dev br-lan 2>/dev/null | awk -v m="$mac" 'tolower($3)==m && $1 !~ /:/ {print $1; exit}')
    fi
    [ -n "$ip" ] && echo "$ip"
  done)

  [ -z "$active_ips" ] && return 0

  for ip in $active_ips; do
    if ping -c 1 -W 2 "$ip" >/dev/null 2>&1; then
      return 0
    fi
  done
  return 1
}

do_recover() {
  reason="$1"
  now=$(date +%s)
  since_reset=$((now - last_reset))

  if [ "$last_reset" -gt 0 ] && [ "$since_reset" -lt 300 ]; then
    wlog "REBOOT: repeated stall (${reason}) within ${since_reset}s"
    sync
    reboot
    exit 0
  fi

  wlog "RECOVER: stall detected (${reason}), running clean driver + USB reset"
  wifi down 2>/dev/null
  i=0
  while [ "$i" -lt 5 ]; do
    [ -z "$(get_ap_iface)" ] && break
    sleep 1
    i=$((i + 1))
  done

  rmmod rtw88_8822bu 2>/dev/null
  sleep 1
  usbreset 0846:9055 >/dev/null 2>&1
  sleep 2
  modprobe rtw88_8822bu 2>/dev/null
  sleep 2
  ensure_usb_power
  wifi up 2>/dev/null

  recovered=0
  i=0
  while [ "$i" -lt 15 ]; do
    iface=$(get_ap_iface)
    if [ -n "$iface" ] && grep -q "^up$" "/sys/class/net/${iface}/operstate" 2>/dev/null; then
      recovered=1
      break
    fi
    sleep 1
    i=$((i + 1))
  done

  if [ "$recovered" -ne 1 ]; then
    wlog "REBOOT: AP interface failed to recover after clean reset"
    sync
    reboot
    exit 0
  fi

  last_reset=$(date +%s)
  last_rsvd=$(dmesg | grep -c "failed to download drv rsvd page")
  last_txrep=$(dmesg | grep -c "failed to get tx report from firmware")
  down_strikes=0
  tx_strikes=0
  wlog "RECOVER OK: clean reset succeeded, ${iface} is UP"
}

ensure_usb_power
ensure_socat
pgrep -f ap-qlog.sh >/dev/null || setsid /usr/sbin/ap-qlog.sh >/dev/null 2>&1 </dev/null &
wlog "watchdog started (pid=$$)"

last_rsvd=$(dmesg | grep -c "failed to download drv rsvd page")
last_txrep=$(dmesg | grep -c "failed to get tx report from firmware")
last_reset=0
down_strikes=0
tx_strikes=0
gw_strikes=0

while sleep 15; do
  ensure_usb_power
  ensure_socat
  pgrep -f ap-qlog.sh >/dev/null || setsid /usr/sbin/ap-qlog.sh >/dev/null 2>&1 </dev/null &

  uptime_s=$(cut -d. -f1 /proc/uptime)
  [ "$uptime_s" -lt 45 ] && continue

  # 1. Host gateway check (VirtualBox NAT 10.0.3.2)
  if ping -c 1 -W 2 10.0.3.2 >/dev/null 2>&1; then
    gw_strikes=0
  else
    gw_strikes=$((gw_strikes + 1))
    if [ "$gw_strikes" -eq 2 ]; then
      wlog "WAN: 10.0.3.2 unreachable, running ifup wan"
      ifup wan >/dev/null 2>&1
    elif [ "$gw_strikes" -ge 4 ]; then
      wlog "REBOOT: 10.0.3.2 still unreachable after ifup wan"
      sync
      reboot
      exit 0
    fi
  fi

  # 2. Known rtw88 dmesg stalls (ignore isolated transient messages if TX still works)
  rsvd=$(dmesg | grep -c "failed to download drv rsvd page")
  new_rsvd=$((rsvd - last_rsvd))
  last_rsvd="$rsvd"
  if [ "$new_rsvd" -ge 4 ]; then
    do_recover "rsvd_page_burst(${new_rsvd})"
    continue
  elif [ "$new_rsvd" -gt 0 ]; then
    if ! check_clients_tx; then
      do_recover "rsvd_page_tx_stall(${new_rsvd})"
      continue
    fi
    wlog "INFO: transient rsvd_page (${new_rsvd}), clients still healthy"
  fi

  txrep=$(dmesg | grep -c "failed to get tx report from firmware")
  new_txrep=$((txrep - last_txrep))
  last_txrep="$txrep"
  if [ "$new_txrep" -ge 5 ]; then
    do_recover "tx_report_burst(${new_txrep})"
    continue
  elif [ "$new_txrep" -ge 2 ]; then
    if ! check_clients_tx; then
      do_recover "tx_report_tx_stall(${new_txrep})"
      continue
    fi
    wlog "INFO: transient tx_report (${new_txrep}), clients still healthy"
  fi

  # 3. Full TX queue indicator in dnsmasq
  eagain=$(logread | tail -n 30 | grep -c "dnsmasq.*failed to send packet: Resource temporarily unavailable")
  if [ "$eagain" -ge 5 ]; then
    now=$(date +%s)
    if [ "$last_reset" -eq 0 ] || [ $((now - last_reset)) -ge 45 ]; then
      do_recover "dnsmasq_tx_queue_full"
      continue
    fi
  fi

  # 4. AP interface UP check
  iface=$(get_ap_iface)
  if [ -n "$iface" ] && grep -q "^up$" "/sys/class/net/${iface}/operstate" 2>/dev/null; then
    down_strikes=0
  else
    down_strikes=$((down_strikes + 1))
    if [ "$down_strikes" -ge 2 ]; then
      do_recover "ap_iface_down"
      continue
    fi
  fi

  # 5. Active silent-TX-stall check via client ping
  if check_clients_tx; then
    tx_strikes=0
  else
    tx_strikes=$((tx_strikes + 1))
    wlog "WARN: active client ping failed (strike ${tx_strikes}/3)"
    /usr/sbin/ap-diag.sh "$tx_strikes"
    if [ "$tx_strikes" -ge 3 ]; then
      do_recover "silent_client_tx_stall"
      continue
    fi
  fi
done
