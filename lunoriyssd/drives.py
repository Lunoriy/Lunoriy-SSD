"""Everything known about the drives. Reads sysfs and asks UDisks and systemd over D-Bus; nothing here needs root and nothing here draws."""
import json
import os
import re
import subprocess
import time
from pathlib import Path

from gi.repository import Gio, GLib

SYS = Path("/sys/class/nvme")
UDISKS, NVME = "org.freedesktop.UDisks2", "org.freedesktop.UDisks2.NVMe.Controller"
SYSTEMD, UNIT = "org.freedesktop.systemd1", "org.freedesktop.systemd1.Unit"
DATA = Path(GLib.get_user_data_dir()) / "lunoriy-ssd"
GEN = {2.5: 1, 5: 2, 8: 3, 16: 4, 32: 5, 64: 6}
# From Samsung's data sheets: (part of the model name, GB): written TB covered by the warranty, MB/s read, MB/s write
RATED = {("960 EVO", 250): (100, 3200, 1500), ("960 EVO", 500): (200, 3200, 1800), ("960 EVO", 1000): (400, 3200, 1900),
         ("990 PRO", 1000): (600, 7450, 6900), ("990 PRO", 2000): (1200, 7450, 6900), ("990 PRO", 4000): (2400, 7450, 6900)}


class Refused(Exception):
    """The person closed the password window or may not do this."""


def read(path, default=""):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return default


def number(s, default=0.0):
    m = re.match(r"-?[\d.]+", s)
    return float(m[0]) if m else default


def call(name, path, face, method, args=None, ask=False, wait=20000):
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    flags = Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION if ask else Gio.DBusCallFlags.NONE
    try:
        return bus.call_sync(name, path, face, method, args, None, flags, 180000 if ask else wait, None).unpack()
    except GLib.Error as e:
        kind = Gio.DBusError.get_remote_error(e) or ""
        Gio.DBusError.strip_remote_error(e)
        if "NotAuthorized" in kind or "AccessDenied" in kind or "InteractiveAuthorizationRequired" in kind:
            raise Refused("Not allowed without your password") from None
        raise RuntimeError(e.message) from None


def props(name, path, face):
    return call(name, path, "org.freedesktop.DBus.Properties", "GetAll", GLib.Variant("(s)", (face,)))[0]


# ---- the drives
def link(node):
    """PCIe generation: what is used now, what the drive can do, what its connection can do."""
    pci = Path(os.path.realpath(node / "device"))
    gen = lambda p: GEN.get(number(read(p)), 0)  # noqa: E731
    return {"now": gen(pci / "current_link_speed"), "drive": gen(pci / "max_link_speed"), "slot": gen(pci.parent / "max_link_speed"),
            "lanes": int(number(read(pci / "current_link_width"))), "lanes_max": int(number(read(pci / "max_link_width")))}


def mounts(disk, table=None):
    """Mounted partitions of a disk: [{part, at, size, used, free}], each file system once."""
    found, seen = [], set()
    for line in (table if table is not None else read("/proc/self/mounts")).splitlines():
        dev, at, *_ = line.split()
        at = re.sub(r"\\(\d{3})", lambda m: chr(int(m[1], 8)), at)
        if not re.fullmatch(re.escape(f"/dev/{disk}") + r"(p\d+)?", dev) or dev in seen:
            continue
        seen.add(dev)
        try:
            v = os.statvfs(at)
        except OSError:
            continue
        size, free = v.f_blocks * v.f_frsize, v.f_bavail * v.f_frsize
        found.append({"part": dev[5:], "at": at, "size": size, "used": (v.f_blocks - v.f_bfree) * v.f_frsize, "free": free})
    return found


def sensors(node):
    for h in sorted(node.glob("hwmon*")) + sorted(node.glob("device/hwmon/hwmon*")):
        if (h / "temp1_input").exists():
            return h
    return None


