"""Runs the measuring program and keeps the results."""
import json
import os
import subprocess
import threading
import time
from pathlib import Path

from .drives import DATA

BENCH = Path(__file__).with_name("bench")
TESTS = (("seq-read", "Sequential read"), ("seq-write", "Sequential write"), ("rand-read", "Random read"), ("rand-write", "Random write"))


def folder(d):
    """A place on this drive where we may write; the home folder first."""
    home = str(Path.home())
    for m in sorted(d["mounts"], key=lambda m: -m["free"]):
        tries = [home] if os.path.exists(home) and os.path.ismount(m["at"]) and os.stat(home).st_dev == os.stat(m["at"]).st_dev else []
        for p in (*tries, m["at"]):
            if os.access(p, os.W_OK | os.X_OK) and m["free"] > 3.3e9:
                return p
    return None


class Run:
    """tell(kind, test, bytes per second) comes from a thread; kind is live, done, end or error (then test is the reason)."""

    def __init__(self, place, tell, program=BENCH):
        self.stopped = False
        self.p = subprocess.Popen([str(program), place], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        threading.Thread(target=self.follow, args=(tell,), daemon=True).start()

    def follow(self, tell):
        for line in self.p.stdout:
            kind, test, value = line.split()
            tell(kind, test, float(value))
        words = self.p.stderr.read().strip()
        self.p.stdout.close()
        self.p.stderr.close()
        if self.p.wait() == 0:
            tell("end", "", 0)
        else:
            tell("error", "" if self.stopped else words.splitlines()[-1].removeprefix("bench: ") if words else "The measurement stopped", 0)

    def stop(self):
        self.stopped = True
        self.p.terminate()


class History:
    def __init__(self, path=DATA / "speed.json"):
        self.path = path
        try:
            self.all = json.loads(path.read_text())
        except (OSError, ValueError):
            self.all = {}

    def of(self, d):
        """Newest first."""
        return self.all.get(d["serial"], [])

    def add(self, d, results):
        self.all[d["serial"]] = ([{"at": time.time()} | results] + self.of(d))[:30]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = self.path.with_suffix(".new")
        new.write_text(json.dumps(self.all))
        new.replace(self.path)
