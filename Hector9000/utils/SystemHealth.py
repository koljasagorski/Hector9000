#!/usr/bin/env python3
# -*- coding: utf8 -*-
##
#   SystemHealth.py     Reads the vital signs of the Pi (and degrades gracefully)
#
#   Every reader returns None when the information is not available (for
#   example on a laptop during development) instead of raising.
#

import os
import shutil
import socket
import subprocess
import time

# Bits of `vcgencmd get_throttled`
THROTTLE_BITS = {
    0x1: "Unterspannung (jetzt)",
    0x2: "Frequenz begrenzt (jetzt)",
    0x4: "gedrosselt (jetzt)",
    0x8: "Temperaturlimit (jetzt)",
    0x10000: "Unterspannung (seit Start)",
    0x20000: "Frequenz begrenzt (seit Start)",
    0x40000: "gedrosselt (seit Start)",
    0x80000: "Temperaturlimit (seit Start)",
}

# the four things that can be wrong; the same bit << 16 stays set until the next boot
THROTTLE_NOW = {"undervoltage": 0x1, "capped": 0x2, "throttled": 0x4, "hot": 0x8}

# services whose crashes are counted
UNITS = ("hector-server", "hector-controller", "hector-led", "hector-kiosk", "hector-stats")

# processes that make up a running Hector (substring of the command line)
EXPECTED_PROCESSES = {
    "server": "HectorServer.py",
    "controller": "HectorController.py",
    "led": "LEDStripServer.py",
}


def _run(args, timeout=3):
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def cpu_temp():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return round(int(f.read().strip()) / 1000.0, 1)
    except (OSError, ValueError):
        pass
    out = _run(["vcgencmd", "measure_temp"])        # temp=48.3'C
    try:
        return float(out.split("=")[1].split("'")[0])
    except (AttributeError, IndexError, ValueError):
        return None


def load1():
    try:
        return round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):
        return None


def memory(path="/proc/meminfo"):
    """(percent used, MB free)"""
    try:
        info = {}
        with open(path) as f:
            for line in f:
                key, _, rest = line.partition(":")
                info[key] = int(rest.split()[0])
        return round(100.0 * (1 - info["MemAvailable"] / info["MemTotal"]), 1), info["MemAvailable"] // 1024
    except (OSError, KeyError, ValueError, IndexError, ZeroDivisionError):
        return None, None


def _word(path, index=0):
    try:
        with open(path) as f:
            return f.read().split()[index]
    except (OSError, IndexError, ValueError):
        return None


def wifi_dbm(path="/proc/net/wireless"):
    """Signal of the first Wi-Fi interface: about -40 is excellent, -80 hardly usable."""
    try:
        with open(path) as f:
            for line in f.read().splitlines()[2:]:          # wlan0: 0000   54.  -56.  -256 ...
                level = float(line.split()[3])
                return level if -120 <= level < 0 else None
    except (OSError, IndexError, ValueError):
        pass
    return None


def net_bytes(path="/proc/net/dev"):
    """(received, sent) since the boot over all interfaces except loopback"""
    try:
        rows = []
        with open(path) as f:
            for line in f.read().splitlines()[2:]:
                name, _, rest = line.partition(":")
                if name.strip() != "lo":
                    rows.append([int(v) for v in rest.split()])
        return (sum(r[0] for r in rows), sum(r[8] for r in rows)) if rows else (None, None)
    except (OSError, IndexError, ValueError):
        return None, None


def sd_bytes(path="/sys/block/mmcblk0/stat"):
    """Written to the SD card since the boot"""
    sectors = _word(path, 6)
    return int(sectors) * 512 if sectors and sectors.isdigit() else None


def cpu_mhz(path="/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq"):
    khz = _word(path)
    return int(khz) // 1000 if khz and khz.isdigit() else None


def core_v():
    out = _run(["vcgencmd", "measure_volts", "core"])        # volt=1.2000V
    try:
        return round(float(out.split("=")[1].rstrip("V")), 3)
    except (AttributeError, IndexError, ValueError):
        return None


def boot_id(path="/proc/sys/kernel/random/boot_id"):
    """Another one after every boot; works without a correct clock."""
    return _word(path)


def disk_pct(path="/"):
    try:
        usage = shutil.disk_usage(path)
        return round(100.0 * usage.used / usage.total, 1)
    except OSError:
        return None


