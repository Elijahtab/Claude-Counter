"""
Native Cocoa floating HUD pinned to the top-right of the active screen.
Terminal-styled, compact: monospace SF Mono on near-black, two rows of
ASCII-block progress bars with utilization % and reset countdown.

Borderless, always-on-top, draggable. Drag the edges to resize width and
height independently (new size persists to config.json). Right-click for
menu, Cmd-Q to quit.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import objc
from AppKit import (
    NSApp,
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSBackingStoreBuffered,
    NSBezierPath,
    NSColor,
    NSCursor,
    NSEvent,
    NSEventTypeKeyDown,
    NSEventModifierFlagCommand,
    NSFont,
    NSFontAttributeName,
    NSForegroundColorAttributeName,
    NSMenu,
    NSMenuItem,
    NSScreen,
    NSStatusBar,
    NSString,
    NSTimer,
    NSTrackingArea,
    NSTrackingActiveAlways,
    NSTrackingInVisibleRect,
    NSTrackingMouseEnteredAndExited,
    NSTrackingMouseMoved,
    NSVariableStatusItemLength,
    NSView,
    NSWindow,
    NSWindowStyleMaskBorderless,
    NSStatusWindowLevel,
)
from Foundation import NSMakeRect, NSMakePoint, NSObject

from oauth_usage import UsageFetchError, fetch_usage, format_countdown

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"

# Terminal palette — gray on black
COL_BG       = (0.04, 0.04, 0.04, 0.94)
COL_BORDER   = (0.20, 0.20, 0.20, 1.00)
COL_LABEL    = (0.78, 0.78, 0.78, 1.00)
COL_FG       = (0.85, 0.85, 0.85, 1.00)
COL_DIM      = (0.58, 0.58, 0.58, 1.00)
COL_TRACK    = (0.18, 0.18, 0.18, 1.00)
COL_BAR      = (0.72, 0.72, 0.72, 1.00)

BAR_FILL  = "▓"
BAR_EMPTY = "░"

# Layout budget (in monospace chars / px) used to size the bar dynamically
# so the window can be dragged narrower without truncating the row.
LEFT_PAD        = 10.0
RIGHT_PAD       = 10.0
LABEL_CHARS     = 3   # "5h" + gutter
PCT_CHARS       = 5   # "100%" + gutter
COUNTDOWN_CHARS = 6   # worst case "23h59m"
GAP_CHARS       = 1   # bar→pct gutter
MIN_BAR_CHARS   = 3
MAX_BAR_CHARS   = 14

# Edge-resize hit zone, in points from the window edge.
EDGE_MARGIN = 6.0
MIN_WIN_W   = 140.0
MIN_WIN_H   = 36.0


def _color(rgba):
    return NSColor.colorWithRed_green_blue_alpha_(*rgba)


def _bar_color(_util_pct: float):
    return _color(COL_BAR)


class HudView(NSView):
    def initWithFrame_(self, frame):
        self = objc.super(HudView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._snap = None
        self._error = None
        # SF Mono looks crisper than Menlo for HUDs; fall back if missing.
        self._font = NSFont.fontWithName_size_("SFMono-Regular", 11.0) \
            or NSFont.fontWithName_size_("Menlo", 11.0) \
            or NSFont.systemFontOfSize_(11.0)
        # All glyphs in a monospace font share advance width.
        sample = NSString.stringWithString_("M")
        self._char_w = sample.sizeWithAttributes_({NSFontAttributeName: self._font}).width
        self._line_h = self._font.ascender() - self._font.descender() + self._font.leading()
        # Resize-drag state. _resize_edges is None when not resizing, else
        # a (left, right, top, bottom) tuple of booleans for the active edges.
        self._resize_edges = None
        self._drag_start_mouse = None
        self._drag_start_frame = None
        return self

    def isFlipped(self):
        return True

    def acceptsFirstMouse_(self, _event):
        return True

    def setSnapshot_(self, snap):
        self._snap = snap
        self._error = None
        self.setNeedsDisplay_(True)

    def setError_(self, msg):
        self._error = msg
        self.setNeedsDisplay_(True)

    @objc.python_method
    def _draw(self, text, x, y, color):
        attrs = {NSFontAttributeName: self._font, NSForegroundColorAttributeName: color}
        NSString.stringWithString_(text).drawAtPoint_withAttributes_(NSMakePoint(x, y), attrs)

    @objc.python_method
    def _bar_chars(self, width: float) -> int:
        avail = (width - LEFT_PAD - RIGHT_PAD) / self._char_w
        bar = int(avail - LABEL_CHARS - GAP_CHARS - PCT_CHARS - COUNTDOWN_CHARS)
        return max(MIN_BAR_CHARS, min(MAX_BAR_CHARS, bar))

    @objc.python_method
    def _draw_row(self, label: str, util: float, countdown: str, top: float, bar_chars: int):
        cw = self._char_w
        x = LEFT_PAD
        self._draw(f"{label:<2}", x, top, _color(COL_LABEL))
        x += cw * LABEL_CHARS

        filled = max(0, min(bar_chars, round(util / 100.0 * bar_chars)))
        empty = bar_chars - filled
        if filled:
            self._draw(BAR_FILL * filled, x, top, _bar_color(util))
        if empty:
            self._draw(BAR_EMPTY * empty, x + cw * filled, top, _color(COL_TRACK))
        x += cw * (bar_chars + GAP_CHARS)

        self._draw(f"{util:3.0f}%", x, top, _color(COL_FG))
        x += cw * PCT_CHARS

        if countdown:
            self._draw(countdown, x, top, _color(COL_DIM))

    def drawRect_(self, _rect):
        bounds = self.bounds()
        outline = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(bounds, 6, 6)
        _color(COL_BG).set()
        outline.fill()
        _color(COL_BORDER).set()
        outline.setLineWidth_(1.0)
        outline.stroke()

        if self._error is not None:
            self._draw("⚠ counter error", 10, 8, _color((0.97, 0.44, 0.44, 1.0)))
            msg = self._error.replace("\n", " ")
            max_chars = max(10, int((bounds.size.width - 20) / self._char_w))
            if len(msg) > max_chars:
                msg = msg[: max_chars - 1] + "…"
            self._draw(msg, 10, 8 + self._line_h, _color(COL_DIM))
            return

        if self._snap is None:
            self._draw("loading…", 10, 8, _color(COL_DIM))
            return

        snap = self._snap
        bar_chars = self._bar_chars(bounds.size.width)
        rows = [
            ("5h", snap.five_hour),
            ("wk", snap.seven_day),
        ]
        if snap.seven_day_fable is not None:
            rows.append(("fb", snap.seven_day_fable))
        # Vertically center the rows so increased height adds padding,
        # not awkward top-anchored whitespace.
        row_gap = 4.0
        content_h = len(rows) * self._line_h + (len(rows) - 1) * row_gap
        top = max(4.0, (bounds.size.height - content_h) / 2.0)
        for label, win in rows:
            self._draw_row(label, win.utilization,
                           format_countdown(win.resets_at), top, bar_chars)
            top += self._line_h + row_gap

    def updateTrackingAreas(self):
        for area in list(self.trackingAreas()):
            self.removeTrackingArea_(area)
        opts = (NSTrackingMouseEnteredAndExited
                | NSTrackingMouseMoved
                | NSTrackingActiveAlways
                | NSTrackingInVisibleRect)
        area = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), opts, self, None
        )
        self.addTrackingArea_(area)

    @objc.python_method
    def _edges_at(self, point):
        b = self.bounds()
        # isFlipped: y=0 is top of view.
        left   = point.x <= EDGE_MARGIN
        right  = point.x >= b.size.width - EDGE_MARGIN
        top    = point.y <= EDGE_MARGIN
        bottom = point.y >= b.size.height - EDGE_MARGIN
        return left, right, top, bottom

    @objc.python_method
    def _cursor_for(self, edges):
        left, right, top, bottom = edges
        horiz = left or right
        vert = top or bottom
        if horiz and vert:
            # AppKit has no public diagonal cursor; crosshair signals "drag here".
            return NSCursor.crosshairCursor()
        if horiz:
            return NSCursor.resizeLeftRightCursor()
        if vert:
            return NSCursor.resizeUpDownCursor()
        return None

    def mouseMoved_(self, event):
        if self._resize_edges is not None:
            return
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        cursor = self._cursor_for(self._edges_at(point))
        (cursor or NSCursor.arrowCursor()).set()

    def mouseExited_(self, _event):
        if self._resize_edges is None:
            NSCursor.arrowCursor().set()

    def mouseDown_(self, event):
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        edges = self._edges_at(point)
        if any(edges):
            self._resize_edges = edges
            self._drag_start_frame = self.window().frame()
            self._drag_start_mouse = NSEvent.mouseLocation()
        else:
            # Click on the body — let the window drag normally.
            self._resize_edges = None
            self.window().performWindowDragWithEvent_(event)

    def mouseDragged_(self, event):
        if self._resize_edges is None:
            return
        left, right, top, bottom = self._resize_edges
        now = NSEvent.mouseLocation()
        dx = now.x - self._drag_start_mouse.x
        dy = now.y - self._drag_start_mouse.y
        start = self._drag_start_frame
        new_x, new_y = start.origin.x, start.origin.y
        new_w, new_h = start.size.width, start.size.height

        if right:
            new_w = max(MIN_WIN_W, start.size.width + dx)
        elif left:
            new_w = max(MIN_WIN_W, start.size.width - dx)
            new_x = start.origin.x + (start.size.width - new_w)

        # Screen coords: y grows upward, so top edge of window = origin.y + height.
        if top:
            # Drag top edge: anchor the bottom; height tracks mouse y.
            new_h = max(MIN_WIN_H, start.size.height + dy)
        elif bottom:
            # Drag bottom edge: anchor the top; origin.y moves with mouse.
            new_h = max(MIN_WIN_H, start.size.height - dy)
            new_y = start.origin.y + (start.size.height - new_h)

        self.window().setFrame_display_(NSMakeRect(new_x, new_y, new_w, new_h), True)

    def mouseUp_(self, _event):
        if self._resize_edges is not None:
            self._resize_edges = None
            self._persist_size()
            NSCursor.arrowCursor().set()

    @objc.python_method
    def _persist_size(self):
        try:
            frame = self.window().frame()
            with CONFIG_PATH.open() as f:
                cfg = json.load(f)
            cfg["window_width"] = int(round(frame.size.width))
            cfg["window_height"] = int(round(frame.size.height))
            with CONFIG_PATH.open("w") as f:
                json.dump(cfg, f, indent=2)
                f.write("\n")
        except Exception as e:
            print(f"could not persist window size: {e}", file=sys.stderr)

    def rightMouseDown_(self, event):
        menu = NSMenu.alloc().init()
        item_refresh = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Refresh now", b"refreshNow:", "")
        item_refresh.setTarget_(self)
        menu.addItem_(item_refresh)
        menu.addItem_(NSMenuItem.separatorItem())
        item_quit = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Quit", b"terminate:", "q")
        item_quit.setTarget_(NSApp)
        menu.addItem_(item_quit)
        NSMenu.popUpContextMenu_withEvent_forView_(menu, event, self)

    def refreshNow_(self, _sender):
        try:
            self.setSnapshot_(fetch_usage())
        except UsageFetchError as e:
            print(f"refresh error: {e}", file=sys.stderr)
            self.setError_(str(e))
        except Exception as e:
            print(f"unexpected error: {e}", file=sys.stderr)
            self.setError_(f"unexpected: {e}")


class AppDelegate(NSObject):
    def initWithConfig_(self, cfg):
        self = objc.super(AppDelegate, self).init()
        if self is None:
            return None
        self._cfg = cfg
        return self

    def applicationDidFinishLaunching_(self, _notification):
        cfg = self._cfg
        w = float(cfg["window_width"])
        h = float(cfg["window_height"])
        margin = float(cfg["edge_margin_px"])

        screen = NSScreen.mainScreen().visibleFrame()
        x = screen.origin.x + screen.size.width - w - margin
        y = screen.origin.y + screen.size.height - h - margin

        win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(x, y, w, h),
            NSWindowStyleMaskBorderless,
            NSBackingStoreBuffered,
            False,
        )
        win.setOpaque_(False)
        win.setBackgroundColor_(NSColor.clearColor())
        win.setHasShadow_(True)
        win.setLevel_(NSStatusWindowLevel)
        # Manual drag in HudView so edge clicks can claim resize first.
        win.setMovableByWindowBackground_(False)
        win.setAcceptsMouseMovedEvents_(True)
        try:
            win.setCollectionBehavior_(1 << 0 | 1 << 8)
        except Exception:
            pass

        view = HudView.alloc().initWithFrame_(NSMakeRect(0, 0, w, h))
        win.setContentView_(view)
        view.refreshNow_(None)
        win.makeKeyAndOrderFront_(None)

        interval = float(cfg.get("refresh_seconds", 30))
        self._timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            interval, view, b"refreshNow:", None, True
        )

        def handler(event):
            if event.type() == NSEventTypeKeyDown and (event.modifierFlags() & NSEventModifierFlagCommand):
                if event.charactersIgnoringModifiers() == "q":
                    NSApp.terminate_(None)
                    return None
            return event
        self._key_monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            1 << NSEventTypeKeyDown, handler
        )

        # Menu-bar status item — gives a permanently visible Quit affordance
        # since the HUD itself is borderless and accessory-mode hides the Dock
        # icon. Retained on self so AppKit doesn't release it.
        self._status_item = NSStatusBar.systemStatusBar().statusItemWithLength_(
            NSVariableStatusItemLength
        )
        button = self._status_item.button()
        if button is not None:
            button.setTitle_("◧")
            button.setToolTip_("Claude Counter")
        status_menu = NSMenu.alloc().init()
        sm_refresh = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Refresh now", b"refreshNow:", ""
        )
        sm_refresh.setTarget_(view)
        status_menu.addItem_(sm_refresh)
        status_menu.addItem_(NSMenuItem.separatorItem())
        sm_quit = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Quit Claude Counter", b"terminate:", "q"
        )
        sm_quit.setTarget_(NSApp)
        status_menu.addItem_(sm_quit)
        self._status_item.setMenu_(status_menu)

        self._win = win
        self._view = view


def main():
    with CONFIG_PATH.open() as f:
        cfg = json.load(f)
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    delegate = AppDelegate.alloc().initWithConfig_(cfg)
    app.setDelegate_(delegate)
    app.run()


if __name__ == "__main__":
    main()
