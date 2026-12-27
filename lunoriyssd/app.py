"""Lunoriy SSD: the window and its pages."""
import json
import sys
import threading
import time
from collections import deque
from pathlib import Path

import gi

for _n, _v in (("Gtk", "4.0"), ("Adw", "1"), ("Gdk", "4.0"), ("Gsk", "4.0")):
    gi.require_version(_n, _v)
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import drives, speed  # noqa: E402
from .drives import size, when  # noqa: E402
from .motion import Segmented, Stage, glide  # noqa: E402
from .parts import CENTER, FAR, FILL, START, Bar, Drawn, H, Ring, Trace, V, box, button, clear, rows, text  # noqa: E402

ID = "io.github.lunoriy.SSD"
PAGES = (("overview", "Overview"), ("speed", "Speed"), ("care", "Care"), ("details", "Details"))
NAMES = [p[0] for p in PAGES]
BEAT, ROOM = 3, 100   # seconds between two looks at the temperature, how many are kept
FIRMWARE = "https://semiconductor.samsung.com/consumer-storage/support/tools/"


def degrees(t):
    return f"{t:.0f} °C" if t is not None else "–"


def rate(test, v):
    """Large number and unit: random access counts operations of 4 KB."""
    return (f"{v / 4096 / 1000:,.0f}K", "IOPS") if test.startswith("rand") else (f"{v / 1e6:,.0f}", "MB/s")


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=ID)
        self.window = self.run_ = self.trimmed = self.last = None
        self.page, self.live, self.stamp, self.loading, self.testing, self.asked, self.measured, self.drawn = "overview", {}, 0, False, None, None, None, False
        self.conf = drives.DATA / "settings.json"
        try:
            self.settings = json.loads(self.conf.read_text())
        except (OSError, ValueError):
            self.settings = {}

    def do_activate(self):
        if self.window:
            return self.window.present()
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
        self.history = speed.History()
        self.drives = drives.find()
        self.heat = {d["id"]: deque(maxlen=ROOM) for d in self.drives}
        self.chosen = next((d["id"] for d in self.drives if d["serial"] == self.settings.get("drive")), self.drives[0]["id"] if self.drives else None)   # the serial number stays, nvme0 and nvme1 may swap names
        self.build()
        self.feel()
        self.go("overview")
        self.window.present()
        self.load()
        GLib.timeout_add_seconds(BEAT, self.beat)

    drive = property(lambda s: next((d for d in s.drives if d["id"] == s.chosen), None))

    # ---- window
    def build(self):
        self.tabs = Segmented(PAGES, self.go, "overview")
        self.which = Segmented([(d["id"], d["name"]) for d in self.drives], self.choose, self.chosen)
        self.which.set_visible(False)
        top = Gtk.CenterBox(css_classes=["headbar"], start_widget=self.tabs, end_widget=box(H, self.which, Gtk.WindowControls(side=Gtk.PackType.END, valign=CENTER), gap=10))
        self.stack = Stage()
        self.toasts = Adw.ToastOverlay(child=box(V, Gtk.WindowHandle(child=top), self.stack))
        w, h = self.settings.get("size", [1000, 760])
        self.window = Adw.ApplicationWindow(application=self, title="Lunoriy SSD", default_width=w, default_height=h, content=self.toasts, width_request=720, height_request=480)
        self.window.add_css_class("ssd")
        source = Gio.SettingsSchemaSource.get_default()
        shell = source and source.lookup("org.gnome.shell", True)
        if not (shell and any(x.startswith(("glas@", "liquid-glass@")) for x in Gio.Settings.new("org.gnome.shell").get_strv("enabled-extensions"))):
            self.window.add_css_class("solid")   # nothing blurs behind the window
        self.window.connect("close-request", self.closing)
        self.window.connect("notify::is-active", lambda w, _p: w.is_active() and time.time() - self.stamp > 60 and self.load())
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key)
        self.window.add_controller(keys)

    def closing(self, _w):
        if self.run_:
            self.run_.stop()
        if not self.window.is_maximized() and not self.window.is_fullscreen():
            self.settings["size"] = [self.window.get_width(), self.window.get_height()]
        self.settings["drive"] = self.drive["serial"] if self.drive else None
        try:
            self.conf.parent.mkdir(parents=True, exist_ok=True)
            self.conf.write_text(json.dumps(self.settings))
        except OSError as e:
            print("lunoriy-ssd: settings", e)
        return False

    def key(self, _c, key, _code, state):
        name = Gdk.keyval_name(key)
        if state & Gdk.ModifierType.CONTROL_MASK:
            if name in ("q", "w"):
                self.window.close()
            elif name == "r":
                self.load()
            elif name in "1234":
                self.go(NAMES[int(name) - 1])
            else:
                return False
            return True
        return False

    def toast(self, words):
        if self.last:
            self.last.dismiss()
        self.last = Adw.Toast(title=GLib.markup_escape_text(words), timeout=4)
        self.toasts.add_toast(self.last)

    def go(self, page):
        way = "none" if not self.stack.page else "right" if NAMES.index(page) > NAMES.index(self.page) else "left"
        if self.stack.page and page == self.page:
            return
        self.page = page
        self.tabs.pick(page)
        self.which.set_visible(page != "overview" and len(self.drives) > 1)
        self.show(way)

    def choose(self, id):
        if id == self.chosen:
            return
        ids = [d["id"] for d in self.drives]
        way = "right" if ids.index(id) > ids.index(self.chosen) else "left"
        self.chosen = id
        self.which.pick(id)
        self.show(way)

    def show(self, way="none"):
        """Builds the page anew. In place it keeps where you had scrolled to."""
        at = self.stack.page.get_vadjustment().get_value() if way == "none" and self.stack.page else 0
        self.live = {}
        known = bool(self.drives and self.drives[0]["smart"])
        Drawn.still, self.drawn = way == "none" and known and self.drawn, known
        inner = box(V, css=["page"], gap=14)
        if not self.drives:
            inner.append(text("No Samsung NVMe drive found", "big"))
        else:
            for w in getattr(self, "page_" + self.page)():
                if w:
                    inner.append(w)
        Drawn.still = False
        view = glide(Gtk.ScrolledWindow(child=Adw.Clamp(child=inner, maximum_size=1160), hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.stack.show(view, way)
        if at:
            a = view.get_vadjustment()
            once = a.connect("changed", lambda *_: a.get_upper() > a.get_page_size() and (a.disconnect(once), a.set_value(at)))

    # ---- data
    def work(self, job, done):
        """job() in a thread, then done(result, error) here."""
        def run():
            try:
                got = job(), None
            except Exception as e:  # noqa: BLE001  shown to the person
                got = None, e
            GLib.idle_add(lambda: done(*got) and False)
        threading.Thread(target=run, daemon=True).start()

    def load(self):
        if self.loading:
            return
        self.loading, self.stamp = True, time.time()

        def job():
            found, trimmed = drives.find(), None
            for part in ("smart", "trim"):
                try:
                    if part == "smart":
                        drives.smart(found)
                    else:
                        trimmed = drives.trim()
                except Exception as e:  # noqa: BLE001  the rest of the app works without it
                    print("lunoriy-ssd:", part, e)
            return found, trimmed

        def done(got, e):
            self.loading = False
            if e:
                return self.toast(str(e))
            same = [d["id"] for d in got[0]] == [d["id"] for d in self.drives]
            if same:
                self.drives, self.trimmed = got
                self.follow_test()
                if not self.run_ and not self.stack.pending and not self.stack.anim:
                    self.show()
                elif not self.run_:
                    GLib.timeout_add(700, lambda: self.run_ or self.show())
        self.work(job, done)

    def feel(self):
        for d in self.drives:
            t = drives.temperature(d)
            if t is not None:
                self.heat[d["id"]].append(t)

    def beat(self):
        """Only while someone may be looking: a sleeping drive should stay asleep."""
        if not self.window or not self.window.get_mapped() or self.window.is_suspended():
            return True
        self.feel()
        for id, (label, trace) in self.live.items():
            if self.heat[id]:
                label.set_label(degrees(self.heat[id][-1]))
                trace.queue_draw()
        if (self.trimmed and self.trimmed["running"]) or self.testing:
            self.load()
        elif time.time() - self.stamp > 120 and self.window.is_active():
            self.load()
        return True

    # ---- overview
    def page_overview(self):
        yield text("Your drives", "big")
        yield box(H, *[self.card(d) for d in self.drives], gap=14, homogeneous=True)
        notes = drives.hints(self.drives, self.trimmed) if self.drives[0]["smart"] or self.trimmed else []
        if notes:
            yield text("Worth knowing", "section")
            yield box(V, *[box(H, box(H, css=["spot", tone], valign=START), box(V, text(title, "name"), text(words, "dim", lines=0), gap=2, hexpand=True), gap=13, css=["fact"]) for tone, title, words in notes], css=["glass", "rows"])

    def card(self, d):
        word, tone, why = drives.verdict(d) if d["smart"] or not self.loading and self.stamp else ("Reading …", "", "")
        left = drives.life(d)
        ring = Gtk.Overlay(child=Ring((left or 0) / 100, tone=tone), valign=CENTER, halign=START)
        ring.add_overlay(box(V, text(f"{left}%" if left is not None else "–", "figure", "num", xalign=.5), text("health", "dim", "small", xalign=.5), valign=CENTER, halign=CENTER))
        t, trace = text(degrees(self.heat[d["id"]][-1] if self.heat[d["id"]] else None), "figure", "num"), Trace(self.heat[d["id"]], ROOM)
        self.live[d["id"]] = (t, trace)
        written = d["smart"]["total_data_written"] if d["smart"] else None
        room, used = sum(m["size"] for m in d["mounts"]), sum(m["used"] for m in d["mounts"])
        inner = box(V,
                    box(V, text(d["name"], "title"), text(f"{size(d['size'])} · PCIe {d['link']['now']}.0 x{d['link']['lanes']}", "dim", "small", "num"), gap=1),
                    box(H, ring, box(V, text(word, "state", tone), text(why, "dim", "small", lines=0), gap=3, valign=CENTER, hexpand=True), gap=18),
                    box(H, box(V, t, text("Temperature", "dim", "small"), gap=1), trace, gap=18),
                    self.line("Written", f"{size(written)} of {d['tbw']} TB" if written is not None and d["tbw"] else size(written) if written is not None else "–", written / d["tbw"] / 1e12 if written and d["tbw"] else 0),
                    self.line("Storage", f"{size(used)} of {size(room)}" if room else "Not mounted", used / room if room else 0), gap=18)
        b = Gtk.Button(child=inner, css_classes=["drive"], valign=FILL, hexpand=True, tooltip_text="Show all values")
        b.connect("clicked", lambda _b: self.open(d))
        return b

    def open(self, d):
        self.chosen = d["id"]
        self.which.pick(d["id"])
        self.go("details")

    def line(self, name, value, part, tone=""):
        return box(V, box(H, text(name, "dim", hexpand=True), text(value, "num", "name"), gap=12), Bar(part, tone), gap=7)

    # ---- speed
    def page_speed(self):
        d = self.drive
        past = self.history.of(d)
        here = self.run_ and self.measured is d["id"]
        now = self.results if here else past[0] if past else {}
        self.start = button("Stop" if here else "Measure", "go", self.measure)
        self.start.set_sensitive(here or not self.run_)
        yield box(H, box(V, text("Speed", "big"), text(f"Last measured: {when(past[0]['at'])}" if past and not here else d["model"], "dim", "num"), gap=2, hexpand=True), self.start)
        self.meters, tiles = {}, []
        for test, name in speed.TESTS:
            number, unit, bar, foot = text("–", "meter", "num"), text(rate(test, 0)[1], "dim"), Bar(), text("", "dim", "small", "num")
            self.meters[test] = (number, bar, foot)
            tiles.append(box(V, text(name, "dim"), box(H, number, unit, gap=7), bar, foot, gap=8, css=["glass", "panel"], hexpand=True))
            if test in now:
                self.meter(test, now[test])
        yield box(H, *tiles[:2], gap=14, homogeneous=True)
        yield box(H, *tiles[2:], gap=14, homogeneous=True)
        place = speed.folder(d)
        yield text("Takes about 20 seconds and writes up to 7 GB into a temporary file. Close games and downloads first." if place else "There is no folder on this drive with 3 GB of free space where you may write.", "dim", "small", lines=0)
        if len(past) > 1:
            yield text("Before", "section")
            yield rows(*[(when(p["at"]), " · ".join(" ".join(rate(t, p[t])) for t, _n in speed.TESTS if t in p)) for p in past[1:7]])

    def meter(self, test, v):
        d = self.drive
        number, bar, foot = self.meters[test]
        rated = {"seq-read": d["read"], "seq-write": d["write"]}.get(test, 0) * 1e6
        best = max([p.get(test, 0) for p in self.history.of(d)] + [v, 1])
        number.set_label(rate(test, v)[0])
        bar.set(v / (rated or best))
        foot.set_label(f"up to {d['read'] if test == 'seq-read' else d['write']:,} MB/s by Samsung" if rated else f"best so far {rate(test, best)[0]} IOPS")

    def measure(self):
        if self.run_:
            return self.run_.stop()
        d = self.drive
        place = speed.folder(d)
        if not place:
            return self.toast("No folder with enough free space on this drive")
        self.results, self.measured = {}, d["id"]

        def tell(kind, test, v):
            GLib.idle_add(lambda: self.told(d, kind, test, v) and False)
        try:
            self.run_ = speed.Run(place, tell)
        except OSError:
            return self.toast("The measuring program is missing, run install.sh again")
        self.show()

    def told(self, d, kind, test, v):
        if kind in ("live", "done"):
            if kind == "done":
                self.results[test] = v
            if self.page == "speed" and self.chosen == d["id"]:
                self.meter(test, v)
            return
        self.run_ = self.measured = None
        if kind == "end":
            self.history.add(d, self.results)
        else:
            self.toast(test or "Stopped")
        if self.page == "speed":
            self.show()

    # ---- care
    def page_care(self):
        d, t = self.drive, self.trimmed
        yield text("Care", "big")
        yield text("TRIM", "section")
        if t:
            last = t["last"]
            state = {"done": "Finished", "failed": "Interrupted", "running": "Running"}[last["state"]] if last else ""
            here = [m["at"] for m in d["mounts"]]
            freed = [f"{at} {size(n)}" for at, n in (last["parts"] if last else {}).items() if at in here]
            go = button("Running …" if t["running"] else "Run now", "chip", self.trim)
            go.set_sensitive(not t["running"])
            yield rows(("Free the unused blocks", go, "Tells all your drives which blocks are empty. That keeps writing fast."),
                       ("Last run", f"{when(last['at'])} · {state}" if last else "Not found", "On this drive: " + " · ".join(freed) if freed else None),
                       ("Every week", (when(t["next"]) if t["next"] else "On") if t["timer"] else "Off", None if t["timer"] else "Turn it on with: systemctl enable --now fstrim.timer"))
        else:
            yield rows(("TRIM", "Reading …" if self.loading else "Not available"))

        yield text("Self-test", "section")
        s = d["smart"]
        if not s:
            yield rows(("Self-test", "Reading …" if self.loading else "Not available"))
        elif not s["test"]:
            yield rows(("Not supported", "", f"The {d['name']} has no built-in self-test. Its health values are watched all the same."))
        elif s["test"] == "inprogress":
            left = s["test_left"]
            yield rows(("Test is running", button("Stop", "chip", lambda: self.test("abort")), f"{100 - left}% done, you can keep working" if left >= 0 else "You can keep working"))
        else:
            words = {"success": "Passed", "aborted": "Stopped", "ctrl_reset": "Stopped by a restart", "aborted_format": "Stopped", "aborted_sanitize": "Stopped", "ns_removed": "Stopped", "unknown_seg_fail": "Failed", "known_seg_fail": "Failed", "fatal_error": "Could not finish"}
            yield rows(("Short test", button("Start", "chip", lambda: self.test("short")), "About two minutes. Checks the electronics and samples of the memory."),
                       ("Long test", button("Start", "chip", lambda: self.test("extended")), "Checks the whole drive and may take an hour or more."),
                       ("Status", words.get(s["test"], s["test"]), "The last result the drive reports. It may also say passed if no test was ever run."))

        yield text("Room to breathe", "section")
        items = []
        for m in d["mounts"]:
            part = m["free"] / m["size"]
            tight = part < .15 and m["size"] > 4e9
            items.append(box(V, box(H, text(m["at"], hexpand=True), text(f"{size(m['free'])} free", "num", "name"), gap=12), Bar(m["used"] / m["size"], "warn" if tight else ""), text(f"{part * 100:.0f}% free of {size(m['size'])}", "dim", "small", "num"), gap=7, css=["fact"]))
        yield box(V, *items, css=["glass", "rows"]) if items else rows(("No mounted partition", ""))
        yield text("Free space works as reserve for the drive after TRIM, like over-provisioning in Samsung Magician. About 10 to 15% is a good amount.", "dim", "small", lines=0)

    def trim(self):
        def done(_got, e):
            self.toast(str(e) if e else "TRIM is running, this can take some minutes" if self.trimmed and self.trimmed["running"] else "TRIM started")
            self.load()
        self.work(drives.trim_now, done)

    def test(self, kind):
        d = self.drive

        def done(_got, e):
            if e:
                return self.toast(str(e))
            self.testing = d["id"] if kind != "abort" else None
            self.asked = time.time()
            self.toast("Self-test stopped" if kind == "abort" else "Self-test started")
            self.load()
        self.work(lambda: drives.self_test(d, kind), done)

    def follow_test(self):
        """Keeps asking while a test runs and tells when it is over."""
        busy = next((d for d in self.drives if d["smart"] and d["smart"]["test"] == "inprogress"), None)
        if busy:
            self.testing = busy["id"]
        elif self.testing and time.time() - (self.asked or 0) > 8:   # the drive needs a moment to begin
            d = next(d for d in self.drives if d["id"] == self.testing)
            self.testing = None
            self.toast(f"{d['name']}: self-test " + ("passed" if d["smart"] and d["smart"]["test"] == "success" else "ended, see Care"))

    # ---- details
    def page_details(self):
        d, s = self.drive, self.drive["smart"]
        yield box(V, text(d["model"], "big"), text(drives.verdict(d)[2] if s else "", "dim", visible=bool(s)), gap=2)
        yield text("Health", "section")
        if s:
            yield rows(("Life left", f"{drives.life(d)}%", "The drive's own estimate"),
                       ("Written", size(s["total_data_written"]) + (f" of {d['tbw']} TB" if d["tbw"] else ""), "Covered by the warranty" if d["tbw"] else None),
                       ("Read", size(s["total_data_read"])),
                       ("Reserve blocks", f"{s['avail_spare']}%", f"Critical below {s['spare_thresh']}%"),
                       ("Data errors", f"{s['media_errors']:,}"),
                       ("Error log entries", f"{s['num_err_log_entries']:,}", "Mostly commands the drive does not know, harmless on their own"),
                       ("Powered on", f"{s['hours']:,} h"),
                       ("Starts", f"{s['power_cycles']:,}"),
                       ("Power lost without warning", f"{s['unsafe_shutdowns']:,}", "Hard resets, crashes and power cuts"))
        else:
            yield rows(("Health data", "Reading …" if self.loading else "Not available", None if self.loading else "Needs the udisks2 service"))
        yield text("Temperature", "section")
        now = self.heat[d["id"]]
        t, trace = text(degrees(now[-1] if now else None), "figure", "num"), Trace(now, ROOM, 60)
        self.live[d["id"]] = (t, trace)
        yield box(H, box(V, t, text(f"slows down from {d['warm']:.0f} °C" if d["warm"] else "now", "dim", "small", "num"), gap=1, valign=CENTER), trace, gap=22, css=["glass", "panel"])
        a = d["link"]
        yield text("Drive", "section")
        site = Gtk.LinkButton(uri=FIRMWARE, child=Gtk.Label(label="Samsung downloads"), css_classes=["chip"], valign=CENTER)
        yield rows(("Firmware", d["firmware"]),
                   ("Newer firmware?", site, "Updates come as a bootable image from Samsung. Compare the version there."),
                   ("Connection", f"PCIe {a['now']}.0 x{a['lanes']}", f"Drive up to PCIe {a['drive']}.0" + (f", connection up to PCIe {a['slot']}.0" if a["slot"] else "")),
                   ("Capacity", size(d["size"])),
                   ("Serial number", d["serial"]),
                   *([("NVMe version", s["nvme"])] if s else []),
                   ("Device", f"/dev/{d['id']}"))


def main():
    GLib.set_prgname(ID)
    GLib.set_application_name("Lunoriy SSD")
    sys.exit(App().run(sys.argv))
