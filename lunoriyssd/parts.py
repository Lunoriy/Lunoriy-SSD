"""Small building blocks, the same ones the sibling apps use."""
import math

import cairo  # noqa: F401  needed for append_cairo
from gi.repository import Graphene, Gtk, Pango

from .motion import spring

V, H = Gtk.Orientation.VERTICAL, Gtk.Orientation.HORIZONTAL
START, CENTER, FAR, FILL = Gtk.Align.START, Gtk.Align.CENTER, Gtk.Align.END, Gtk.Align.FILL
TONES = {"good": (.56, .90, .68), "warn": (1, .83, .54), "bad": (1, .64, .60), "": (1, 1, 1)}


def box(way, *kids, gap=0, css=(), **kw):
    b = Gtk.Box(orientation=way, spacing=gap, css_classes=list(css), **kw)
    for k in kids:
        if k:
            b.append(k)
    return b


def text(s="", *css, lines=1, **kw):
    return Gtk.Label(label=s, css_classes=[c for c in css if c], **({"xalign": 0, "ellipsize": Pango.EllipsizeMode.END if lines else Pango.EllipsizeMode.NONE, "lines": lines or -1, "wrap": lines != 1, "wrap_mode": Pango.WrapMode.WORD_CHAR} | kw))


def button(label, css, act, tip=None, **kw):
    b = Gtk.Button(child=Gtk.Label(label=label), css_classes=css.split(), **({"valign": CENTER} | kw))
    if tip:
        b.set_tooltip_text(tip)
    b.connect("clicked", lambda _b: act())
    return b


def clear(b):
    while k := b.get_first_child():
        b.remove(k)


def rows(*items, css=("glass", "rows")):
    """Lines of name and value in one card."""
    b = box(V, css=css)
    for name, value, *more in items:
        words = box(V, text(name), text(more[0], "dim", "small", lines=0) if more and more[0] else None, gap=1, hexpand=True, valign=CENTER)
        b.append(box(H, words, value if isinstance(value, Gtk.Widget) else text(value, "num", "name", selectable=True, xalign=1), gap=20, css=["fact"]))
    return b


class Drawn(Gtk.Widget):
    """Draws itself in once with a spring."""
    __gtype_name__ = "SsdDrawn"
    still = False   # True while a page is only refreshed: then everything is simply there

    def __init__(self, w, h, **kw):
        super().__init__(**kw)
        self.w, self.h, self.p, self.begun = w, h, int(Drawn.still), Drawn.still
        self.connect("map", lambda _w: self.begin())

    def begin(self):
        if not self.begun:
            self.begun = True
            spring(self, self.step, damping=.9, stiffness=70)

    def step(self, v):
        self.p = v
        self.queue_draw()

    def do_measure(self, way, _s):
        n = self.w if way == H else self.h
        return n, n, -1, -1

    def do_snapshot(self, s):
        w, h = self.get_width(), self.get_height()
        self.draw(s.append_cairo(Graphene.Rect().init(0, 0, w, h)), w, h)


class Ring(Drawn):
    __gtype_name__ = "SsdRing"

    def __init__(self, part, size=104, tone="", **kw):
        super().__init__(size, size, **kw)
        self.part, self.tone = part, TONES[tone]

    def draw(self, c, w, h):
        c.set_line_width(9)
        c.set_line_cap(1)
        c.set_source_rgba(1, 1, 1, .14)
        c.arc(w / 2, h / 2, w / 2 - 6, 0, 7)
        c.stroke()
        if self.part > 0:
            c.set_source_rgba(*self.tone, .95)
            c.arc(w / 2, h / 2, w / 2 - 6, -math.pi / 2, -math.pi / 2 + max(.02, min(1, self.part * self.p)) * 2 * math.pi)
            c.stroke()


class Bar(Drawn):
    """A slim line that glides to its new value."""
    __gtype_name__ = "SsdBar"

    def __init__(self, part=0, tone="", **kw):
        super().__init__(40, 6, **({"hexpand": True, "valign": CENTER} | kw))
        self.part, self.a, self.tone, self.anim = part, 0, TONES[tone], None

    def set(self, part):
        if part == self.part:
            return
        if self.anim:
            self.anim.pause()
        self.a, self.part, self.p, self.begun = self.a + (self.part - self.a) * self.p, part, 0, True
        self.anim = spring(self, self.step, stiffness=160)

    def draw(self, c, w, h):
        r = h / 2
        for part, light in ((1, .14), (self.a + (self.part - self.a) * self.p, .92)):
            if part <= 0:
                continue
            long = max(h, w * min(1, part))
            c.new_sub_path()
            c.arc(r, r, r, math.pi / 2, math.pi * 1.5)
            c.arc(long - r, r, r, -math.pi / 2, math.pi / 2)
            c.close_path()
            c.set_source_rgba(*(self.tone if light > .5 else (1, 1, 1)), light)
            c.fill()


class Trace(Gtk.Widget):
    """The temperature of the last minutes."""
    __gtype_name__ = "SsdTrace"

    def __init__(self, values, room, h=44):
        super().__init__(hexpand=True)
        self.values, self.room, self.h = values, room, h

    def do_measure(self, way, _s):
        n = 60 if way == H else self.h
        return n, n, -1, -1

    def do_snapshot(self, s):
        v, w, h = list(self.values), self.get_width(), self.get_height()
        if len(v) < 2:
            v = v * 2
        if not v:
            return
        low, high = min(v), max(v)
        mid = (low + high) / 2
        low, high = min(low, mid - 5), max(high, mid + 5)   # one degree more or less is not a mountain
        c = s.append_cairo(Graphene.Rect().init(0, 0, w, h))
        step = (w - 8) / max(self.room - 1, len(v) - 1)
        pts = [(w - 4 - (len(v) - 1 - i) * step, 4 + (h - 8) * (1 - (t - low) / (high - low))) for i, t in enumerate(v)]
        if pts[0][0] > 0:   # nothing known from before: a level line
            pts.insert(0, (0, pts[0][1]))
        c.move_to(*pts[0])
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            c.curve_to((x0 + x1) / 2, y0, (x0 + x1) / 2, y1, x1, y1)
        c.set_line_width(2)
        c.set_line_cap(1)
        c.set_source_rgba(1, 1, 1, .85)
        c.stroke_preserve()
        c.line_to(pts[-1][0], h)
        c.line_to(pts[0][0], h)
        c.close_path()
        c.set_source_rgba(1, 1, 1, .08)
        c.fill()
        c.arc(*pts[-1], 3.5, 0, 7)
        c.set_source_rgba(1, 1, 1, 1)
        c.fill()
