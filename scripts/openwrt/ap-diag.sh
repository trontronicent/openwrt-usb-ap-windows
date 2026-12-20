#!/bin/sh
# Snapshot of AP state while the client ping check fails. Arg 1: strike number.
OUT=/root/ap-diag.log
D=$(ls -d /sys/kernel/debug/ieee80211/phy*/ 2>/dev/null | tail -1)
IF=$(basename /sys/class/net/phy*-ap0 2>/dev/null)
{
echo "===== $(date '+%Y-%m-%d %H:%M:%S') strike $1 iface $IF"
for mac in $(iw dev "$IF" station dump 2>/dev/null | awk '/^Station/{print $2}'); do
  ip=$(awk -v m="$mac" 'tolower($2)==m {print $3; exit}' /tmp/dhcp.leases)
  if ping -c 2 -W 1 "$ip" >/dev/null 2>&1; then p=OK; else p=FAIL; fi
  s="$D/netdev:$IF/stations/$mac"
  echo "-- $mac $ip ping=$p flags: $(cat $s/flags 2>/dev/null | tr '\n' ' ')"
  iw dev "$IF" station get "$mac" 2>/dev/null | grep -E "inactive|tx (packets|retries|failed)|rx packets|signal:|tx bitrate"
  echo "aqm:"; cat $s/aqm 2>/dev/null
  echo "airtime: $(cat $s/airtime 2>/dev/null | tr '\n' ' ')"
  echo "agg: $(cat $s/agg_status 2>/dev/null | tr '\n' ' ')"
done
echo "aql_pending: $(cat $D/aql_pending 2>/dev/null | tr '\n' ' ')"
echo "ps_buffered: $(cat $D/total_ps_buffered 2>/dev/null)  queues: $(cat $D/queues 2>/dev/null | tr '\n' ' ')"
echo "phy aqm:"; cat $D/aqm 2>/dev/null
echo "driver: $(cat /sys/kernel/debug/rtw88_usb/stats 2>/dev/null)"
echo "stall monitor:"; dmesg | grep "TX stall" | tail -5
echo "dmesg:"; dmesg | tail -15
} >> "$OUT" 2>&1
{ echo "qlog history (3 s steps):"; if [ "$1" = 1 ]; then tail -n 40 /tmp/ap-qlog.txt; else tail -n 6 /tmp/ap-qlog.txt; fi; } >> "$OUT" 2>&1
if [ "$(wc -c < "$OUT")" -gt 400000 ]; then tail -c 200000 "$OUT" > "$OUT.tmp" && mv "$OUT.tmp" "$OUT"; fi
