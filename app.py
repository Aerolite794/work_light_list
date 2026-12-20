"""Borderless, offline Windows task widget."""

import calendar
import ctypes
import logging
import os
import sqlite3
import sys
import tkinter as tk
from contextlib import contextmanager
from ctypes import wintypes
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from store import Store

try:
    import winsound
except ImportError:  # pragma: no cover - the widget only runs on Windows
    winsound = None

# Paper-craft palette: warm paper stock, printed ink, one dark-teal brand colour
# and two sharp sticker accents. Every surface is a flat fill with a drawn edge
# and a hard offset shadow -- there is no blur and no gradient anywhere, which
# is exactly what Tkinter can reproduce without pre-rendered images.
BG = "#F6F0E2"          # paper stock, the window background
CARD = "#FFFDF6"        # the white sheet a card is printed on
INK = "#2B2B2B"         # printed text
MUTED = "#7A6C55"       # secondary text on paper
GREEN = "#10564F"       # brand teal: title bar, primary actions, selected day
LIGHT = "#EFE6D2"       # recessed paper: inputs and inactive tabs
RED = "#C4452A"         # over-due accent
BORDER = "#D7C9AF"      # the edge drawn around every card and panel
RAIL = "#10564F"        # title strip
RAIL_TEXT = "#F6F0E2"
SHADOW = "#C2B49A"      # the hard shadow the whole window casts on the desk
CARD_SHADOW = "#E1D6C0" # the lighter hard shadow under a single card
ACCENT = "#E4572E"      # orange sticker: the active tab, and a due date today
ACCENT_TEXT = "#F6F0E2"
MARK = "#E3B505"        # yellow sticker, marks the "new" action
MARK_INK = "#3A2C05"    # the printed ink that goes on the yellow sticker
TINT = "#FFF4E2"        # warm sheet for a card that needs attention
FOOT_TEXT = "#E8DCC8"   # cream ink on the dark footer strip
CHIP = "#2D6A64"        # raised label chip on the footer
TAB_IDLE = "#5C5140"    # inactive tab label
ICON_FILE = "app.ico"
FONT = "Microsoft YaHei UI"
EDGE_W = 3              # the printed edge that runs all round the window
SHADOW_W = 8            # how far the window's own hard shadow is offset
WINDOW_RADIUS = 6       # the corner the style sheet rounds the paper sheet to
MIN_WIDTH, MIN_HEIGHT = 260 + SHADOW_W, 260 + SHADOW_W
DEFAULT_WIDTH, DEFAULT_HEIGHT = 340 + SHADOW_W, 470 + SHADOW_W
DPI_SCALE = 1.0
REPEAT_LABELS = {"none": "不重复", "daily": "每天", "weekly": "每周", "monthly": "每月",
                 "weekdays": "仅工作日"}


def label(parent, text, size=10, color=INK, bg=BG, bold=False, **kw):
    """Flat printed text: no relief, no border, no padding of its own.

    Tk's default label chrome (a 2px border plus a pixel of padding all round)
    adds 6px to every line, which is what pushed a list row 16px past the
    height the style sheet draws; the caller decides all spacing instead.
    """
    font = (FONT, size, "bold") if bold else (FONT, size)
    options = {"bd": 0, "highlightthickness": 0, "padx": 0, "pady": 0}
    options.update(kw)
    return tk.Label(parent, text=text, font=font, fg=color, bg=bg, **options)


def button(parent, text, command, bg=BG, fg=INK, **kw):
    options = {
        "bg": bg, "fg": fg, "activebackground": LIGHT, "activeforeground": INK,
        "relief": "flat", "bd": 0, "highlightthickness": 0, "cursor": "hand2",
        "font": (FONT, 9), "padx": 7, "pady": 3,
    }
    options.update(kw)
    return tk.Button(parent, text=text, command=command, **options)


def chip(parent, text, command, bg=CHIP, fg=FOOT_TEXT, hover="#0B4038",
         size=-11, **kw):
    """A printed control: flat text on a flat face, with hand-bound feedback.

    Tk's themed button adds an inset of its own on top of whatever padding it
    is given, so a button chip stood 26px tall against the 20px the style sheet
    draws, and a title-bar tool always came out a few pixels wider than the
    text plus its padding. A label carries the padding exactly; the hover tint
    a button gives for free is rebound here instead.
    """
    options = {"padx": 6, "pady": 2}
    options.update(kw)
    widget = label(parent, text, size, fg, bg, cursor="hand2", **options)
    widget.bind("<Button-1>", lambda event: command())
    widget.bind("<Enter>", lambda event: widget.configure(bg=hover))
    widget.bind("<Leave>", lambda event: widget.configure(bg=bg))
    return widget


class Sticker:
    """A tab or action sticker: printed text on a flat face inside a drawn edge.

    Tk's button never paints the highlight ring Windows reserves for it, and it
    pins its height to the font's line spacing, so a tab could neither carry the
    2px printed edge the style sheet draws nor settle on its 25px face. A label
    inside a frame reproduces both exactly. The hard shadow is placed behind the
    frame rather than reserved inside it, so a shadowed sticker is centred on
    the same baseline as the tabs next to it.
    """

    def __init__(self, parent, text, command, face, ink, edge, shadow=None,
                 padx=11, pady=4, font=None):
        self.face = face
        self.ink = ink
        self.edge = edge
        self.frame = tk.Frame(parent, bg=edge)
        self.rim = tk.Frame(self.frame, bg=face)
        self.rim.pack(fill="both", expand=True, padx=2, pady=2)
        self.label = tk.Label(self.rim, text=text, bg=face, fg=ink, bd=0,
                              highlightthickness=0, padx=padx, pady=pady,
                              cursor="hand2", font=font or (FONT, -12, "bold"))
        self.label.pack(fill="both", expand=True)
        self.label.bind("<Button-1>", lambda e: command())
        if shadow:
            self.shadow = tk.Frame(parent, bg=shadow)
            self.shadow.place(in_=self.frame, x=3, y=3, relwidth=1, relheight=1)

    def pack(self, **kw):
        self.frame.pack(**kw)
        if hasattr(self, "shadow"):
            self.frame.lift()
        return self

    def reconfigure(self, text=None, face=None, ink=None, edge=None):
        """Repaint the sticker: the active tab is the accent-filled one."""
        self.face = self.face if face is None else face
        self.edge = self.edge if edge is None else edge
        self.ink = self.ink if ink is None else ink
        self.frame.configure(bg=self.edge)
        self.rim.configure(bg=self.face)
        self.label.configure(bg=self.face, fg=self.ink)
        if text is not None:
            self.label.configure(text=text)


def resource_path(name):
    """A bundled data file, both when frozen into one file and when run from source."""
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) / name if base else Path(__file__).resolve().parent / name


def blend(color, ratio, base=BG):
    """Mix ``color`` into ``base``: CSS opacity, which Tk has no equivalent of."""
    pairs = [(int(color[i:i + 2], 16), int(base[i:i + 2], 16)) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(a * ratio + b * (1 - ratio)):02X}" for a, b in pairs)


def paper_card(parent, tint=None):
    """One paper-craft card: a drawn edge, a flat sheet and a hard offset shadow.

    Tk cannot blur, so the shadow is a solid frame showing three pixels to the
    right and below the drawn edge, and the edge itself comes first -- exactly
    the order the style sheet paints them in: ``border`` then ``box-shadow``
    outside it. Keeping the shadow on the outer frame is what puts the card's
    bottom edge at the 50px the style sheet draws instead of sinking it 3px in.
    """
    wrap = tk.Frame(parent, bg=CARD_SHADOW)
    edge = tk.Frame(wrap, bg=tint or CARD, highlightthickness=2,
                    highlightbackground=ACCENT if tint else BORDER)
    edge.pack(fill="both", expand=True, padx=(0, 3), pady=(0, 3))
    # The sheet keeps the same breathing room the style sheet gives an item:
    # 9px on each side, and 6px above and below once Tk's own line leading --
    # about two pixels over and under every glyph -- is counted in.
    sheet = tk.Frame(edge, bg=tint or CARD, padx=9, pady=6)
    sheet.pack(fill="both", expand=True)
    # The drag highlight repaints the edge, so keep it reachable from the frame
    # the caller packs and reorders.
    wrap.edge = edge
    return wrap, sheet


def check_ring(parent, bg, color, command):
    """The drawn status ring: a paper disc inside a 2.4px ink outline.

    Tk has no stroke opacity, so the inner dot is the outline colour mixed
    into the paper at the 28% the style sheet fades it to.
    """
    ring = tk.Canvas(parent, width=15, height=15, bg=bg, highlightthickness=0,
                     bd=0, cursor="hand2")
    # The box below is not square on purpose: a two-pixel outline is drawn
    # from the centre line outwards, and Tk rounds the top and left edges
    # differently from the bottom and right, so a 12x13 box is what actually
    # rasterises to the 13x13 ink square the style sheet draws.
    ring.create_oval(1.5, 1.5, 12.5, 13.5, fill=BG, outline=color, width=2)
    ring.create_oval(4.9, 5.9, 9.1, 10.1, fill=blend(color, 0.28, BG), outline="")
    ring.bind("<Button-1>", lambda e: command())
    return ring


def entry(parent, **kw):
    """A plain field printed on the paper: flat, drawn edge, brand focus ring."""
    options = {
        "font": (FONT, 9), "relief": "flat", "bg": CARD, "fg": INK,
        "insertbackground": GREEN, "disabledbackground": CARD,
        "readonlybackground": CARD, "disabledforeground": MUTED,
        "highlightthickness": 1, "highlightbackground": BORDER,
        "highlightcolor": GREEN, "bd": 0,
    }
    options.update(kw)
    return tk.Entry(parent, **options)


def paper_menu(parent):
    """A right-click menu printed on the same paper as everything else."""
    return tk.Menu(parent, tearoff=False, font=(FONT, 10), bg=CARD, fg=INK,
                   activebackground=GREEN, activeforeground=RAIL_TEXT,
                   activeborderwidth=0, bd=0, relief="flat",
                   disabledforeground=MUTED)


def load_window_icon(window):
    """Give a borderless window the same icon the executable carries.

    Only the positional form reaches Windows. ``wm iconbitmap -default`` is
    accepted by Tk but never sends WM_SETICON, so the taskbar falls back to the
    generic icon; every toplevel therefore gets the bitmap explicitly.
    """
    path = resource_path(ICON_FILE)
    if not path.exists():
        return
    try:
        window.iconbitmap(str(path))
    except tk.TclError:
        logging.exception("Window icon unavailable")


def raise_modal(window):
    window.lift()
    if sys.platform == "win32":
        # Owned borderless windows need a native raise above their topmost parent.
        user32 = ctypes.windll.user32
        user32.GetParent.argtypes = (ctypes.c_void_p,)
        user32.GetParent.restype = ctypes.c_void_p
        user32.SetWindowPos.argtypes = (
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        )
        hwnd = user32.GetParent(window.winfo_id())
        user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0043)


def screen_box(root):
    """Whole virtual desktop, so windows can be dragged across monitors."""
    if sys.platform == "win32":
        user32 = ctypes.windll.user32
        left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
        width, height = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
        if width > 0 and height > 0:
            return left, top, width, height
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def native_mouse_down():
    """True while any physical mouse button is held, even outside our windows."""
    if sys.platform != "win32":
        return False
    return any(ctypes.windll.user32.GetAsyncKeyState(key) & 0x8000
               for key in (0x01, 0x02, 0x04))


def cursor_position():
    point = wintypes.POINT()
    user32 = ctypes.windll.user32
    user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
    return (point.x, point.y) if user32.GetCursorPos(ctypes.byref(point)) else None


def top_level_hwnd(widget):
    """Real top-level HWND behind a Tk widget; Tk nests its window in a wrapper."""
    user32 = ctypes.windll.user32
    user32.GetAncestor.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    user32.GetAncestor.restype = ctypes.c_void_p
    return user32.GetAncestor(widget.winfo_id(), 2)