def uptime_s():
    try:
        with open("/proc/uptime") as f:
            return int(float(f.read().split()[0]))
    except (OSError, ValueError, IndexError):
        return None


def throttled():
    """Raw `vcgencmd get_throttled` value, or None when not on a Pi."""
    out = _run(["vcgencmd", "get_throttled"])        # throttled=0x50005
    try:
        return int(out.split("=")[1], 16)
    except (AttributeError, IndexError, ValueError):
        return None


def throttle_reasons(value):
    return [text for bit, text in THROTTLE_BITS.items() if value and value & bit]


def throttle_problems(value, before=None):
    """Names of what is wrong now or was since the last look. before: the value of that look, 0 after a boot."""
    if value is None:
        return []
    new = value & ~before if before is not None else 0
    return [name for name, bit in THROTTLE_NOW.items() if value & bit or new & bit << 16]


def unit_restarts(units=UNITS):
    """unit -> how often systemd had to start it again since it was started by hand or by the boot"""
    out = _run(["systemctl", "show", "-p", "Id", "-p", "LoadState", "-p", "NRestarts"] + list(units), timeout=5)
    if out is None:
        return None
    found = {}
    for block in out.split("\n\n"):
        d = dict(line.partition("=")[::2] for line in block.splitlines())
        if d.get("LoadState") == "loaded" and d.get("NRestarts", "").isdigit():
            found[d.get("Id", "").replace(".service", "")] = int(d["NRestarts"])
    return found


def clock_synced():
    out = _run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    if out is None:
        return None
    return out.lower() == "yes"


def ip_addresses():
    out = _run(["hostname", "-I"])
    if out:
        return out.split()[:4]
    try:        # works without a default route being reachable: no packet is sent
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return [ip]
    except OSError:
        return []


MQTT_PORTS = (1883, 9001)


def mqtt_exposure(ips=None, ports=MQTT_PORTS, timeout=0.4, connect=socket.create_connection):
    """MQTT ports that answer on one of this machine's OWN network addresses.

    Everything that talks MQTT here runs on this machine, so the broker should be reachable on
    127.0.0.1 only. A port that also answers on the LAN address means anybody in the Wi-Fi can
    start dosing, reboot or leave the kiosk.
    [] = only local (good), [1883, ...] = exposed, None = could not be checked (no address)."""
    candidates = [ip for ip in (ip_addresses() if ips is None else ips)
                  if ip and ":" not in ip and not ip.startswith("127.")]
    if not candidates:
        return None
    exposed = []
    for port in ports:
        for ip in candidates:
            try:
                connect((ip, port), timeout).close()
            except OSError:
                continue
            exposed.append(port)
            break
    return exposed


def running_processes(expected=None):
    """name -> True/False for every expected process, or None if `ps` is unavailable."""
    expected = EXPECTED_PROCESSES if expected is None else expected
    out = _run(["ps", "-eo", "args"], timeout=5)
    if out is None:
        return None
    return {name: any(pattern in line and "pytest" not in line for line in out.splitlines())
            for name, pattern in expected.items()}


def git_revision(path):
    if not path or not os.path.isdir(path):
        return None
    # read-only questions about a checkout that belongs to another user (e.g. root in /opt):
    # git refuses that ("dubious ownership") unless the directory is declared safe on the command line
    git = ["git", "-c", "safe.directory=" + os.path.abspath(path), "-C", path]
    rev = _run(git + ["rev-parse", "--short", "HEAD"])
    branch = _run(git + ["rev-parse", "--abbrev-ref", "HEAD"])
    return {"rev": rev, "branch": branch} if rev else None


def snapshot(disk_path="/"):
    """One consistent reading of everything that is cheap to read (files, and vcgencmd twice)."""
    t = throttled()
    mem, free = memory()
    received, sent = net_bytes()
    return {
        "ts": time.time(),
        "cpu_temp": cpu_temp(),
        "load1": load1(),
        "mem_pct": mem,
        "mem_free_mb": free,
        "disk_pct": disk_pct(disk_path),
        "uptime": uptime_s(),
        "throttled": t,
        "wifi_dbm": wifi_dbm(),
        "net_rx": received,
        "net_tx": sent,
        "sd_bytes": sd_bytes(),
        "cpu_mhz": cpu_mhz(),
        "core_v": core_v(),
        "boot_id": boot_id(),
    }
