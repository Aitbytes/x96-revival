#!/bin/sh
# powercycle.sh - power-cycle the Amlogic box on a USB hub port.
#
# Works when the box is BUS-POWERED (its only supply is the USB port). If the
# box has its own 5 V DC jack, cutting the USB port does NOT reset the SoC and
# a physical unplug is required.
#
# Strategy:
#   1. uhubctl -l <hub> -p <port> -a off/on      (preferred)
#   2. sysfs hub port "disable" attribute        (fallback)
#
# Usage: powercycle.sh [off_seconds] [hub] [port]
#   env overrides: X96_HUB, X96_HUB_PORT, OFFV
#
set -u

OFF="${1:-${OFFV:-2}}"
HUB="${2:-${X96_HUB:-1-1}}"
PORT="${3:-${X96_HUB_PORT:-2}}"

echo "powercycle: hub=$HUB port=$PORT off=${OFF}s"

if command -v uhubctl >/dev/null 2>&1; then
    uhubctl -l "$HUB" -p "$PORT" -a off >/dev/null 2>&1 || true
    sleep "$OFF"
    uhubctl -l "$HUB" -p "$PORT" -a on >/dev/null 2>&1 || true
    echo "powercycle: done (uhubctl)"
    exit 0
fi

# --- sysfs fallback: toggle the hub port "disable" attribute ---------------
DISABLE="/sys/bus/usb/devices/${HUB}-port${PORT}/disable"
AUTH="/sys/bus/usb/devices/${HUB}-port${PORT}/authorized"

if [ -e "$DISABLE" ]; then
    if [ "$(id -u)" != "0" ]; then
        echo "powercycle: $DISABLE needs root (run with sudo)" >&2
        exit 3
    fi
    echo 1 > "$DISABLE" 2>/dev/null || true
    sleep "$OFF"
    echo 0 > "$DISABLE" 2>/dev/null || true
    echo "powercycle: done (sysfs disable)"
    exit 0
fi

if [ -e "$AUTH" ]; then
    echo 0 > "$AUTH" 2>/dev/null || true
    sleep "$OFF"
    echo 1 > "$AUTH" 2>/dev/null || true
    echo "powercycle: done (sysfs authorized)"
    exit 0
fi

echo "powercycle: no uhubctl and no sysfs port found." >&2
echo "  Install uhubctl, or unplug the box's 5 V jack for ~30 s." >&2
exit 3