def round_window(widget, width, height):
    """Crop a borderless window to its paper sheet and the shadow it casts.

    Tk fills rectangles only, so the 6px corners the style sheet rounds off and
    the step where its hard shadow begins cannot be drawn with widgets. Windows
    can still crop a window to any outline, and the outline the style sheet
    describes -- ``border-radius:6px`` over ``box-shadow:8px 8px`` -- is exactly
    the sheet's rounded rectangle united with the same rectangle pushed eight
    pixels down and right, which is what is built here.
    """
    if sys.platform != "win32" or width <= SHADOW_W or height <= SHADOW_W:
        return
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    gdi32.CreateRoundRectRgn.argtypes = (ctypes.c_int,) * 6
    gdi32.CreateRoundRectRgn.restype = ctypes.c_void_p
    gdi32.CombineRgn.argtypes = (ctypes.c_void_p,) * 4
    gdi32.CombineRgn.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = (ctypes.c_void_p,)
    gdi32.DeleteObject.restype = ctypes.c_int
    user32.SetWindowRgn.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)
    user32.SetWindowRgn.restype = ctypes.c_int
    radius = WINDOW_RADIUS
    # A GDI round rectangle stops a pixel short on its right and bottom, so both
    # sheets are grown a pixel to keep the window's last column and row, and the
    # corner ellipse is the value measured to rasterise to the 6px radius.
    sheet = gdi32.CreateRoundRectRgn(0, 0, width - SHADOW_W + 1,
                                     height - SHADOW_W + 1, radius, radius)
    shadow = gdi32.CreateRoundRectRgn(SHADOW_W, SHADOW_W, width + 1, height + 1,
                                      radius, radius)
    gdi32.CombineRgn(sheet, sheet, shadow, 2)   # RGN_OR
    gdi32.DeleteObject(shadow)
    # The call owns the region from here on: Windows frees it with the window.
    user32.SetWindowRgn(top_level_hwnd(widget), sheet, True)


# WINFUNCTYPE is the stdcall flavour Windows wants for callbacks; CFUNCTYPE keeps
# this module importable elsewhere, where the tray is simply not created.
WIN_CALLBACK = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    """NOTIFYICONDATAW; the shell validates the version through cbSize."""
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeout", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


TRAY_WNDPROC = WIN_CALLBACK(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                            wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", TRAY_WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class ShellTray:
    """Taskbar icon plus balloon notifications, built on the shell API.

    A due reminder is delivered as a taskbar balloon. The shell needs a window
    that owns the icon and receives its callback message, so a small hidden
    window is created on the Tk thread -- Tk's own message pump dispatches its
    messages, so no extra thread or event loop is needed.
    """

    WM_TRAY = 0x8001                 # WM_APP + 1, private to this window
    NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
    NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 1, 2, 4, 0x10
    NIIF_INFO, NIIF_NOSOUND = 1, 0x10
    IDI_APPLICATION = 32512
    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x10
    ERROR_CLASS_ALREADY_EXISTS = 1410
    WM_LBUTTONUP, WM_RBUTTONUP = 0x0202, 0x0205
    CLASS_NAME = "LightTodoTrayWindow"

    def __init__(self, on_activate, on_menu):
        self.on_activate, self.on_menu = on_activate, on_menu
        self.ready = False
        self.hwnd = None
        self.icon_owned = False
        if sys.platform != "win32":
            return
        try:
            self.create()
        except OSError:
            logging.exception("Tray icon unavailable")
            self.destroy()

    def create(self):
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = self.user32
        user32.RegisterClassW.argtypes = (ctypes.POINTER(WNDCLASSW),)
        user32.RegisterClassW.restype = ctypes.c_ushort
        user32.CreateWindowExW.argtypes = (
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p)
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT,
                                          wintypes.WPARAM, wintypes.LPARAM)
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.LoadIconW.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
        user32.LoadIconW.restype = wintypes.HICON
        user32.LoadImageW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR, wintypes.UINT,
                                      ctypes.c_int, ctypes.c_int, wintypes.UINT)
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.DestroyIcon.argtypes = (wintypes.HANDLE,)
        user32.DestroyIcon.restype = wintypes.BOOL
        user32.DestroyWindow.argtypes = (wintypes.HWND,)
        user32.DestroyWindow.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        self.shell32.Shell_NotifyIconW.argtypes = (
            wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
        self.shell32.Shell_NotifyIconW.restype = wintypes.BOOL

        self.proc = TRAY_WNDPROC(self.window_proc)
        instance = kernel32.GetModuleHandleW(None)
        window_class = WNDCLASSW()
        window_class.lpfnWndProc = self.proc
        window_class.hInstance = instance
        window_class.lpszClassName = self.CLASS_NAME
        if not user32.RegisterClassW(ctypes.byref(window_class)):
            error = ctypes.get_last_error()
            if error != self.ERROR_CLASS_ALREADY_EXISTS:
                raise ctypes.WinError(error)
        self.hwnd = user32.CreateWindowExW(
            0, self.CLASS_NAME, "轻待办", 0, 0, 0, 0, 0, None, None,
            instance, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self.icon = self.load_icon(user32)
        item = self.data()
        item.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
        item.uCallbackMessage = self.WM_TRAY
        item.hIcon = self.icon
        item.szTip = "轻待办"
        if not self.shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(item)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.ready = True

    def load_icon(self, user32):
        """The tray shows the app's own icon, loaded at taskbar size."""
        self.icon_owned = False
        path = resource_path(ICON_FILE)
        if path.exists():
            icon = user32.LoadImageW(None, str(path), self.IMAGE_ICON, 16, 16,
                                     self.LR_LOADFROMFILE)
            if icon:
                self.icon_owned = True
                return icon
        return user32.LoadIconW(None, ctypes.c_void_p(self.IDI_APPLICATION))

    def window_proc(self, hwnd, message, wparam, lparam):
        if message == self.WM_TRAY:
            event = lparam & 0xFFFF
            if event == self.WM_LBUTTONUP:
                self.on_activate()
            elif event == self.WM_RBUTTONUP:
                self.on_menu()
            return 0
        return self.user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def data(self):
        item = NOTIFYICONDATAW()
        item.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        item.hWnd = self.hwnd
        item.uID = 1
        return item

    def notify(self, title, text):
        """Show one balloon; the caller plays the sound, so the shell stays quiet."""
        if not self.ready:
            return False
        item = self.data()
        item.uFlags = self.NIF_INFO
        item.szInfoTitle = title[:63]
        item.szInfo = text[:255]
        item.dwInfoFlags = self.NIIF_INFO | self.NIIF_NOSOUND
        return bool(self.shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(item)))

    def destroy(self):
        self.ready = False
        if sys.platform != "win32" or not self.hwnd:
            return
        try:
            self.shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(self.data()))
            self.user32.DestroyWindow(self.hwnd)
            if self.icon_owned and self.icon:
                self.user32.DestroyIcon(self.icon)
        except (AttributeError, OSError):
            logging.exception("Tray icon cleanup failed")
        self.icon_owned = False
        self.hwnd = None


def reminder_message(reminders):
    """Title and body for one batch of due reminders, merged into one balloon."""
    if len(reminders) == 1:
        return "轻待办提醒", reminders[0]["title"]
    lines = [reminder["title"] for reminder in reminders[:5]]
    if len(reminders) > 5:
        lines.append(f"…等共 {len(reminders)} 条")
    return f"轻待办提醒（{len(reminders)} 条）", "\n".join(lines)


def enable_dpi_awareness():
    """Render at the display's own DPI instead of being bitmap-stretched.

    A process that does not declare DPI awareness is drawn at 96 DPI and then
    rescaled by the compositor on any display scaled above 100%. That blurs the
    UI and adds a rescale step to every repaint, which is why an unscaled
    machine looks fine while an ordinary laptop feels sluggish.
    """
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    context = getattr(user32, "SetProcessDpiAwarenessContext", None)
    if context is not None:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 (Windows 10 1703 and later)
        context.argtypes = (ctypes.c_void_p,)
        context.restype = ctypes.c_int
        if context(ctypes.c_void_p(-4)):
            return
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE (Windows 8.1 and later)
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return
    except (AttributeError, OSError):
        pass
    user32.SetProcessDPIAware()


def system_dpi(root):
    """Current display DPI; 96 means no scaling."""
    if sys.platform == "win32":
        get = getattr(ctypes.windll.user32, "GetDpiForSystem", None)
        if get is not None:
            get.restype = ctypes.c_uint
            return int(get())
    return int(root.winfo_fpixels("1i"))


def setup_dpi(root):
    """Grow the layout with the DPI so the widget keeps its physical size."""
    global DPI_SCALE, MIN_WIDTH, MIN_HEIGHT, DEFAULT_WIDTH, DEFAULT_HEIGHT
    dpi = system_dpi(root)
    # A point is dpi/72 pixels; Tk scales every point-sized font by this value.
    root.tk.call("tk", "scaling", dpi / 72.0)
    DPI_SCALE = dpi / 96.0
    if abs(DPI_SCALE - 1.0) >= 0.01:
        MIN_WIDTH = round(MIN_WIDTH * DPI_SCALE)
        MIN_HEIGHT = round(MIN_HEIGHT * DPI_SCALE)
        DEFAULT_WIDTH = round(DEFAULT_WIDTH * DPI_SCALE)
        DEFAULT_HEIGHT = round(DEFAULT_HEIGHT * DPI_SCALE)
    else:
        DPI_SCALE = 1.0
    return DPI_SCALE


class TabPage:
    """Widgets of one tab, kept alive so switching does not rebuild them."""

    def __init__(self, frame):
        self.frame = frame
        self.area = None
        self.task_body = None
        self.cards = {}
        self.handles = {}
        self.calendar = None
        self.history_label = None
        self.history_signature = None
        self.sort_var = None
        self.sort_selector = None


class ScrollArea(tk.Frame):
    def __init__(self, parent):
        super().__init__(parent, bg=BG)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        # The list keeps the inset the style sheet gives it: 7px above and
        # below, 11px on the left. The right inset is 8px, because a card's
        # hard shadow is painted outside the card, in the strip the style
        # sheet's own padding leaves free -- a card that reserved that strip
        # inside itself would come out 3px short of the drawn width.
        self.body = tk.Frame(self.canvas, bg=BG, pady=7)
        self.list = tk.Frame(self.body, bg=BG)
        self.list.pack(fill="x", padx=(11, 8))
        self.window = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.region = None
        self.body.bind("<Configure>", lambda e: self.update_region())
        self.canvas.bind("<Configure>", self.resize_canvas)

    def resize_canvas(self, event):
        self.canvas.itemconfigure(self.window, width=event.width)
        self.update_region()

    def update_region(self):
        viewport = max(1, self.canvas.winfo_height())
        content = self.body.winfo_height()
        height = max(viewport, content)
        offset = min(max(0, self.canvas.canvasy(0)), max(0, content - viewport))
        # A shorter scroll region lets Tk move its origin below zero when scrolling up.
        # Re-configuring it repaints the whole canvas, and it rarely changes while
        # scrolling, so it is only sent when the values actually differ.
        region = (self.canvas.winfo_width(), height)
        if region != self.region:
            self.region = region
            self.canvas.configure(scrollregion=(0, 0, region[0], region[1]))
        self.canvas.yview_moveto(offset / height)

    def scroll(self, units):
        self.update_region()
        if self.body.winfo_height() <= self.canvas.winfo_height():
            return
        first, last = self.canvas.yview()
        if (units < 0 and first <= 0) or (units > 0 and last >= 1):
            return
        self.canvas.yview_scroll(units, "units")
        self.update_region()


