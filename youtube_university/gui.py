"""Tkinter desktop interface for YouTube University.

Threading model: Tk widgets are only touched on the main thread. Long tasks
(book search, playlist creation/updates, Google sign-in) run on worker
threads that push events into ``self.events``; ``_poll_events`` drains the
queue from the Tk event loop and updates the UI.
"""

from __future__ import annotations

import logging
import os
import queue
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import __version__, app_updates, config, library, telegram
from .isbn import clean_isbn, load_isbn_file, normalize_isbn, parse_isbn_list, same_isbn
from .models import Book, PlaylistRecord, Video, format_timestamp
from .playlist_engine import BuildOptions, CancelledError, EngineError, PlaylistEngine
from .storage import Storage
from .topics import MAX_CUSTOM_TOPICS, parse_topic_list
from .updater import AutoUpdater, describe_next_due, next_due_time
from .youtube_api import ClientSecretMissing, NotSignedIn, QuotaExceeded, YouTubeError

# ---------------------------------------------------------------------------
# Palette & fonts
# ---------------------------------------------------------------------------

BG = "#111318"
PANEL = "#191c23"
PANEL_HI = "#222734"
FIELD = "#0e1015"
TEXT = "#e8eaed"
MUTED = "#9aa1ad"
ACCENT = "#e5484d"
ACCENT_ACTIVE = "#c93a3f"
GREEN = "#3fb950"
AMBER = "#d29922"
BORDER = "#2a2f3a"
CARD_SELECTED_BG = "#2b1d22"  # Library card background when selected (accent tint)

FONT = ("Segoe UI", 10)
FONT_SMALL = ("Segoe UI", 9)
FONT_BOLD = ("Segoe UI", 10, "bold")
FONT_TITLE = ("Segoe UI", 17, "bold")
FONT_MONO = ("Consolas", 9)

PRIVACY_CHOICES = ("private", "unlisted", "public")


def _asset_path(name: str) -> Optional[Path]:
    """Locate a branding asset (icon, logo) in a source checkout or a frozen build."""
    for parts in (("assets", name), ("packaging", "assets", name)):
        path = config.resource_path(*parts)
        if path.exists():
            return path
    return None


def _fmt_views(count: int) -> str:
    try:
        count = int(count)
    except (TypeError, ValueError):
        return "0"
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}K"
    return str(count)


