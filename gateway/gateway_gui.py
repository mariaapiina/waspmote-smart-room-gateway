import csv
import queue
import re
import threading
import time
import tkinter as tk
from collections import defaultdict, deque
from datetime import datetime
from tkinter import ttk, messagebox, filedialog

import serial.tools.list_ports
import matplotlib
matplotlib.use("TkAgg")
import matplotlib.dates as mdates
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

from digi.xbee.devices import Raw802Device
from digi.xbee.exception import TimeoutException, XBeeException

# --- Default 802.15.4 network settings ---
DEFAULT_PORT = "COM5"
DEFAULT_BAUD = "115200"
DEFAULT_PAN_ID = "1234"   # hex
DEFAULT_CHANNEL = "0C"    # hex

MAX_POINTS = 300
BATTERY_KEY = "BAT"
BATTERY_LOW = 20

# Stima potenze (Watt) per calcolo energetico simulato
WATT_LUCE = 40.0
WATT_AC = 850.0

# --- Palette Colori Dark Theme ---
BG_DARK = "#181825"
BG_PANEL = "#242436"
BG_CARD = "#2e2e44"
FG_TEXT = "#cdd6f4"
FG_MUTED = "#a6adc8"
ACCENT = "#89b4fa"
GREEN = "#a6e3a1"
RED = "#f38ba8"
YELLOW = "#f9e2af"


def parse_waspmote_frame(raw: bytes):
    """Return dict(serial, node, seq, values, raw_fields) or None."""
    idx = raw.find(b"<=>")
    if idx == -1:
        return None
    body = raw[idx + 5:].decode("ascii", errors="replace")
    tokens = body.split("#")
    if len(tokens) < 4:
        return None

    values = {}
    raw_fields = {}
    for tok in tokens[4:]:
        if ":" not in tok:
            continue
        if tok.startswith("STR:"):
            tok = tok[4:]
        if ":" not in tok:
            continue

        key, val = tok.split(":", 1)
        key = key.strip()
        val = val.strip()
        raw_fields[key] = val

        nums = []
        for part in re.split(r"[;,]", val):
            try:
                nums.append(float(part))
            except ValueError:
                nums = []
                break
        if not nums:
            continue
        if len(nums) == 1:
            values[key] = nums[0]
        else:
            for i, n in enumerate(nums, 1):
                values[f"{key}_{i}"] = n

    return {
        "serial": tokens[1],
        "node": tokens[2],
        "seq": tokens[3],
        "values": values,
        "raw_fields": raw_fields,
    }


class ToastNotification(tk.Frame):
    """Pop-up non bloccante in basso a destra che si chiude da solo."""
    def __init__(self, parent, title, message, accent_color=ACCENT, duration_ms=3500):
        super().__init__(
            parent, bg=BG_CARD, bd=0,
            highlightbackground=accent_color, highlightthickness=2
        )
        bar = tk.Frame(self, bg=accent_color, width=6)
        bar.pack(side="left", fill="y")

        content = tk.Frame(self, bg=BG_CARD, padx=12, pady=8)
        content.pack(side="left", fill="both", expand=True)

        hdr = tk.Frame(content, bg=BG_CARD)
        hdr.pack(fill="x")
        tk.Label(hdr, text=title, bg=BG_CARD, fg=accent_color, font=("Segoe UI", 9, "bold")).pack(side="left")
        btn_x = tk.Label(hdr, text="✕", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9, "bold"), cursor="hand2")
        btn_x.pack(side="right", padx=(10, 0))
        btn_x.bind("<Button-1>", lambda e: self.destroy())

        tk.Label(content, text=message, bg=BG_CARD, fg=FG_TEXT, font=("Segoe UI", 9), justify="left").pack(anchor="w", pady=(2, 0))

        self.after(duration_ms, self._safe_destroy)

    def _safe_destroy(self):
        if self.winfo_exists():
            self.destroy()


class ReceiverApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Waspmote Smart Room Gateway")
        self.geometry("1140x780")
        self.minsize(920, 640)
        self.configure(bg=BG_DARK)

        self.worker = None
        self.stop_event = threading.Event()
        self.msg_queue = queue.Queue()
        self.packet_count = 0

        self.data = defaultdict(lambda: defaultdict(lambda: deque(maxlen=MAX_POINTS)))
        self.node_cards = {}
        self.node_last_state = {}   # per rilevare cambi di stato (es. PIR 0 -> 1)
        self.active_toasts = []
        self.history_rows = []
        self.chart_dirty = False

        # Contatori energetici
        self.last_energy_ts = None
        self.total_kwh = 0.0
        self.eco_packets = 0

        self._setup_styles()
        self._build_ui()
        self._refresh_ports()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self._process_queue)

    # ------------------------------------------------------------ Stili TTK
    def _setup_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")

        style.configure(".", background=BG_DARK, foreground=FG_TEXT, font=("Segoe UI", 10))
        style.configure("TFrame", background=BG_DARK)
        style.configure("Panel.TFrame", background=BG_PANEL)
        style.configure("TLabel", background=BG_DARK, foreground=FG_TEXT)
        style.configure("Panel.TLabel", background=BG_PANEL, foreground=FG_TEXT)

        style.configure("TCheckbutton", background=BG_PANEL, foreground=FG_TEXT, font=("Segoe UI", 9))
        style.map("TCheckbutton", background=[("active", BG_PANEL)])

        style.configure("TEntry", fieldbackground=BG_CARD, foreground=FG_TEXT, insertcolor=FG_TEXT, bordercolor="#45475a")
        style.configure("TCombobox", fieldbackground=BG_CARD, background=BG_CARD, foreground=FG_TEXT, arrowcolor=ACCENT)
        style.map("TCombobox", fieldbackground=[("readonly", BG_CARD)], selectbackground=[("readonly", BG_CARD)])

        style.configure("Accent.TButton", background=ACCENT, foreground="#11111b", font=("Segoe UI", 10, "bold"), padding=6)
        style.map("Accent.TButton", background=[("active", "#b4befe"), ("disabled", "#45475a")])

        style.configure("Stop.TButton", background=RED, foreground="#11111b", font=("Segoe UI", 10, "bold"), padding=6)
        style.map("Stop.TButton", background=[("active", "#eba0ac"), ("disabled", "#45475a")])

        style.configure("Ghost.TButton", background=BG_CARD, foreground=FG_TEXT, padding=5)
        style.map("Ghost.TButton", background=[("active", "#3e3e5e")])

        style.configure("TNotebook", background=BG_DARK, borderwidth=0)
        style.configure("TNotebook.Tab", background=BG_PANEL, foreground=FG_MUTED, padding=(14, 7), font=("Segoe UI", 10, "bold"))
        style.map("TNotebook.Tab", background=[("selected", BG_CARD)], foreground=[("selected", ACCENT)])

        style.configure("Treeview", background=BG_PANEL, foreground=FG_TEXT, fieldbackground=BG_PANEL, rowheight=26, bordercolor="#313244")
        style.configure("Treeview.Heading", background=BG_CARD, foreground=ACCENT, font=("Segoe UI", 9, "bold"))
        style.map("Treeview", background=[("selected", "#45475a")])

    # ------------------------------------------------------------ UI Layout
    def _build_ui(self):
        # --- Header & Connection Bar ---
        top_frame = ttk.Frame(self, style="Panel.TFrame", padding=12)
        top_frame.pack(fill="x", padx=12, pady=(12, 6))

        hdr_row = tk.Frame(top_frame, bg=BG_PANEL)
        hdr_row.grid(row=0, column=0, columnspan=12, sticky="ew", pady=(0, 8))

        tk.Label(
            hdr_row, text="WASPMOTE 802.15.4 GATEWAY",
            bg=BG_PANEL, fg=ACCENT, font=("Segoe UI", 13, "bold")
        ).pack(side="left")

        # Toggle notifiche pop-up e suono
        self.var_popups = tk.BooleanVar(value=True)
        self.var_beep = tk.BooleanVar(value=False)
        ttk.Checkbutton(hdr_row, text="🔊 Suono", variable=self.var_beep).pack(side="right", padx=(10, 0))
        ttk.Checkbutton(hdr_row, text="🔔 Pop-up Eventi", variable=self.var_popups).pack(side="right")

        self.var_port = tk.StringVar(value=DEFAULT_PORT)
        self.var_baud = tk.StringVar(value=DEFAULT_BAUD)
        self.var_pan = tk.StringVar(value=DEFAULT_PAN_ID)
        self.var_ch = tk.StringVar(value=DEFAULT_CHANNEL)

        ttk.Label(top_frame, text="Porta COM:", style="Panel.TLabel").grid(row=1, column=0, padx=(0, 4))
        self.port_combo = ttk.Combobox(top_frame, textvariable=self.var_port, width=10)
        self.port_combo.grid(row=1, column=1, padx=(0, 4))

        ttk.Button(top_frame, text="↻", width=3, style="Ghost.TButton", command=self._refresh_ports).grid(row=1, column=2, padx=(0, 12))

        fields = [
            ("Baud:", self.var_baud, 9),
            ("PAN ID (hex):", self.var_pan, 7),
            ("Canale (hex):", self.var_ch, 5),
        ]
        col = 3
        for label, var, width in fields:
            ttk.Label(top_frame, text=label, style="Panel.TLabel").grid(row=1, column=col, padx=(4, 4))
            ttk.Entry(top_frame, textvariable=var, width=width).grid(row=1, column=col + 1, padx=(0, 12))
            col += 2

        self.btn_connect = ttk.Button(top_frame, text="▶ Avvia Ricezione", style="Accent.TButton", command=self.start)
        self.btn_connect.grid(row=1, column=col, padx=(10, 6))

        self.btn_disconnect = ttk.Button(top_frame, text="■ Stop", style="Stop.TButton", command=self.stop, state="disabled")
        self.btn_disconnect.grid(row=1, column=col + 1, padx=4)

        # --- Notebook Tabs ---
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=6)
        self.notebook.bind("<<NotebookTabChanged>>", lambda e: self._redraw_charts())

        self._build_dashboard_tab()
        self._build_charts_tab()
        self._build_packets_tab()

        # --- Status Bar ---
        bar = ttk.Frame(self, style="Panel.TFrame", padding=(12, 8))
        bar.pack(fill="x", padx=12, pady=(0, 12))

        self.lbl_led = tk.Label(bar, text="●", bg=BG_PANEL, fg=RED, font=("Segoe UI", 12))
        self.lbl_led.pack(side="left", padx=(0, 6))

        self.var_status = tk.StringVar(value="Disconnesso")
        self.var_count = tk.StringVar(value="Pacchetti: 0")
        self.var_last_seen = tk.StringVar(value="Ultimo pacchetto: -")

        ttk.Label(bar, textvariable=self.var_status, style="Panel.TLabel", font=("Segoe UI", 10, "bold")).pack(side="left")
        ttk.Label(bar, textvariable=self.var_count, style="Panel.TLabel").pack(side="left", padx=25)
        ttk.Label(bar, textvariable=self.var_last_seen, style="Panel.TLabel", foreground=FG_MUTED).pack(side="left")

        ttk.Button(bar, text="Pulisci Dati", style="Ghost.TButton", command=self.clear).pack(side="right", padx=(6, 0))
        ttk.Button(bar, text="Esporta CSV", style="Ghost.TButton", command=self.export_csv).pack(side="right")

    # ------------------------------------------------------------ Pop-up Toast Manager
    def show_toast(self, title, message, color=ACCENT, duration_ms=3500):
        if not self.var_popups.get():
            return
        if self.var_beep.get():
            self.bell()

        # Rimuove eventuali toast già chiusi
        self.active_toasts = [t for t in self.active_toasts if t.winfo_exists()]
        if len(self.active_toasts) >= 3:
            old = self.active_toasts.pop(0)
            old.destroy()

        toast = ToastNotification(self, title, message, accent_color=color, duration_ms=duration_ms)
        self.active_toasts.append(toast)
        self._reposition_toasts()
        toast.bind("<Destroy>", lambda e: self.after(10, self._reposition_toasts))

    def _reposition_toasts(self):
        self.active_toasts = [t for t in self.active_toasts if t.winfo_exists()]
        y_offset = 58
        for toast in reversed(self.active_toasts):
            toast.place(relx=1.0, rely=1.0, x=-20, y=-y_offset, anchor="se")
            toast.lift()
            y_offset += 72

    # ------------------------------------------------------------ TAB 1: Smart Room Dashboard
    def _build_dashboard_tab(self):
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="  🏠 Smart Room Live  ")

        # Barra riepilogo energetico in alto nel tab Dashboard
        kpi_bar = tk.Frame(tab, bg=BG_PANEL, padx=14, pady=10)
        kpi_bar.pack(fill="x", padx=8, pady=(8, 0))

        self.var_power = tk.StringVar(value="⚡ Consumo Istantaneo: 0 W")
        self.var_energy = tk.StringVar(value="📊 Energia Sessione: 0.000 Wh")
        self.var_eco = tk.StringVar(value="🌿 Modalità Eco-Saving: --%")

        tk.Label(kpi_bar, textvariable=self.var_power, bg=BG_PANEL, fg=YELLOW, font=("Segoe UI", 10, "bold")).pack(side="left")
        tk.Label(kpi_bar, textvariable=self.var_energy, bg=BG_PANEL, fg=ACCENT, font=("Segoe UI", 10, "bold")).pack(side="left", padx=30)
        tk.Label(kpi_bar, textvariable=self.var_eco, bg=BG_PANEL, fg=GREEN, font=("Segoe UI", 10, "bold")).pack(side="right")

        self.empty_dash_lbl = tk.Label(
            tab,
            text="In attesa di pacchetti dai nodi Waspmote...\nAvvia la connessione per visualizzare lo stato delle stanze.",
            bg=BG_DARK, fg=FG_MUTED, font=("Segoe UI", 12)
        )
        self.empty_dash_lbl.pack(expand=True)

        self.cards_container = ttk.Frame(tab)

    def _get_or_create_node_card(self, node_id, mac):
        if node_id in self.node_cards:
            return self.node_cards[node_id]

        if self.empty_dash_lbl.winfo_ismapped():
            self.empty_dash_lbl.pack_forget()
            self.cards_container.pack(fill="both", expand=True, padx=8, pady=8)

        idx = len(self.node_cards)
        row, col = divmod(idx, 2)
        self.cards_container.columnconfigure(col, weight=1)

        card = tk.Frame(self.cards_container, bg=BG_PANEL, bd=1, relief="solid", highlightbackground="#3b3b54", highlightthickness=1)
        card.grid(row=row, column=col, sticky="nsew", padx=8, pady=8)

        # Header Card
        hdr = tk.Frame(card, bg=BG_CARD, padx=14, pady=10)
        hdr.pack(fill="x")
        tk.Label(hdr, text=f"📍 {node_id}", bg=BG_CARD, fg=ACCENT, font=("Segoe UI", 13, "bold")).pack(side="left")
        lbl_mac = tk.Label(hdr, text=f"MAC: {mac}", bg=BG_CARD, fg=FG_MUTED, font=("Consolas", 9))
        lbl_mac.pack(side="right")

        # Body Card
        body = tk.Frame(card, bg=BG_PANEL, padx=16, pady=14)
        body.pack(fill="both", expand=True)

        lbl_pir = tk.Label(
            body, text="NESSUNA PRESENZA", bg="#313244", fg=FG_MUTED,
            font=("Segoe UI", 11, "bold"), padx=12, pady=8
        )
        lbl_pir.pack(fill="x", pady=(0, 12))

        act_frame = tk.Frame(body, bg=BG_PANEL)
        act_frame.pack(fill="x", pady=(0, 12))
        act_frame.columnconfigure(0, weight=1)
        act_frame.columnconfigure(1, weight=1)

        lbl_light = tk.Label(act_frame, text="💡 Luce: OFF", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 10, "bold"), pady=8)
        lbl_light.grid(row=0, column=0, sticky="ew", padx=(0, 5))

        lbl_ac = tk.Label(act_frame, text="❄️ Clima: OFF", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 10, "bold"), pady=8)
        lbl_ac.grid(row=0, column=1, sticky="ew", padx=(5, 0))

        # Riga ultimo cambio di stato
        lbl_event = tk.Label(
            body, text="Ultimo cambio stato: in attesa...",
            bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 9, "italic"), anchor="w"
        )
        lbl_event.pack(fill="x", pady=(0, 8))

        # Batteria + Timestamp
        foot = tk.Frame(body, bg=BG_PANEL)
        foot.pack(fill="x", pady=(4, 0))
        lbl_bat = tk.Label(foot, text="🔋 Batteria: --%", bg=BG_PANEL, fg=FG_TEXT, font=("Segoe UI", 10, "bold"))
        lbl_bat.pack(side="left")

        lbl_time = tk.Label(foot, text="Aggiornato: --:--:--", bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 9))
        lbl_time.pack(side="right")

        widgets = {
            "card": card,
            "pir": lbl_pir,
            "light": lbl_light,
            "ac": lbl_ac,
            "event": lbl_event,
            "bat": lbl_bat,
            "time": lbl_time,
        }
        self.node_cards[node_id] = widgets
        return widgets

    def _update_node_card(self, node_id, mac, values, now_str):
        w = self._get_or_create_node_card(node_id, mac)
        w["time"].configure(text=f"Aggiornato: {now_str}")

        pir_val = None
        for k, v in values.items():
            if "PIR" in k.upper():
                pir_val = int(v)
                break

        luce_val = int(values["LUCE"]) if "LUCE" in values else pir_val
        ac_val = int(values["AC"]) if "AC" in values else pir_val

        # Controlla se c'è stato un cambio di stato rispetto al pacchetto precedente
        prev = self.node_last_state.get(node_id, {})
        if pir_val is not None and prev.get("pir") != pir_val:
            if pir_val == 1:
                w["event"].configure(text=f"Ultimo cambio: Presenza rilevata alle {now_str}", fg=GREEN)
                self.show_toast(
                    f"🚶 Movimento in {node_id}",
                    "Presenza rilevata: Luce e Clima accesi.",
                    color=GREEN
                )
            else:
                w["event"].configure(text=f"Ultimo cambio: Stanza vuota alle {now_str}", fg=FG_MUTED)
                self.show_toast(
                    f"💤 Risparmio Energetico ({node_id})",
                    "Nessuna presenza: Luce e Clima spenti.",
                    color=ACCENT
                )

        if pir_val is not None:
            if pir_val == 1:
                w["pir"].configure(text="🚶 PRESENZA RILEVATA (PIR = 1)", bg="#2d4f3e", fg=GREEN)
            else:
                w["pir"].configure(text="💤 NESSUNA PRESENZA (PIR = 0)", bg="#313244", fg=FG_MUTED)

        if luce_val is not None:
            if luce_val == 1:
                w["light"].configure(text="💡 Luce: ACCESA", bg="#4a442d", fg=YELLOW)
            else:
                w["light"].configure(text="💡 Luce: SPENTA", bg=BG_CARD, fg=FG_MUTED)

        if ac_val is not None:
            if ac_val == 1:
                w["ac"].configure(text="❄️ Clima: ATTIVO", bg="#264359", fg=ACCENT)
            else:
                w["ac"].configure(text="❄️ Clima: SPENTO", bg=BG_CARD, fg=FG_MUTED)

        if BATTERY_KEY in values:
            bat = int(values[BATTERY_KEY])
            bat_color = RED if bat <= BATTERY_LOW else GREEN
            w["bat"].configure(text=f"🔋 Batteria: {bat}%", fg=bat_color)
            if bat <= BATTERY_LOW and prev.get("bat_alerted") is not True:
                self.show_toast(f"⚠️ Batteria Scarica ({node_id})", f"Livello batteria al {bat}%!", color=RED, duration_ms=5000)
                prev["bat_alerted"] = True
            elif bat > BATTERY_LOW:
                prev["bat_alerted"] = False

        prev["pir"] = pir_val
        prev["luce"] = luce_val
        prev["ac"] = ac_val
        self.node_last_state[node_id] = prev

        # Aggiorna KPI energetici
        now_ts = time.time()
        inst_watt = (WATT_LUCE if luce_val == 1 else 0.0) + (WATT_AC if ac_val == 1 else 0.0)
        if self.last_energy_ts is not None:
            dt_hours = (now_ts - self.last_energy_ts) / 3600.0
            self.total_kwh += (inst_watt * dt_hours) / 1000.0
        self.last_energy_ts = now_ts

        if inst_watt == 0:
            self.eco_packets += 1
        eco_pct = (self.eco_packets / max(1, self.packet_count + 1)) * 100.0

        self.var_power.set(f"⚡ Consumo Istantaneo: {inst_watt:.0f} W")
        self.var_energy.set(f"📊 Energia Sessione: {self.total_kwh * 1000:.2f} Wh")
        self.var_eco.set(f"🌿 Modalità Eco-Saving: {eco_pct:.1f}%")

    # ------------------------------------------------------------ TAB 2: Grafici
    def _build_charts_tab(self):
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="  📈 Grafici Sensori  ")

        top = ttk.Frame(tab, padding=(6, 8))
        top.pack(fill="x")
        ttk.Label(top, text="Variabile da visualizzare:").pack(side="left", padx=(4, 8))
        self.var_selected = tk.StringVar()
        self.combo = ttk.Combobox(top, textvariable=self.var_selected, state="readonly", width=18)
        self.combo.pack(side="left")
        self.combo.bind("<<ComboboxSelected>>", lambda e: self._redraw_charts(force=True))

        self.fig = Figure(figsize=(8, 5), dpi=100, constrained_layout=True, facecolor=BG_DARK)
        self.ax_bat = self.fig.add_subplot(2, 1, 1)
        self.ax_var = self.fig.add_subplot(2, 1, 2)
        self.canvas = FigureCanvasTkAgg(self.fig, master=tab)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        self._style_axes()

    def _style_axes(self):
        for ax in (self.ax_bat, self.ax_var):
            ax.set_facecolor(BG_PANEL)
            ax.tick_params(colors=FG_MUTED, labelsize=9)
            ax.xaxis.label.set_color(FG_TEXT)
            ax.yaxis.label.set_color(FG_TEXT)
            ax.title.set_color(ACCENT)
            for spine in ax.spines.values():
                spine.set_color("#45475a")
            ax.grid(True, color="#3b3b54", linestyle="--", alpha=0.6)
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M:%S"))

        self.ax_bat.set_title("Livello Batteria Nodi (%)", fontsize=11, fontweight="bold")
        self.ax_bat.set_ylabel("%")
        self.ax_bat.set_ylim(0, 105)

    # ------------------------------------------------------------ TAB 3: Pacchetti & Log
    def _build_packets_tab(self):
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="  📡 Log & Pacchetti Grezzi  ")

        columns = ("n", "time", "mac", "node", "bat", "length", "frame")
        self.tree = ttk.Treeview(tab, columns=columns, show="headings", height=12)
        headers = {
            "n": ("#", 45),
            "time": ("Ora", 80),
            "mac": ("MAC Mittente", 150),
            "node": ("Nodo", 100),
            "bat": ("BAT %", 60),
            "length": ("Len", 45),
            "frame": ("Frame ASCII", 480),
        }
        for col, (text, width) in headers.items():
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor="w", stretch=(col == "frame"))

        vsb = ttk.Scrollbar(tab, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")

        self.log = tk.Text(
            tab, height=7, state="disabled", wrap="word",
            bg="#11111b", fg=FG_TEXT, font=("Consolas", 9),
            insertbackground=FG_TEXT, relief="flat", padx=8, pady=6
        )
        log_vsb = ttk.Scrollbar(tab, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=log_vsb.set)
        self.log.grid(row=1, column=0, sticky="nsew", pady=(8, 0))
        log_vsb.grid(row=1, column=1, sticky="ns", pady=(8, 0))

        tab.rowconfigure(0, weight=3)
        tab.rowconfigure(1, weight=1)
        tab.columnconfigure(0, weight=1)

    # ------------------------------------------------------------ Helpers
    def _refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self.port_combo["values"] = ports
        if ports and self.var_port.get() not in ports:
            self.var_port.set(ports[0])

    def write_log(self, text):
        stamp = time.strftime("%H:%M:%S")
        self.log.configure(state="normal")
        self.log.insert("end", f"[{stamp}] {text}\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def export_csv(self):
        if not self.history_rows:
            messagebox.showinfo("Esporta CSV", "Nessun dato da esportare.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv")],
            initialfile=f"waspmote_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        )
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Numero", "Timestamp", "MAC", "Nodo", "Batteria", "Frame"])
            writer.writerows(self.history_rows)
        self.write_log(f"Dati esportati in {path}")
        self.show_toast("💾 Esportazione Completata", f"Salvato: {path.split('/')[-1]}", color=GREEN)

    def clear(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        for w in self.node_cards.values():
            w["card"].destroy()
        self.node_cards.clear()
        self.node_last_state.clear()
        self.cards_container.pack_forget()
        self.empty_dash_lbl.pack(expand=True)

        self.packet_count = 0
        self.eco_packets = 0
        self.total_kwh = 0.0
        self.last_energy_ts = None
        self.history_rows.clear()
        self.data.clear()
        self.combo["values"] = []
        self.var_selected.set("")
        self.var_count.set("Pacchetti: 0")
        self.var_last_seen.set("Ultimo pacchetto: -")
        self.var_power.set("⚡ Consumo Istantaneo: 0 W")
        self.var_energy.set("📊 Energia Sessione: 0.00 Wh")
        self.var_eco.set("🌿 Modalità Eco-Saving: --%")
        self.chart_dirty = True
        self._redraw_charts(force=True)

    # ------------------------------------------------------------ Charts
    def _plot_variable(self, ax, variable):
        colors = [ACCENT, GREEN, YELLOW, RED, "#cba6f7", "#94e2d5"]
        is_binary = any(k in variable.upper() for k in ("PIR", "LUCE", "AC"))
        for idx, (node, pts) in enumerate(sorted(self.data.get(variable, {}).items())):
            if not pts:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            color = colors[idx % len(colors)]
            drawstyle = "steps-post" if is_binary else "default"
            ax.plot(xs, ys, marker="o", markersize=4, linewidth=2, color=color, drawstyle=drawstyle, label=f"Nodo {node}")

    def _redraw_charts(self, force=False):
        if self.notebook.index(self.notebook.select()) != 1:
            return
        if not (self.chart_dirty or force):
            return
        self.chart_dirty = False

        self.ax_bat.clear()
        self._plot_variable(self.ax_bat, BATTERY_KEY)
        self.ax_bat.axhline(BATTERY_LOW, color=RED, linestyle="--", linewidth=1.2, label=f"Soglia Bassa ({BATTERY_LOW}%)")
        self._style_axes()
        if self.data.get(BATTERY_KEY):
            leg = self.ax_bat.legend(loc="lower left", fontsize=8, facecolor=BG_CARD, edgecolor="#45475a")
            for text in leg.get_texts():
                text.set_color(FG_TEXT)

        self.ax_var.clear()
        variable = self.var_selected.get()
        if variable:
            self._plot_variable(self.ax_var, variable)
            self.ax_var.set_title(f"Sensore / Attuatore: {variable}", fontsize=11, fontweight="bold")
            if self.data.get(variable):
                leg = self.ax_var.legend(loc="upper left", fontsize=8, facecolor=BG_CARD, edgecolor="#45475a")
                for text in leg.get_texts():
                    text.set_color(FG_TEXT)
        self._style_axes()
        if variable:
            self.ax_var.set_title(f"Sensore / Attuatore: {variable}", fontsize=11, fontweight="bold")

        self.canvas.draw_idle()

    def _update_combo(self):
        variables = sorted(self.data.keys())
        if list(self.combo["values"]) != variables:
            self.combo["values"] = variables
            if not self.var_selected.get() and variables:
                others = [v for v in variables if v != BATTERY_KEY]
                self.var_selected.set(others[0] if others else variables[0])

    # ------------------------------------------------------------ Start / Stop
    def start(self):
        try:
            baud = int(self.var_baud.get())
            pan = bytearray.fromhex(self.var_pan.get().zfill(4))
            ch = bytearray.fromhex(self.var_ch.get().zfill(2))
        except ValueError:
            messagebox.showerror("Errore", "Valori Baud / PAN ID / Canale non validi.")
            return

        self.btn_connect.configure(state="disabled")
        self.var_status.set("Connessione in corso...")
        self.lbl_led.configure(fg=YELLOW)
        self.stop_event.clear()
        self.worker = threading.Thread(
            target=self._worker, args=(self.var_port.get(), baud, pan, ch), daemon=True
        )
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        self.btn_disconnect.configure(state="disabled")
        self.var_status.set("Arresto in corso...")

    # ------------------------------------------------------------ Worker Thread
    def _worker(self, port, baud, pan, ch):
        xbee = Raw802Device(port, baud)
        try:
            xbee.open()
            xbee.set_pan_id(pan)
            xbee.set_parameter("CH", ch)
            self.msg_queue.put(("connected", f"PAN ID: {pan.hex().upper()}, Canale: {ch.hex().upper()}"))

            while not self.stop_event.is_set():
                try:
                    packet = xbee.read_data(timeout=1)
                    if packet is not None:
                        mac = str(packet.remote_device.get_64bit_addr())
                        self.msg_queue.put(("packet", (mac, bytes(packet.data))))
                except TimeoutException:
                    pass
                except XBeeException as e:
                    self.msg_queue.put(("log", f"Errore ricezione: {e}"))
        except Exception as e:
            self.msg_queue.put(("error", f"Errore connessione XBee: {e}"))
        finally:
            try:
                if xbee.is_open():
                    xbee.close()
            except Exception:
                pass
            self.msg_queue.put(("closed", "Porta seriale chiusa."))

    # ------------------------------------------------------------ Queue Processing
    def _handle_packet(self, mac, raw):
        now = datetime.now()
        now_str = now.strftime("%H:%M:%S")
        frame = raw.decode("ascii", errors="replace")
        parsed = parse_waspmote_frame(raw)

        node, bat = "-", ""
        if parsed:
            node = parsed["node"] or mac
            for var, value in parsed["values"].items():
                self.data[var][node].append((now, value))
            if BATTERY_KEY in parsed["values"]:
                bat = f"{parsed['values'][BATTERY_KEY]:.0f}"
            self._update_node_card(node, mac, parsed["values"], now_str)
            self.chart_dirty = True
            self._update_combo()

        self.packet_count += 1
        self.history_rows.append((self.packet_count, now.isoformat(), mac, node, bat, frame))
        self.tree.insert("", "end", values=(self.packet_count, now_str, mac, node, bat, len(raw), frame))
        self.tree.yview_moveto(1)

        self.var_count.set(f"Pacchetti: {self.packet_count}")
        self.var_last_seen.set(f"Ultimo pacchetto: {now_str} ({node})")
        self.write_log(f"Pacchetto da {node} [{mac}] ({len(raw)} byte)")

    def _process_queue(self):
        try:
            while True:
                kind, data = self.msg_queue.get_nowait()
                if kind == "connected":
                    self.var_status.set("In ascolto (Online)")
                    self.lbl_led.configure(fg=GREEN)
                    self.btn_disconnect.configure(state="normal")
                    self.write_log("Gateway avviato. " + data)
                    self.show_toast("📡 Gateway Online", data, color=GREEN)
                elif kind == "packet":
                    self._handle_packet(*data)
                elif kind == "log":
                    self.write_log(data)
                elif kind == "error":
                    self.write_log(data)
                    messagebox.showerror("Errore", data)
                elif kind == "closed":
                    self.write_log(data)
                    self.var_status.set("Disconnesso")
                    self.lbl_led.configure(fg=RED)
                    self.btn_connect.configure(state="normal")
                    self.btn_disconnect.configure(state="disabled")
        except queue.Empty:
            pass
        self._redraw_charts()
        self.after(200, self._process_queue)

    def on_close(self):
        self.stop_event.set()
        if self.worker is not None and self.worker.is_alive():
            self.worker.join(timeout=3)
        self.destroy()


if __name__ == "__main__":
    ReceiverApp().mainloop()