class MonthGrid(tk.Frame):
    def __init__(self, parent, selected, on_select, counts=None, jump_controls=False):
        super().__init__(parent, bg=BG)
        self.selected = selected
        self.year, self.month = selected.year, selected.month
        self.on_select = on_select
        self.counts = counts or (lambda month: {})
        self.has_counts = counts is not None
        self.jump_controls = jump_controls
        self.render()

    def move(self, offset):
        index = self.year * 12 + self.month - 1 + offset
        year, month = index // 12, index % 12 + 1
        if 1 <= year <= 9999:
            self.year, self.month = year, month
            self.render()

    @staticmethod
    def day_colors(selected, today):
        """Today is a yellow sticker, the selected day is filled with the brand."""
        if selected:
            return {"bg": GREEN, "fg": RAIL_TEXT,
                    "activebackground": GREEN, "activeforeground": RAIL_TEXT}
        if today:
            return {"bg": MARK, "fg": MARK_INK,
                    "activebackground": MARK, "activeforeground": MARK_INK}
        return {"bg": BG, "fg": INK, "activebackground": LIGHT, "activeforeground": INK}

    def render(self):
        for child in self.winfo_children():
            child.destroy()
        self.day_buttons = {}
        nav = tk.Frame(self, bg=BG)
        nav.pack(fill="x", pady=(0, 3))
        button(nav, "<", lambda: self.move(-1)).pack(side="left")
        button(nav, ">", lambda: self.move(1)).pack(side="right")
        label(nav, f"{self.year} 年 {self.month:02d} 月", 10, INK, bold=True).pack(pady=3)
        if self.jump_controls:
            jump = tk.Frame(self, bg=BG)
            jump.pack(pady=(0, 5))
            self.year_var = tk.StringVar(value=str(self.year))
            self.month_var = tk.StringVar(value=str(self.month))
            years = list(range(max(1, self.year - 100), min(9999, self.year + 100) + 1))
            year = ttk.Combobox(jump, textvariable=self.year_var, values=years,
                                state="readonly", width=6, font=(FONT, 9),
                                style="Office.TCombobox")
            year.pack(side="left")
            label(jump, "年", 9).pack(side="left", padx=(3, 12))
            month = ttk.Combobox(jump, textvariable=self.month_var,
                                 values=list(range(1, 13)), state="readonly",
                                 width=4, font=(FONT, 9), style="Office.TCombobox")
            month.pack(side="left")
            label(jump, "月", 9).pack(side="left", padx=3)
            for selector in (year, month):
                selector.bind("<<ComboboxSelected>>", self.jump)
        grid = tk.Frame(self, bg=BG)
        grid.pack(fill="x")
        counts = self.counts(f"{self.year:04d}-{self.month:02d}")
        for col, name in enumerate("一二三四五六日"):
            grid.columnconfigure(col, weight=1, uniform="days")
            label(grid, name, 8, MUTED).grid(row=0, column=col, pady=2)
        for row, week in enumerate(calendar.monthcalendar(self.year, self.month), 1):
            for col, day in enumerate(week):
                if not day:
                    continue
                value = date(self.year, self.month, day)
                count = counts.get(value.isoformat(), 0)
                text = f"{day}\n{str(count) + '项' if count else ' '}" if self.has_counts else str(day)
                selected = value == self.selected
                today = value == date.today()
                b = button(
                    grid, text, lambda d=value: self.choose(d), padx=0, pady=0,
                    font=(FONT, 8 if self.has_counts else 9),
                    **self.day_colors(selected, today),
                )
                b.grid(row=row, column=col, sticky="nsew", padx=1, pady=0)
                self.day_buttons[value] = b

    def jump(self, event=None):
        self.year, self.month = int(self.year_var.get()), int(self.month_var.get())
        self.render()

    def set_selected(self, value):
        previous = self.selected
        self.selected = value
        for day in {previous, value}:
            if day not in self.day_buttons:
                continue
            self.day_buttons[day].configure(
                **self.day_colors(day == value, day == date.today()))

    def choose(self, value):
        self.set_selected(value)
        self.on_select(value)


class DatePicker:
    def __init__(self, parent, selected, on_select, on_close):
        self.on_select, self.on_close = on_select, on_close
        self.parent = parent
        self.win = tk.Toplevel(parent)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.transient(parent)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=BORDER)
        inside = tk.Frame(self.win, bg=BG, padx=10, pady=8)
        inside.pack(padx=2, pady=2, fill="both", expand=True)
        heading = tk.Frame(inside, bg=BG)
        heading.pack(fill="x")
        label(heading, "选择截止日期", 11, GREEN, bold=True).pack(side="left")
        button(heading, "×", self.close, fg=MUTED).pack(side="right")
        quick = tk.Frame(inside, bg=BG)
        quick.pack(fill="x", pady=(4, 6))
        self.quick_buttons = {}
        for text, days in (("今天", 0), ("明天", 1), ("一周后", 7)):
            b = button(quick, text, lambda n=days: self.choose(date.today() + timedelta(days=n)),
                       bg=LIGHT, fg=GREEN)
            b.pack(side="left", padx=(0, 6))
            self.quick_buttons[text] = b
        self.calendar = MonthGrid(inside, selected, self.choose, jump_controls=True)
        self.calendar.pack(fill="both", expand=True)
        self.win.update_idletasks()
        width = max(280, self.win.winfo_reqwidth())
        week_height = next(iter(self.calendar.day_buttons.values())).winfo_reqheight() + 2
        weeks = len(calendar.monthcalendar(selected.year, selected.month))
        height = self.win.winfo_reqheight() + (6 - weeks) * week_height
        x = max(0, min(parent.winfo_x() + 15, parent.winfo_screenwidth() - width))
        y = max(0, min(parent.winfo_y() + 20, parent.winfo_screenheight() - height - 40))
        self.win.geometry(f"{width}x{height}+{x}+{y}")
        self.win.deiconify()
        self.win.lift()
        self.win.grab_set()
        self.win.focus_force()
        self.win.bind("<Escape>", lambda e: self.close())
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.raise_timer = self.win.after_idle(self.raise_window)

    def raise_window(self):
        raise_modal(self.win)

    def choose(self, day):
        self.on_select(day)
        self.close()

    def close(self):
        if not self.win.winfo_exists():
            return
        self.win.after_cancel(self.raise_timer)
        self.win.grab_release()
        self.win.destroy()
        if self.parent.winfo_exists():
            self.parent.grab_set()
            self.parent.focus_force()
        self.on_close()


class TaskDialog:
    def __init__(self, app, task=None):
        self.app = app
        self.task = task
        self.picker = None
        self.poll_timer = None
        self.outside_binding = None
        self.mouse_down = native_mouse_down()
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg=BORDER)
        self.win.transient(app.root)
        self.win.attributes("-topmost", True)
        content = tk.Frame(self.win, bg=BG, padx=12, pady=10)
        content.pack(fill="both", expand=True, padx=2, pady=2)
        head = tk.Frame(content, bg=BG)
        head.pack(fill="x")
        label(head, "编辑事项" if task else "新建待办", 12, GREEN, bold=True).pack(side="left")
        button(head, "×", self.close, fg=MUTED).pack(side="right")
        label(content, "事项名称", 9, MUTED).pack(anchor="w", pady=(8, 4))
        self.title = entry(content, font=(FONT, 10))
        self.title.pack(fill="x", ipady=6)
        if task:
            self.title.insert(0, task["title"])
        self.has_due = tk.BooleanVar(value=bool(task and task["due"]))
        check = tk.Checkbutton(
            content, text="设置预期结束日期（可选）", variable=self.has_due,
            command=lambda: self.toggle_due(open_picker=True), font=(FONT, 9), bg=BG,
            activebackground=BG, fg=INK, selectcolor=BG, bd=0,
        )
        check.pack(anchor="w", pady=(9, 4))
        self.due_row = tk.Frame(content, bg=BG)
        self.due_row.pack(fill="x")
        self.due_var = tk.StringVar(
            value=task["due"] if task and task["due"] else date.today().isoformat())
        self.due = entry(self.due_row, textvariable=self.due_var, cursor="hand2")
        self.due.pack(side="left", fill="x", expand=True, ipady=5)
        self.due.bind("<Button-1>", self.date_field_clicked)
        self.pick_button = button(self.due_row, "选日期", self.pick_date, bg=LIGHT)
        self.pick_button.pack(side="right", padx=(8, 0))
        self.error = label(content, "", 8, RED, wraplength=int(275 * DPI_SCALE), anchor="w")
        self.error.pack(fill="x", pady=5)
        actions = tk.Frame(content, bg=BG)
        actions.pack(fill="x")
        self.save_button = button(actions, "保存事项", self.save, bg=GREEN,
                                  fg=RAIL_TEXT, padx=12, pady=4)
        self.save_button.pack(side="right")
        button(actions, "取消", self.close, padx=10, pady=4).pack(side="right", padx=8)
        self.toggle_due()
        self.win.update_idletasks()
        width, height = 310, max(245, self.win.winfo_reqheight())
        left, top, screen_w, screen_h = screen_box(app.root)
        x = app.root.winfo_x() + (app.root.winfo_width() - width) // 2
        y = app.root.winfo_y() + 45
        x = max(left, min(x, left + screen_w - width))
        y = max(top, min(y, top + screen_h - height - 40))
        self.win.geometry(f"{width}x{height}+{x}+{y}")
        self.win.deiconify()
        self.win.grab_set()
        self.title.focus_force()
        self.win.bind("<Escape>", lambda e: self.close())
        self.win.bind("<Return>", lambda e: self.save())
        self.raise_timer = self.win.after_idle(lambda: raise_modal(self.win))
        if task is None and sys.platform == "win32":
            # A new-task dialog closes when the user clicks the original window,
            # instead of ignoring the click and appearing frozen.
            self.poll_timer = self.win.after(30, self.poll_outside_click)

    def toggle_due(self, open_picker=False):
        state = "readonly" if self.has_due.get() else "disabled"
        self.due.configure(state=state)
        if open_picker and self.has_due.get():
            self.pick_date()

    def date_field_clicked(self, event):
        self.pick_date()
        return "break"

    def pick_date(self):
        if self.picker and self.picker.win.winfo_exists():
            self.picker.win.lift()
            return
        try:
            selected = date.fromisoformat(self.due.get())
        except ValueError:
            selected = date.today()

        def choose(day):
            self.has_due.set(True)
            self.due_var.set(day.isoformat())
            self.toggle_due()

        self.picker = DatePicker(self.win, selected, choose, self.picker_closed)

    def picker_closed(self):
        self.picker = None

    def click_inside(self, x, y):
        """True when the point belongs to the dialog, its date picker or a dropdown."""
        windows = [self.win]
        if self.picker and self.picker.win.winfo_exists():
            windows.append(self.picker.win)
        for win in windows:
            if (win.winfo_rootx() <= x < win.winfo_rootx() + win.winfo_width()
                    and win.winfo_rooty() <= y < win.winfo_rooty() + win.winfo_height()):
                return True
        widget = self.win.winfo_containing(x, y)
        while widget is not None:
            if widget in windows:
                return True
            widget = getattr(widget, "master", None)
        return False

    def poll_outside_click(self):
        if self.poll_timer:
            self.win.after_cancel(self.poll_timer)
        self.poll_timer = None
        if not self.win.winfo_exists():
            return
        pressed = native_mouse_down()
        if pressed and not self.mouse_down:
            point = cursor_position()
            if point and not self.click_inside(*point):
                self.close()
                return
        self.mouse_down = pressed
        self.poll_timer = self.win.after(30, self.poll_outside_click)

    def save(self):
        try:
            title, due = self.title.get(), self.due.get() if self.has_due.get() else None
            if self.task:
                self.app.store.edit(self.task["id"], title, due)
            else:
                self.app.store.add(title, due)
        except ValueError as exc:
            self.error.configure(text=str(exc))
            return
        self.close()
        self.app.refresh()

    def close(self):
        if not self.win.winfo_exists():
            return
        if self.poll_timer:
            self.win.after_cancel(self.poll_timer)
            self.poll_timer = None
        if self.outside_binding:
            self.app.root.unbind("<ButtonPress-1>", self.outside_binding)
            self.outside_binding = None
        if self.picker:
            self.picker.close()
        self.win.after_cancel(self.raise_timer)
        self.win.grab_release()
        self.win.destroy()