class App:
    """The YouTube University main window."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.storage = Storage()
        self.settings: dict[str, Any] = self.storage.load_settings()
        self.engine = PlaylistEngine(storage=self.storage, settings=self.settings)

        # ---- state ---------------------------------------------------------
        self.events: queue.Queue = queue.Queue()
        self.search_results: list[Book] = []
        self.selected_books: list[Book] = []
        self.playlists: list[PlaylistRecord] = []
        self.signed_in: bool = False
        self.channel: Optional[dict[str, Any]] = None
        self._worker: Optional[threading.Thread] = None
        self._cancel_event: Optional[threading.Event] = None
        self._busy_label: str = ""
        self._busy_on_success: Optional[Callable[[Any], None]] = None
        self._last_progress_message: str = ""
        self._name_autofilled: bool = True
        self._busy_widgets: list[tk.Widget] = []
        self._details_playlist_id: Optional[str] = None
        self._updater: Optional[AutoUpdater] = None
        self._logo_images: list[tk.PhotoImage] = []  # keep references alive

        # ---- Library tab (cover gallery) state ---------------------------------
        self.library_books: list[Book] = []
        self.library_filtered: list[Book] = []
        self.library_selected: set[str] = set()
        self._library_cards: dict[str, dict[str, Any]] = {}
        self._library_images: dict[str, tk.PhotoImage] = {}
        self._library_no_cover: set[str] = set()
        self._library_cover_requests: set[str] = set()
        self._library_columns: int = 0
        self._library_signature: Optional[tuple[Any, ...]] = None
        self._library_built: bool = False
        self._cover_queue: queue.Queue = queue.Queue()
        self._cover_threads: list[threading.Thread] = []

        # ---- tk vars ---------------------------------------------------------
        self.search_var = tk.StringVar()
        self.name_var = tk.StringVar()
        self.videos_per_topic_var = tk.StringVar(value=str(self.settings.get("videos_per_topic", 10)))
        self.max_videos_var = tk.StringVar(value=str(self.settings.get("max_videos", 100)))
        self.min_minutes_var = tk.StringVar(value=str(max(0, int(self.settings.get("min_duration_seconds", 180)) // 60)))
        self.privacy_var = tk.StringVar(value=str(self.settings.get("privacy", "unlisted")))
        self.publish_var = tk.BooleanVar(value=True)
        self.topics_count_var = tk.StringVar(value="")
        self.library_filter_var = tk.StringVar()
        self.library_info_var = tk.StringVar(value="")
        self.account_var = tk.StringVar(value="Not signed in")
        self.status_var = tk.StringVar(value="Ready.")
        self.playlists_info_var = tk.StringVar(value="")
        self.signin_button_var = tk.StringVar(value="Sign in with Google")

        root.title(f"{config.APP_NAME} {__version__}")
        root.configure(bg=BG)
        root.geometry("1280x860")
        root.minsize(1060, 700)
        # Cover size for the Library gallery follows the display scaling.
        try:
            scale = max(1.0, float(root.winfo_fpixels("1i")) / 96.0)
        except Exception:  # pragma: no cover - depends on the display
            scale = 1.0
        self._cover_w = int(round(120 * scale))
        self._cover_h = int(round(180 * scale))

        self._build_style()
        self._apply_branding()
        self._build_ui()
        self._bind_shortcuts()

        # ---- initial data & background services -------------------------------
        self._refresh_playlists()
        self._set_progress_bar(0.0)
        self.root.after(150, self._initial_library_load)
        self._check_auth_async()

        self._updater = AutoUpdater(
            self.engine, on_event=lambda level, msg: self.events.put(("autoupdate", level, msg))
        )
        self._updater.start()

        self.root.after(80, self._poll_events)
        self.root.after(3500, self._auto_check_updates)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ==================================================================
    # Styling
    # ==================================================================
    def _build_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:  # pragma: no cover
            pass

        style.configure(".", background=BG, foreground=TEXT, font=FONT, borderwidth=0)
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("Header.TFrame", background="#0c0e12")
        style.configure("Header.TLabel", background="#0c0e12")
        style.configure("Card.TFrame", background=PANEL, relief="flat")

        style.configure("TLabel", background=BG, foreground=TEXT, font=FONT)
        style.configure("Panel.TLabel", background=PANEL, foreground=TEXT)
        style.configure("Muted.TLabel", background=BG, foreground=MUTED, font=FONT_SMALL)
        style.configure("PanelMuted.TLabel", background=PANEL, foreground=MUTED, font=FONT_SMALL)
        style.configure("Section.TLabel", background=PANEL, foreground=TEXT, font=FONT_BOLD)
        style.configure("Title.TLabel", background="#0c0e12", foreground=TEXT, font=FONT_TITLE)
        style.configure("DialogTitle.TLabel", background=PANEL, foreground=TEXT, font=("Segoe UI", 14, "bold"))
        style.configure("Subtitle.TLabel", background="#0c0e12", foreground=MUTED, font=FONT_SMALL)
        style.configure("Account.TLabel", background="#0c0e12", foreground=AMBER, font=FONT_SMALL)
        style.configure("AccountOn.TLabel", background="#0c0e12", foreground=GREEN, font=FONT_SMALL)

        # Buttons
        style.configure(
            "TButton",
            background="#262b37", foreground=TEXT, font=FONT, padding=(12, 6),
            borderwidth=0, focusthickness=0, relief="flat",
        )
        style.map(
            "TButton",
            background=[("disabled", "#1b1f28"), ("pressed", "#333a49"), ("active", "#323948")],
            foreground=[("disabled", "#5b6270")],
        )
        style.configure(
            "Accent.TButton",
            background=ACCENT, foreground="#ffffff", font=FONT_BOLD, padding=(16, 9), borderwidth=0,
        )
        style.map(
            "Accent.TButton",
            background=[("disabled", "#5a2a2d"), ("pressed", ACCENT_ACTIVE), ("active", "#f05a5f")],
            foreground=[("disabled", "#b9a2a3")],
        )
        style.configure("Small.TButton", padding=(8, 4), font=FONT_SMALL)
        style.configure("Header.TButton", background="#1d222c", foreground=TEXT, padding=(12, 6))
        style.map("Header.TButton", background=[("active", "#2a3140"), ("pressed", "#333a49")])

        # Inputs
        for name in ("TEntry", "TCombobox", "TSpinbox"):
            style.configure(
                name,
                fieldbackground=FIELD, background=FIELD, foreground=TEXT,
                insertcolor=TEXT, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                arrowcolor=MUTED, padding=(6, 5), relief="flat",
            )
            style.map(
                name,
                fieldbackground=[("readonly", FIELD), ("disabled", "#15171d")],
                foreground=[("disabled", "#5b6270")],
                bordercolor=[("focus", ACCENT)],
                lightcolor=[("focus", ACCENT)],
                darkcolor=[("focus", ACCENT)],
                selectbackground=[("readonly", FIELD)],
                selectforeground=[("readonly", TEXT)],
            )
        style.configure("TSpinbox", arrowsize=12)
        self.root.option_add("*TCombobox*Listbox.background", PANEL_HI)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")

        style.configure("TCheckbutton", background=PANEL, foreground=TEXT, font=FONT, focuscolor=PANEL)
        style.map(
            "TCheckbutton",
            background=[("active", PANEL)],
            indicatorcolor=[("selected", ACCENT), ("active", "#3a4150")],
            foreground=[("disabled", "#5b6270")],
        )

        # Notebook
        style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(8, 6, 8, 0))
        style.configure(
            "TNotebook.Tab", background=BG, foreground=MUTED, font=FONT, padding=(18, 9),
            borderwidth=0, focuscolor=BG,
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", PANEL), ("active", "#15181f")],
            foreground=[("selected", TEXT)],
            expand=[("selected", (0, 0, 0, 0))],
        )

        # Treeview
        style.configure(
            "Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT,
            rowheight=27, font=FONT, borderwidth=0, relief="flat",
        )
        style.map(
            "Treeview",
            background=[("selected", "#4a2226")],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "Treeview.Heading", background="#20242e", foreground=MUTED, font=("Segoe UI", 9, "bold"),
            relief="flat", padding=(6, 6), borderwidth=0,
        )
        style.map("Treeview.Heading", background=[("active", "#272c38")])

        # Scrollbars
        style.configure(
            "TScrollbar", background="#2a303c", troughcolor=PANEL, bordercolor=PANEL,
            arrowcolor=MUTED, borderwidth=0, relief="flat",
        )
        style.map("TScrollbar", background=[("active", "#3a4152")])

        # Progress bar
        style.configure(
            "Horizontal.TProgressbar", background=ACCENT, troughcolor="#232833",
            bordercolor=PANEL, lightcolor=ACCENT, darkcolor=ACCENT, thickness=8,
        )

    def _make_text(self, parent: tk.Widget, height: int = 8, mono: bool = False, bg: str = PANEL) -> tk.Text:
        widget = tk.Text(
            parent, height=height, wrap="word", bg=bg, fg=TEXT, insertbackground=TEXT,
            relief="flat", borderwidth=0, highlightthickness=0, padx=10, pady=8,
            font=FONT_MONO if mono else FONT_SMALL, spacing1=1, spacing3=2,
            selectbackground="#4a2226", selectforeground="#ffffff",
        )
        widget.configure(state="disabled")
        return widget

    @staticmethod
    def _set_text(widget: tk.Text, content: str, tags: Optional[dict[str, str]] = None) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        if tags:
            for text, tag in tags.items():
                widget.insert("end", text, tag)
        else:
            widget.insert("end", content)
        widget.configure(state="disabled")

    # ==================================================================
    # Layout
    # ==================================================================
    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        self._build_header()

        notebook = ttk.Notebook(self.root)
        notebook.grid(row=1, column=0, sticky="nsew", padx=10, pady=(8, 4))
        self.notebook = notebook

        self.find_tab = ttk.Frame(notebook, style="Panel.TFrame", padding=(12, 12))
        self.library_tab = ttk.Frame(notebook, style="Panel.TFrame", padding=(12, 12))
        self.playlists_tab = ttk.Frame(notebook, style="Panel.TFrame", padding=(12, 12))
        notebook.add(self.find_tab, text="  Find Textbooks  ")
        notebook.add(self.library_tab, text="  Library  ")
        notebook.add(self.playlists_tab, text="  My Playlists  ")
        notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

        self._build_find_tab(self.find_tab)
        self._build_library_tab(self.library_tab)
        self._build_playlists_tab(self.playlists_tab)
        self._build_status_bar()

    def _on_tab_changed(self, _event: Any = None) -> None:
        """Refresh the Library gallery when its tab is opened."""
        try:
            current = self.notebook.select()
        except (tk.TclError, AttributeError):
            return
        if current == str(self.library_tab) and hasattr(self, "library_canvas"):
            self._refresh_library()

    def _apply_branding(self) -> None:
        """Give the main window the app icon: multi-size .ico on Windows, PNG elsewhere."""
        ico = _asset_path("app.ico")
        if ico is not None and sys.platform == "win32":
            try:
                self.root.iconbitmap(default=str(ico))
                return
            except tk.TclError:
                pass
        self._set_png_icon(self.root)

    def _set_png_icon(self, win: tk.Misc) -> None:
        png = _asset_path("logo-64.png") or _asset_path("logo.png")
        if png is None:
            return
        try:
            image = tk.PhotoImage(file=str(png), master=win)
        except (tk.TclError, RuntimeError):
            return
        self._logo_images.append(image)
        try:
            win.iconphoto(True, image)
        except tk.TclError:
            pass

    def _set_dialog_icon(self, win: tk.Toplevel) -> None:
        """Give a dialog the app icon (the root default is not always inherited)."""
        ico = _asset_path("app.ico")
        if ico is not None and sys.platform == "win32":
            try:
                win.iconbitmap(str(ico))
                return
            except tk.TclError:
                pass
        if self._logo_images:
            try:
                win.iconphoto(False, *self._logo_images)
            except tk.TclError:
                pass

    def _load_logo(self, size: int = 64) -> Optional[tk.PhotoImage]:
        """Load the header logo (64 px PNG, falling back to a subsampled master)."""
        path = _asset_path("logo-64.png")
        if path is not None and size <= 64:
            try:
                image = tk.PhotoImage(file=str(path), master=self.root)
                self._logo_images.append(image)
                return image
            except tk.TclError:
                pass
        master = _asset_path("logo.png")
        if master is None:
            return None
        try:
            image = tk.PhotoImage(file=str(master), master=self.root)
            factor = max(1, round(512 / max(1, size)))
            if factor > 1:
                image = image.subsample(factor, factor)
        except tk.TclError:
            return None
        self._logo_images.append(image)
        return image

    def _build_header(self) -> None:
        wrap = ttk.Frame(self.root, style="Header.TFrame")
        wrap.grid(row=0, column=0, sticky="ew")
        wrap.columnconfigure(0, weight=1)
        header = ttk.Frame(wrap, style="Header.TFrame", padding=(18, 10))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(1, weight=1)
        tk.Frame(wrap, bg="#1f2532", height=1).grid(row=1, column=0, sticky="ew")  # hairline under the header

        brand = ttk.Frame(header, style="Header.TFrame")
        brand.grid(row=0, column=0, sticky="w")
        logo = self._load_logo(64)
        if logo is not None:
            ttk.Label(brand, image=logo, style="Header.TLabel").grid(
                row=0, column=0, rowspan=2, sticky="w", padx=(0, 14)
            )
        text_col = 1 if logo is not None else 0
        ttk.Label(brand, text="YouTube University", style="Title.TLabel").grid(row=0, column=text_col, sticky="w")
        ttk.Label(
            brand, text="Turn textbooks into living YouTube playlists",
            style="Subtitle.TLabel",
        ).grid(row=1, column=text_col, sticky="w", pady=(2, 0))

        account = ttk.Frame(header, style="Header.TFrame")
        account.grid(row=0, column=2, sticky="e")
        self.account_label = ttk.Label(account, textvariable=self.account_var, style="Account.TLabel")
        self.account_label.grid(row=0, column=0, padx=(0, 10))
        self.signin_button = ttk.Button(
            account, textvariable=self.signin_button_var, style="Header.TButton", command=self._on_signin_clicked
        )
        self.signin_button.grid(row=0, column=1, padx=(0, 6))
        self.updates_button = ttk.Button(
            account, text="Check for updates", style="Header.TButton", command=self._on_check_updates_clicked
        )
        self.updates_button.grid(row=0, column=2, padx=(0, 6))
        self.settings_button = ttk.Button(account, text="⚙ Settings", style="Header.TButton", command=self._open_settings)
        self.settings_button.grid(row=0, column=3)

    # ------------------------------------------------------------------
    def _build_find_tab(self, tab: ttk.Frame) -> None:
        tab.columnconfigure(0, weight=3, uniform="split")
        tab.columnconfigure(1, weight=2, uniform="split")
        tab.rowconfigure(1, weight=1)
        tab.rowconfigure(2, weight=0)

        # --- search bar -------------------------------------------------------
        bar = ttk.Frame(tab, style="Panel.TFrame")
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        bar.columnconfigure(1, weight=1)
        ttk.Label(bar, text="Search textbooks", style="Section.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.search_entry = ttk.Entry(bar, textvariable=self.search_var, font=("Segoe UI", 11))
        self.search_entry.grid(row=0, column=1, sticky="ew", ipady=3)
        self.search_button = ttk.Button(bar, text="Search", command=self._on_search)
        self.search_button.grid(row=0, column=2, padx=(8, 4))
        self.isbn_button = ttk.Button(bar, text="Add by ISBN…", command=self._on_add_by_isbn)
        self.isbn_button.grid(row=0, column=3)
        self.import_isbns_button = ttk.Button(bar, text="Import ISBNs…", command=self._open_import_isbns)
        self.import_isbns_button.grid(row=0, column=4, padx=(4, 0))
        self._busy_widgets += [self.search_button, self.isbn_button, self.import_isbns_button]

        # --- results ----------------------------------------------------------
        results_frame = ttk.Frame(tab, style="Panel.TFrame")
        results_frame.grid(row=1, column=0, sticky="nsew", padx=(0, 10))
        results_frame.columnconfigure(0, weight=1)
        results_frame.rowconfigure(1, weight=1)

        top = ttk.Frame(results_frame, style="Panel.TFrame")
        top.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="1 · Search results", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.add_all_button = ttk.Button(top, text="＋ Add all", command=self._on_add_all_results)
        self.add_all_button.grid(row=0, column=1, sticky="e", padx=(0, 6))
        self.add_selected_button = ttk.Button(top, text="＋ Add selected textbook", command=self._on_add_result)
        self.add_selected_button.grid(row=0, column=2, sticky="e")
        self._busy_widgets += [self.add_all_button, self.add_selected_button]

        tree_wrap = ttk.Frame(results_frame, style="Card.TFrame")
        tree_wrap.grid(row=1, column=0, sticky="nsew")
        tree_wrap.columnconfigure(0, weight=1)
        tree_wrap.rowconfigure(0, weight=1)
        self.results_tree = ttk.Treeview(
            tree_wrap, columns=("title", "author", "year", "isbn"), show="headings", selectmode="browse", height=9
        )
        for col, text, width, anchor, stretch in (
            ("title", "Title", 270, "w", True),
            ("author", "Author", 140, "w", True),
            ("year", "Year", 55, "center", False),
            ("isbn", "ISBN", 132, "w", False),
        ):
            self.results_tree.heading(col, text=text, anchor=anchor)
            self.results_tree.column(col, width=width, minwidth=48, anchor=anchor, stretch=stretch)
        self.results_tree.grid(row=0, column=0, sticky="nsew")
        results_scroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.results_tree.yview)
        results_scroll.grid(row=0, column=1, sticky="ns")
        self.results_tree.configure(yscrollcommand=results_scroll.set)
        self.results_tree.bind("<<TreeviewSelect>>", self._on_result_selected)
        self.results_tree.bind("<Double-1>", lambda _e: self._on_add_result())

        details_wrap = ttk.Frame(results_frame, style="Card.TFrame")
        details_wrap.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        details_wrap.columnconfigure(0, weight=1)
        self.book_details = self._make_text(details_wrap, height=7)
        self.book_details.grid(row=0, column=0, sticky="ew")
        self._set_text(self.book_details, "Search for a topic (e.g. “organic chemistry”) or add a textbook by ISBN.\n"
                                         "Double-click a result to add it, use “＋ Add all” for every result, or “Import ISBNs…” to paste a list.")

        # --- right column: playlist setup -----------------------------------------
        setup = ttk.Frame(tab, style="Panel.TFrame")
        setup.grid(row=1, column=1, rowspan=2, sticky="nsew")
        setup.columnconfigure(0, weight=1)
        setup.rowconfigure(3, weight=1)
        setup.rowconfigure(12, weight=2)

        ttk.Label(setup, text="2 · Playlist setup", style="Section.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 4))

        name_frame = ttk.Frame(setup, style="Panel.TFrame")
        name_frame.grid(row=1, column=0, sticky="ew")
        name_frame.columnconfigure(0, weight=1)
        ttk.Label(name_frame, text="Playlist name", style="PanelMuted.TLabel").grid(row=0, column=0, sticky="w")
        self.name_entry = ttk.Entry(name_frame, textvariable=self.name_var)
        self.name_entry.grid(row=1, column=0, sticky="ew", ipady=3)
        self.name_entry.bind("<KeyRelease>", self._on_name_typed)

        sel_header = ttk.Frame(setup, style="Panel.TFrame")
        sel_header.grid(row=2, column=0, sticky="ew", pady=(6, 2))
        sel_header.columnconfigure(0, weight=1)
        ttk.Label(sel_header, text="Selected textbooks", style="PanelMuted.TLabel").grid(row=0, column=0, sticky="w")
        self.clear_books_button = ttk.Button(sel_header, text="Clear", style="Small.TButton", command=self._on_clear_books)
        self.clear_books_button.grid(row=0, column=1, padx=(4, 0))
        self.remove_book_button = ttk.Button(sel_header, text="Remove", style="Small.TButton", command=self._on_remove_book)
        self.remove_book_button.grid(row=0, column=2, padx=(4, 0))

        sel_wrap = ttk.Frame(setup, style="Card.TFrame")
        sel_wrap.grid(row=3, column=0, sticky="nsew")
        sel_wrap.columnconfigure(0, weight=1)
        sel_wrap.rowconfigure(0, weight=1)
        self.selected_tree = ttk.Treeview(
            sel_wrap, columns=("title", "author"), show="headings", selectmode="browse", height=2
        )
        self.selected_tree.heading("title", text="Textbook", anchor="w")
        self.selected_tree.heading("author", text="Author", anchor="w")
        self.selected_tree.column("title", width=200, anchor="w", stretch=True)
        self.selected_tree.column("author", width=110, anchor="w", stretch=True)
        self.selected_tree.grid(row=0, column=0, sticky="nsew")
        sel_scroll = ttk.Scrollbar(sel_wrap, orient="vertical", command=self.selected_tree.yview)
        sel_scroll.grid(row=0, column=1, sticky="ns")
        self.selected_tree.configure(yscrollcommand=sel_scroll.set)

        # options grid
        opts = ttk.Frame(setup, style="Panel.TFrame")
        opts.grid(row=4, column=0, sticky="ew", pady=(6, 2))
        for col in range(4):
            opts.columnconfigure(col, weight=1)
        ttk.Label(opts, text="Videos / topic", style="PanelMuted.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(opts, text="Max videos", style="PanelMuted.TLabel").grid(row=0, column=1, sticky="w", padx=(6, 0))
        ttk.Label(opts, text="Min length (min)", style="PanelMuted.TLabel").grid(row=0, column=2, sticky="w", padx=(6, 0))
        ttk.Label(opts, text="Privacy", style="PanelMuted.TLabel").grid(row=0, column=3, sticky="w", padx=(6, 0))
        self.videos_per_topic_spin = ttk.Spinbox(opts, from_=1, to=10, textvariable=self.videos_per_topic_var, width=6)
        self.videos_per_topic_spin.grid(row=1, column=0, sticky="ew", ipady=2)
        self.max_videos_spin = ttk.Spinbox(opts, from_=5, to=100, increment=5, textvariable=self.max_videos_var, width=6)
        self.max_videos_spin.grid(row=1, column=1, sticky="ew", padx=(6, 0), ipady=2)
        self.min_minutes_spin = ttk.Spinbox(opts, from_=0, to=120, textvariable=self.min_minutes_var, width=6)
        self.min_minutes_spin.grid(row=1, column=2, sticky="ew", padx=(6, 0), ipady=2)
        self.privacy_box = ttk.Combobox(
            opts, textvariable=self.privacy_var, values=PRIVACY_CHOICES, state="readonly", width=9
        )
        self.privacy_box.grid(row=1, column=3, sticky="ew", padx=(6, 0), ipady=2)
        self._busy_widgets += [self.videos_per_topic_spin, self.max_videos_spin, self.min_minutes_spin, self.privacy_box]

        # optional topics supplied by the user (empty = derived from the textbooks)
        topics_header = ttk.Frame(setup, style="Panel.TFrame")
        topics_header.grid(row=5, column=0, sticky="ew", pady=(6, 2))
        topics_header.columnconfigure(0, weight=1)
        ttk.Label(topics_header, text="Topics (optional)", style="PanelMuted.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(topics_header, textvariable=self.topics_count_var, style="PanelMuted.TLabel").grid(
            row=0, column=1, sticky="e"
        )
        self.topics_text = tk.Text(
            setup, height=2, wrap="word", bg=FIELD, fg=TEXT, insertbackground=TEXT,
            relief="flat", borderwidth=0, highlightthickness=1, highlightbackground=BORDER,
            highlightcolor=ACCENT, padx=8, pady=4, font=FONT_SMALL,
            selectbackground="#4a2226", selectforeground="#ffffff",
        )
        self.topics_text.grid(row=6, column=0, sticky="ew")
        self.topics_hint = ttk.Label(
            setup,
            text="Empty = textbook topics · or your own list, no textbook needed",
            style="PanelMuted.TLabel", justify="left", wraplength=440,
        )
        self.topics_hint.grid(row=7, column=0, sticky="w", pady=(2, 0))

        def _resize_topics_hint(event: tk.Event) -> None:
            width = max(180, int(event.width) - 8)
            try:
                current = int(self.topics_hint.cget("wraplength") or 0)
                if abs(current - width) > 4:
                    self.topics_hint.configure(wraplength=width)
            except tk.TclError:
                pass

        setup.bind("<Configure>", _resize_topics_hint)

        def _on_topics_modified(_event: Any = None) -> None:
            # Fires for typing, paste, undo and programmatic edits alike.
            if self.topics_text.edit_modified():
                self.topics_text.edit_modified(False)
                self._refresh_topics_count()

        self.topics_text.bind("<<Modified>>", _on_topics_modified)
        self.topics_text.bind("<KeyRelease>", self._refresh_topics_count)

        self.publish_check = ttk.Checkbutton(
            setup,
            text="Publish to my YouTube account (uncheck to keep local only)",
            variable=self.publish_var,
        )
        self.publish_check.grid(row=8, column=0, sticky="w", pady=(6, 4))
        self._busy_widgets.append(self.publish_check)

        self.create_button = ttk.Button(
            setup, text="▶  Create playlist", style="Accent.TButton", command=self._on_create_playlist
        )
        self.create_button.grid(row=9, column=0, sticky="ew", pady=(0, 8))
        self._busy_widgets.append(self.create_button)

        ttk.Label(setup, text="Activity", style="PanelMuted.TLabel").grid(row=11, column=0, sticky="w", pady=(4, 2))
        log_wrap = ttk.Frame(setup, style="Card.TFrame")
        log_wrap.grid(row=12, column=0, sticky="nsew")
        log_wrap.columnconfigure(0, weight=1)
        log_wrap.rowconfigure(0, weight=1)
        self.log_text = self._make_text(log_wrap, height=5, mono=True, bg=FIELD)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll = ttk.Scrollbar(log_wrap, orient="vertical", command=self.log_text.yview)
        log_scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.tag_configure("error", foreground="#ff7b72")
        self.log_text.tag_configure("warn", foreground=AMBER)
        self.log_text.tag_configure("success", foreground=GREEN)
        self.log_text.tag_configure("dim", foreground=MUTED)
        self.log_text.tag_configure("info", foreground=TEXT)

    # ------------------------------------------------------------------
    def _build_playlists_tab(self, tab: ttk.Frame) -> None:
        tab.columnconfigure(0, weight=3, uniform="split2")
        tab.columnconfigure(1, weight=2, uniform="split2")
        tab.rowconfigure(1, weight=1)

        top = ttk.Frame(tab, style="Panel.TFrame")
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text="Living playlists", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(top, textvariable=self.playlists_info_var, style="PanelMuted.TLabel").grid(row=0, column=1, sticky="e")

        tree_wrap = ttk.Frame(tab, style="Card.TFrame")
        tree_wrap.grid(row=1, column=0, sticky="nsew", padx=(0, 10))
        tree_wrap.columnconfigure(0, weight=1)
        tree_wrap.rowconfigure(0, weight=1)
        self.playlists_tree = ttk.Treeview(
            tree_wrap,
            columns=("name", "videos", "topics", "account", "auto", "updated"),
            show="headings",
            selectmode="browse",
        )
        for col, text, width, anchor, stretch in (
            ("name", "Playlist", 200, "w", True),
            ("videos", "Videos", 62, "center", False),
            ("topics", "Topics", 62, "center", False),
            ("account", "Account", 76, "center", False),
            ("auto", "Auto", 52, "center", False),
            ("updated", "Updated", 152, "w", False),
        ):
            self.playlists_tree.heading(col, text=text, anchor=anchor)
            self.playlists_tree.column(col, width=width, minwidth=48, anchor=anchor, stretch=stretch)
        self.playlists_tree.grid(row=0, column=0, sticky="nsew")
        pl_scroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.playlists_tree.yview)
        pl_scroll.grid(row=0, column=1, sticky="ns")
        self.playlists_tree.configure(yscrollcommand=pl_scroll.set)
        self.playlists_tree.bind("<<TreeviewSelect>>", self._on_playlist_selected)
        self.playlists_tree.bind("<Double-1>", lambda _e: self._on_open_youtube())

        buttons = ttk.Frame(tab, style="Panel.TFrame")
        buttons.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        for col in range(4):
            buttons.columnconfigure(col, weight=1)
        specs = (
            ("Open on YouTube", self._on_open_youtube, 0, 0),
            ("Update now", self._on_update_now, 0, 1),
            ("Check for new videos", self._on_check_new, 0, 2),
            ("Prune unavailable", self._on_prune, 0, 3),
            ("Export to YouTube", self._on_export, 1, 0),
            ("Auto-update: on/off", self._on_toggle_auto, 1, 1),
            ("Delete playlist", self._on_delete_playlist, 1, 2),
            ("Refresh", lambda: self._refresh_playlists(), 1, 3),
        )
        self._playlist_buttons: list[ttk.Button] = []
        for text, cmd, row, col in specs:
            btn = ttk.Button(buttons, text=text, command=cmd, style="TButton")
            btn.grid(row=row, column=col, sticky="ew", padx=(0 if col == 0 else 5, 0), pady=(0 if row == 0 else 5, 0))
            self._playlist_buttons.append(btn)
            if text not in ("Refresh", "Auto-update: on/off"):
                self._busy_widgets.append(btn)

        details_wrap = ttk.Frame(tab, style="Card.TFrame")
        details_wrap.grid(row=1, column=1, rowspan=2, sticky="nsew")
        details_wrap.columnconfigure(0, weight=1)
        details_wrap.rowconfigure(0, weight=1)
        self.playlist_details = self._make_text(details_wrap, height=20)
        self.playlist_details.grid(row=0, column=0, sticky="nsew")
        details_scroll = ttk.Scrollbar(details_wrap, orient="vertical", command=self.playlist_details.yview)
        details_scroll.grid(row=0, column=1, sticky="ns")
        self.playlist_details.configure(yscrollcommand=details_scroll.set)
        self.playlist_details.tag_configure("h", font=("Segoe UI", 12, "bold"), foreground="#ffffff")
        self.playlist_details.tag_configure("sub", foreground=MUTED, font=FONT_SMALL)
        self.playlist_details.tag_configure("link", foreground="#7cb7ff")
        self.playlist_details.tag_configure("topic", foreground="#ffd580", font=FONT_BOLD)
        self.playlist_details.tag_configure("vid", foreground=TEXT)
        self.playlist_details.tag_configure("meta", foreground=MUTED, font=FONT_SMALL)
        self._set_text(self.playlist_details, "Playlists you create appear here.\n\n"
                                             "Playlists with auto-update on are refreshed in the background "
                                             "(daily by default) and gain new videos as they are published.")

    def _build_library_tab(self, tab: ttk.Frame) -> None:
        """Library tab: an alphabetized cover gallery of every textbook you imported."""
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(2, weight=1)

        bar = ttk.Frame(tab, style="Panel.TFrame")
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        bar.columnconfigure(2, weight=1)
        ttk.Label(bar, text="Textbook library", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(bar, textvariable=self.library_info_var, style="PanelMuted.TLabel").grid(
            row=0, column=1, sticky="w", padx=(12, 12)
        )
        self.library_filter_entry = ttk.Entry(bar, textvariable=self.library_filter_var)
        self.library_filter_entry.grid(row=0, column=2, sticky="ew", ipady=3)
        self.library_refresh_button = ttk.Button(bar, text="Refresh", command=self._refresh_library)
        self.library_refresh_button.grid(row=0, column=3, padx=(8, 0))

        actions = ttk.Frame(tab, style="Panel.TFrame")
        actions.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        actions.columnconfigure(4, weight=1)
        self.library_add_button = ttk.Button(
            actions, text="＋ Add selected to playlist", style="Accent.TButton",
            command=self._on_library_add_selected, state="disabled",
        )
        self.library_add_button.grid(row=0, column=0)
        self.library_remove_button = ttk.Button(
            actions, text="Remove from library", command=self._on_library_remove_selected, state="disabled"
        )
        self.library_remove_button.grid(row=0, column=1, padx=(6, 0))
        ttk.Button(actions, text="Select all", command=self._on_library_select_all).grid(row=0, column=2, padx=(18, 0))
        ttk.Button(actions, text="Clear selection", command=self._on_library_clear_selection).grid(
            row=0, column=3, padx=(6, 0)
        )
        ttk.Label(
            actions, text="Click a cover to select it · double-click to add it to your playlist",
            style="PanelMuted.TLabel",
        ).grid(row=0, column=4, sticky="e")

        gallery = ttk.Frame(tab, style="Card.TFrame")
        gallery.grid(row=2, column=0, sticky="nsew")
        gallery.columnconfigure(0, weight=1)
        gallery.rowconfigure(0, weight=1)
        self.library_canvas = tk.Canvas(gallery, bg=PANEL, highlightthickness=0, borderwidth=0)
        self.library_canvas.grid(row=0, column=0, sticky="nsew")
        self.library_scrollbar = ttk.Scrollbar(gallery, orient="vertical", command=self.library_canvas.yview)
        self.library_scrollbar.grid(row=0, column=1, sticky="ns")
        self.library_canvas.configure(yscrollcommand=self.library_scrollbar.set)
        self.library_grid = tk.Frame(self.library_canvas, bg=PANEL)
        self._library_grid_window = self.library_canvas.create_window(0, 0, window=self.library_grid, anchor="nw")
        self.library_canvas.bind("<Configure>", self._on_library_canvas_configure)
        self.library_grid.bind("<Configure>", self._on_library_grid_configure)
        self.library_canvas.bind("<MouseWheel>", self._on_library_wheel)
        self.library_filter_var.trace_add("write", lambda *_args: self._on_library_filter_changed())

    # ------------------------------------------------------------------
    def _build_status_bar(self) -> None:
        bar = ttk.Frame(self.root, style="Header.TFrame", padding=(14, 8))
        bar.grid(row=2, column=0, sticky="ew")
        bar.columnconfigure(1, weight=1)
        self.progress = ttk.Progressbar(
            bar, style="Horizontal.TProgressbar", orient="horizontal", length=240, maximum=100, mode="determinate"
        )
        self.progress.grid(row=0, column=0, padx=(0, 12), sticky="w")
        self.status_label = ttk.Label(bar, textvariable=self.status_var, style="Subtitle.TLabel")
        self.status_label.grid(row=0, column=1, sticky="w")
        self.cancel_button = ttk.Button(bar, text="Cancel", style="Header.TButton", command=self._on_cancel, state="disabled")
        self.cancel_button.grid(row=0, column=2, sticky="e")

    def _bind_shortcuts(self) -> None:
        self.search_entry.bind("<Return>", lambda _e: self._on_search())
        self.root.bind("<Control-f>", lambda _e: self._focus_search())
        self.root.bind("<F5>", lambda _e: self._refresh_playlists())

    def _focus_search(self) -> None:
        self.notebook.select(self.find_tab)
        self.search_entry.focus_set()
        self.search_entry.select_range(0, "end")

    # ==================================================================
    # Event pump & task plumbing
    # ==================================================================
    def _poll_events(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "progress":
                    self._apply_progress(event[1], event[2])
                elif kind == "log":
                    self._add_log(event[1], event[2])
                elif kind == "task_done":
                    self._handle_task_done(*event[1:])
                elif kind == "auth":
                    self._apply_auth(event[1])
                elif kind == "autoupdate":
                    self._handle_autoupdate(event[1], event[2])
                elif kind == "update_check":
                    self._handle_update_check(event[1], manual=bool(event[2]) if len(event) > 2 else True)
                elif kind == "import_progress":
                    # Bulk ISBN lookup: update the status bar silently (no log spam).
                    self._set_progress_bar(event[2])
                    self.status_var.set(event[1])
                elif kind == "cover":
                    # Library cover thumbnail finished downloading in a worker thread.
                    self._handle_cover_loaded(event[1], event[2])
        except queue.Empty:
            pass
        try:
            self.root.after(80, self._poll_events)
        except tk.TclError:  # window destroyed
            pass

    def _progress_cb(self, stage: str, message: str, fraction: float) -> None:
        """Called from worker threads; forwards progress to the UI queue."""
        self.events.put(("progress", message, fraction))

    def _start_task(
        self,
        label: str,
        target: Callable[[threading.Event], Any],
        on_success: Optional[Callable[[Any], None]] = None,
    ) -> bool:
        if self._worker is not None and self._worker.is_alive():
            messagebox.showinfo(config.APP_NAME, "Please wait for the current task to finish (or cancel it).")
            return False
        cancel = threading.Event()
        self._cancel_event = cancel
        self._busy_label = label
        self._busy_on_success = on_success
        self._last_progress_message = ""
        self._set_busy(True, f"{label}…")
        self._set_progress_bar(0.0)

        def runner() -> None:
            try:
                result = target(cancel)
            except CancelledError as exc:
                self.events.put(("task_done", label, None, ("cancelled", str(exc))))
            except ClientSecretMissing as exc:
                self.events.put(("task_done", label, None, ("client_secret", str(exc))))
            except (NotSignedIn, QuotaExceeded, YouTubeError, EngineError) as exc:
                self.events.put(("task_done", label, None, ("error", str(exc))))
            except Exception as exc:  # noqa: BLE001 - show anything unexpected to the user
                self.events.put(("task_done", label, None, ("error", f"{type(exc).__name__}: {exc}")))
            else:
                self.events.put(("task_done", label, result, None))

        self._worker = threading.Thread(target=runner, daemon=True, name=f"ytu-{label}")
        self._worker.start()
        return True

    def _handle_task_done(self, label: str, result: Any, error: Optional[tuple[str, str]]) -> None:
        self._worker = None
        self._set_busy(False, "Ready.")
        if error is not None:
            kind, message = error
            if kind == "cancelled":
                self._add_log(f"{label} cancelled.", "warn")
                self.status_var.set("Cancelled.")
                self._set_progress_bar(0.0)
            elif kind == "client_secret":
                self._add_log("Google sign-in needs a client secret file (see the setup dialog).", "warn")
                self.status_var.set("Google sign-in is not configured yet.")
                self._set_progress_bar(0.0)
                self._show_signin_help()
            else:
                self._add_log(f"{label} failed: {message}", "error")
                self.status_var.set(f"{label} failed.")
                self._set_progress_bar(0.0)
                messagebox.showerror(config.APP_NAME, message)
            return
        callback, self._busy_on_success = self._busy_on_success, None
        if callback is not None:
            callback(result)

    def _apply_progress(self, message: str, fraction: float) -> None:
        self._set_progress_bar(fraction)
        self.status_var.set(message)
        if message != self._last_progress_message:
            self._last_progress_message = message
            self._add_log(message, "dim")

    def _set_progress_bar(self, fraction: float) -> None:
        try:
            self.progress.configure(value=max(0.0, min(1.0, float(fraction))) * 100)
        except tk.TclError:
            pass

    def _set_busy(self, busy: bool, status: Optional[str] = None) -> None:
        for widget in self._busy_widgets:
            try:
                widget.configure(state="disabled" if busy else "normal")
            except tk.TclError:
                pass
        if not busy:
            try:
                self.privacy_box.configure(state="readonly")
            except tk.TclError:
                pass
        try:
            self.cancel_button.configure(state="normal" if busy else "disabled")
        except tk.TclError:
            pass
        if busy and self._worker is not None and self._worker.is_alive():
            pass
        if status:
            self.status_var.set(status)

    def _on_cancel(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._add_log("Cancelling after the current step…", "warn")
            self.status_var.set("Cancelling…")

    # ==================================================================
    # Logging
    # ==================================================================
    def _add_log(self, message: str, level: str = "info") -> None:
        stamp = time.strftime("%H:%M:%S")
        try:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", f"[{stamp}] {message}\n", level)
            # keep the log bounded
            lines = int(self.log_text.index("end-1c").split(".")[0])
            if lines > 400:
                self.log_text.delete("1.0", f"{lines - 400}.0")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        except tk.TclError:
            pass

    # ==================================================================
    # Account / auth
    # ==================================================================
    def _check_auth_async(self) -> None:
        def runner() -> None:
            info = None
            try:
                youtube = self.engine.youtube
                if youtube.is_signed_in():
                    try:
                        info = youtube.get_channel_info()
                    except YouTubeError:
                        info = {"title": "Google account", "url": "", "id": ""}
            except Exception:  # noqa: BLE001 - signed-out is a valid state
                info = None
            self.events.put(("auth", info))

        threading.Thread(target=runner, daemon=True, name="ytu-authcheck").start()

    def _apply_auth(self, info: Optional[dict[str, Any]]) -> None:
        self.signed_in = info is not None
        self.channel = info
        if info:
            title = info.get("title") or "Google account"
            self.account_var.set(f"● Signed in as {title}")
            self.account_label.configure(style="AccountOn.TLabel")
            self.signin_button_var.set("Sign out")
        else:
            self.account_var.set("● Not signed in")
            self.account_label.configure(style="Account.TLabel")
            self.signin_button_var.set("Sign in with Google")

    def _on_signin_clicked(self) -> None:
        if self.signed_in:
            self.engine.youtube.sign_out()
            self._apply_auth(None)
            self._add_log("Signed out; the stored Google token was removed.", "info")
            return
        self._start_task("sign in", lambda cancel: self.engine.youtube.sign_in(open_browser=True), on_success=self._after_signin)

    def _after_signin(self, info: dict[str, Any]) -> None:
        self._apply_auth(info)
        self._add_log(f"Signed in as {info.get('title', 'Google account')} — you can now publish playlists.", "success")

    def _show_signin_help(self) -> None:
        """Explain the one-time Google Cloud setup and let the user pick the JSON file."""
        win = tk.Toplevel(self.root)
        self._set_dialog_icon(win)
        win.title("Connect your Google account")
        win.configure(bg=PANEL)
        win.geometry("660x480")
        win.transient(self.root)
        win.grab_set()
        win.columnconfigure(0, weight=1)
        win.rowconfigure(1, weight=1)

        ttk.Label(
            win, text="One-time Google setup (about 5 minutes)", style="DialogTitle.TLabel"
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 4))

        text = self._make_text(win, height=16, bg=PANEL)
        text.grid(row=1, column=0, sticky="nsew", padx=8)
        self._set_text(
            text,
            "YouTube University signs in with Google's official OAuth flow so playlist changes "
            "are made with your permission - it never sees your Google password.\n\n"
            "1.  Open the Google Cloud Console and create (or choose) a project.\n"
            "2.  APIs & Services → Library → enable “YouTube Data API v3”.\n"
            "3.  APIs & Services → OAuth consent screen: choose External, fill in the app name, "
            "and add your own Google account under “Test users”.\n"
            "4.  Credentials → Create credentials → OAuth client ID → Application type: "
            "“Desktop app” → Create → Download JSON.\n"
            "5.  Click “Select client_secret.json…” below and choose the downloaded file.\n\n"
            "Then click “Sign in with Google” again. Your browser will open; if Google warns that "
            "the app isn't verified, choose Advanced → Continue (it is your own app).\n\n"
            "A step-by-step guide with screenshots' worth of detail is in docs/GOOGLE_SETUP.md.",
        )

        buttons = ttk.Frame(win, style="Panel.TFrame")
        buttons.grid(row=2, column=0, sticky="ew", padx=16, pady=12)
        buttons.columnconfigure(0, weight=1)

        def open_console() -> None:
            webbrowser.open("https://console.cloud.google.com/apis/credentials")

        def open_guide() -> None:
            guide = config.resource_path("docs", "GOOGLE_SETUP.md")
            if guide.is_file():
                webbrowser.open(guide.as_uri())
            else:
                webbrowser.open("https://console.cloud.google.com/apis/credentials")

        def choose_secret() -> None:
            path = filedialog.askopenfilename(
                parent=win, title="Select the OAuth client secret JSON",
                filetypes=[("Google client secret", "*.json"), ("All files", "*.*")],
            )
            if not path:
                return
            try:
                import json as _json

                with open(path, "r", encoding="utf-8") as fh:
                    data = _json.load(fh)
                if not isinstance(data, dict) or not ({"installed", "web"} & set(data.keys())):
                    raise ValueError("not a Google OAuth client secret file")
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror(config.APP_NAME, f"That file doesn't look like a Google client secret:\n{exc}", parent=win)
                return
            try:
                import shutil as _shutil

                target = config.PROJECT_ROOT / "client_secret.json"
                _shutil.copyfile(path, target)
                self.storage.update_settings({"client_secret_path": str(target)})
                self.settings = self.storage.load_settings()
                self.engine.apply_settings(self.settings)
            except OSError as exc:
                messagebox.showerror(config.APP_NAME, f"Could not save the file: {exc}", parent=win)
                return
            messagebox.showinfo(
                config.APP_NAME,
                "Client secret saved. Click “Sign in with Google” to continue.",
                parent=win,
            )
            win.destroy()

        ttk.Button(buttons, text="Open Google Cloud Console", command=open_console).grid(row=0, column=0, sticky="w")
        ttk.Button(buttons, text="Setup guide", command=open_guide).grid(row=0, column=1, padx=6)
        ttk.Button(buttons, text="Select client_secret.json…", style="Accent.TButton", command=choose_secret).grid(row=0, column=2, padx=6)
        ttk.Button(buttons, text="Close", command=win.destroy).grid(row=0, column=3)

    # ==================================================================
    # Textbook search
    # ==================================================================
    def _on_search(self) -> None:
        query = self.search_var.get().strip()
        if not query:
            messagebox.showinfo(config.APP_NAME, "Type a topic (for example “organic chemistry”) or an ISBN.")
            self.search_entry.focus_set()
            return
        limit = int(self.settings.get("search_results_limit", 20))
        self._add_log(f'Searching textbooks for “{query}”…', "info")

        def target(cancel: threading.Event) -> list[Book]:
            return self.engine.finder.search(query, limit=limit)

        self._start_task(f"search “{query}”", target, on_success=lambda books: self._show_search_results(books, query))

    def _show_search_results(self, books: list[Book], query: str) -> None:
        self.search_results = list(books)
        self.results_tree.delete(*self.results_tree.get_children())
        if not books:
            self._set_text(
                self.book_details,
                f"No textbooks found for “{query}”.\n\nTry a broader phrase (e.g. “calculus” instead of a chapter "
                "name) or add the book directly by ISBN.",
            )
            self.status_var.set("No textbooks found.")
            self._add_log(f"No textbooks found for “{query}”.", "warn")
            return
        for idx, book in enumerate(books):
            self.results_tree.insert(
                "", "end", iid=f"r{idx}",
                values=(book.title_with_subtitle(), book.display_authors, book.published_year or "—", book.isbn or "—"),
            )
        children = self.results_tree.get_children()
        if children:
            self.results_tree.selection_set(children[0])
            self.results_tree.focus(children[0])
        self.status_var.set(f"Found {len(books)} textbook(s) for “{query}”. Double-click one to add it, or use “＋ Add all”.")
        self._add_log(f"Found {len(books)} textbook(s) for “{query}”.", "success")

    def _result_from_selection(self) -> Optional[Book]:
        sel = self.results_tree.selection()
        if not sel:
            return None
        try:
            idx = int(str(sel[0])[1:])
        except ValueError:
            return None
        if 0 <= idx < len(self.search_results):
            return self.search_results[idx]
        return None

    def _on_result_selected(self, _event: Any = None) -> None:
        book = self._result_from_selection()
        if book is None:
            return
        lines = [f"{book.title_with_subtitle()}", f"{book.display_authors}" + (f"  ·  {book.published_year}" if book.published_year else "")]
        meta = []
        if book.publisher:
            meta.append(book.publisher)
        if book.page_count:
            meta.append(f"{book.page_count} pages")
        if book.edition_count:
            meta.append(f"{book.edition_count} editions")
        if book.isbn:
            meta.append(f"ISBN {book.isbn}")
        if meta:
            lines.append(" · ".join(meta))
        if book.subjects:
            lines.append("Subjects: " + ", ".join(book.subjects[:8]))
        if book.description:
            lines.append("")
            desc = book.description if len(book.description) <= 700 else book.description[:700].rstrip() + "…"
            lines.append(desc)
        elif book.isbn:
            lines.append("")
            lines.append("(Full description and subjects are fetched automatically when you create the playlist.)")
        self._set_text(self.book_details, "\n".join(lines))

    def _on_add_result(self) -> None:
        book = self._result_from_selection()
        if book is None:
            messagebox.showinfo(config.APP_NAME, "Select a textbook in the results list first.")
            return
        self._add_book_to_selection(book)

    def _is_book_selected(self, book: Book) -> bool:
        return any(
            existing.key == book.key or (existing.isbn and existing.isbn == book.isbn)
            for existing in self.selected_books
        )

    def _add_books_to_selection(self, books: Sequence[Book]) -> tuple[int, int]:
        """Add ``books`` to the playlist selection and save them to the library.

        Returns ``(added, already_selected)``. The first selected book suggests
        a playlist name unless the user typed one already.
        """
        added = 0
        already = 0
        for book in books:
            if self._is_book_selected(book):
                already += 1
                continue
            self.selected_books.append(book)
            added += 1
            try:
                # Everything added to a playlist is kept in the Library gallery.
                self.storage.add_book(book)
            except Exception:  # noqa: BLE001 - the library is best effort
                self._add_log(f"Could not save “{book.title}” to the library.", "warn")
        if added:
            self._render_selected_books()
            self.status_var.set(
                f"{len(self.selected_books)} textbook(s) selected. Name the playlist and press “Create playlist”."
            )
            if self._name_autofilled or not self.name_var.get().strip():
                self.name_var.set(f"{self.selected_books[0].title} — Video Companion")
                self._name_autofilled = True
        return added, already

    def _on_add_all_results(self) -> None:
        """Add every textbook in the current search results to the playlist."""
        if not self.search_results:
            messagebox.showinfo(
                config.APP_NAME, "Search for textbooks first — there are no results to add.", parent=self.root
            )
            return
        added, skipped = self._add_books_to_selection(self.search_results)
        if added == 0:
            self._add_log("All textbooks in the results are already selected.", "warn")
            self.status_var.set("All textbooks in the results are already selected.")
            return
        suffix = f" ({skipped} already selected)" if skipped else ""
        self._add_log(f"Added {added} textbook{'s' if added != 1 else ''} from the search results{suffix}.", "success")

    def _add_book_to_selection(self, book: Book) -> None:
        if self._is_book_selected(book):
            self._add_log(f"“{book.title}” is already in the playlist.", "warn")
            self.status_var.set("That textbook is already selected.")
            return
        self._add_books_to_selection([book])
        self._add_log(f"Added textbook: {book.title_with_subtitle()} ({book.display_authors})", "success")

    def _render_selected_books(self) -> None:
        self.selected_tree.delete(*self.selected_tree.get_children())
        for idx, book in enumerate(self.selected_books):
            self.selected_tree.insert("", "end", iid=str(idx), values=(book.title_with_subtitle(), book.display_authors))

    def _on_name_typed(self, _event: Any = None) -> None:
        self._name_autofilled = False

    def _on_remove_book(self) -> None:
        sel = self.selected_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.selected_books):
            removed = self.selected_books.pop(idx)
            self._render_selected_books()
            self._add_log(f"Removed textbook: {removed.title}", "dim")
            if not self.selected_books and self._name_autofilled:
                self.name_var.set("")
            if not self.selected_books:
                self._refresh_topics_count()

    def _on_clear_books(self) -> None:
        if not self.selected_books:
            return
        self.selected_books.clear()
        self._render_selected_books()
        if self._name_autofilled:
            self.name_var.set("")
        self._add_log("Cleared selected textbooks.", "dim")
        self._refresh_topics_count()

    def _on_add_by_isbn(self) -> None:
        raw = simpledialog.askstring("Add by ISBN", "Enter an ISBN-10 or ISBN-13:", parent=self.root)
        if raw is None:
            return
        raw = raw.strip()
        if not raw:
            return
        isbn13, isbn10 = normalize_isbn(clean_isbn(raw))
        if not (isbn13 or isbn10):
            messagebox.showinfo(config.APP_NAME, f"“{raw}” is not a valid ISBN-10 or ISBN-13.")
            return
        self._add_log(f"Looking up ISBN {isbn13 or isbn10}…", "info")

        def target(cancel: threading.Event) -> Optional[Book]:
            return self.engine.finder.lookup_isbn(isbn13 or isbn10)

        def done(book: Optional[Book]) -> None:
            if book is None:
                self._add_log(f"No textbook metadata found for ISBN {isbn13 or isbn10}.", "warn")
                messagebox.showinfo(config.APP_NAME, f"No textbook found for ISBN {isbn13 or isbn10}.")
                return
            self._add_book_to_selection(book)
            # Also show it at the top of the results list / details panel.
            if all(b.key != book.key for b in self.search_results):
                self.search_results.insert(0, book)
            self._rerender_results()

        self._start_task(f"lookup ISBN {isbn13 or isbn10}", target, on_success=done)

    def _open_import_isbns(self) -> None:
        """Dialog: paste or load a list of ISBNs, then import every valid one as a selected textbook."""
        win = tk.Toplevel(self.root)
        self._set_dialog_icon(win)
        win.title("Import ISBNs")
        win.configure(bg=PANEL)
        win.geometry("640x540")
        win.minsize(520, 420)
        win.transient(self.root)
        win.grab_set()
        win.columnconfigure(0, weight=1)
        win.rowconfigure(2, weight=1)

        ttk.Label(win, text="Import a list of ISBNs", style="DialogTitle.TLabel").grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 2)
        )
        ttk.Label(
            win,
            text="Paste ISBN-10s or ISBN-13s — one per line, or separated by commas, tabs or spaces.\n"
                 "Rows copied from a spreadsheet or CSV work too: every ISBN found is imported.",
            style="PanelMuted.TLabel", justify="left",
        ).grid(row=1, column=0, sticky="w", padx=16, pady=(0, 8))

        text_wrap = ttk.Frame(win, style="Card.TFrame")
        text_wrap.grid(row=2, column=0, sticky="nsew", padx=16)
        text_wrap.columnconfigure(0, weight=1)
        text_wrap.rowconfigure(0, weight=1)
        text = tk.Text(
            text_wrap, height=14, wrap="none", bg=FIELD, fg=TEXT, insertbackground=TEXT,
            relief="flat", borderwidth=0, highlightthickness=1, highlightbackground=BORDER,
            highlightcolor=ACCENT, padx=10, pady=8, font=FONT_MONO,
            selectbackground="#4a2226", selectforeground="#ffffff",
        )
        text.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(text_wrap, orient="vertical", command=text.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        text.configure(yscrollcommand=scroll.set)

        count_var = tk.StringVar(value="No ISBNs detected yet.")
        ttk.Label(win, textvariable=count_var, style="PanelMuted.TLabel").grid(
            row=3, column=0, sticky="w", padx=16, pady=(6, 0)
        )

        def refresh_count(_event: Any = None) -> None:
            valid, invalid = parse_isbn_list(text.get("1.0", "end"))
            if not valid and not invalid:
                count_var.set("No ISBNs detected yet.")
                return
            msg = f"{len(valid)} valid ISBN{'s' if len(valid) != 1 else ''} detected"
            if invalid:
                msg += f" · {len(invalid)} invalid will be ignored"
            count_var.set(msg + ".")

        def load_file() -> None:
            path = filedialog.askopenfilename(
                parent=win, title="Load a list of ISBNs",
                filetypes=[("ISBN lists", "*.txt *.csv *.tsv"), ("All files", "*.*")],
            )
            if not path:
                return
            try:
                content = Path(path).read_text(encoding="utf-8-sig", errors="replace")
            except OSError as exc:
                messagebox.showerror(config.APP_NAME, f"Could not read {path}:\n{exc}", parent=win)
                return
            isbns, invalid = parse_isbn_list(content)
            text.delete("1.0", "end")
            text.insert("1.0", content)
            refresh_count()
            self._add_log(
                f"Loaded ISBN list from {Path(path).name}: {len(isbns)} valid ISBN(s)"
                + (f", {len(invalid)} invalid ignored" if invalid else "") + ".",
                "info",
            )

        def do_import() -> None:
            valid, invalid = parse_isbn_list(text.get("1.0", "end"))
            if not valid:
                messagebox.showinfo(
                    config.APP_NAME,
                    "No valid ISBN-10 or ISBN-13 numbers were found.\n\n"
                    "Paste one ISBN per line, or separate them with commas, tabs or spaces.",
                    parent=win,
                )
                return
            win.destroy()
            self._import_isbns(valid, invalid)

        footer = ttk.Frame(win, style="Panel.TFrame")
        footer.grid(row=4, column=0, sticky="ew", padx=16, pady=12)
        footer.columnconfigure(1, weight=1)
        ttk.Button(footer, text="Load from file…", command=load_file).grid(row=0, column=0)
        ttk.Button(footer, text="Cancel", command=win.destroy).grid(row=0, column=2, padx=(0, 6))
        ttk.Button(footer, text="Import", style="Accent.TButton", command=do_import).grid(row=0, column=3)

        def on_modified(_event: Any = None) -> None:
            # Fires for every change (typing, paste, drag-drop, programmatic).
            if text.edit_modified():
                text.edit_modified(False)
                refresh_count()

        text.bind("<KeyRelease>", refresh_count)
        text.bind("<<Paste>>", lambda _e: win.after(30, refresh_count))
        text.bind("<<Modified>>", on_modified)
        text.bind("<Control-Return>", lambda _e: (do_import(), "break")[1])
        win.after(60, text.focus_set)

    def _import_isbns(self, isbns: Sequence[str], invalid: Sequence[str] = ()) -> None:
        """Look up a list of ISBNs in the background and add every book found to the selection."""
        if not isbns:
            return
        if invalid:
            sample = ", ".join(invalid[:8]) + ("…" if len(invalid) > 8 else "")
            self._add_log(f"Ignored {len(invalid)} invalid ISBN(s): {sample}", "warn")
        selected_isbns = [b.isbn for b in self.selected_books if b.isbn]
        already: list[str] = []
        pending: list[str] = []
        for isbn in isbns:
            if any(same_isbn(isbn, existing) for existing in selected_isbns):
                already.append(isbn)
            else:
                pending.append(isbn)
        if already:
            self._add_log(f"{len(already)} ISBN(s) are already selected and were not looked up again.", "dim")
        if not pending:
            self._add_log("Every ISBN in the list is already selected.", "warn")
            self.status_var.set("Every ISBN in the list is already selected.")
            messagebox.showinfo(config.APP_NAME, "Every ISBN in the list is already selected.", parent=self.root)
            return
        self._add_log(f"Importing {len(pending)} ISBN(s)…", "info")
        finder = self.engine.finder

        def target(cancel: threading.Event) -> dict[str, Any]:
            found: list[Book] = []
            missing: list[str] = []
            stopped = False
            total = len(pending)
            for idx, isbn in enumerate(pending, 1):
                if cancel.is_set():
                    stopped = True
                    break
                self.events.put((
                    "import_progress",
                    f"Importing ISBNs… {idx}/{total} — {isbn}",
                    0.02 + 0.96 * (idx - 1) / total,
                ))
                try:
                    book = finder.lookup_isbn(isbn)
                except Exception as exc:  # noqa: BLE001 - one bad lookup must not abort the list
                    self.events.put(("log", f"ISBN lookup failed for {isbn}: {exc}", "warn"))
                    book = None
                if book is None:
                    missing.append(isbn)
                else:
                    found.append(book)
            return {
                "found": found, "missing": missing, "already": already,
                "invalid": list(invalid), "stopped": stopped, "total": total,
            }

        self._start_task(f"import {len(pending)} ISBN(s)", target, on_success=self._after_isbn_import)

    def _after_isbn_import(self, result: dict[str, Any]) -> None:
        found: list[Book] = result.get("found") or []
        missing: list[str] = result.get("missing") or []
        already: list[str] = result.get("already") or []
        invalid: list[str] = result.get("invalid") or []
        # Every textbook found by an ISBN import is saved to the library, even
        # when it is already in the current selection.
        for book in found:
            try:
                self.storage.add_book(book)
            except Exception:  # noqa: BLE001 - the library is best effort
                pass
        added = 0
        duplicates = 0
        for book in found:
            if self._is_book_selected(book):
                duplicates += 1
                continue
            self.selected_books.append(book)
            added += 1
        if added:
            self._render_selected_books()
            self._add_log(f"Imported {added} textbook{'s' if added != 1 else ''} from the ISBN list.", "success")
            if self._name_autofilled or not self.name_var.get().strip():
                self.name_var.set(f"{self.selected_books[0].title} — Video Companion")
                self._name_autofilled = True
        # Show the imported books in the results list and details panel too.
        fresh = [b for b in found if all(existing.key != b.key for existing in self.search_results)]
        for book in reversed(fresh):
            self.search_results.insert(0, book)
        if fresh:
            self._rerender_results()
        self._refresh_library()
        self._set_progress_bar(0.0)
        self.status_var.set(f"{len(self.selected_books)} textbook(s) selected. Name the playlist and press “Create playlist”.")

        lines = [f"Imported {added} textbook{'s' if added != 1 else ''} from the ISBN list."]
        notes: list[str] = []
        if result.get("stopped"):
            notes.append("The import was cancelled before every ISBN was looked up (books found so far were kept).")
        if duplicates:
            notes.append(f"{duplicates} book(s) were already selected.")
        if already:
            notes.append(f"{len(already)} ISBN(s) were already selected and not looked up again.")
        if missing:
            sample = ", ".join(missing[:8]) + ("…" if len(missing) > 8 else "")
            notes.append(f"No metadata found for {len(missing)} ISBN(s): {sample}")
        if invalid:
            sample = ", ".join(invalid[:8]) + ("…" if len(invalid) > 8 else "")
            notes.append(f"{len(invalid)} invalid ISBN(s) ignored: {sample}")
        for note in notes:
            lines.append("• " + note)
            self._add_log(note, "warn")
        messagebox.showinfo("ISBN import finished", "\n".join(lines), parent=self.root)

    def _rerender_results(self) -> None:
        self.results_tree.delete(*self.results_tree.get_children())
        for idx, book in enumerate(self.search_results):
            self.results_tree.insert(
                "", "end", iid=f"r{idx}",
                values=(book.title_with_subtitle(), book.display_authors, book.published_year or "—", book.isbn or "—"),
            )
        if self.search_results:
            self.results_tree.selection_set("r0")
            self._on_result_selected()

    # ==================================================================
    # Library tab (cover gallery)
    # ==================================================================
    def _on_library_grid_configure(self, _event: Any = None) -> None:
        try:
            self.library_canvas.configure(scrollregion=self.library_canvas.bbox("all"))
        except tk.TclError:
            pass

    def _on_library_wheel(self, event: Any) -> str:
        delta = getattr(event, "delta", 0)
        if delta:
            try:
                self.library_canvas.yview_scroll(-1 if delta > 0 else 1, "units")
            except tk.TclError:
                pass
        return "break"

    def _library_column_count(self, width: int) -> int:
        return max(1, int(width) // (self._cover_w + 44))

    def _on_library_canvas_configure(self, event: Any) -> None:
        try:
            self.library_canvas.itemconfigure(self._library_grid_window, width=max(1, int(event.width)))
        except tk.TclError:
            return
        if self._library_built and self._library_column_count(int(event.width)) != self._library_columns:
            self._render_library_cards()

    def _on_library_filter_changed(self) -> None:
        if self._library_built:
            self._render_library_cards()

    def _refresh_library_info(self) -> None:
        total = len(self.library_books)
        bits: list[str] = []
        if not total:
            bits.append("No textbooks saved yet")
        else:
            bits.append(f"{total} textbook{'s' if total != 1 else ''} · A–Z")
            if self._library_built and len(self.library_filtered) != total:
                bits.append(f"{len(self.library_filtered)} shown")
            if self.library_selected:
                bits.append(f"{len(self.library_selected)} selected")
        try:
            self.library_info_var.set("  ·  ".join(bits))
        except tk.TclError:
            pass

    def _update_library_controls(self) -> None:
        count = len(self.library_selected)
        try:
            self.library_add_button.configure(
                state="normal" if count else "disabled",
                text=f"＋ Add {count} selected to playlist" if count else "＋ Add selected to playlist",
            )
            self.library_remove_button.configure(state="normal" if count else "disabled")
        except (tk.TclError, AttributeError):
            pass
        self._refresh_library_info()

    def _initial_library_load(self) -> None:
        """First library load: import textbooks of pre-Library playlists once."""
        try:
            added = library.backfill_from_playlists(self.storage)
            if added:
                self._add_log(f"Imported {added} textbook{'s' if added != 1 else ''} from your playlists into the library.", "info")
        except Exception:  # noqa: BLE001 - never block startup
            pass
        self._refresh_library()

    def _refresh_library(self) -> None:
        """Re-read the saved textbook library and update the gallery."""
        if not hasattr(self, "library_canvas"):
            return
        books = library.sort_books(self.storage.list_books())
        signature = tuple((b.key, b.title, b.cover_url) for b in books)
        changed = signature != self._library_signature
        self.library_books = books
        self._library_signature = signature
        valid_keys = {b.key for b in books}
        self.library_selected &= valid_keys
        for key in list(self._library_images):
            if key not in valid_keys:
                self._library_images.pop(key, None)
        self._library_no_cover &= valid_keys
        if changed or not self._library_built:
            self._render_library_cards()
        else:
            self._update_library_controls()
        self._queue_library_covers()

    def _render_library_cards(self) -> None:
        if not hasattr(self, "library_grid"):
            return
        self._library_built = True
        query = self.library_filter_var.get()
        self.library_filtered = [b for b in self.library_books if library.matches_filter(b, query)]
        visible_keys = {b.key for b in self.library_filtered}
        self.library_selected &= visible_keys

        for child in self.library_grid.winfo_children():
            child.destroy()
        self._library_cards.clear()

        width = self.library_canvas.winfo_width()
        if width <= 1:
            width = 900
        cols = self._library_column_count(width)
        self._library_columns = cols
        for col in range(cols):
            self.library_grid.columnconfigure(col, weight=1, uniform="libcol")

        if not self.library_books:
            tk.Label(
                self.library_grid, bg=PANEL, fg=MUTED, font=FONT, justify="center",
                text="Your library is empty.\n\nEverything you add in “Find Textbooks” — search results, ISBN lookups\n"
                     "or an imported ISBN list — is saved here with its cover, alphabetized for quick access later.",
            ).grid(row=0, column=0, columnspan=cols, padx=30, pady=70)
            self._update_library_controls()
            return
        if not self.library_filtered:
            tk.Label(
                self.library_grid, bg=PANEL, fg=MUTED, font=FONT,
                text=f"No textbooks in your library match “{query.strip()}”.",
            ).grid(row=0, column=0, columnspan=cols, padx=30, pady=70)
            self._update_library_controls()
            return

        for idx, book in enumerate(self.library_filtered):
            card = self._build_library_card(book)
            card["frame"].grid(row=idx // cols, column=idx % cols, padx=6, pady=6, sticky="n")
        self._update_library_controls()

    def _build_library_card(self, book: Book) -> dict[str, Any]:
        key = book.key
        selected = key in self.library_selected
        bg = CARD_SELECTED_BG if selected else PANEL
        border = ACCENT if selected else BORDER
        card = tk.Frame(
            self.library_grid, bg=bg, highlightthickness=2, highlightbackground=border,
            highlightcolor=border, bd=0, cursor="hand2",
        )

        holder = tk.Frame(card, width=self._cover_w, height=self._cover_h, bg=FIELD, cursor="hand2")
        holder.grid(row=0, column=0, padx=8, pady=(8, 4))
        holder.grid_propagate(False)
        holder.pack_propagate(False)
        image_label = tk.Label(holder, bg=FIELD, fg=MUTED, text="No cover", font=FONT_SMALL, cursor="hand2")
        image_label.place(relx=0.5, rely=0.5, anchor="center")

        title = " ".join((book.title or "Untitled").split())
        if len(title) > 70:
            title = title[:69].rstrip() + "…"
        title_label = tk.Label(
            card, text=title, bg=bg, fg=TEXT, font=FONT_SMALL, justify="left", anchor="w",
            wraplength=self._cover_w + 10, cursor="hand2",
        )
        title_label.grid(row=1, column=0, padx=8, sticky="ew")
        author = book.display_authors
        if len(author) > 34:
            author = author[:33].rstrip() + "…"
        author_label = tk.Label(
            card, text=author, bg=bg, fg=MUTED, font=FONT_SMALL, anchor="w",
            wraplength=self._cover_w + 10, justify="left", cursor="hand2",
        )
        author_label.grid(row=2, column=0, padx=8, pady=(0, 8), sticky="ew")

        info: dict[str, Any] = {
            "frame": card, "holder": holder, "image": image_label,
            "title": title_label, "author": author_label,
        }
        self._library_cards[key] = info
        for widget in (card, holder, image_label, title_label, author_label):
            widget.bind("<Button-1>", lambda _e, k=key: self._on_library_card_click(k))
            widget.bind("<Double-Button-1>", lambda _e, k=key: self._on_library_card_double_click(k))
            widget.bind("<MouseWheel>", self._on_library_wheel)

        photo = self._library_images.get(key)
        if photo is not None:
            image_label.configure(image=photo, text="")
        return info

    def _apply_library_card_state(self, key: str) -> None:
        info = self._library_cards.get(key)
        if info is None:
            return
        selected = key in self.library_selected
        bg = CARD_SELECTED_BG if selected else PANEL
        border = ACCENT if selected else BORDER
        try:
            info["frame"].configure(bg=bg, highlightbackground=border, highlightcolor=border)
            info["title"].configure(bg=bg)
            info["author"].configure(bg=bg)
        except tk.TclError:
            pass

    def _on_library_card_click(self, key: str) -> None:
        if key in self.library_selected:
            self.library_selected.discard(key)
        else:
            self.library_selected.add(key)
        self._apply_library_card_state(key)
        self._update_library_controls()

    def _on_library_card_double_click(self, key: str) -> None:
        book = next((b for b in self.library_books if b.key == key), None)
        if book is None:
            return
        self.library_selected.discard(key)
        self._apply_library_card_state(key)
        added, _already = self._add_books_to_selection([book])
        self._update_library_controls()
        if added:
            self._add_log(f"Added textbook from your library: {book.title_with_subtitle()}", "success")
            self.notebook.select(self.find_tab)

    def _on_library_select_all(self) -> None:
        self.library_selected = {b.key for b in self.library_filtered}
        for key in list(self._library_cards):
            self._apply_library_card_state(key)
        self._update_library_controls()

    def _on_library_clear_selection(self) -> None:
        self.library_selected.clear()
        for key in list(self._library_cards):
            self._apply_library_card_state(key)
        self._update_library_controls()

    def _on_library_add_selected(self) -> None:
        books = [b for b in self.library_filtered if b.key in self.library_selected]
        if not books:
            return
        self.library_selected.clear()
        for key in list(self._library_cards):
            self._apply_library_card_state(key)
        added, already = self._add_books_to_selection(books)
        self._update_library_controls()
        if added:
            self._add_log(
                f"Added {added} textbook{'s' if added != 1 else ''} from your library to the playlist"
                + (f" ({already} already selected)." if already else "."), "success"
            )
            self.notebook.select(self.find_tab)
        else:
            self._add_log("Every selected library textbook is already in the playlist.", "warn")

    def _on_library_remove_selected(self) -> None:
        books = [b for b in self.library_books if b.key in self.library_selected]
        if not books:
            return
        label = f"{len(books)} textbook{'s' if len(books) != 1 else ''}"
        if not messagebox.askyesno(
            "Remove from library",
            f"Remove {label} from your library?\n\nPlaylists you already created are not changed.",
            parent=self.root,
        ):
            return
        for book in books:
            self.storage.remove_book(book.key)
        self.library_selected.clear()
        self._add_log(f"Removed {label} from the library.", "dim")
        self._refresh_library()

    # -- cover images ----------------------------------------------------
    def _queue_library_covers(self) -> None:
        for book in self.library_books:
            key = book.key
            if key in self._library_images or key in self._library_no_cover or key in self._library_cover_requests:
                continue
            path = library.cached_cover(self.storage.data_dir, book)
            if path is not None:
                self._attach_library_cover(key, path)
                continue
            self._library_cover_requests.add(key)
            self._submit_cover_task(book)

    def _submit_cover_task(self, book: Book) -> None:
        """Queue a cover download on daemon worker threads (never blocks app exit)."""
        if not self._cover_threads:
            for idx in range(3):
                thread = threading.Thread(target=self._cover_worker, daemon=True, name=f"ytu-cover-{idx + 1}")
                thread.start()
                self._cover_threads.append(thread)
        # Hand the worker its own copy of the book so UI-thread mutation cannot race.
        self._cover_queue.put((book.key, Book.from_dict(book.to_dict()), self.storage.data_dir))

    def _cover_worker(self) -> None:
        while True:
            item = self._cover_queue.get()
            if item is None:
                return
            key, book, data_dir = item
            try:
                path = library.ensure_cover(book, data_dir)
            except Exception:  # pragma: no cover - ensure_cover is defensive already
                path = None
            try:
                self.events.put(("cover", key, str(path) if path else ""))
            except Exception:  # pragma: no cover - interpreter shutting down
                return

    def _handle_cover_loaded(self, key: str, path_str: str) -> None:
        self._library_cover_requests.discard(key)
        if not path_str:
            self._library_no_cover.add(key)
            return
        self._attach_library_cover(key, Path(path_str))

    def _attach_library_cover(self, key: str, path: Path) -> None:
        if key in self._library_images:
            return
        photo = self._load_cover_photo(path)
        if photo is None:
            self._library_no_cover.add(key)
            return
        self._library_images[key] = photo
        card = self._library_cards.get(key)
        if card is not None:
            try:
                card["image"].configure(image=photo, text="")
            except tk.TclError:
                pass

    def _load_cover_photo(self, path: Path) -> Optional[tk.PhotoImage]:
        try:
            from PIL import Image, ImageTk
        except Exception:  # pragma: no cover - Pillow is bundled
            Image = None  # type: ignore[assignment]
        if Image is not None:
            try:
                with Image.open(path) as img:
                    img = img.convert("RGB")
                    resample = getattr(Image, "Resampling", Image).LANCZOS
                    img.thumbnail((self._cover_w, self._cover_h), resample)
                    return ImageTk.PhotoImage(img, master=self.root)
            except Exception as exc:  # noqa: BLE001 - a broken cache file just means no cover
                logging.getLogger(__name__).debug("Could not load cover %s: %s", path, exc)
                return None
        try:
            photo = tk.PhotoImage(file=str(path), master=self.root)
            factor = max(photo.width() // max(1, self._cover_w), photo.height() // max(1, self._cover_h), 1)
            if factor > 1:
                photo = photo.subsample(factor, factor)
            return photo
        except Exception:  # pragma: no cover - Tk without PNG support
            return None

    def _shutdown_cover_pool(self) -> None:
        threads, self._cover_threads = self._cover_threads, []
        for _ in threads:
            try:
                self._cover_queue.put(None)
            except Exception:  # pragma: no cover
                pass

    # ==================================================================
    # Playlist creation
    # ==================================================================
    def _refresh_topics_count(self, _event: Any = None) -> None:
        """Live counter for the optional topics box (e.g. "3 topics").

        When no textbook is selected, the first topic also suggests a playlist
        name (never overwrites a name the user typed).
        """
        try:
            names = parse_topic_list(self.topics_text.get("1.0", "end"))
        except tk.TclError:
            return
        if not names:
            self.topics_count_var.set("")
        elif len(names) > MAX_CUSTOM_TOPICS:
            self.topics_count_var.set(f"{len(names)} topics — first {MAX_CUSTOM_TOPICS} used")
        else:
            self.topics_count_var.set(f"{len(names)} topic{'s' if len(names) != 1 else ''}")
        if not self.selected_books and (self._name_autofilled or not self.name_var.get().strip()):
            if names:
                suggested = f"{names[0]} — Video Companion"
                if self.name_var.get() != suggested:
                    self.name_var.set(suggested)
                    self._name_autofilled = True
            elif self._name_autofilled:
                self.name_var.set("")

    def _collect_options(self) -> BuildOptions:
        try:
            per_topic = int(self.videos_per_topic_var.get())
            max_videos = int(self.max_videos_var.get())
            min_minutes = int(self.min_minutes_var.get())
        except ValueError as exc:
            raise ValueError("The numeric options must be whole numbers (videos per topic, max videos, min length).") from exc
        if not (1 <= per_topic <= 10):
            raise ValueError("Videos per topic must be between 1 and 10.")
        if not (1 <= max_videos <= 200):
            raise ValueError("Max videos must be between 1 and 200.")
        if not (0 <= min_minutes <= 180):
            raise ValueError("Minimum length must be between 0 and 180 minutes.")
        custom_topics = parse_topic_list(self.topics_text.get("1.0", "end"))
        return BuildOptions.from_settings(
            self.settings,
            videos_per_topic=per_topic,
            max_videos=max_videos,
            min_duration_seconds=min_minutes * 60,
            privacy=self.privacy_var.get() if self.privacy_var.get() in PRIVACY_CHOICES else "private",  # invalid input fails closed
            custom_topics=custom_topics,
            auto_update=True,
        )

    def _on_create_playlist(self) -> None:
        name = " ".join(self.name_var.get().split())
        if not name:
            messagebox.showinfo(config.APP_NAME, "Give your playlist a name first.")
            self.name_entry.focus_set()
            return
        try:
            options = self._collect_options()
        except ValueError as exc:
            messagebox.showinfo(config.APP_NAME, str(exc))
            return
        if not self.selected_books and not options.custom_topics:
            messagebox.showinfo(
                config.APP_NAME,
                "Add at least one textbook — or type the topics you want in “Topics (optional)” "
                "to build the playlist without a textbook.",
            )
            self.topics_text.focus_set()
            return

        publish = bool(self.publish_var.get())
        if publish and not self.signed_in:
            create_local = messagebox.askyesno(
                "Not signed in",
                "You're not signed in to Google, so the playlist can't be published to YouTube yet.\n\n"
                "Create it locally now? You can export it to YouTube later with one click after signing in.",
            )
            if not create_local:
                return
            publish = False

        books = list(self.selected_books)
        if options.custom_topics and books:
            self._add_log(
                f"Creating “{name}” from {len(books)} textbook(s) using {len(options.custom_topics)} of your own topic(s) — "
                "headless Chrome will search YouTube for each topic.", "info"
            )
        elif options.custom_topics:
            self._add_log(
                f"Creating “{name}” from {len(options.custom_topics)} of your own topic(s) (no textbook) — "
                "headless Chrome will search YouTube for each topic.", "info"
            )
        else:
            self._add_log(
                f"Creating “{name}” from {len(books)} textbook(s) — headless Chrome will search YouTube for each topic.", "info"
            )

        def target(cancel: threading.Event) -> PlaylistRecord:
            return self.engine.create_playlist(
                name, books, options=options, publish=publish, description="",
                on_progress=self._progress_cb, cancel=cancel,
            )

        self._start_task("create playlist", target, on_success=self._after_create)

    def _after_create(self, record: PlaylistRecord) -> None:
        where = "on YouTube" if record.youtube_playlist_id else "locally"
        self._add_log(f"Playlist “{record.name}” created {where} with {record.active_count()} videos.", "success")
        self.selected_books.clear()
        self._render_selected_books()
        self.name_var.set("")
        self._name_autofilled = True
        self.topics_text.delete("1.0", "end")
        self._refresh_topics_count()
        self._refresh_playlists(select_id=record.id)
        self._refresh_library()
        self.notebook.select(self.playlists_tab)
        topics = ", ".join(t.name for t in record.topic_objects())
        lines = [
            f"“{record.name}” was created {where}.",
            "",
            f"Videos added: {record.active_count()}   ·   Topics: {topics}",
            f"Next automatic check: {format_timestamp(record.next_update_at)}",
        ]
        if record.youtube_url:
            lines.append(f"\nYouTube: {record.youtube_url}")
        else:
            lines.append("\nIt is saved locally only. Sign in and use “Export to YouTube” to publish it.")
        messagebox.showinfo("Playlist created", "\n".join(lines))

    # ==================================================================
    # Playlists tab
    # ==================================================================
    def _refresh_playlists(self, select_id: Optional[str] = None) -> None:
        try:
            current = select_id or self._current_playlist_id()
        except Exception:
            current = select_id
        self.playlists = self.storage.list_playlists()
        self.playlists_tree.delete(*self.playlists_tree.get_children())
        for record in self.playlists:
            self.playlists_tree.insert(
                "", "end", iid=record.id,
                values=(
                    record.name,
                    record.active_count(),
                    len(record.topics),
                    "YouTube" if record.youtube_playlist_id else "Local",
                    "on" if record.auto_update else "off",
                    format_timestamp(record.last_updated_at),
                ),
            )
        if self.settings.get("auto_update_enabled", True):
            self.playlists_info_var.set(f"Auto-update ON · {describe_next_due(next_due_time(self.playlists))}")
        else:
            self.playlists_info_var.set("Auto-update OFF (enable in Settings)")
        if current and current in self.playlists_tree.get_children():
            self.playlists_tree.selection_set(current)
            self.playlists_tree.focus(current)
            self._show_playlist_details(current)
        elif self.playlists:
            first = self.playlists_tree.get_children()[0]
            self.playlists_tree.selection_set(first)
            self._show_playlist_details(first)
        else:
            self._details_playlist_id = None
            self._set_text(
                self.playlist_details,
                "No playlists yet.\n\nGo to “Find Textbooks”, search for a subject, add one or more textbooks and "
                "press “Create playlist”. Your playlist will appear here with its books, topics and videos.",
            )

    def _current_playlist_id(self) -> Optional[str]:
        sel = self.playlists_tree.selection()
        return sel[0] if sel else None

    def _current_playlist(self) -> Optional[PlaylistRecord]:
        pid = self._current_playlist_id()
        if not pid:
            return None
        return next((p for p in self.playlists if p.id == pid), None)

    def _on_playlist_selected(self, _event: Any = None) -> None:
        pid = self._current_playlist_id()
        if pid:
            self._show_playlist_details(pid)

    def _show_playlist_details(self, playlist_id: str) -> None:
        record = next((p for p in self.playlists if p.id == playlist_id), None)
        if record is None:
            record = self.storage.get_playlist(playlist_id)
        if record is None:
            return
        self._details_playlist_id = record.id
        widget = self.playlist_details
        widget.configure(state="normal")
        widget.delete("1.0", "end")

        def add(text: str, tag: Optional[str] = None) -> None:
            widget.insert("end", text, tag)

        add(record.name + "\n", "h")
        if record.youtube_playlist_id:
            add("On YouTube: ")
            add(record.youtube_url + "\n", "link")
        else:
            add("Local only — not on YouTube yet (use “Export to YouTube”).\n", "sub")
        add(f"Created {format_timestamp(record.created_at)} · Last updated {format_timestamp(record.last_updated_at)} · "
            f"Last checked {format_timestamp(record.last_checked_at)}\n", "sub")
        add(f"Auto-update: {'on' if record.auto_update else 'off'} (every {record.update_interval_hours}h) · "
            f"Next check: {format_timestamp(record.next_update_at)}\n", "sub")

        add("\nBooks\n", "topic")
        record_books = record.book_objects()
        if record_books:
            for book in record_books:
                add(f"  • {book.title_with_subtitle()} — {book.display_authors}"
                    + (f" ({book.published_year})" if book.published_year else "")
                    + (f"  [{book.isbn}]" if book.isbn else "") + "\n")
        else:
            add("  (none — built from your own topics)\n", "meta")
        add("\nTopics\n", "topic")
        for topic in record.topic_objects():
            add(f"  • {topic.name}")
            if topic.source == "user":
                add("  (your topic)", "meta")
            add("\n")
            add("      searches: " + " | ".join(topic.queries) + "\n", "meta")

        videos = record.video_objects()
        active = [v for v in videos if v.status != "unavailable"]
        add(f"\nVideos ({len(active)})\n", "topic")
        for video in videos:
            flag = "   ⚠ unavailable" if video.status == "unavailable" else ""
            add(f"  {video.position:>2}. [{video.topic}] {video.title}{flag}\n", "vid")
            add(f"       {video.channel} · {video.duration_text} · {_fmt_views(video.view_count)} views · score {video.score:.2f}\n", "meta")

        add("\nDescription\n", "topic")
        add((record.description or "—") + "\n")
        widget.configure(state="disabled")

    def _require_selection(self) -> Optional[PlaylistRecord]:
        record = self._current_playlist()
        if record is None:
            messagebox.showinfo(config.APP_NAME, "Select a playlist in the list first.")
        return record

    def _on_open_youtube(self) -> None:
        record = self._require_selection()
        if record is None:
            return
        if record.youtube_url:
            webbrowser.open(record.youtube_url)
        else:
            messagebox.showinfo(
                config.APP_NAME,
                "This playlist is stored locally only.\nSign in, then use “Export to YouTube” to publish it.",
            )

    def _on_update_now(self) -> None:
        record = self._require_selection()
        if record is None:
            return
        if record.youtube_playlist_id and not self.signed_in:
            messagebox.showinfo(config.APP_NAME, "This playlist lives on YouTube — sign in with Google to update it.")
            return
        pid = record.id
        self._add_log(f"Looking for new videos for “{record.name}”…", "info")

        def target(cancel: threading.Event) -> list[Video]:
            return self.engine.update_playlist(pid, on_progress=self._progress_cb, cancel=cancel)

        self._start_task(f"update “{record.name}”", target, on_success=lambda videos: self._after_update(pid, videos))

    def _after_update(self, playlist_id: str, videos: list[Video]) -> None:
        record = self.storage.get_playlist(playlist_id)
        name = record.name if record else "playlist"
        self._refresh_playlists(select_id=playlist_id)
        if videos:
            self._add_log(f"Added {len(videos)} new video(s) to “{name}”.", "success")
            for video in videos:
                self._add_log(f"   + [{video.topic}] {video.title} — {video.channel}", "dim")
            lines = [f"Added {len(videos)} new video(s) to “{name}”:"]
            for video in videos[:8]:
                lines.append(f"  • [{video.topic}] {video.title} — {video.channel}")
            if len(videos) > 8:
                lines.append(f"  …and {len(videos) - 8} more")
            messagebox.showinfo("Playlist updated", "\n".join(lines))
        else:
            self._add_log(f"No new videos for “{name}” this time.", "info")
            self.status_var.set("Playlist is up to date.")

    def _on_check_new(self) -> None:
        record = self._require_selection()
        if record is None:
            return
        pid = record.id
        self._add_log(f"Checking “{record.name}” for new videos (preview only)…", "info")

        def target(cancel: threading.Event) -> list[Video]:
            return self.engine.check_for_updates(pid, apply=False, on_progress=self._progress_cb, cancel=cancel)

        self._start_task(f"check “{record.name}”", target, on_success=lambda videos: self._after_check(record.name, videos))

    def _after_check(self, name: str, videos: list[Video]) -> None:
        if not videos:
            self._add_log(f"No new videos for “{name}” right now.", "info")
            messagebox.showinfo("Check complete", f"No new matching videos for “{name}” right now.")
            return
        self._add_log(f"{len(videos)} new video(s) found for “{name}”.", "success")
        for video in videos:
            self._add_log(f"   would add: [{video.topic}] {video.title} — {video.channel} ({video.score:.2f})", "dim")
        lines = [f"Found {len(videos)} new video(s) for “{name}”:", ""]
        for video in videos[:8]:
            lines.append(f"  • [{video.topic}] {video.title} — {video.channel} ({video.score:.2f})")
        if len(videos) > 8:
            lines.append(f"  …and {len(videos) - 8} more")
        lines += ["", "Press “Update now” to add them to the playlist."]
        messagebox.showinfo("New videos found", "\n".join(lines))

    def _on_prune(self) -> None:
        record = self._require_selection()
        if record is None:
            return
        pid = record.id
        if not messagebox.askyesno(
            "Prune unavailable videos",
            f"Check every video in “{record.name}” and remove any that YouTube no longer serves?",
        ):
            return

        def target(cancel: threading.Event) -> int:
            return self.engine.prune_unavailable(pid, on_progress=self._progress_cb)

        def done(removed: int) -> None:
            self._refresh_playlists(select_id=pid)
            self._add_log(f"Pruned {removed} unavailable video(s) from “{record.name}”.", "success" if removed else "info")
            messagebox.showinfo("Prune complete", f"Removed {removed} unavailable video(s).")

        self._start_task("prune videos", target, on_success=done)

    def _on_export(self) -> None:
        record = self._require_selection()
        if record is None:
            return
        if record.youtube_playlist_id:
            messagebox.showinfo(config.APP_NAME, "This playlist is already on YouTube.")
            return
        if not self.signed_in:
            messagebox.showinfo(config.APP_NAME, "Sign in with Google first, then export the playlist to YouTube.")
            return
        pid = record.id

        def target(cancel: threading.Event) -> PlaylistRecord:
            return self.engine.export_local_playlist(pid, on_progress=self._progress_cb)

        def done(updated: PlaylistRecord) -> None:
            self._refresh_playlists(select_id=pid)
            self._add_log(f"Exported “{updated.name}” to YouTube: {updated.youtube_url}", "success")
            messagebox.showinfo("Exported", f"“{updated.name}” is now on YouTube:\n{updated.youtube_url}")

        self._start_task("export playlist", target, on_success=done)

    def _on_toggle_auto(self) -> None:
        record = self._require_selection()
        if record is None:
            return
        updated = self.engine.set_auto_update(record.id, not record.auto_update)
        self._refresh_playlists(select_id=updated.id)
        self._add_log(f"Auto-update for “{updated.name}” is now {'on' if updated.auto_update else 'off'}.", "info")
        if self._updater is not None:
            self._updater.wake()

    def _on_delete_playlist(self) -> None:
        record = self._require_selection()
        if record is None:
            return
        delete_yt = False
        if record.youtube_playlist_id:
            answer = messagebox.askyesnocancel(
                "Delete playlist",
                f"Delete “{record.name}”?\n\nYes  → delete from YouTube AND from {config.APP_NAME}\n"
                "No   → remove the local record only (the YouTube playlist stays)\nCancel → keep everything",
            )
            if answer is None:
                return
            delete_yt = bool(answer)
            if delete_yt and not self.signed_in:
                messagebox.showinfo(config.APP_NAME, "Sign in with Google to delete the playlist from YouTube.")
                return
        else:
            if not messagebox.askyesno("Delete playlist", f"Delete the local playlist “{record.name}”?"):
                return
        pid = record.id

        def target(cancel: threading.Event) -> None:
            self.engine.delete_playlist(pid, delete_from_youtube=delete_yt)

        def done(_result: Any) -> None:
            self._add_log(f"Deleted “{record.name}”" + (" (including from YouTube)." if delete_yt else "."), "info")
            self._details_playlist_id = None
            self._refresh_playlists()

        self._start_task("delete playlist", target, on_success=done)

    # ==================================================================
    # Auto-updater events
    # ==================================================================
    def _handle_autoupdate(self, level: str, message: str) -> None:
        if level == "error":
            self._add_log(message, "error")
        elif level == "progress":
            self._add_log(message, "success")
        else:
            self._add_log(message, "success")
        # Playlist records may have changed; refresh the list & details.
        try:
            self._refresh_playlists()
        except tk.TclError:
            pass

    # ==================================================================
    # Application updates (GitHub Releases)
    # ==================================================================
    def _update_repo(self) -> str:
        return str(self.settings.get("github_repo") or config.GITHUB_REPO).strip()

    def _auto_check_updates(self) -> None:
        if not self.settings.get("check_updates_on_launch", True):
            return
        repo = self._update_repo()

        def runner() -> None:
            result = app_updates.check_for_update(repo)
            self.events.put(("update_check", result, False))

        threading.Thread(target=runner, daemon=True, name="ytu-updatecheck").start()

    def _on_check_updates_clicked(self) -> None:
        repo = self._update_repo()

        def target(cancel: threading.Event) -> app_updates.UpdateCheck:
            return app_updates.check_for_update(repo)

        self._start_task(
            "check for updates", target, on_success=lambda result: self._handle_update_check(result, manual=True)
        )

    def _handle_update_check(self, result: app_updates.UpdateCheck, manual: bool = True) -> None:
        if result.error:
            self._add_log(f"Update check: {result.error}", "warn" if manual else "dim")
            if manual:
                messagebox.showinfo("Check for updates", f"Couldn't check for updates.\n\n{result.error}")
            return
        release = result.release
        if release is None:
            return
        if result.update_available:
            self._add_log(f"Update available: v{result.latest} (you have v{result.current}).", "success")
            self._show_update_dialog(result)
            return
        self._add_log(f"Up to date (v{result.current}).", "dim")
        if manual:
            self.status_var.set(f"You're up to date (v{result.current}).")
            messagebox.showinfo(
                "Check for updates",
                f"You're running the latest version (v{result.current}).",
            )

    def _show_update_dialog(self, result: app_updates.UpdateCheck) -> None:
        release = result.release
        if release is None:
            return
        win = tk.Toplevel(self.root)
        self._set_dialog_icon(win)
        win.title(f"Update available — v{result.latest}")
        win.configure(bg=PANEL)
        win.transient(self.root)
        win.grab_set()
        win.geometry("620x440")
        win.columnconfigure(0, weight=1)
        win.rowconfigure(1, weight=1)
        ttk.Label(win, text=f"Version {result.latest} is available", style="DialogTitle.TLabel").grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 4)
        )
        text = self._make_text(win, height=12, bg=PANEL)
        text.grid(row=1, column=0, sticky="nsew", padx=8)
        when = format_timestamp(release.published_at)
        lines = [
            f"You have v{result.current}. The latest release is “{release.name or release.tag}”"
            + (f" ({when})." if when != "—" else "."),
            "",
        ]
        notes = (release.notes or "").strip()
        if notes:
            lines += ["What's new:", notes[:2000], ""]
        if release.has_installer:
            lines.append(
                f"Installer: {release.installer_name} ({app_updates.format_size(release.installer_size)})"
            )
        else:
            lines.append(
                "This release has no installer attached — use “Open release page” to download it manually."
            )
        self._set_text(text, "\n".join(lines))

        buttons = ttk.Frame(win, style="Panel.TFrame")
        buttons.grid(row=2, column=0, sticky="ew", padx=16, pady=12)
        buttons.columnconfigure(0, weight=1)

        def open_page() -> None:
            webbrowser.open(release.html_url or f"https://github.com/{result.repo}/releases")

        ttk.Button(buttons, text="Later", command=win.destroy).grid(row=0, column=0, sticky="w")
        if release.html_url:
            ttk.Button(buttons, text="Open release page", command=open_page).grid(row=0, column=1, padx=6)
        if release.has_installer:
            ttk.Button(
                buttons, text="Download & install", style="Accent.TButton",
                command=lambda: (win.destroy(), self._download_update(result)),
            ).grid(row=0, column=2)

    def _download_update(self, result: app_updates.UpdateCheck) -> None:
        release = result.release
        if release is None or not release.has_installer:
            return
        filename = release.installer_name or f"YouTubeUniversity-Setup-{result.latest}.exe"
        dest = app_updates.default_download_dir() / filename
        self._add_log(f"Downloading update v{result.latest}…", "info")

        def target(cancel: threading.Event) -> Path:
            def report(fraction: float) -> None:
                # throttle log lines to steps of 5%
                shown = int(fraction * 100) // 5 * 5
                self._progress_cb("download", f"Downloading update v{result.latest}… {shown}%", shown / 100.0)

            try:
                return app_updates.download_file(release.installer_url, dest, progress=report, cancel=cancel)
            except app_updates.UpdateError as exc:
                if "cancelled" in str(exc).lower():
                    raise CancelledError("Update download cancelled.") from exc
                raise

        self._start_task("download update", target, on_success=self._install_update)

    def _install_update(self, path: Path) -> None:
        self._add_log(f"Update downloaded: {path}", "success")
        confirmed = messagebox.askyesno(
            "Update ready",
            f"The installer was downloaded to:\n{path}\n\n"
            "YouTube University will close now and the installer will start. Continue?",
        )
        if not confirmed:
            return
        try:
            app_updates.launch_installer(path)
        except app_updates.UpdateError as exc:
            messagebox.showerror("Update", str(exc))
            return
        self._on_close()

    # ==================================================================
    # Settings dialog
    # ==================================================================
    def _open_settings(self) -> None:
        win = tk.Toplevel(self.root)
        self._set_dialog_icon(win)
        win.title("Settings")
        win.configure(bg=PANEL)
        win.transient(self.root)
        win.grab_set()
        win.resizable(False, True)
        win.columnconfigure(0, weight=1)
        win.rowconfigure(0, weight=1)

        # The form can be taller than small screens, so it scrolls inside a
        # canvas while the Save/Cancel bar stays pinned at the bottom.
        canvas = tk.Canvas(win, bg=PANEL, highlightthickness=0, borderwidth=0, width=580, height=200)
        canvas.grid(row=0, column=0, sticky="nsew")
        vscroll = ttk.Scrollbar(win, orient="vertical", command=canvas.yview)
        vscroll.grid(row=0, column=1, sticky="ns")
        canvas.configure(yscrollcommand=vscroll.set)
        body = ttk.Frame(canvas, style="Panel.TFrame", padding=16)
        body.columnconfigure(1, weight=1)
        body_window = canvas.create_window((0, 0), window=body, anchor="nw")

        def _sync_scroll(_event: Any = None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.itemconfigure(body_window, width=canvas.winfo_width())

        body.bind("<Configure>", _sync_scroll)
        canvas.bind("<Configure>", _sync_scroll)

        def _on_wheel(event: Any) -> None:
            if getattr(event, "delta", 0):
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

        win.bind("<MouseWheel>", _on_wheel)

        ttk.Label(body, text="Settings", style="Section.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))

        fields_spec: list[tuple[str, str, str, str]] = [
            ("update_interval_hours", "Update every (hours)", "int", "How often living playlists are refreshed in the background."),
            ("max_new_per_update", "New videos per update", "int", "How many fresh videos each refresh may add."),
            ("max_topics", "Topics per playlist", "int", "How many topics are derived from the textbooks."),
            ("queries_per_topic", "Searches per topic", "int", "YouTube searches made for each topic."),
            ("max_per_channel", "Max videos per channel", "int", "Keeps any single channel from dominating."),
            ("results_per_query", "Results per search", "int", "Videos parsed from each YouTube search (max 20)."),
            ("google_books_api_key", "Google Books API key", "str", "Optional. Raises Google Books quota; Open Library works without it."),
            ("scrape_timeout_seconds", "Page timeout (s)", "int", "How long headless Chrome waits for a page."),
            ("github_repo", "Update repo (GitHub)", "str", "owner/name of the GitHub repository whose Releases are checked for app updates."),
            ("telegram_bot_token", "Telegram bot token", "secret", "From @BotFather in Telegram. Stored only in this computer's settings file; leave empty to turn Telegram off."),
            ("telegram_chat_id", "Telegram chat ID", "str", "Where update messages are sent: your numeric Telegram user ID (or a group/channel ID)."),
        ]
        row = 1
        vars_map: dict[str, tk.Variable] = {}
        current = self.storage.load_settings()
        for key, label, kind, hint in fields_spec:
            ttk.Label(body, text=label, style="Panel.TLabel").grid(row=row, column=0, sticky="w", pady=(6, 0), padx=(0, 12))
            var = tk.StringVar(value=str(current.get(key, "")))
            vars_map[key] = var
            entry = ttk.Entry(body, textvariable=var, width=28, show="•" if kind == "secret" else "")
            entry.grid(row=row, column=1, sticky="ew", pady=(6, 0), ipady=2)
            ttk.Label(body, text=hint, style="PanelMuted.TLabel", wraplength=380).grid(row=row + 1, column=1, sticky="w")
            row += 2

        bool_spec = [
            ("auto_update_enabled", "Automatically update living playlists in the background"),
            ("auto_update_on_launch", "Run due updates when the app starts"),
            ("telegram_notifications", "Send a Telegram message whenever videos are added to a playlist"),
            ("check_updates_on_launch", "Automatically check for app updates on launch"),
            ("headless", "Run Chrome headless (recommended)"),
        ]
        bool_vars: dict[str, tk.BooleanVar] = {}
        for key, label in bool_spec:
            var = tk.BooleanVar(value=bool(current.get(key, True)))
            bool_vars[key] = var
            ttk.Checkbutton(body, text=label, variable=var).grid(row=row, column=0, columnspan=2, sticky="w", pady=(6, 0))
            row += 1

        buttons = ttk.Frame(win, style="Panel.TFrame", padding=(16, 10, 16, 12))
        buttons.grid(row=1, column=0, columnspan=2, sticky="ew")
        buttons.columnconfigure(0, weight=1)

        def save() -> None:
            patch: dict[str, Any] = {}
            for key, _label, kind, _hint in fields_spec:
                raw = str(vars_map[key].get()).strip()
                if kind == "int":
                    try:
                        patch[key] = int(raw)
                    except ValueError:
                        messagebox.showerror("Settings", f"“{key}” must be a whole number.", parent=win)
                        return
                else:
                    patch[key] = raw
            for key, var in bool_vars.items():
                patch[key] = bool(var.get())
            if not (1 <= patch["update_interval_hours"] <= 720):
                messagebox.showerror("Settings", "Update interval must be between 1 and 720 hours.", parent=win)
                return
            self.settings = self.storage.update_settings(patch)
            self.engine.apply_settings(self.settings)
            self._add_log("Settings saved.", "success")
            win.destroy()
            self._refresh_playlists()
            if self._updater is not None:
                self._updater.wake()

        def send_telegram_test() -> None:
            token = str(vars_map["telegram_bot_token"].get()).strip()
            chat_id = str(vars_map["telegram_chat_id"].get()).strip()
            if not token or not chat_id:
                messagebox.showinfo("Settings", "Enter a Telegram bot token and chat ID first.", parent=win)
                return
            ok, detail = telegram.send_test_message(token, chat_id)
            if ok:
                messagebox.showinfo("Settings", "Test message sent — check Telegram.", parent=win)
            else:
                messagebox.showerror("Settings", f"Telegram message could not be sent:\n{detail}", parent=win)

        ttk.Button(buttons, text="Send Telegram test", command=send_telegram_test).grid(row=0, column=0, sticky="w")
        ttk.Button(buttons, text="Cancel", command=win.destroy).grid(row=0, column=1, padx=(0, 6))
        ttk.Button(buttons, text="Save", style="Accent.TButton", command=save).grid(row=0, column=2)

        # Size the dialog to its content, capped to 85% of the screen height;
        # anything taller scrolls.
        win.update_idletasks()
        width = body.winfo_reqwidth() + vscroll.winfo_reqwidth() + 2
        wanted = body.winfo_reqheight() + buttons.winfo_reqheight()
        height = min(wanted, int(win.winfo_screenheight() * 0.85))
        win.geometry(f"{width}x{height}")
        win.minsize(width, min(height, 360))

    # ==================================================================
    # Shutdown
    # ==================================================================
    def _on_close(self) -> None:
        try:
            if self._updater is not None:
                self._updater.stop()
            if self._cancel_event is not None:
                self._cancel_event.set()
            self._shutdown_cover_pool()
            self.engine.close()
        except Exception:  # noqa: BLE001 - never block closing
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover
        pass


def main() -> None:
    """Launch the desktop application."""
    # Windowed (PyInstaller) builds have no console: make stdout/stderr safe and
    # keep a log file next to the settings for troubleshooting.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    try:
        config.ensure_data_dir()
        logging.basicConfig(
            filename=str(config.DATA_DIR / "youtube_university.log"),
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
    except OSError:
        pass
    _enable_windows_dpi_awareness()
    root = tk.Tk()
    app = App(root)  # noqa: F841 - keeps the app alive with the Tk loop

    def _on_error(exc_type, exc_value, exc_tb) -> None:  # pragma: no cover - UI safety net
        import traceback

        traceback.print_exception(exc_type, exc_value, exc_tb)
        try:
            messagebox.showerror(config.APP_NAME, f"Unexpected error:\n{exc_value}")
        except Exception:
            pass

    root.report_callback_exception = _on_error  # type: ignore[assignment]
    root.mainloop()


if __name__ == "__main__":
    main()
