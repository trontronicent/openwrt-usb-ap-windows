#!/bin/sh
# Samples WiFi queue lengths every 3 s into a RAM ring buffer (/tmp/ap-qlog.txt, last ~30 min).
# ap-diag.sh copies the recent history into /root/ap-diag.log when the watchdog ping fails.
OUT=/tmp/ap-qlog.txt
INTERVAL=3
n=0
while :; do
  IF=$(basename /sys/class/net/phy*-ap0 2>/dev/null)
  D=$(ls -d /sys/kernel/debug/ieee80211/phy*/ 2>/dev/null | tail -1)
  if [ -e "/sys/class/net/$IF" ] && [ -n "$D" ]; then
    aql=$(awk '/^(VO|VI|BE|BK|BC\/MC|total)/{printf "%s:%s ", $1, $2}' $D/aql_pending 2>/dev/null)
    fq=$(awk '$2=="fq_backlog"||$2=="fq_overlimit"||$2=="fq_overmemory"{sub("fq_","",$2); printf "%s=%s ", $2, $3}' $D/aqm 2>/dev/null)
    hwq=$(awk '{printf "%s", $2 " "}' $D/queues 2>/dev/null)
    line="$(date +%H:%M:%S) aql[ $aql] fq[ $fq] hwq[ $hwq] psbuf=$(cat $D/total_ps_buffered 2>/dev/null) drop=$(cat /sys/class/net/$IF/statistics/tx_dropped)"
    stinfo=$(iw dev "$IF" station dump 2>/dev/null | awk '
      /^Station/{m=$2} /inactive time/{i[m]=$3} /tx packets/{t[m]=$3} /tx retries/{r[m]=$3} /tx failed/{f[m]=$3}
      END{for (m in t) print m, i[m], t[m], r[m], f[m]}')
    for s in $D/netdev:$IF/stations/*; do
      [ -d "$s" ] || continue
      mac=$(basename $s)
      ps=$(grep -c PS_STA $s/flags)
      q=$(awk '$1 ~ /^[0-9]+$/ {b+=$3; p+=$4; d+=$6} END{printf "%db/%dp drops=%d", b, p, d}' $s/aqm)
      st=$(echo "$stinfo" | awk -v m="$mac" '$1==m{printf "inact=%s txp=%s rtr=%s fail=%s", $2, $3, $4, $5}')
      line="$line | ${mac#??:??:??:??:} ps=$ps q=$q $st"
    done
    # Driver and chip TX state from the rtw88_usb stats patch (006), if loaded
    [ -r /sys/kernel/debug/rtw88_usb/stats ] && line="$line | drv $(cat /sys/kernel/debug/rtw88_usb/stats)"
  else
    line="$(date +%H:%M:%S) no AP interface"
  fi
  echo "$line" >> "$OUT"
  n=$((n + 1))
  if [ "$n" -ge 100 ]; then
    n=0
    tail -n 600 "$OUT" > "$OUT.tmp" && mv "$OUT.tmp" "$OUT"
  fi
  sleep $INTERVAL
done