class ReminderDialog:
    """Create or edit one reminder: what to say, when, and how often."""

    def __init__(self, app, reminder=None):
        self.app = app
        self.reminder = reminder
        self.picker = None
        self.poll_timer = None
        self.mouse_down = native_mouse_down()
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg=BORDER)
        self.win.transient(app.root)
        self.win.attributes("-topmost", True)
        content = tk.Frame(self.win, bg=BG, padx=12, pady=10)
        content.pack(fill="both", expand=True, padx=2, pady=2)
        head = tk.Frame(content, bg=BG)
        head.pack(fill="x")
        label(head, "编辑提醒" if reminder else "新建提醒", 12, GREEN, bold=True).pack(side="left")
        button(head, "×", self.close, fg=MUTED).pack(side="right")
        label(content, "提醒内容", 9, MUTED).pack(anchor="w", pady=(8, 4))
        self.title = entry(content, font=(FONT, 10))
        self.title.pack(fill="x", ipady=6)
        if reminder:
            self.title.insert(0, reminder["title"])
        label(content, "提醒时间", 9, MUTED).pack(anchor="w", pady=(9, 4))
        moment = (datetime.fromisoformat(reminder["next_at"]) if reminder
                  else (datetime.now() + timedelta(hours=1)).replace(
                      second=0, microsecond=0))
        when = tk.Frame(content, bg=BG)
        when.pack(fill="x")
        self.date_var = tk.StringVar(value=moment.date().isoformat())
        self.date = entry(when, textvariable=self.date_var, cursor="hand2",
                          width=11, justify="center", state="readonly")
        self.date.pack(side="left", ipady=5)
        self.date.bind("<Button-1>", self.date_clicked)
        button(when, "选日期", self.pick_date, bg=LIGHT).pack(side="left", padx=(6, 0))
        self.time_var = tk.StringVar(value=f"{moment:%H:%M}")
        entry(when, textvariable=self.time_var, width=6,
              justify="center").pack(side="right", ipady=5)
        label(content, "重复", 9, MUTED).pack(anchor="w", pady=(9, 4))
        self.repeat_var = tk.StringVar(
            value=REPEAT_LABELS[reminder["repeat"] if reminder else "none"])
        ttk.Combobox(content, textvariable=self.repeat_var,
                     values=list(REPEAT_LABELS.values()), state="readonly",
                     font=(FONT, 9), style="Office.TCombobox").pack(fill="x")
        self.error = label(content, "", 8, RED, wraplength=int(275 * DPI_SCALE),
                           anchor="w")
        self.error.pack(fill="x", pady=5)
        label(content, "程序运行时才会提醒，退出后不提醒。", 8, MUTED).pack(anchor="w")
        actions = tk.Frame(content, bg=BG)
        actions.pack(fill="x", pady=(8, 0))
        self.save_button = button(actions, "保存提醒", self.save, bg=GREEN,
                                  fg=RAIL_TEXT, padx=12, pady=4)
        self.save_button.pack(side="right")
        button(actions, "取消", self.close, padx=10, pady=4).pack(side="right", padx=8)
        self.win.update_idletasks()
        width, height = 310, max(260, self.win.winfo_reqheight())
        left, top, screen_w, screen_h = screen_box(app.root)
        x = app.root.winfo_x() + (app.root.winfo_width() - width) // 2
        y = app.root.winfo_y() + 45
        x = max(left, min(x, left + screen_w - width))
        y = max(top, min(y, top + screen_h - height - 40))
        self.win.geometry(f"{width}x{height}+{x}+{y}")
        self.win.deiconify()
        self.win.grab_set()
        self.title.focus_force()
        self.win.bind("<Escape>", lambda e: self.close())
        self.win.bind("<Return>", lambda e: self.save())
        self.raise_timer = self.win.after_idle(lambda: raise_modal(self.win))
        if reminder is None and sys.platform == "win32":
            # Matches the new-task dialog: clicking the window it came from
            # cancels, instead of ignoring the click and looking frozen.
            self.poll_timer = self.win.after(30, self.poll_outside_click)

    def date_clicked(self, event):
        self.pick_date()
        return "break"

    def pick_date(self):
        if self.picker and self.picker.win.winfo_exists():
            self.picker.win.lift()
            return
        try:
            selected = date.fromisoformat(self.date_var.get())
        except ValueError:
            selected = date.today()

        def choose(day):
            self.date_var.set(day.isoformat())

        self.picker = DatePicker(self.win, selected, choose, self.picker_closed)

    def picker_closed(self):
        self.picker = None

    def contains(self, x, y):
        """True when the point belongs to the dialog or its date picker."""
        windows = [self.win]
        if self.picker and self.picker.win.winfo_exists():
            windows.append(self.picker.win)
        for win in windows:
            if (win.winfo_rootx() <= x < win.winfo_rootx() + win.winfo_width()
                    and win.winfo_rooty() <= y < win.winfo_rooty() + win.winfo_height()):
                return True
        widget = self.win.winfo_containing(x, y)
        while widget is not None:
            if widget in windows:
                return True
            widget = getattr(widget, "master", None)
        return False

    def poll_outside_click(self):
        if self.poll_timer:
            self.win.after_cancel(self.poll_timer)
        self.poll_timer = None
        if not self.win.winfo_exists():
            return
        pressed = native_mouse_down()
        if pressed and not self.mouse_down:
            point = cursor_position()
            if point and not self.contains(*point):
                self.close()
                return
        self.mouse_down = pressed
        self.poll_timer = self.win.after(30, self.poll_outside_click)

    def save(self):
        try:
            moment = datetime.strptime(
                f"{self.date_var.get().strip()} {self.time_var.get().strip()}",
                "%Y-%m-%d %H:%M")
        except ValueError:
            self.error.configure(text="请输入有效时间，例如 09:30。")
            return
        repeat = next(key for key, text in REPEAT_LABELS.items()
                      if text == self.repeat_var.get())
        try:
            if self.reminder:
                self.app.store.edit_reminder(
                    self.reminder["id"], self.title.get(),
                    moment.isoformat(timespec="minutes"), repeat)
            else:
                self.app.store.add_reminder(
                    self.title.get(), moment.isoformat(timespec="minutes"), repeat)
        except ValueError as exc:
            self.error.configure(text=str(exc))
            return
        self.close()
        self.app.refresh_reminders()

    def close(self):
        if not self.win.winfo_exists():
            return
        if self.poll_timer:
            self.win.after_cancel(self.poll_timer)
            self.poll_timer = None
        if self.picker:
            self.picker.close()
        self.win.after_cancel(self.raise_timer)
        self.win.grab_release()
        self.win.destroy()


class AppearanceDialog:
    def __init__(self, app):
        self.app = app
        self.closed = False
        self.focus_timer = None
        self.poll_timer = None
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.transient(app.root)
        self.win.attributes("-topmost", True)
        # The panel stays fully opaque even when the main window is see-through.
        self.win.attributes("-alpha", 1.0)
        self.win.configure(bg=BORDER)
        body = tk.Frame(self.win, bg=BG, padx=12, pady=10)
        body.pack(fill="both", expand=True, padx=2, pady=2)
        header = tk.Frame(body, bg=BG)
        header.pack(fill="x")
        label(header, "显示设置", 12, GREEN, bold=True).pack(side="left")
        button(header, "×", self.close, fg=MUTED).pack(side="right")
        row = tk.Frame(body, bg=BG)
        row.pack(fill="x", pady=(10, 0))
        label(row, "窗口透明度", 9).pack(side="left")
        self.value_label = label(row, "", 9, GREEN)
        self.value_label.pack(side="right")
        self.scale = tk.Scale(
            body, from_=0, to=60, resolution=1, orient="horizontal",
            command=self.change, showvalue=False, bg=BG, troughcolor=LIGHT,
            activebackground=GREEN, highlightthickness=0, bd=0, relief="flat",
            sliderlength=16, width=8,
        )
        self.scale.pack(fill="x", pady=(4, 0))
        self.scale.set(round((1 - app.opacity) * 100))
        self.value_label.configure(text=f"{self.scale.get()}%")
        hint = tk.Frame(body, bg=BG)
        hint.pack(fill="x", pady=(0, 8))
        label(hint, "0% 清晰  /  60% 轻透", 8, MUTED).pack(side="left")
        button(hint, "重置", lambda: self.scale.set(0), fg=GREEN,
               padx=4, pady=0).pack(side="right")
        tk.Frame(body, bg=BORDER, height=1).pack(fill="x", pady=(0, 8))
        sizes = tk.Frame(body, bg=BG)
        sizes.pack(fill="x")
        preset = {"bg": LIGHT, "fg": GREEN, "highlightthickness": 1,
                  "highlightbackground": BORDER}
        self.compact_button = button(
            sizes, "紧凑窗口", lambda: app.preset_size(280, 320), **preset)
        self.compact_button.pack(side="left")
        self.standard_button = button(
            sizes, "标准窗口", lambda: app.preset_size(DEFAULT_WIDTH, DEFAULT_HEIGHT),
            **preset)
        self.standard_button.pack(side="left", padx=(6, 0))
        label(body, "主窗实时变化，操作弹窗保持清晰。", 8, MUTED).pack(
            anchor="w", pady=(8, 0))
        self.win.update_idletasks()
        width, height = 280, self.win.winfo_reqheight()
        x = min(app.root.winfo_x() + app.root.winfo_width() - width,
                app.root.winfo_screenwidth() - width)
        y = min(app.root.winfo_y() + 30, app.root.winfo_screenheight() - height - 40)
        self.win.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        self.win.deiconify()
        self.win.focus_force()
        self.raise_timer = self.win.after_idle(lambda: raise_modal(self.win))
        self.outside_binding = app.root.bind(
            "<ButtonPress-1>", self.outside_click, add="+")
        self.win.bind("<FocusOut>", self.focus_out, add="+")
        self.win.bind("<Escape>", lambda e: self.close())
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.mouse_down = self.native_mouse_down()
        if sys.platform == "win32":
            self.poll_timer = self.win.after(30, self.poll_outside_click)

    def change(self, value):
        percent = round(float(value))
        self.value_label.configure(text=f"{percent}%")
        self.app.set_opacity(1 - percent / 100)

    def contains(self, x, y):
        return (self.win.winfo_rootx() <= x < self.win.winfo_rootx() + self.win.winfo_width()
                and self.win.winfo_rooty() <= y < self.win.winfo_rooty() + self.win.winfo_height())

    def outside_click(self, event):
        if (not self.closed and not self.contains(event.x_root, event.y_root)
                and not self.app.is_appearance_trigger(event.x_root, event.y_root)):
            self.close()

    @staticmethod
    def native_mouse_down():
        return native_mouse_down()

    def poll_outside_click(self):
        if self.poll_timer:
            self.win.after_cancel(self.poll_timer)
        self.poll_timer = None
        if self.closed:
            return
        pressed = self.native_mouse_down()
        if pressed and not self.mouse_down:
            point = cursor_position()
            if (point and not self.contains(*point)
                    and not self.app.is_appearance_trigger(*point)):
                self.close()
                return
        self.mouse_down = pressed
        self.poll_timer = self.win.after(30, self.poll_outside_click)

    def focus_out(self, event):
        if not self.closed:
            if self.focus_timer:
                self.win.after_cancel(self.focus_timer)
            self.focus_timer = self.win.after(60, self.check_focus)

    def check_focus(self):
        self.focus_timer = None
        if self.closed:
            return
        focused = self.win.focus_get()
        while focused is not None:
            if focused == self.win:
                return
            focused = getattr(focused, "master", None)
        # Moving a pressed slider outside the panel is not an outside click.
        if self.native_mouse_down():
            self.focus_timer = self.win.after(60, self.check_focus)
        else:
            self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.win.after_cancel(self.raise_timer)
        if self.focus_timer:
            self.win.after_cancel(self.focus_timer)
        if self.poll_timer:
            self.win.after_cancel(self.poll_timer)
        self.app.root.unbind("<ButtonPress-1>", self.outside_binding)
        self.app.persist_opacity()
        self.win.destroy()
        self.app.appearance = None