def find(root=SYS):
    """All Samsung NVMe drives, oldest model first."""
    out = []
    for node in sorted(root.glob("nvme[0-9]*")):
        model = " ".join(read(node / "model").split())
        if not model.lower().startswith("samsung"):
            continue
        disk = next((p.name for p in sorted(node.glob("nvme*n*")) if re.fullmatch(r"nvme\d+n\d+", p.name)), None)
        if not disk:
            continue
        size = int(read(f"/sys/class/block/{disk}/size", "0")) * 512
        short = re.sub(r"^samsung\s+(ssd\s+)?|\s+\d+\s*[GT]B$", "", model, flags=re.I)
        heat = sensors(node)
        rated = next((v for (name, gb), v in RATED.items() if name in model.upper() and abs(size / 1e9 / gb - 1) < .06), (0, 0, 0))
        out.append({"id": disk, "model": model, "name": short, "size": size, "serial": read(node / "serial"), "firmware": read(node / "firmware_rev"), "link": link(node), "mounts": mounts(disk),
                    "heat": heat, "warm": number(read(heat / "temp1_max")) / 1000 if heat else 0, "hot": number(read(heat / "temp1_crit")) / 1000 if heat else 0,
                    "tbw": rated[0], "read": rated[1], "write": rated[2], "smart": None})
    return sorted(out, key=lambda d: d["name"])


def temperature(d):
    s = read(d["heat"] / "temp1_input") if d["heat"] else ""
    return number(s) / 1000 if s else None