class TaskApp:
    def __init__(self, root, store):
        self.root, self.store = root, store
        self.pinned = bool(store.setting("pinned", True))
        self.mode = store.setting("sort", "created")
        self.tab = "pending"
        self.selected_day = date.today()
        self.drag_id = None
        self.drag_timer = None
        self.drag_order = []
        self.drag_original = []
        self.drag_edge = BORDER
        self.pages = {}
        self.pending_total = 0
        self.reminder_total = 0
        self.closed = False
        self.collapsed = False
        self.expanded_height = DEFAULT_HEIGHT
        self.resize_pending = None
        self.resize_target = None
        self.window_shape = None
        self.appearance = None
        self.alpha_timer = None
        self.alpha_pending = None
        self.opacity_applied = False
        self.opacity = self.normalize_opacity(store.setting("opacity", 1.0))
        self.root.title("轻待办")
        # The window is a paper sheet: the root shows the shadow it casts, and
        # the 3px drawn edge belongs to the sheet frame packed inside it.
        self.root.configure(bg=SHADOW)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", self.pinned)
        # A see-through window is composited expensively on every repaint, so the
        # style is only applied when the saved setting really is translucent.
        if self.opacity < 1.0:
            self.root.attributes("-alpha", self.opacity)
            self.opacity_applied = True
        self.root.minsize(MIN_WIDTH, MIN_HEIGHT)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Office.TCombobox", fieldbackground=BG, background=BG,
                        foreground=TAB_IDLE, arrowcolor=GREEN, bordercolor=BORDER,
                        lightcolor=BORDER, darkcolor=BORDER, borderwidth=2,
                        relief="solid", padding=1)
        style.map("Office.TCombobox", fieldbackground=[("readonly", BG)],
                  background=[("readonly", BG)],
                  selectbackground=[("readonly", BG)], selectforeground=[("readonly", TAB_IDLE)])
        width, height = DEFAULT_WIDTH, DEFAULT_HEIGHT
        left, top, screen_w, screen_h = screen_box(root)
        x = max(left, left + screen_w - width - 70)
        y = min(top + 90, max(top, top + screen_h - height - 50))
        saved = store.setting("window")
        # 4 is the first layout that draws its own edge and shadow; a size saved
        # by an older build has no room reserved for either.
        if saved and len(saved) == 4 and store.setting("ui_version") == 4:
            width = min(max(MIN_WIDTH, saved[0]), screen_w)
            height = min(max(MIN_HEIGHT, saved[1]), screen_h)
            x = max(left, min(saved[2], left + screen_w - width))
            y = max(top, min(saved[3], top + screen_h - height))
        store.set_setting("ui_version", 4)
        self.expanded_height = height
        root.geometry(f"{width}x{height}+{x}+{y}")
        # The title bar lives in its own window, owned by the main window, so
        # lowering the main window opacity never dims it. It follows the main
        # window and is hidden together with it when minimised.
        self.bar = tk.Toplevel(root)
        self.bar.withdraw()
        self.bar.overrideredirect(True)
        load_window_icon(self.bar)
        self.bar.transient(root)
        self.bar.attributes("-topmost", self.pinned)
        self.header = tk.Frame(self.bar, bg=RAIL, padx=9)
        self.header.pack(fill="x")
        self.header.configure(height=34)
        self.header.pack_propagate(False)
        # The brand is a printed dot and a word, with the yellow DESK sticker
        # right after it, exactly as the style sheet draws the title bar.
        self.dot = tk.Canvas(self.header, width=11, height=11, bg=RAIL,
                             highlightthickness=0, bd=0)
        # A cream border printed around an orange square, 11px across as drawn:
        # two pixels of cream, a seven pixel square, two pixels of cream. Tk
        # fills a rectangle up to but not including its far edge, so both boxes
        # are drawn one pixel past the size they should be.
        self.dot.create_rectangle(0, 0, 11, 11, fill=RAIL_TEXT, outline="", width=0)
        self.dot.create_rectangle(2, 2, 9, 9, fill=ACCENT, outline="", width=0)
        self.dot.pack(side="left", padx=(0, 6), pady=(1, 0))
        self.brand = label(self.header, "轻待办", -13, RAIL_TEXT, RAIL, bold=True)
        self.brand.pack(side="left")
        self.wordmark = label(self.header, "DESK", -8, MARK_INK, MARK, padx=7)
        self.wordmark.pack(side="left", padx=(6, 0))
        # The style sheet lays the tools out with a 7px gap, so every tool but
        # the right-most one carries it on the right.
        rail_options = {"bg": RAIL, "fg": RAIL_TEXT, "hover": "#0B4038",
                        "padx": 5, "pady": 2, "size": -11}
        chip(self.header, "×", self.close, **rail_options).pack(side="right")
        chip(self.header, "−", self.minimize,
             **rail_options).pack(side="right", padx=(0, 7))
        # The sample sheet has no folding control, so the affordance is kept but
        # printed a shade back from the buttons beside it.
        self.collapse_button = chip(
            self.header, "▴", self.toggle_collapse,
            **{**rail_options, "fg": blend(RAIL_TEXT, 0.62, RAIL), "size": -10})
        self.collapse_button.pack(side="right", padx=(0, 7))
        self.settings_button = chip(
            self.header, "设置", self.toggle_appearance, **rail_options)
        self.settings_button.pack(side="right", padx=(0, 7))
        self.pin_button = chip(self.header, "", self.toggle_pin, **rail_options)
        self.pin_button.pack(side="right", padx=(0, 7))
        self.update_pin_text()
        self.bar.update_idletasks()
        self.bar_height = max(1, self.bar.winfo_reqheight())
        # The sheet: 3px of printed ink all round, packed so that the bottom and
        # right 8px of the window stay uncovered and show the hard shadow.
        self.sheet = tk.Frame(root, bg=INK, padx=EDGE_W, pady=EDGE_W)
        self.sheet.pack(fill="both", expand=True,
                        padx=(0, SHADOW_W), pady=(0, SHADOW_W))
        # Reserves the title strip inside the sheet, behind the bar, so the
        # content below stays aligned and a collapsed window is fully covered.
        self.spacer = tk.Frame(self.sheet, bg=RAIL, height=self.bar_height)
        self.spacer.pack(fill="x")
        for widget in (self.header, self.brand, self.wordmark, self.dot):
            widget.bind("<ButtonPress-1>", self.window_drag_start)
            widget.bind("<B1-Motion>", self.window_drag)
            widget.bind("<ButtonRelease-1>", lambda e: self.save_window())
        self.shell = tk.Frame(self.sheet, bg=BG)
        self.shell.pack(fill="both", expand=True)
        tabs = tk.Frame(self.shell, bg=LIGHT, padx=10)
        tabs.pack(fill="x")
        # 40px of stock plus the 2px rule packed under it is the 42px the style
        # sheet draws for the tab strip.
        tabs.configure(height=40)
        tabs.pack_propagate(False)
        # Tabs are paper stickers: the active one is filled with the orange
        # accent under a printed edge, the rest sit on the recessed stock. The
        # 1px of top padding settles each sticker on the 43px the style sheet
        # draws; Tk centres a 29px sticker in the 40px strip half a pixel high.
        self.pending_button = Sticker(tabs, "待办事项", lambda: self.switch("pending"),
                                      BG, TAB_IDLE, BORDER, padx=10)
        self.pending_button.pack(side="left", pady=(1, 0))
        self.history_button = Sticker(tabs, "完成日历", lambda: self.switch("history"),
                                      BG, TAB_IDLE, BORDER)
        self.history_button.pack(side="left", padx=(6, 0), pady=(1, 0))
        self.reminder_button = Sticker(tabs, "提醒 0", lambda: self.switch("reminders"),
                                       BG, TAB_IDLE, BORDER)
        self.reminder_button.pack(side="left", padx=(6, 0), pady=(1, 0))
        # "+ 新建" is a sticker with its own printed edge and hard shadow.
        self.add_button = Sticker(tabs, "+ 新建", self.new_task, MARK, MARK_INK, INK,
                                  shadow=INK, padx=10)
        self.add_button.pack(side="right", pady=(1, 0))
        tk.Frame(self.shell, bg=BORDER, height=2).pack(fill="x")
        self.content = tk.Frame(self.shell, bg=BG)
        # The footer is the dark printed strip of the style: status on the left,
        # small label chips on the right.
        footer = tk.Frame(self.shell, bg=BG)
        footer.pack(side="bottom", fill="x")
        band = tk.Frame(footer, bg=RAIL, padx=10)
        band.pack(fill="x")
        band.configure(height=36)
        band.pack_propagate(False)
        self.status = label(band, "本地保存", -11, FOOT_TEXT, RAIL)
        self.status.pack(side="left")
        self.import_button = chip(band, "导入", self.import_data)
        # The right-hand group is drawn one pixel clear of the strip's own
        # padding in the style sheet, so the row of chips starts a pixel in.
        self.import_button.pack(side="right", padx=(0, 1))
        self.export_button = chip(band, "导出", self.export_data)
        self.export_button.pack(side="right", padx=(0, 9))
        self.opacity_button = chip(band, "", self.toggle_appearance)
        self.opacity_button.pack(side="right", padx=(0, 9))
        self.update_opacity_text()
        self.content.pack(fill="both", expand=True)
        # The grip floats over the dark footer strip, so it is printed on the
        # same teal: a label carries its own background, and one left on the
        # desk colour would punch a paper-coloured square through the footer.
        self.grip = label(root, "◢", 8, blend(FOOT_TEXT, 0.22, RAIL), RAIL)
        self.grip.place(relx=1, rely=1, anchor="se",
                        x=-(SHADOW_W + EDGE_W), y=-(SHADOW_W + EDGE_W))
        self.grip.configure(cursor="size_nw_se")
        self.grip.bind("<ButtonPress-1>", self.resize_start)
        self.grip.bind("<B1-Motion>", self.resize_move)
        self.grip.bind("<ButtonRelease-1>", lambda e: self.save_window())
        root.bind("<Map>", self.on_map)
        # Any move or resize of the main window keeps the opaque bar glued on top.
        root.bind("<Configure>", self.on_configure)
        root.bind_all("<MouseWheel>", self.mousewheel)
        root.bind("<Control-n>", lambda e: self.new_task())
        root.bind("<Control-comma>", lambda e: self.show_appearance())
        root.bind("<Escape>", lambda e: self.cancel_drag())
        # The title bar is a separate window, so it needs the same shortcuts.
        self.bar.bind("<Control-n>", lambda e: self.new_task())
        self.bar.bind("<Control-comma>", lambda e: self.show_appearance())
        self.bar.bind("<Escape>", lambda e: self.cancel_drag())
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.report_callback_exception = self.report_error
        self.refresh()
        if store.setting("collapsed", False):
            self.collapse(True)
        self.day_seen = date.today()
        # The first tick comes quickly so a reminder that fell due while the
        # widget was closed is announced soon after launch, not half a minute in.
        self.timer = root.after(3000, self.tick)
        self.taskbar_timer = root.after(200, self.enable_taskbar)
        self.stack_timer = root.after(400, self.watch_stack)
        self.tray = ShellTray(self.present, self.tray_menu)
        self.root.update_idletasks()
        self.place_bar()
        self.bar.deiconify()
        self.enforce_bar_stack()
        # An override-redirect window is shown by Tk without activating it, so on
        # a machine where the widget is not pinned Windows can leave it behind
        # the window that already had focus: only the (always-on-top) title bar
        # stayed visible until the pin was toggled. Re-assert it once, after the
        # first paint has happened.
        self.root.after(150, self.raise_initial_window)

    @staticmethod
    def normalize_opacity(value):
        if type(value) not in (int, float) or not 0.4 <= value <= 1:
            return 1.0
        return float(value)

    def update_opacity_text(self):
        self.opacity_button.configure(text=f"透明度 {round((1 - self.opacity) * 100)}%")

    def set_opacity(self, value):
        self.opacity = self.normalize_opacity(value)
        # Dragging the slider fires once per pixel; applying each step makes the
        # compositor rebuild the whole window every time, so the value is folded
        # into a single update per idle cycle instead.
        if self.alpha_pending is None:
            self.alpha_pending = self.root.after_idle(self.apply_opacity)
        if self.alpha_timer:
            self.root.after_cancel(self.alpha_timer)
        self.alpha_timer = self.root.after(150, self.persist_opacity)

    def apply_opacity(self):
        self.alpha_pending = None
        if self.closed:
            return
        # A fully opaque window that never was translucent needs no -alpha at all.
        if self.opacity < 1.0 or self.opacity_applied:
            self.root.attributes("-alpha", self.opacity)
        self.opacity_applied = self.opacity < 1.0
        self.update_opacity_text()

    def persist_opacity(self):
        if self.alpha_timer:
            self.root.after_cancel(self.alpha_timer)
            self.alpha_timer = None
        if self.alpha_pending is not None:
            self.root.after_cancel(self.alpha_pending)
            self.alpha_pending = None
            self.apply_opacity()
        self.store.set_setting("opacity", self.opacity)

    def show_appearance(self):
        self.cancel_drag()
        if self.appearance:
            raise_modal(self.appearance.win)
        elif self.root.grab_current() is None:
            self.appearance = AppearanceDialog(self)

    def toggle_appearance(self):
        if self.appearance:
            self.appearance.close()
        else:
            self.show_appearance()

    def is_appearance_trigger(self, x, y):
        return any(widget.winfo_rootx() <= x < widget.winfo_rootx() + widget.winfo_width()
                   and widget.winfo_rooty() <= y < widget.winfo_rooty() + widget.winfo_height()
                   for widget in (self.settings_button, self.opacity_button))

    @property
    def page(self):
        return self.pages[self.tab]

    def _page_property(name):
        def getter(self):
            return getattr(self.pages[self.tab], name)

        def setter(self, value):
            setattr(self.pages[self.tab], name, value)

        return property(getter, setter)

    area = _page_property("area")
    task_body = _page_property("task_body")
    cards = _page_property("cards")
    handles = _page_property("handles")
    calendar = _page_property("calendar")
    history_label = _page_property("history_label")
    history_signature = _page_property("history_signature")
    sort_var = _page_property("sort_var")
    sort_selector = _page_property("sort_selector")
    del _page_property

    def toggle_collapse(self):
        self.collapse(not self.collapsed)

    def collapse(self, value):
        """Fold the window up so only the title bar stays visible."""
        value = bool(value)
        if value == self.collapsed or self.closed:
            return
        self.cancel_drag(restore=False)
        if self.appearance:
            self.appearance.close()
        self.root.update_idletasks()
        if value:
            self.expanded_height = self.root.winfo_height()
            self.shell.pack_forget()
            self.grip.place_forget()
            self.collapsed = True
            folded = self.bar_height + 2 * EDGE_W + SHADOW_W
            self.root.minsize(MIN_WIDTH, folded)
            self.root.geometry(f"{self.root.winfo_width()}x{folded}")
        else:
            self.collapsed = False
            self.shell.pack(fill="both", expand=True)
            self.grip.place(relx=1, rely=1, anchor="se",
                            x=-(SHADOW_W + EDGE_W), y=-(SHADOW_W + EDGE_W))
            self.root.minsize(MIN_WIDTH, MIN_HEIGHT)
            self.root.geometry(
                f"{self.root.winfo_width()}x{max(MIN_HEIGHT, self.expanded_height)}")
        self.collapse_button.configure(text="▾" if self.collapsed else "▴")
        self.store.set_setting("collapsed", self.collapsed)
        self.root.update_idletasks()
        self.place_bar()
        self.save_window()

    def preset_size(self, width, height):
        if self.collapsed:
            self.collapse(False)
        left, top, screen_w, screen_h = screen_box(self.root)
        x = max(left, min(self.root.winfo_x(), left + screen_w - width))
        y = max(top, min(self.root.winfo_y(), top + screen_h - height - 40))
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        self.root.update_idletasks()
        self.place_bar()
        self.save_window()

    def enable_taskbar(self):
        if sys.platform != "win32":
            return
        # Override-redirect windows otherwise disappear from the Windows taskbar.
        user32 = ctypes.windll.user32
        user32.GetParent.argtypes = (ctypes.c_void_p,)
        user32.GetParent.restype = ctypes.c_void_p
        hwnd = user32.GetParent(self.root.winfo_id())
        get_style = user32.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else user32.GetWindowLongW
        set_style = user32.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else user32.SetWindowLongW
        get_style.argtypes = (ctypes.c_void_p, ctypes.c_int)
        get_style.restype = ctypes.c_ssize_t
        set_style.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t)
        set_style.restype = ctypes.c_ssize_t
        style = get_style(hwnd, -20)
        set_style(hwnd, -20, (style | 0x40000) & ~0x80)
        user32.SetWindowPos.argtypes = (ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_uint)
        user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0037)

    def report_error(self, kind, value, tb):
        logging.error("UI callback failed", exc_info=(kind, value, tb))
        messagebox.showerror("操作未成功", "操作未能保存，请重试。错误详情已写入本地日志。",
                             parent=self.root)

    @contextmanager
    def native_dialogs(self):
        # Windows file dialogs must not be covered by an always-on-top widget.
        self.root.attributes("-topmost", False)
        self.bar.attributes("-topmost", False)
        try:
            yield
        finally:
            if not self.closed:
                self.root.attributes("-topmost", self.pinned)
                self.bar.attributes("-topmost", self.pinned)
                self.root.lift()
                self.place_bar()

    def export_data(self):
        with self.native_dialogs():
            path = filedialog.asksaveasfilename(
                parent=self.root, title="导出全部待办数据",
                initialfile=f"轻待办备份-{date.today().isoformat()}.json",
                defaultextension=".json", filetypes=[("轻待办备份", "*.json")])
            if not path:
                return
            try:
                count = self.store.export_data(path)
            except (OSError, ValueError, sqlite3.Error) as exc:
                messagebox.showerror("导出失败", str(exc), parent=self.root)
                return
            messagebox.showinfo("导出成功", f"已导出 {count} 条事项（含完成记录）。\n\n{path}",
                                parent=self.root)

    def import_data(self):
        with self.native_dialogs():
            path = filedialog.askopenfilename(
                parent=self.root, title="导入轻待办数据备份",
                filetypes=[("轻待办备份", "*.json")])
            if not path:
                return
            try:
                backup = self.store.read_backup(path)
                pending = sum(t["completed"] is None for t in backup["tasks"])
                completed = len(backup["tasks"]) - pending
                if not messagebox.askyesno(
                    "确认恢复备份",
                    f"备份包含 {pending} 条待办、{completed} 条完成记录。\n\n"
                    "导入将替换当前的全部事项及排序、置顶设置，不是合并。\n"
                    "替换前会自动备份当前数据。是否继续？",
                    parent=self.root, default="no",
                ):
                    return
                count, safety_copy = self.store.restore_backup(backup)
            except (OSError, ValueError, sqlite3.Error) as exc:
                messagebox.showerror("导入失败", f"未能导入，原数据保留。\n\n{exc}",
                                     parent=self.root)
                return
            self.mode = self.store.setting("sort", "created")
            self.pinned = self.store.setting("pinned", True)
            self.opacity = self.normalize_opacity(self.store.setting("opacity", 1.0))
            self.apply_opacity()
            self.update_pin_text()
            self.refresh()
            messagebox.showinfo(
                "导入成功", f"已恢复 {count} 条事项。\n\n导入前的自动备份：\n{safety_copy}",
                parent=self.root,
            )

    def tick(self):
        if date.today() != self.day_seen:
            self.day_seen = date.today()
            self.refresh()
        self.check_reminders()
        self.timer = self.root.after(30000, self.tick)

    def check_reminders(self):
        """Fire every reminder that has come due, then move it to its next turn."""
        now = datetime.now()
        due = self.store.due_reminders(now)
        if not due:
            return
        for reminder in due:
            self.store.reschedule_reminder(
                reminder["id"], reminder["next_at"], reminder["repeat"], now)
        self.notify(*reminder_message(due))
        self.refresh_reminders()

    def refresh_reminders(self):
        """Re-read reminders after an edit, keeping the tab counter accurate."""
        self.reminder_total = self.store.enabled_reminder_count()
        self.update_tab_buttons()
        if self.tab == "reminders":
            self.render_reminders()

    def notify(self, title, text):
        """Announce due reminders on the desktop, with a sound."""
        self.play_sound()
        if self.tray and self.tray.ready:
            self.tray.notify(title, text)
            return
        # Without a notification-area icon there is no balloon to show, so the
        # same text is put in front of the user instead of being dropped.
        self.present()
        messagebox.showinfo(title, text, parent=self.root)

    @staticmethod
    def play_sound():
        if winsound is None:
            return
        try:
            winsound.PlaySound("SystemAsterisk", winsound.SND_ALIAS | winsound.SND_ASYNC)
        except RuntimeError:
            logging.exception("Reminder sound failed")

    def present(self):
        """Bring the widget back from the tray icon or the taskbar."""
        if self.closed:
            return
        if self.root.state() != "normal":
            self.root.deiconify()
        self.bar.deiconify()
        self.root.attributes("-topmost", self.pinned)
        self.bar.attributes("-topmost", self.pinned)
        self.enable_taskbar()
        self.place_bar()
        self.root.lift()
        self.root.focus_force()
        self.enforce_bar_stack()

    def tray_menu(self):
        if self.closed:
            return
        menu = paper_menu(self.root)
        menu.add_command(label="显示轻待办", command=self.present)
        menu.add_separator()
        menu.add_command(label="退出", command=self.close)
        try:
            menu.tk_popup(*(cursor_position() or (0, 0)))
        finally:
            menu.grab_release()

    def update_pin_text(self):
        self.pin_button.configure(text="已置顶" if self.pinned else "置顶")

    def toggle_pin(self):
        self.pinned = not self.pinned
        self.root.attributes("-topmost", self.pinned)
        self.bar.attributes("-topmost", self.pinned)
        self.store.set_setting("pinned", self.pinned)
        self.update_pin_text()
        self.enforce_bar_stack()

    def window_drag_start(self, event):
        self.window_origin = (event.x_root, event.y_root,
                              self.root.winfo_x(), self.root.winfo_y())

    def window_drag(self, event):
        sx, sy, x, y = self.window_origin
        left, top, width, height = screen_box(self.root)
        limit_x = max(80, self.root.winfo_width() - 80)
        nx = min(max(x + event.x_root - sx, left - limit_x), left + width - 80)
        ny = min(max(y + event.y_root - sy, top), top + height - 40)
        self.root.geometry(f"+{nx}+{ny}")
        self.place_bar(nx, ny)

    def resize_start(self, event):
        self.resize_origin = (event.x_root, event.y_root,
                              self.root.winfo_width(), self.root.winfo_height())
        self.resize_target = None

    def resize_move(self, event):
        x, y, w, h = self.resize_origin
        self.resize_target = (max(MIN_WIDTH, w + event.x_root - x),
                              max(MIN_HEIGHT, h + event.y_root - y))
        # Coalesce motion events into one geometry call per idle cycle.
        if self.resize_pending is None:
            self.resize_pending = self.root.after_idle(self.apply_resize)

    def apply_resize(self):
        self.resize_pending = None
        if self.resize_target and not self.closed:
            width, height = self.resize_target
            self.root.geometry(f"{width}x{height}")
            self.place_bar(width=width)

    def place_bar(self, x=None, y=None, width=None):
        """Keeps the opaque title bar exactly over the top of the main window."""
        if self.closed or not self.bar.winfo_exists():
            return
        if x is None:
            x = self.root.winfo_x()
        if y is None:
            y = self.root.winfo_y()
        if width is None:
            width = self.root.winfo_width()
        # The bar sits inside the sheet's printed edge: EDGE_W in from the left
        # and top, and short of both the right edge and the shadow beyond it.
        x += EDGE_W
        y += EDGE_W
        width = max(1, width - SHADOW_W - 2 * EDGE_W)
        # Compare with the bar's real geometry: a request made before the window
        # is mapped can be dropped, and this re-applies it on the next event.
        current = (self.bar.winfo_x(), self.bar.winfo_y(),
                   self.bar.winfo_width(), self.bar.winfo_height())
        if current != (x, y, width, self.bar_height):
            self.bar.geometry(f"{width}x{self.bar_height}+{x}+{y}")
        self.enforce_bar_stack()

    def reshape(self):
        """Re-cut the window outline whenever the sheet changes size.

        SetWindowRgn rebuilds the window on screen and is not worth repeating,
        so nothing happens unless the size really changed.
        """
        size = (self.root.winfo_width(), self.root.winfo_height())
        if size == self.window_shape:
            return
        self.window_shape = size
        round_window(self.root, *size)

    def bar_is_covered(self, bar, main, user32):
        """True when the main window's own pixels sit over the title bar.

        Hit-testing the middle of the bar is far cheaper than re-ordering the
        windows: SetWindowPos on a topmost, see-through window makes the
        compositor rebuild the whole window, and repeating that a few times a
        second is what makes the widget feel sluggish on slower machines.
        """
        rect = wintypes.RECT()
        user32.GetWindowRect.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.RECT))
        user32.GetWindowRect.restype = ctypes.c_int
        if not user32.GetWindowRect(bar, ctypes.byref(rect)):
            return True  # Unknown geometry: re-asserting is the safe choice.
        user32.WindowFromPoint.argtypes = (wintypes.POINT,)
        user32.WindowFromPoint.restype = ctypes.c_void_p
        user32.GetAncestor.argtypes = (ctypes.c_void_p, ctypes.c_uint)
        user32.GetAncestor.restype = ctypes.c_void_p
        centre = wintypes.POINT((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
        hit = user32.WindowFromPoint(centre)
        return bool(hit) and user32.GetAncestor(hit, 2) == main

    def enforce_bar_stack(self):
        """Keep the opaque title bar in front of the main window.

        The two windows are siblings, so Windows orders them freely and
        activating the main window (a click, or the focus_force done while
        dragging a row) raises it above the bar. That buries the bar, hiding its
        buttons and swallowing their clicks.

        When pinned both windows are always-on-top, so the main window can
        simply be dropped just below the bar. When not pinned an active main
        window refuses to be lowered below a sibling, so the bar is raised to the
        front instead -- but only while our own window is in the foreground,
        otherwise an unpinned bar would keep floating over other applications.
        """
        if sys.platform != "win32" or self.closed:
            return
        if not self.bar.winfo_exists() or self.bar.state() != "normal":
            return
        bar = top_level_hwnd(self.bar)
        main = top_level_hwnd(self.root)
        if not bar or not main:
            return
        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint)
        user32.SetWindowPos.restype = ctypes.c_int
        if not self.bar_is_covered(bar, main, user32):
            return
        if self.pinned:
            # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
            user32.SetWindowPos(main, bar, 0, 0, 0, 0, 0x0013)
            return
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        foreground = user32.GetForegroundWindow()
        if foreground and user32.GetAncestor(foreground, 2) in (bar, main):
            # HWND_TOP lifts the bar above the main window in the same band.
            user32.SetWindowPos(bar, None, 0, 0, 0, 0, 0x0013)

    def on_configure(self, event):
        # Configure events from child widgets also reach the toplevel binding.
        if event.widget is self.root:
            self.place_bar()
            # The sheet's rounded corners and the step at the top of its shadow
            # are part of the window outline, so they are re-cut on every resize.
            self.reshape()

    def watch_stack(self):
        """Safety net: an OS-level z-order change (activating the main window,
        restoring it, raising it) can leave the title bar buried underneath it.
        Re-assert the stacking order a few times a second."""
        self.enforce_bar_stack()
        self.stack_timer = self.root.after(400, self.watch_stack)

    def raise_initial_window(self):
        """Put the freshly opened widget in front and repaint it once.

        Tk shows an override-redirect window without activating it, so a widget
        that is not pinned can open behind the window that already had focus --
        only the always-on-top title bar stayed visible until the pin was
        toggled. A plain HWND_TOP cannot lift it there, because Windows refuses
        to raise a window above the foreground one unless the caller holds the
        foreground. A short topmost hop is allowed for a background process, so
        the window is pushed up that way and, when it is not pinned, dropped back
        to the top of the ordinary band straight away.
        """
        if self.closed or sys.platform != "win32" or not self.bar.winfo_exists():
            return
        # Re-assert the saved pin state: a topmost flag set while the window was
        # still hidden can be dropped by the shell.
        self.root.attributes("-topmost", self.pinned)
        self.bar.attributes("-topmost", self.pinned)
        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint)
        user32.SetWindowPos.restype = ctypes.c_int
        topmost = ctypes.c_void_p(-1)   # HWND_TOPMOST
        normal = ctypes.c_void_p(-2)    # HWND_NOTOPMOST
        flags = 0x0013                  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
        main = top_level_hwnd(self.root)
        bar = top_level_hwnd(self.bar) if self.bar.state() == "normal" else None
        # The bar is raised after the body so it stays on top of it.
        for hwnd in (main, bar):
            if not hwnd:
                continue
            user32.SetWindowPos(hwnd, topmost, 0, 0, 0, 0, flags)
            if not self.pinned:
                user32.SetWindowPos(hwnd, normal, 0, 0, 0, 0, flags)
        self.enforce_bar_stack()

    def save_window(self):
        height = self.expanded_height if self.collapsed else self.root.winfo_height()
        self.store.set_setting("window", [
            self.root.winfo_width(), height,
            self.root.winfo_x(), self.root.winfo_y()])

    def minimize(self):
        self.cancel_drag()
        self.save_window()
        self.bar.withdraw()
        self.root.overrideredirect(False)
        self.root.iconify()

    def on_map(self, event):
        if event.widget == self.root and self.root.state() == "normal":
            self.root.after_idle(self.restore_borderless)

    def restore_borderless(self):
        if not self.closed and self.root.state() == "normal":
            self.root.overrideredirect(True)
            self.root.attributes("-topmost", self.pinned)
            # Windows rebuilt the window, so a translucent setting has to be
            # re-applied; a fully opaque one never needs -alpha.
            if self.opacity < 1.0:
                self.root.attributes("-alpha", self.opacity)
            self.enable_taskbar()
            self.place_bar()
            self.bar.attributes("-topmost", self.pinned)
            self.bar.deiconify()
            self.enforce_bar_stack()

    def switch(self, tab):
        if tab == self.tab:
            return
        self.cancel_drag(restore=False)
        self.page.frame.pack_forget()
        self.tab = tab
        if tab in self.pages:
            self.pages[tab].frame.pack(fill="both", expand=True)
        else:
            self.build_page(tab)
        self.update_tab_buttons()

    def set_mode(self, mode):
        self.mode = mode
        self.store.set_setting("sort", mode)
        self.refresh()

    def show_sort_menu(self):
        """Open the sort modes from the printed selector, under its own pill."""
        choices = {"created": "记录时间", "due": "截止日期", "manual": "手动排序"}

        def choose(mode, text):
            self.sort_var.set(text)
            self.set_mode(mode)

        menu = paper_menu(self.root)
        for mode, text in choices.items():
            menu.add_command(label=text, command=lambda m=mode, t=text: choose(m, t))
        frame = self.sort_selector.frame
        try:
            menu.tk_popup(frame.winfo_rootx(),
                          frame.winfo_rooty() + frame.winfo_height())
        finally:
            menu.grab_release()

    def new_task(self):
        self.cancel_drag()
        if self.appearance:
            self.appearance.close()
        if self.root.grab_current() is not None:
            return
        if self.tab == "reminders":
            self.dialog = ReminderDialog(self)
        else:
            self.dialog = TaskDialog(self)

    @staticmethod
    def tab_colors(active):
        """Sticker colours for one tab: filled when active, flat when not."""
        if active:
            return {"face": ACCENT, "ink": ACCENT_TEXT, "edge": INK}
        return {"face": BG, "ink": TAB_IDLE, "edge": BORDER}

    def update_tab_buttons(self):
        self.pending_button.reconfigure(
            text=f"待办 {self.pending_total}", **self.tab_colors(self.tab == "pending"))
        self.history_button.reconfigure(**self.tab_colors(self.tab == "history"))
        self.reminder_button.reconfigure(
            text=f"提醒 {self.reminder_total}", **self.tab_colors(self.tab == "reminders"))
        self.add_button.reconfigure(
            text="+ 新建提醒" if self.tab == "reminders" else "+ 新建")

    def drop_page(self, tab):
        page = self.pages.pop(tab, None)
        if page is not None:
            page.frame.destroy()

    def invalidate_page(self, tab):
        """Drop another tab's cached widgets so they rebuild with fresh data."""
        if tab != self.tab:
            self.drop_page(tab)

    def remove_card(self, task_id):
        """Drop one row in place instead of rebuilding every card.

        Finishing or deleting a task removes a single row and leaves the rest
        untouched, so paying for a full page rebuild -- the dominant cost of a
        click, and far worse on a slower machine -- would be wasted work.
        """
        card = self.cards.pop(task_id, None)
        self.handles.pop(task_id, None)
        if card is not None:
            card.destroy()
        if self.tab == "pending":
            self.pending_total = len(self.cards)
            self.update_tab_buttons()
            if not self.cards:
                self.empty("暂无待办", "点击「新建」记录一件事。")
        self.area.update_region()

    def refresh(self):
        self.cancel_drag(restore=False)
        for tab in list(self.pages):
            self.drop_page(tab)
        self.build_page(self.tab)
        self.update_tab_buttons()

    def build_page(self, tab):
        frame = tk.Frame(self.content, bg=BG)
        self.pages[tab] = TabPage(frame)
        frame.pack(fill="both", expand=True)
        pending = self.store.pending(self.mode)
        self.pending_total = len(pending)
        self.reminder_total = self.store.enabled_reminder_count()
        if tab == "pending":
            # The sort row is the recessed paper strip above the list: the
            # selector on the left, a hint on the right, 30px tall as drawn.
            modes = tk.Frame(frame, bg=LIGHT, padx=12)
            modes.pack(fill="x")
            modes.configure(height=30)
            modes.pack_propagate(False)
            choices = {"created": "记录时间", "due": "截止日期", "manual": "手动排序"}
            self.sort_var = tk.StringVar(value=choices.get(self.mode, "记录时间"))
            # The selector is printed exactly as the style sheet draws it: a
            # pill of 11px text on the recessed strip, not a combo box, whose
            # arrow and inner padding Tk gives no way to take away. Clicking it
            # opens the same three modes in a menu.
            self.sort_selector = Sticker(
                modes, f"{self.sort_var.get()} ▾", self.show_sort_menu,
                BG, TAB_IDLE, BORDER, padx=10, pady=2, font=(FONT, -11))
            self.sort_selector.pack(side="left")
            self.sort_var.trace_add(
                "write",
                lambda *_: self.sort_selector.reconfigure(text=f"{self.sort_var.get()} ▾"))
            label(modes, "拖动 ≡ 排序", -11, MUTED, LIGHT).pack(side="right")
            self.area = ScrollArea(frame)
            self.area.pack(fill="both", expand=True)
            self.task_body = self.area.list
            if not pending:
                self.empty("暂无待办", "点击「新建」记录一件事。")
            for task in pending:
                self.make_card(task)
        elif tab == "history":
            # Calendar and records share one scroll surface at small window heights.
            self.area = ScrollArea(frame)
            self.area.pack(fill="both", expand=True)
            self.calendar = MonthGrid(
                self.area.list, self.selected_day, self.select_day, self.store.month_counts)
            self.calendar.pack(fill="x")
            heading = tk.Frame(self.area.list, bg=BG)
            heading.pack(fill="x", pady=(5, 3))
            self.history_label = label(heading, "", 9)
            self.history_label.pack(side="left")
            button(heading, "今天", lambda: self.select_day(date.today(), True),
                   bg=LIGHT, fg=GREEN, padx=8, pady=2,
                   highlightthickness=1, highlightbackground=BORDER).pack(side="right")
            self.task_body = tk.Frame(self.area.list, bg=BG)
            self.task_body.pack(fill="x")
            self.render_history()
        else:
            hint = tk.Frame(frame, bg=LIGHT, padx=12)
            hint.pack(fill="x")
            hint.configure(height=30)
            hint.pack_propagate(False)
            label(hint, "到点弹出系统提示，双击可编辑。", -11, MUTED, LIGHT).pack(side="left")
            self.area = ScrollArea(frame)
            self.area.pack(fill="both", expand=True)
            self.task_body = self.area.list
            self.render_reminders()

    def render_reminders(self):
        for child in self.task_body.winfo_children():
            child.destroy()
        reminders = self.store.reminders()
        if not reminders:
            self.empty("暂无提醒", "点击「+ 新建提醒」添加一件事。")
        for reminder in reminders:
            self.make_reminder_card(reminder)
        self.area.update_region()

    def make_reminder_card(self, reminder):
        reminder_id = reminder["id"]
        enabled = bool(reminder["enabled"])
        wrap, frame = paper_card(self.task_body)
        # The card's own 3px of hard shadow sits below it, so only 3 more
        # pixels are needed to make the 6px gap the style sheet draws.
        wrap.pack(fill="x", pady=(0, 3))
        ring = check_ring(frame, CARD, GREEN if enabled else MUTED,
                          lambda: self.toggle_reminder(reminder_id, not enabled))
        ring.pack(side="left", padx=(0, 9))
        text = tk.Frame(frame, bg=CARD)
        text.pack(side="left", fill="x", expand=True)
        title = label(text, reminder["title"], -12, INK if enabled else MUTED, CARD,
                      anchor="w", justify="left", wraplength=int(200 * DPI_SCALE))
        title.pack(fill="x")
        if enabled:
            moment = datetime.fromisoformat(reminder["next_at"])
            detail = (f"{REPEAT_LABELS.get(reminder['repeat'], '不重复')}"
                      f"  ·  下次 {moment:%Y-%m-%d %H:%M}")
            late = moment <= datetime.now()
            color = RED if late else MUTED
        else:
            detail, color, late = "已停用，点击左侧圆点重新开启", MUTED, False
        subtitle = label(text, detail, -10, color, CARD, anchor="w", bold=late)
        subtitle.pack(fill="x", pady=(4, 0))
        for widget in (wrap, frame, text, title, subtitle):
            widget.bind("<Double-Button-1>", lambda e, r=reminder: self.edit_reminder(r))
            widget.bind("<Button-3>", lambda e, r=reminder: self.reminder_menu(e, r))

    def edit_reminder(self, reminder):
        self.cancel_drag()
        if self.appearance:
            self.appearance.close()
        if self.root.grab_current() is None:
            self.dialog = ReminderDialog(self, reminder)

    def reminder_menu(self, event, reminder):
        enabled = bool(reminder["enabled"])
        menu = paper_menu(self.root)
        menu.add_command(label="编辑提醒", command=lambda: self.edit_reminder(reminder))
        menu.add_command(label="停用提醒" if enabled else "启用提醒",
                         command=lambda: self.toggle_reminder(reminder["id"], not enabled))
        menu.add_separator()
        menu.add_command(label="删除提醒", command=lambda: self.delete_reminder(reminder))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def toggle_reminder(self, reminder_id, enabled):
        self.store.set_reminder_enabled(reminder_id, enabled)
        self.refresh_reminders()

    def delete_reminder(self, reminder):
        if messagebox.askyesno("删除提醒", "确定永久删除这条提醒吗？", parent=self.root):
            self.store.delete_reminder(reminder["id"])
            self.refresh_reminders()

    def empty(self, title, subtitle):
        label(self.task_body, title, 10, GREEN, bold=True).pack(pady=(18, 5))
        label(self.task_body, subtitle, 8, MUTED, wraplength=int(210 * DPI_SCALE)).pack(pady=3)

    def select_day(self, day, refresh=False):
        self.selected_day = day
        if self.tab != "history":
            return
        self.calendar.set_selected(day)
        if refresh and (self.calendar.year, self.calendar.month) != (day.year, day.month):
            self.calendar.year, self.calendar.month = day.year, day.month
            self.calendar.render()
        self.render_history()

    def render_history(self):
        tasks = self.store.completed_on(self.selected_day.isoformat())
        self.history_label.configure(text=f"{self.selected_day:%m 月 %d 日} · 完成 {len(tasks)} 项")
        signature = tuple((t["id"], t["title"], t["due"], t["created"], t["completed"])
                          for t in tasks)
        if signature == self.history_signature:
            return
        # Build the replacement offscreen, leaving the calendar and scroll position intact.
        old_body = self.task_body
        self.task_body = tk.Frame(self.area.list, bg=BG)
        self.cards, self.handles = {}, {}
        if not tasks:
            self.empty("当日暂无完成记录", "完成事项会自动归档到当天。")
        for task in tasks:
            self.make_card(task, completed=True)
        old_body.pack_forget()
        self.task_body.pack(fill="x")
        old_body.destroy()
        self.history_signature = signature

    def make_card(self, task, completed=False):
        task_id = task["id"]
        # The ring and the detail line carry the same status colour, so a card
        # can be read from across the room before any of the text is parsed.
        warn = False
        if completed:
            detail = f"完成于 {task['completed'][11:16]}  ·  点击圆点撤回"
            ring, sheet, color = MUTED, CARD, MUTED
        elif task["due"]:
            days = (date.fromisoformat(task["due"]) - date.today()).days
            state = f"逾期 {-days} 天" if days < 0 else "今天截止" if days == 0 else f"还剩 {days} 天"
            detail = f"{task['due']}  ·  {state}"
            ring = RED if days < 0 else ACCENT if days == 0 else GREEN
            # Only the item that falls due today is printed on the warm sheet,
            # exactly as the style sample tints it; a late item keeps the white
            # sheet and turns both its ring and its detail line brick red.
            sheet = TINT if days == 0 else CARD
            warn = days <= 0
            color = RED if warn else MUTED
        else:
            detail = f"记录于 {task['created'][:10]}  ·  无截止日期"
            ring, sheet, color = MARK, CARD, MUTED
        wrap, frame = paper_card(self.task_body, sheet if sheet != CARD else None)
        # The card's own 3px of hard shadow sits below it, so only 3 more
        # pixels are needed to make the 6px gap the style sheet draws.
        wrap.pack(fill="x", pady=(0, 3))
        self.cards[task_id] = wrap
        check = check_ring(
            frame, sheet, ring,
            (lambda: self.restore(task_id)) if completed else (lambda: self.finish(task_id)))
        check.pack(side="left", padx=(0, 9))
        if not completed:
            handle = label(frame, "≡", -12, blend(INK, 0.42, sheet), sheet,
                           cursor="fleur")
            handle.pack(side="right", padx=(9, 0))
            handle.bind("<ButtonPress-1>", lambda e, i=task_id: self.drag_start(e, i))
            handle.bind("<B1-Motion>", self.drag_move)
            handle.bind("<ButtonRelease-1>", self.drag_end)
            self.handles[task_id] = handle
        text = tk.Frame(frame, bg=sheet)
        text.pack(side="left", fill="x", expand=True)
        title = label(text, task["title"], -12, MUTED if completed else INK, sheet,
                      anchor="w", justify="left", wraplength=int(200 * DPI_SCALE))
        title.pack(fill="x")
        # Tk sets a bold line a pixel shorter than a plain one at the same size,
        # so a card whose detail line is a warning would come out a pixel taller
        # than its neighbours and every card below it would drift. The detail
        # line therefore gets a box of its own, fixed at the height the style
        # sheet draws, and the text is centred inside it.
        line = tk.Frame(text, bg=sheet, height=16, bd=0, highlightthickness=0)
        line.pack(fill="x", pady=(1, 0))
        line.pack_propagate(False)
        # The style sheet fades an ordinary detail line to 72% and prints a
        # warning one at full strength, so only the calm line is mixed back
        # into the sheet it sits on.
        subtitle = label(line, detail, -10, color if warn else blend(color, 0.72, sheet),
                         sheet, anchor="w", justify="left", bold=warn)
        subtitle.pack(fill="both", expand=True)

        def resize_text(event, title=title, subtitle=subtitle, last=[0]):
            # Re-wrapping on every Configure forces another layout pass per card.
            width = max(100, event.width)
            if width != last[0]:
                last[0] = width
                title.configure(wraplength=width)
                subtitle.configure(wraplength=width)

        text.bind("<Configure>", resize_text)
        for widget in (wrap, frame, text, title, subtitle):
            widget.bind("<Double-Button-1>", lambda e, t=task: self.edit_task(t))
            widget.bind("<Button-3>", lambda e, t=task: self.context_menu(e, t))

    def edit_task(self, task):
        self.cancel_drag()
        if self.appearance:
            self.appearance.close()
        self.dialog = TaskDialog(self, task)

    def context_menu(self, event, task):
        menu = paper_menu(self.root)
        menu.add_command(label="编辑事项", command=lambda: self.edit_task(task))
        menu.add_command(label="撤回完成" if task["completed"] else "标记完成",
                         command=lambda: self.restore(task["id"]) if task["completed"]
                         else self.finish(task["id"]))
        menu.add_separator()
        menu.add_command(label="删除事项", command=lambda: self.delete_task(task))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def delete_task(self, task):
        if messagebox.askyesno("删除事项", "确定永久删除这条事项吗？", parent=self.root):
            self.cancel_drag(restore=False)
            self.store.delete(task["id"])
            if self.tab == "history":
                self.invalidate_page("pending")
                self.render_history()
            else:
                self.remove_card(task["id"])
                self.invalidate_page("history")

    def finish(self, task_id):
        self.cancel_drag(restore=False)
        self.store.complete(task_id)
        # The row leaves the list, so the remaining cards stay exactly as they are.
        self.remove_card(task_id)
        self.invalidate_page("history")

    def restore(self, task_id):
        self.cancel_drag(restore=False)
        self.store.restore(task_id)
        self.invalidate_page("pending")
        # The task returns to the pending list, so its counter has to grow again.
        self.pending_total = len(self.store.pending(self.mode))
        self.update_tab_buttons()
        # Only the completed list lost a row; the month grid above it is unchanged.
        self.render_history()

    def drag_start(self, event, task_id):
        self.cancel_drag()
        if self.tab != "pending" or task_id not in self.cards:
            return
        self.drag_id = task_id
        self.drag_y = event.y_root
        self.drag_pointer_y = event.y_root
        self.drag_moved = False
        self.drag_order = list(self.cards)
        self.drag_original = list(self.cards)
        self.root.focus_force()
        self.enforce_bar_stack()
        # Remember the drawn edge so a tinted card goes back to its own colour.
        self.drag_edge = self.cards[task_id].edge.cget("highlightbackground")
        self.cards[task_id].edge.configure(highlightbackground=GREEN)

    def drag_move(self, event):
        if self.drag_id is None:
            return
        self.drag_pointer_y = event.y_root
        if abs(event.y_root - self.drag_y) > 4:
            self.drag_moved = True
        if not self.drag_moved:
            return
        self.drag_scroll_step()
        self.preview_drag(event.y_root)
        if self.drag_timer is None:
            self.drag_timer = self.root.after(60, self.drag_autoscroll)

    def drag_scroll_step(self):
        canvas = self.area.canvas
        top = canvas.winfo_rooty()
        bottom = top + canvas.winfo_height()
        if self.drag_pointer_y < top + 20:
            self.area.scroll(-1)
        elif self.drag_pointer_y > bottom - 20:
            self.area.scroll(1)

    def drag_autoscroll(self):
        self.drag_timer = None
        if self.drag_id is None:
            return
        self.drag_scroll_step()
        self.preview_drag(self.drag_pointer_y)
        self.drag_timer = self.root.after(60, self.drag_autoscroll)

    def set_drag_order(self, order):
        moved_id = self.drag_id
        if moved_id is None or order == self.drag_order:
            return
        index = order.index(moved_id)
        frame = self.cards[moved_id]
        # Repack only the dragged row; its widgets and implicit mouse capture stay alive.
        if index + 1 < len(order):
            frame.pack_configure(before=self.cards[order[index + 1]])
        elif index:
            frame.pack_configure(after=self.cards[order[index - 1]])
        self.cards = {task_id: self.cards[task_id] for task_id in order}
        self.drag_order = list(order)
        self.task_body.update_idletasks()

    def preview_drag(self, pointer_y):
        if self.drag_id is None:
            return
        self.task_body.update_idletasks()
        ids = [i for i in self.drag_order if i != self.drag_id]
        index = len(ids)
        for j, task_id in enumerate(ids):
            card = self.cards[task_id]
            if pointer_y < card.winfo_rooty() + card.winfo_height() / 2:
                index = j
                break
        ids.insert(index, self.drag_id)
        self.set_drag_order(ids)
        self.status.configure(text=f"第 {index + 1}/{len(ids)} 位")

    def drag_end(self, event):
        if self.drag_id is None:
            return
        try:
            if self.drag_moved:
                self.preview_drag(event.y_root)
                self.store.reorder(self.drag_order)
                self.mode = "manual"
                self.sort_var.set("手动排序")
        except Exception:
            self.cancel_drag()
            raise
        self.cancel_drag(restore=False)

    def cancel_drag(self, restore=True):
        if self.drag_timer:
            self.root.after_cancel(self.drag_timer)
            self.drag_timer = None
        if self.drag_id is not None and self.drag_id in self.cards:
            if restore and set(self.drag_original) == set(self.cards):
                self.set_drag_order(self.drag_original)
            self.cards[self.drag_id].edge.configure(highlightbackground=self.drag_edge)
            self.area.update_region()
        self.drag_id = None
        self.drag_order = []
        self.drag_original = []
        self.status.configure(text="本地保存")

    def mousewheel(self, event):
        if self.root.grab_current() is not None:
            return
        # Scroll only the task area, not the calendar or title controls.
        widget = self.root.winfo_containing(event.x_root, event.y_root)
        while widget is not None:
            if widget == self.area:
                self.area.scroll(-int(event.delta / 120))
                break
            widget = getattr(widget, "master", None)

    def close(self):
        if self.closed:
            return
        if self.appearance:
            self.appearance.close()
        self.cancel_drag()
        self.persist_opacity()
        self.save_window()
        self.closed = True
        if self.resize_pending:
            self.root.after_cancel(self.resize_pending)
            self.resize_pending = None
        # A stale timer id (its callback already ran or was cancelled) would make
        # after_cancel raise and leave the window open, so cancel defensively.
        for timer in (self.timer, self.taskbar_timer, getattr(self, "stack_timer", None),
                      self.alpha_pending):
            if timer is not None:
                try:
                    self.root.after_cancel(timer)
                except (ValueError, tk.TclError):
                    pass
        if self.tray:
            self.tray.destroy()
            self.tray = None
        self.store.close()
        self.root.destroy()


def main():
    mutex = None
    kernel = None
    if sys.platform == "win32":
        # One writer/window per Windows session avoids conflicting manual orders.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        mutex = kernel.CreateMutexW(None, False, "Local\\LightTodo.Desktop.1")
        if not mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == 183:
            user32 = ctypes.windll.user32
            user32.FindWindowW.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p)
            user32.FindWindowW.restype = ctypes.c_void_p
            hwnd = user32.FindWindowW(None, "轻待办")
            if hwnd:
                user32.ShowWindow.argtypes = (ctypes.c_void_p, ctypes.c_int)
                user32.SetForegroundWindow.argtypes = (ctypes.c_void_p,)
                user32.ShowWindow(hwnd, 9)
                user32.SetForegroundWindow(hwnd)
            kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
            kernel.CloseHandle(mutex)
            return
    data = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "LightTodo"
    data.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=data / "error.log", level=logging.ERROR,
                        format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LightTodo.Desktop.1")
    # Declared before any window exists, so Windows never bitmap-stretches us.
    enable_dpi_awareness()
    root = tk.Tk()
    setup_dpi(root)
    load_window_icon(root)          # the taskbar button uses this bitmap
    try:
        TaskApp(root, Store(data / "tasks.sqlite3"))
        root.mainloop()
    except Exception:
        logging.exception("Startup failed")
        messagebox.showerror("轻待办", f"启动失败，请查看日志：\n{data / 'error.log'}", parent=root)
        root.destroy()
        raise
    finally:
        if mutex:
            kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
            kernel.CloseHandle(mutex)


if __name__ == "__main__":
    main()