def smart(found):
    """Fills in the health of every drive. A drive UDisks cannot read keeps smart = None."""
    for path, faces in call(UDISKS, "/org/freedesktop/UDisks2", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")[0].items():
        serial = faces.get(UDISKS + ".Drive", {}).get("Serial")
        d = next((d for d in found if serial and d["serial"] == serial.strip()), None)
        if not d or NVME not in faces:
            continue
        d["path"] = path
        try:
            call(UDISKS, path, NVME, "SmartUpdate", GLib.Variant("(a{sv})", ({},)))
            more = call(UDISKS, path, NVME, "SmartGetAttributes", GLib.Variant("(a{sv})", ({},)))[0]
            p = props(UDISKS, path, NVME)
        except (RuntimeError, Refused):
            d["smart"] = None
            continue
        d["smart"] = more | {"hours": p["SmartPowerOnHours"], "warnings": p["SmartCriticalWarning"], "test": p["SmartSelftestStatus"], "test_left": p["SmartSelftestPercentRemaining"], "nvme": p["NVMeRevision"]}


def self_test(d, kind):
    if kind == "abort":
        call(UDISKS, d["path"], NVME, "SmartSelftestAbort", GLib.Variant("(a{sv})", ({},)), ask=True)
    else:
        call(UDISKS, d["path"], NVME, "SmartSelftestStart", GLib.Variant("(sa{sv})", (kind, {})), ask=True)


def life(d):
    return max(0, 100 - d["smart"]["percent_used"]) if d["smart"] else None


WARNINGS = {"spare": "Few reserve blocks are left", "temperature": "Too hot or too cold", "degraded": "Reliability has dropped", "readonly": "The drive only allows reading now",
            "volatile_mem": "The backup of the cache has failed", "pmr_readonly": "The persistent memory only allows reading now"}


def verdict(d):
    """(word, tone, reason) for the health of a drive."""
    s = d["smart"]
    if not s:
        return "Unknown", "", "The health data could not be read"
    if s["warnings"]:
        return "Critical", "bad", " · ".join(WARNINGS.get(w, w) for w in s["warnings"])
    if s["avail_spare"] <= s["spare_thresh"] or s["percent_used"] >= 100:
        return "Worn out", "bad", "Back up your data and replace the drive"
    if s["media_errors"]:
        n = s["media_errors"]
        return "Watch it", "warn", f"{n} data error{'s' * (n != 1)} so far, keep a backup"
    if s["percent_used"] >= 80:
        return "Ageing", "warn", "Most of the planned life is used"
    return "Good", "good", "No errors, no warnings"


# ---- TRIM, done by the fstrim service of systemd
def unit(name):
    return call(SYSTEMD, "/org/freedesktop/systemd1", SYSTEMD + ".Manager", "LoadUnit", GLib.Variant("(s)", (name,)))[0]


def trim_log(lines):
    """The last run from the journal (JSON lines, old to new): {"at", "state": done|failed|running, "parts": {mount: bytes}}"""
    last = None
    for line in lines:
        try:
            e = json.loads(line)
            words, at = e["MESSAGE"], int(e["__REALTIME_TIMESTAMP"]) / 1e6
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(words, str):
            continue
        if words.startswith("Starting "):
            last = {"at": at, "state": "running", "parts": {}}
        elif last and (m := re.match(r"(/.*?): .*?\((\d+) bytes\) trimmed", words)):
            last["parts"][m[1]] = int(m[2])
        elif last and "Failed with result" in words:
            last["state"] = "failed"
        elif last and last["state"] == "running" and words.startswith(("Finished ", "fstrim.service: Deactivated successfully")):
            last["state"] = "done"
    return last


def trim():
    """{"timer": bool, "next": time, "running": bool, "last": …}"""
    timer = unit("fstrim.timer")
    t, service = props(SYSTEMD, timer, UNIT), props(SYSTEMD, unit("fstrim.service"), UNIT)
    after = props(SYSTEMD, timer, SYSTEMD + ".Timer")["NextElapseUSecRealtime"]
    log = subprocess.run(["journalctl", "-u", "fstrim.service", "-o", "json", "--output-fields=MESSAGE", "-n", "60", "--no-pager", "-q"], capture_output=True, text=True, timeout=20).stdout
    running, last = service["ActiveState"] == "activating", trim_log(log.splitlines())
    if last and last["state"] == "running" and not running:
        last["state"] = "failed"   # the computer went off in the middle
    return {"timer": t["ActiveState"] == "active", "next": after / 1e6 if 0 < after < 2 ** 63 else 0, "running": running, "last": last}


def trim_now():
    call(SYSTEMD, "/org/freedesktop/systemd1", SYSTEMD + ".Manager", "StartUnit", GLib.Variant("(ss)", ("fstrim.service", "replace")), ask=True)


# ---- hints
def hints(found, trimmed=None):
    """What is worth knowing: [(tone, title, text)]"""
    out = []
    for d in found:
        word, tone, why = verdict(d)
        if tone in ("bad", "warn"):
            out.append((tone, f"{d['name']}: {word.lower()}", why))
        a = d["link"]
        if a["slot"] and a["drive"] > a["slot"]:
            words = f"It supports PCIe {a['drive']}.0, its connection only PCIe {a['slot']}.0. That limits its top speed. First look in the BIOS whether the link speed of its slot is set to Gen {a['slot']}; Auto or Gen {a['drive']} is right."
            other = next((o for o in found if o is not d and o["link"]["slot"] >= a["drive"] and o["link"]["drive"] <= a["slot"]), None)
            if other:
                words += f" If the slot itself is the limit, swapping with the {other['name']} helps, which sits on PCIe {other['link']['slot']}.0 and cannot use it."
            out.append(("warn", f"The {d['name']} is held back", words))
        if a["lanes"] < a["lanes_max"]:
            out.append(("warn", f"The {d['name']} uses {a['lanes']} of {a['lanes_max']} lanes", "Another slot may be faster."))
        for m in d["mounts"]:
            if m["size"] > 4e9 and m["free"] / m["size"] < .15:
                out.append(("warn", f"{m['at']} is getting full", f"{size(m['free'])} left on the {d['name']}. SSDs stay fast with some free space."))
    if trimmed:
        last = trimmed["last"]
        if not trimmed["timer"]:
            out.append(("warn", "Weekly TRIM is off", "Turn it on with: systemctl enable --now fstrim.timer"))
        if last and last["state"] == "failed" and not trimmed["running"]:
            out.append(("warn", "The last TRIM did not finish", "It was interrupted. Run it once on the Care page."))
    return out


# ---- words
def size(n):
    for unit_, step in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6)):
        if n >= step:
            v = n / step
            return f"{v:.0f} {unit_}" if v >= 100 or unit_ == "MB" else f"{v:.1f} {unit_}"
    return f"{n / 1e3:.0f} KB"


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")   # not strftime, it would follow the language of the system


def when(t, now=None):
    now = now or time.time()
    a, b = time.localtime(t), time.localtime(now)
    days = round((time.mktime((b.tm_year, b.tm_mon, b.tm_mday, 12, 0, 0, 0, 0, -1)) - time.mktime((a.tm_year, a.tm_mon, a.tm_mday, 12, 0, 0, 0, 0, -1))) / 86400)
    day = {0: "Today", 1: "Yesterday", -1: "Tomorrow"}.get(days) or f"{a.tm_mday} {MONTHS[a.tm_mon - 1]}" + (f" {a.tm_year}" if a.tm_year != b.tm_year else "")
    return f"{day}, {time.strftime('%H:%M', a)}"
