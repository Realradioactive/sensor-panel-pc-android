import ctypes
import json
import os
import sys
import threading
import tkinter as tk
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

if sys.platform == "win32":
    from ctypes import wintypes

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = SCRIPT_DIR / "shelly_devices.json"
POLL_MS = 3000

DEFAULT_DEVICE = {
    "id": "prizim-default",
    "name": "Prizim",
    "ip": "192.168.1.159",
    "model": "S3PL-30110EU",
    "fw": "2.2.2",
}

# Win32 RegisterHotKey sabitleri
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

# Turkce Q'da AltGr+1/2/3 sembolleriyle cakismamasi icin Ctrl+Alt+Shift kullanilir.
GLOBAL_HOTKEYS = [
    (1, "Aç", MOD_CONTROL | MOD_ALT | MOD_SHIFT, ord("1"), "Ctrl+Alt+Shift+1", "on"),
    (2, "Kapat", MOD_CONTROL | MOD_ALT | MOD_SHIFT, ord("2"), "Ctrl+Alt+Shift+2", "off"),
    (3, "Aç/Kapa", MOD_CONTROL | MOD_ALT | MOD_SHIFT, ord("3"), "Ctrl+Alt+Shift+3", "toggle"),
    (4, "Yenile", MOD_CONTROL | MOD_ALT | MOD_SHIFT, ord("R"), "Ctrl+Alt+Shift+R", "refresh"),
    (5, "Göster", MOD_CONTROL | MOD_ALT | MOD_SHIFT, ord("P"), "Ctrl+Alt+Shift+P", "show"),
]

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

BG = "#12161c"
CARD_BG = "#1c222b"
BORDER = "#2b3441"
TEXT_MAIN = "#f3f4f6"
TEXT_MUTED = "#9ca3af"
GREEN = "#1f8b4c"
GREEN_ACTIVE = "#176c3b"
GREEN_SOFT = "#1f4e3d"
GREEN_TEXT = "#86efac"
RED = "#b83232"
RED_ACTIVE = "#932727"
BLUE = "#2563eb"
BLUE_ACTIVE = "#1d4ed8"
GRAY_BTN = "#374151"
GRAY_BTN_ACTIVE = "#4b5563"


def normalize_host(raw: str) -> str:
    text = (raw or "").strip()
    lower = text.lower()
    if lower.startswith("http://"):
        text = text[7:]
    elif lower.startswith("https://"):
        text = text[8:]
    text = text.split("/", 1)[0].strip()
    return text


def is_valid_host(host: str) -> bool:
    if not host:
        return False
    return not any(ch in host for ch in " \t?#\\")


def make_default_config() -> dict:
    dev = dict(DEFAULT_DEVICE)
    return {"default_id": dev["id"], "devices": [dev]}


def save_config(cfg: dict) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = CONFIG_FILE.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, CONFIG_FILE)


def load_config() -> tuple[dict, str | None]:
    if not CONFIG_FILE.exists():
        cfg = make_default_config()
        try:
            save_config(cfg)
        except OSError:
            pass
        return cfg, None

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        try:
            bak_path = CONFIG_FILE.with_suffix(".json.bak")
            if CONFIG_FILE.exists():
                os.replace(CONFIG_FILE, bak_path)
        except OSError:
            pass
        cfg = make_default_config()
        try:
            save_config(cfg)
        except OSError:
            pass
        return cfg, f"Ayar dosyası okunamadı, yedeklenip sıfırlandı ({exc})."

    devices = []
    seen_ids = set()
    raw_devices = raw.get("devices") if isinstance(raw, dict) else None
    if isinstance(raw_devices, list):
        for item in raw_devices:
            if not isinstance(item, dict):
                continue
            host = normalize_host(str(item.get("ip", "")))
            if not is_valid_host(host):
                continue
            dev_id = str(item.get("id") or uuid.uuid4().hex[:12])
            if dev_id in seen_ids:
                dev_id = uuid.uuid4().hex[:12]
            seen_ids.add(dev_id)
            name = str(item.get("name") or host).strip() or host
            devices.append(
                {
                    "id": dev_id,
                    "name": name,
                    "ip": host,
                    "model": str(item.get("model") or "").strip(),
                    "fw": str(item.get("fw") or "").strip(),
                }
            )

    if not devices:
        cfg = make_default_config()
        try:
            save_config(cfg)
        except OSError:
            pass
        return cfg, "Kayıtlı geçerli cihaz bulunamadı, varsayılan yüklendi."

    default_id = str(raw.get("default_id") or "") if isinstance(raw, dict) else ""
    if default_id not in {d["id"] for d in devices}:
        default_id = devices[0]["id"]

    return {"default_id": default_id, "devices": devices}, None


def call_rpc(host: str, endpoint: str, timeout: float = 4.0) -> dict:
    url = f"http://{host}/rpc/{endpoint}"
    with OPENER.open(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def format_rpc_error(exc: Exception, prefix: str) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 401:
            return f"{prefix}: Şifre koruması (HTTP 401) açık"
        return f"{prefix}: HTTP {exc.code}"
    msg = f"{prefix}: {exc}"
    return msg if len(msg) <= 56 else msg[:53] + "..."


def fmt_num(val, unit: str = "", digits: int = 1) -> str:
    if val is None:
        return "—"
    try:
        text = f"{float(val):.{digits}f}"
        return f"{text} {unit}".strip()
    except (TypeError, ValueError):
        return "—"


def fmt_energy(total_wh) -> str:
    if total_wh is None:
        return "—"
    try:
        wh = float(total_wh)
        if wh >= 1000:
            return f"{wh:.1f} Wh ({wh / 1000:.3f} kWh)"
        return f"{wh:.1f} Wh"
    except (TypeError, ValueError):
        return "—"


def fmt_uptime(seconds) -> str:
    if seconds is None:
        return "—"
    try:
        s = int(seconds)
        days, rem = divmod(s, 86400)
        hours, rem = divmod(rem, 3600)
        mins, secs = divmod(rem, 60)
        parts = []
        if days:
            parts.append(f"{days}g")
        if hours or days:
            parts.append(f"{hours}s")
        parts.append(f"{mins}dk")
        if not days and not hours:
            parts.append(f"{secs}sn")
        return " ".join(parts)
    except (TypeError, ValueError):
        return "—"


def fmt_pf(sw: dict) -> tuple[str, str]:
    if sw.get("pf") is not None:
        return "Güç Faktörü", fmt_num(sw.get("pf"), "", 2)
    apower = sw.get("apower")
    voltage = sw.get("voltage")
    current = sw.get("current")
    try:
        if apower is not None and voltage and current and float(current) >= 0.01:
            pf_est = min(1.0, max(0.0, abs(float(apower)) / (float(voltage) * float(current))))
            return "Güç Faktörü (≈)", f"{pf_est:.2f}"
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    return "Güç Faktörü (≈)", "—"


class GlobalHotkeyManager:
    def __init__(self, on_action, on_status) -> None:
        self._on_action = on_action
        self._on_status = on_status
        self._thread_id = None
        self._ready = threading.Event()
        self._thread = None
        self._id_to_action = {hk[0]: hk[5] for hk in GLOBAL_HOTKEYS}

    def start(self) -> None:
        if sys.platform != "win32":
            self._on_status([], [hk[4] for hk in GLOBAL_HOTKEYS])
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = wintypes.BOOL

        self._thread_id = kernel32.GetCurrentThreadId()
        registered: list[int] = []
        failed: list[str] = []

        for hk_id, _desc, mods, vk, display, _action in GLOBAL_HOTKEYS:
            if user32.RegisterHotKey(None, hk_id, mods | MOD_NOREPEAT, vk):
                registered.append(hk_id)
            else:
                failed.append(display)

        self._ready.set()
        self._on_status(registered, failed)

        msg = wintypes.MSG()
        try:
            while True:
                res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    break
                if msg.message == WM_HOTKEY:
                    action = self._id_to_action.get(int(msg.wParam))
                    if action:
                        self._on_action(action)
        finally:
            for hk_id in registered:
                user32.UnregisterHotKey(None, hk_id)

    def stop(self) -> None:
        if sys.platform != "win32" or self._thread is None:
            return
        self._ready.wait(timeout=0.5)
        if self._thread_id is not None:
            user32 = ctypes.windll.user32
            user32.PostThreadMessageW.argtypes = [
                wintypes.DWORD,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            user32.PostThreadMessageW.restype = wintypes.BOOL
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(timeout=0.5)


class DeviceDialog(tk.Toplevel):
    def __init__(
        self,
        parent: tk.Tk,
        title: str,
        existing_devices: list[dict],
        device: dict | None = None,
        is_default: bool = False,
    ) -> None:
        super().__init__(parent)
        self.title(title)
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self._existing_devices = existing_devices
        self._editing_id = device["id"] if device else None
        self._fetched_fw = device.get("fw", "") if device else ""
        self._was_default = is_default
        self.result: dict | None = None

        self.var_name = tk.StringVar(value=device["name"] if device else "")
        self.var_ip = tk.StringVar(value=device["ip"] if device else "")
        self.var_model = tk.StringVar(value=device.get("model", "") if device else "")
        self.var_default = tk.BooleanVar(value=is_default)

        self._build_ui()
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self._on_save())
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        self.update_idletasks()
        px = parent.winfo_x() + max(0, (parent.winfo_width() - self.winfo_width()) // 2)
        py = parent.winfo_y() + max(0, (parent.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{px}+{py}")
        self.entry_ip.focus_set()

    def _build_ui(self) -> None:
        outer = tk.Frame(self, bg=BG, padx=16, pady=14)
        outer.pack(fill="both", expand=True)

        tk.Label(outer, text="IP / Host (ör. 192.168.1.160)", bg=BG, fg=TEXT_MUTED, font=("Segoe UI", 8), anchor="w").pack(fill="x")
        ip_row = tk.Frame(outer, bg=BG)
        ip_row.pack(fill="x", pady=(2, 8))

        self.entry_ip = tk.Entry(
            ip_row,
            textvariable=self.var_ip,
            bg=CARD_BG,
            fg=TEXT_MAIN,
            insertbackground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 10),
            width=24,
        )
        self.entry_ip.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 6))

        self.btn_probe = tk.Button(
            ip_row,
            text="Bilgi Çek",
            bg=BLUE,
            fg=TEXT_MAIN,
            activebackground=BLUE_ACTIVE,
            activeforeground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=10,
            pady=4,
            cursor="hand2",
            command=self._probe_device,
        )
        self.btn_probe.pack(side="right")

        tk.Label(outer, text="Cihaz Adı (ör. Salon Prizi)", bg=BG, fg=TEXT_MUTED, font=("Segoe UI", 8), anchor="w").pack(fill="x")
        self.entry_name = tk.Entry(
            outer,
            textvariable=self.var_name,
            bg=CARD_BG,
            fg=TEXT_MAIN,
            insertbackground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 10),
        )
        self.entry_name.pack(fill="x", ipady=5, pady=(2, 8))

        tk.Label(outer, text="Model (opsiyonel)", bg=BG, fg=TEXT_MUTED, font=("Segoe UI", 8), anchor="w").pack(fill="x")
        self.entry_model = tk.Entry(
            outer,
            textvariable=self.var_model,
            bg=CARD_BG,
            fg=TEXT_MAIN,
            insertbackground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 10),
        )
        self.entry_model.pack(fill="x", ipady=5, pady=(2, 8))

        tk.Checkbutton(
            outer,
            text="Açılışta bu cihazı getir (varsayılan)",
            variable=self.var_default,
            bg=BG,
            fg=TEXT_MAIN,
            selectcolor=CARD_BG,
            activebackground=BG,
            activeforeground=TEXT_MAIN,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(0, 6))

        self.lbl_info = tk.Label(
            outer,
            text="İpucu: IP yazıp 'Bilgi Çek' dersen model ve ad otomatik okunur.",
            bg=BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
            anchor="w",
            wraplength=320,
            justify="left",
        )
        self.lbl_info.pack(fill="x", pady=(0, 10))

        btn_row = tk.Frame(outer, bg=BG)
        btn_row.pack(fill="x")

        tk.Button(
            btn_row,
            text="İptal",
            bg=GRAY_BTN,
            fg=TEXT_MAIN,
            activebackground=GRAY_BTN_ACTIVE,
            activeforeground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 9),
            padx=14,
            pady=5,
            cursor="hand2",
            command=self.destroy,
        ).pack(side="right", padx=(6, 0))

        tk.Button(
            btn_row,
            text="Kaydet",
            bg=GREEN,
            fg=TEXT_MAIN,
            activebackground=GREEN_ACTIVE,
            activeforeground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=14,
            pady=5,
            cursor="hand2",
            command=self._on_save,
        ).pack(side="right")

    def _probe_device(self) -> None:
        host = normalize_host(self.var_ip.get())
        if not is_valid_host(host):
            self.lbl_info.configure(text="Önce geçerli bir IP veya host adresi gir.", fg="#fbbf24")
            return
        self.var_ip.set(host)
        self.btn_probe.configure(state="disabled")
        self.lbl_info.configure(text=f"{host} sorgulanıyor...", fg=TEXT_MUTED)

        def worker() -> None:
            try:
                info = call_rpc(host, "Shelly.GetDeviceInfo", timeout=4.0)
                self._safe_update(self._on_probe_ok, info)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                self._safe_update(self._on_probe_err, format_rpc_error(exc, "Bağlanılamadı"))

        threading.Thread(target=worker, daemon=True).start()

    def _safe_update(self, func, *args) -> None:
        try:
            if self.winfo_exists():
                self.after(0, func, *args)
        except tk.TclError:
            pass

    def _on_probe_ok(self, info: dict) -> None:
        self.btn_probe.configure(state="normal")
        model = str(info.get("model") or info.get("app") or "").strip()
        fw = str(info.get("ver") or "").strip()
        remote_name = str(info.get("name") or "").strip()

        if model:
            self.var_model.set(model)
        if fw:
            self._fetched_fw = fw
        if remote_name and not self.var_name.get().strip():
            self.var_name.set(remote_name)

        if info.get("auth_en") is True:
            self.lbl_info.configure(
                text=f"Bulundu ({model or 'Shelly'}, FW {fw or '?'}), ancak şifre koruması (auth_en) açık.",
                fg="#fbbf24",
            )
        elif info.get("enhanced_security") is True:
            self.lbl_info.configure(
                text=f"Bulundu ({model or 'Shelly'}, FW {fw or '?'}), ancak enhanced_security (HTTPS) açık.",
                fg="#fbbf24",
            )
        else:
            label = " • ".join(p for p in [model or "Shelly", f"FW {fw}" if fw else ""] if p)
            self.lbl_info.configure(text=f"Bulundu: {label}", fg=GREEN_TEXT)

    def _on_probe_err(self, msg: str) -> None:
        self.btn_probe.configure(state="normal")
        self.lbl_info.configure(text=msg, fg="#f87171")

    def _on_save(self) -> None:
        host = normalize_host(self.var_ip.get())
        name = self.var_name.get().strip()
        model = self.var_model.get().strip()

        if not is_valid_host(host):
            messagebox.showwarning("Geçersiz Adres", "Lütfen geçerli bir IP veya host adresi gir.", parent=self)
            self.entry_ip.focus_set()
            return
        if not name:
            messagebox.showwarning("Eksik Ad", "Lütfen cihaz için bir ad gir.", parent=self)
            self.entry_name.focus_set()
            return

        for d in self._existing_devices:
            if d["id"] != self._editing_id and d["ip"].lower() == host.lower():
                messagebox.showwarning(
                    "Tekrarlanan IP",
                    f"'{host}' adresi zaten '{d['name']}' adıyla kayıtlı.",
                    parent=self,
                )
                return

        self.result = {
            "name": name,
            "ip": host,
            "model": model,
            "fw": self._fetched_fw,
            "make_default": bool(self.var_default.get() or self._was_default),
        }
        self.destroy()


class ShellyGUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Akıllı Priz Kontrol — Shelly")
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        self.root.minsize(430, 0)

        self.config_data, config_warn = load_config()
        self._combo_ids: list[str] = []
        self.active_device: dict = self._find_device(self.config_data["default_id"]) or self.config_data["devices"][0]

        self._device_gen = 0
        self._data_gen = 0
        self._poll_busy = False
        self._cmd_busy = False
        self._dialog_open = False
        self._closing = False
        self._after_id = None

        self.auto_refresh = tk.BooleanVar(value=True)
        self.fields: dict[str, tk.Label] = {}
        self.card_titles: dict[str, tk.Label] = {}

        self._configure_styles()
        self._build_ui()
        self._bind_local_shortcuts()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._refresh_device_combo(select_id=self.active_device["id"])
        self._update_header()

        self.hotkeys = GlobalHotkeyManager(
            on_action=lambda act: self._safe_after(self._handle_action, act),
            on_status=lambda reg, fail: self._safe_after(self._on_hotkey_status, reg, fail),
        )
        self.hotkeys.start()

        if config_warn:
            self.lbl_status.configure(text=config_warn[:56], fg="#fbbf24")

        self._fetch_device_info(self.active_device, self._device_gen)
        self.refresh()

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Device.TCombobox",
            fieldbackground=CARD_BG,
            background=GRAY_BTN,
            foreground=TEXT_MAIN,
            arrowcolor=TEXT_MAIN,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            padding=4,
        )
        style.map(
            "Device.TCombobox",
            fieldbackground=[("readonly", CARD_BG)],
            foreground=[("readonly", TEXT_MAIN)],
            background=[("readonly", GRAY_BTN), ("active", GRAY_BTN_ACTIVE)],
            selectbackground=[("readonly", CARD_BG)],
            selectforeground=[("readonly", TEXT_MAIN)],
        )
        self.root.option_add("*TCombobox*Listbox.background", CARD_BG)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT_MAIN)
        self.root.option_add("*TCombobox*Listbox.selectBackground", BLUE)
        self.root.option_add("*TCombobox*Listbox.selectForeground", TEXT_MAIN)
        self.root.option_add("*TCombobox*Listbox.font", ("Segoe UI", 9))

    def _build_ui(self) -> None:
        outer = tk.Frame(self.root, bg=BG, padx=16, pady=14)
        outer.pack(fill="both", expand=True)

        self.lbl_title = tk.Label(
            outer,
            text=self.active_device["name"],
            bg=BG,
            fg=TEXT_MAIN,
            font=("Segoe UI", 16, "bold"),
            anchor="w",
        )
        self.lbl_title.pack(fill="x")

        self.lbl_subtitle = tk.Label(
            outer,
            text="",
            bg=BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
            anchor="w",
        )
        self.lbl_subtitle.pack(fill="x", pady=(0, 8))

        # Cihaz seçici kartı
        dev_card = tk.Frame(outer, bg=CARD_BG, padx=10, pady=8)
        dev_card.pack(fill="x", pady=(0, 10))

        row1 = tk.Frame(dev_card, bg=CARD_BG)
        row1.pack(fill="x")

        tk.Label(
            row1,
            text="Cihaz:",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        ).pack(side="left", padx=(0, 6))

        self.combo_devices = ttk.Combobox(
            row1,
            state="readonly",
            style="Device.TCombobox",
            font=("Segoe UI", 9),
        )
        self.combo_devices.pack(side="left", fill="x", expand=True)
        self.combo_devices.bind("<<ComboboxSelected>>", self._on_combo_selected)

        self.btn_add = tk.Button(
            row1,
            text="+ Ekle",
            bg=BLUE,
            fg=TEXT_MAIN,
            activebackground=BLUE_ACTIVE,
            activeforeground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=9,
            pady=4,
            cursor="hand2",
            command=self._open_add_dialog,
        )
        self.btn_add.pack(side="left", padx=(6, 0))

        row2 = tk.Frame(dev_card, bg=CARD_BG)
        row2.pack(fill="x", pady=(6, 0))

        self.btn_default = tk.Button(
            row2,
            text="☆ Varsayılan Yap",
            bg=GRAY_BTN,
            fg=TEXT_MAIN,
            activebackground=GRAY_BTN_ACTIVE,
            activeforeground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=9,
            pady=3,
            cursor="hand2",
            command=self._set_default_active,
        )
        self.btn_default.pack(side="left")

        self.btn_delete = tk.Button(
            row2,
            text="Sil",
            bg=GRAY_BTN,
            fg="#fca5a5",
            activebackground=RED_ACTIVE,
            activeforeground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 8),
            padx=9,
            pady=3,
            cursor="hand2",
            command=self._delete_active_device,
        )
        self.btn_delete.pack(side="right", padx=(4, 0))

        self.btn_edit = tk.Button(
            row2,
            text="Düzenle",
            bg=GRAY_BTN,
            fg=TEXT_MAIN,
            activebackground=GRAY_BTN_ACTIVE,
            activeforeground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 8),
            padx=9,
            pady=3,
            cursor="hand2",
            command=self._open_edit_dialog,
        )
        self.btn_edit.pack(side="right")

        # Durum şeridi
        self.lbl_state = tk.Label(
            outer,
            text="BAĞLANIYOR...",
            bg=BORDER,
            fg=TEXT_MAIN,
            font=("Segoe UI", 13, "bold"),
            pady=10,
        )
        self.lbl_state.pack(fill="x", pady=(0, 10))

        btn_row = tk.Frame(outer, bg=BG)
        btn_row.pack(fill="x", pady=(0, 12))

        self.btn_on = tk.Button(
            btn_row,
            text="AÇ (1)",
            bg=GREEN,
            fg=TEXT_MAIN,
            activebackground=GREEN_ACTIVE,
            activeforeground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 10, "bold"),
            pady=7,
            cursor="hand2",
            command=lambda: self.send_command("Switch.Set?id=0&on=true", "Açma"),
        )
        self.btn_on.pack(side="left", expand=True, fill="x", padx=(0, 4))

        self.btn_off = tk.Button(
            btn_row,
            text="KAPAT (2)",
            bg=RED,
            fg=TEXT_MAIN,
            activebackground=RED_ACTIVE,
            activeforeground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 10, "bold"),
            pady=7,
            cursor="hand2",
            command=lambda: self.send_command("Switch.Set?id=0&on=false", "Kapatma"),
        )
        self.btn_off.pack(side="left", expand=True, fill="x", padx=4)

        self.btn_toggle = tk.Button(
            btn_row,
            text="AÇ / KAPA (3)",
            bg=BLUE,
            fg=TEXT_MAIN,
            activebackground=BLUE_ACTIVE,
            activeforeground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 10, "bold"),
            pady=7,
            cursor="hand2",
            command=lambda: self.send_command("Switch.Toggle?id=0", "Aç/Kapa"),
        )
        self.btn_toggle.pack(side="left", expand=True, fill="x", padx=4)

        self.btn_refresh = tk.Button(
            btn_row,
            text="Yenile",
            bg=GRAY_BTN,
            fg=TEXT_MAIN,
            activebackground=GRAY_BTN_ACTIVE,
            activeforeground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 10),
            pady=7,
            cursor="hand2",
            command=self._manual_refresh,
        )
        self.btn_refresh.pack(side="left", padx=(4, 0))

        grid = tk.Frame(outer, bg=BG)
        grid.pack(fill="x")
        grid.columnconfigure(0, weight=1, uniform="col")
        grid.columnconfigure(1, weight=1, uniform="col")

        specs = [
            ("apower", "Anlık Güç"),
            ("voltage", "Gerilim"),
            ("current", "Akım"),
            ("energy", "Toplam Enerji"),
            ("pf", "Güç Faktörü (≈)"),
            ("freq", "Frekans"),
            ("temp", "İç Sıcaklık"),
            ("rssi", "Wi-Fi Sinyali"),
            ("uptime", "Çalışma Süresi"),
            ("source", "Son Komut Kaynağı"),
        ]

        for idx, (key, title) in enumerate(specs):
            r, c = divmod(idx, 2)
            card = tk.Frame(grid, bg=CARD_BG, padx=10, pady=8)
            card.grid(
                row=r,
                column=c,
                sticky="nsew",
                padx=(0, 4) if c == 0 else (4, 0),
                pady=4,
            )
            title_lbl = tk.Label(
                card,
                text=title,
                bg=CARD_BG,
                fg=TEXT_MUTED,
                font=("Segoe UI", 8),
                anchor="w",
            )
            title_lbl.pack(fill="x")
            val_lbl = tk.Label(
                card,
                text="—",
                bg=CARD_BG,
                fg=TEXT_MAIN,
                font=("Segoe UI", 11, "bold"),
                anchor="w",
            )
            val_lbl.pack(fill="x", pady=(2, 0))
            self.card_titles[key] = title_lbl
            self.fields[key] = val_lbl

        err_card = tk.Frame(outer, bg=CARD_BG, padx=10, pady=7)
        err_card.pack(fill="x", pady=(4, 4))
        tk.Label(
            err_card,
            text="Koruma / Hata:",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
        ).pack(side="left")
        self.lbl_errors = tk.Label(
            err_card,
            text="Yok",
            bg=CARD_BG,
            fg=TEXT_MAIN,
            font=("Segoe UI", 9, "bold"),
        )
        self.lbl_errors.pack(side="left", padx=(6, 0))

        hk_card = tk.Frame(outer, bg=CARD_BG, padx=10, pady=7)
        hk_card.pack(fill="x", pady=(4, 10))
        tk.Label(
            hk_card,
            text="Pencere içi: 1 Aç | 2 Kapat | 3 Aç/Kapa | F5 Yenile",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            hk_card,
            text="Global (Ctrl+Alt+Shift+): 1 Aç | 2 Kapat | 3 Aç/Kapa | R Yenile | P Göster",
            bg=CARD_BG,
            fg=TEXT_MAIN,
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(fill="x", pady=(2, 0))
        self.lbl_hk_status = tk.Label(
            hk_card,
            text="Global kısayollar kaydediliyor...",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
            anchor="w",
        )
        self.lbl_hk_status.pack(fill="x", pady=(2, 0))

        footer = tk.Frame(outer, bg=BG)
        footer.pack(fill="x")

        tk.Checkbutton(
            footer,
            text="Oto yenile (3 sn)",
            variable=self.auto_refresh,
            bg=BG,
            fg=TEXT_MUTED,
            selectcolor=CARD_BG,
            activebackground=BG,
            activeforeground=TEXT_MAIN,
            font=("Segoe UI", 8),
            command=self._on_auto_toggle,
        ).pack(side="left")

        self.lbl_status = tk.Label(
            footer,
            text="Son güncelleme: --:--:--",
            bg=BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
            anchor="e",
        )
        self.lbl_status.pack(side="right")

    def _find_device(self, dev_id: str) -> dict | None:
        for d in self.config_data["devices"]:
            if d["id"] == dev_id:
                return d
        return None

    def _refresh_device_combo(self, select_id: str) -> None:
        devices = self.config_data["devices"]
        self._combo_ids = [d["id"] for d in devices]
        labels = [f"{d['name']} ({d['ip']})" for d in devices]
        self.combo_devices["values"] = labels
        if select_id in self._combo_ids:
            self.combo_devices.current(self._combo_ids.index(select_id))
        elif self._combo_ids:
            self.combo_devices.current(0)
        self._update_default_button()

    def _update_default_button(self) -> None:
        is_def = self.active_device["id"] == self.config_data["default_id"]
        if is_def:
            self.btn_default.configure(
                text="★ Varsayılan",
                bg=GREEN_SOFT,
                fg=GREEN_TEXT,
                activebackground=GREEN_SOFT,
                activeforeground=GREEN_TEXT,
            )
        else:
            self.btn_default.configure(
                text="☆ Varsayılan Yap",
                bg=GRAY_BTN,
                fg=TEXT_MAIN,
                activebackground=GRAY_BTN_ACTIVE,
                activeforeground=TEXT_MAIN,
            )

    def _update_header(self) -> None:
        name = self.active_device["name"]
        self.root.title(f"{name} — Shelly Kontrol")
        self.lbl_title.configure(text=name)
        parts = []
        if self.active_device.get("model"):
            parts.append(self.active_device["model"])
        parts.append(self.active_device["ip"])
        if self.active_device.get("fw"):
            parts.append(f"FW {self.active_device['fw']}")
        self.lbl_subtitle.configure(text="  •  ".join(parts))

    def _reset_readings(self) -> None:
        self.lbl_state.configure(text="BAĞLANIYOR...", bg=BORDER)
        for lbl in self.fields.values():
            lbl.configure(text="—")
        self.card_titles["pf"].configure(text="Güç Faktörü (≈)")
        self.lbl_errors.configure(text="Yok", fg=TEXT_MAIN)

    def _select_device(self, dev_id: str) -> None:
        dev = self._find_device(dev_id)
        if not dev:
            return
        self.active_device = dev
        self._device_gen += 1
        self._data_gen += 1
        self._poll_busy = False
        self._cmd_busy = False
        self._set_action_buttons(True)

        self._refresh_device_combo(select_id=dev["id"])
        self._update_header()
        self._reset_readings()
        self.lbl_status.configure(text=f"{dev['name']} yükleniyor...", fg=TEXT_MUTED)

        self._fetch_device_info(dev, self._device_gen)
        self.refresh()

    def _on_combo_selected(self, _event) -> None:
        idx = self.combo_devices.current()
        if 0 <= idx < len(self._combo_ids):
            chosen_id = self._combo_ids[idx]
            if chosen_id != self.active_device["id"]:
                self._select_device(chosen_id)

    def _set_default_active(self) -> None:
        dev = self.active_device
        if self.config_data["default_id"] == dev["id"]:
            self.lbl_status.configure(text=f"{dev['name']} zaten açılış varsayılanı.", fg=GREEN_TEXT)
            return
        self.config_data["default_id"] = dev["id"]
        try:
            save_config(self.config_data)
            self._update_default_button()
            self.lbl_status.configure(text=f"Açılış cihazı kaydedildi: {dev['name']}", fg=GREEN_TEXT)
        except OSError as exc:
            messagebox.showerror("Kayıt Hatası", f"Ayarlar kaydedilemedi:\n{exc}", parent=self.root)

    def _open_add_dialog(self) -> None:
        self._dialog_open = True
        dlg = DeviceDialog(
            self.root,
            "Yeni Cihaz Ekle",
            existing_devices=self.config_data["devices"],
            device=None,
            is_default=False,
        )
        try:
            self.root.wait_window(dlg)
        finally:
            self._dialog_open = False

        if not dlg.result:
            return
        res = dlg.result
        new_dev = {
            "id": uuid.uuid4().hex[:12],
            "name": res["name"],
            "ip": res["ip"],
            "model": res["model"],
            "fw": res["fw"],
        }
        self.config_data["devices"].append(new_dev)
        if res["make_default"]:
            self.config_data["default_id"] = new_dev["id"]
        try:
            save_config(self.config_data)
        except OSError as exc:
            messagebox.showerror("Kayıt Hatası", f"Cihaz kaydedilemedi:\n{exc}", parent=self.root)
            return
        self._select_device(new_dev["id"])

    def _open_edit_dialog(self) -> None:
        dev = self.active_device
        is_def = dev["id"] == self.config_data["default_id"]
        self._dialog_open = True
        dlg = DeviceDialog(
            self.root,
            "Cihazı Düzenle",
            existing_devices=self.config_data["devices"],
            device=dev,
            is_default=is_def,
        )
        try:
            self.root.wait_window(dlg)
        finally:
            self._dialog_open = False

        if not dlg.result:
            return
        res = dlg.result
        dev["name"] = res["name"]
        dev["ip"] = res["ip"]
        dev["model"] = res["model"]
        if res["fw"]:
            dev["fw"] = res["fw"]
        if res["make_default"]:
            self.config_data["default_id"] = dev["id"]
        try:
            save_config(self.config_data)
        except OSError as exc:
            messagebox.showerror("Kayıt Hatası", f"Değişiklik kaydedilemedi:\n{exc}", parent=self.root)
            return
        self._select_device(dev["id"])

    def _delete_active_device(self) -> None:
        devices = self.config_data["devices"]
        if len(devices) <= 1:
            messagebox.showinfo("Bilgi", "En az bir cihaz kayıtlı kalmalıdır.", parent=self.root)
            return
        dev = self.active_device
        ok = messagebox.askyesno(
            "Cihazı Sil",
            f"'{dev['name']}' ({dev['ip']}) listeden silinsin mi?",
            parent=self.root,
        )
        if not ok:
            return
        self.config_data["devices"] = [d for d in devices if d["id"] != dev["id"]]
        if self.config_data["default_id"] == dev["id"]:
            self.config_data["default_id"] = self.config_data["devices"][0]["id"]
        try:
            save_config(self.config_data)
        except OSError as exc:
            messagebox.showerror("Kayıt Hatası", f"Ayarlar güncellenemedi:\n{exc}", parent=self.root)
            return
        self._select_device(self.config_data["default_id"])

    def _bind_local_shortcuts(self) -> None:
        self.root.bind("1", lambda e: self._on_local_key(e, "on"))
        self.root.bind("2", lambda e: self._on_local_key(e, "off"))
        self.root.bind("3", lambda e: self._on_local_key(e, "toggle"))
        self.root.bind("<F5>", lambda e: self._on_local_key(e, "refresh"))

    def _on_local_key(self, event, action: str) -> None:
        if self._dialog_open:
            return
        if event.widget.winfo_class() in ("Entry", "TEntry", "Text", "TCombobox"):
            return
        self._handle_action(action)

    def _handle_action(self, action: str) -> None:
        if action == "on":
            self.send_command("Switch.Set?id=0&on=true", "Açma")
        elif action == "off":
            self.send_command("Switch.Set?id=0&on=false", "Kapatma")
        elif action == "toggle":
            self.send_command("Switch.Toggle?id=0", "Aç/Kapa")
        elif action == "refresh":
            self._manual_refresh()
        elif action == "show":
            self._bring_to_front()

    def _bring_to_front(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(150, lambda: self._safe_drop_topmost())
        self.root.focus_force()

    def _safe_drop_topmost(self) -> None:
        if not self._closing:
            try:
                self.root.attributes("-topmost", False)
            except tk.TclError:
                pass

    def _on_hotkey_status(self, registered: list[int], failed: list[str]) -> None:
        if failed:
            msg = f"Çakışan kısayol: {', '.join(failed)}"
            self.lbl_hk_status.configure(text=msg, fg="#fbbf24")
        else:
            self.lbl_hk_status.configure(
                text=f"Global kısayollar aktif ({len(registered)}/{len(GLOBAL_HOTKEYS)}) • Seçili cihaza uygulanır",
                fg=GREEN_TEXT,
            )

    def _safe_after(self, func, *args) -> None:
        if self._closing:
            return
        try:
            self.root.after(0, func, *args)
        except tk.TclError:
            pass

    def _schedule_next(self) -> None:
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if not self._closing and self.auto_refresh.get():
            self._after_id = self.root.after(POLL_MS, self.refresh)

    def _on_auto_toggle(self) -> None:
        self._schedule_next()

    def _set_action_buttons(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for btn in (self.btn_on, self.btn_off, self.btn_toggle):
            btn.configure(state=state)

    def _manual_refresh(self) -> None:
        self._fetch_device_info(self.active_device, self._device_gen)
        self.refresh()

    def _fetch_device_info(self, dev: dict, dev_gen: int) -> None:
        host = dev["ip"]

        def worker() -> None:
            try:
                info = call_rpc(host, "Shelly.GetDeviceInfo", timeout=4.0)
                self._safe_after(self._on_info_ok, info, dev_gen)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _on_info_ok(self, info: dict, dev_gen: int) -> None:
        if dev_gen != self._device_gen:
            return
        changed = False
        model = str(info.get("model") or info.get("app") or "").strip()
        fw = str(info.get("ver") or "").strip()
        if model and self.active_device.get("model") != model:
            self.active_device["model"] = model
            changed = True
        if fw and self.active_device.get("fw") != fw:
            self.active_device["fw"] = fw
            changed = True
        if changed:
            self._update_header()

    def refresh(self) -> None:
        if self._closing or self._poll_busy or self._cmd_busy:
            self._schedule_next()
            return
        self._poll_busy = True
        host = self.active_device["ip"]
        gen = self._data_gen

        def worker() -> None:
            try:
                data = call_rpc(host, "Shelly.GetStatus")
                self._safe_after(self._on_status_ok, data, gen)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                self._safe_after(self._on_error, format_rpc_error(exc, "Bağlantı hatası"), gen)

        threading.Thread(target=worker, daemon=True).start()

    def send_command(self, endpoint: str, label: str) -> None:
        if self._closing or self._cmd_busy:
            return
        self._data_gen += 1
        self._poll_busy = False
        self._cmd_busy = True
        self._set_action_buttons(False)
        host = self.active_device["ip"]
        gen = self._data_gen
        self.lbl_status.configure(text=f"{label} gönderiliyor...", fg=TEXT_MUTED)

        def worker() -> None:
            try:
                call_rpc(host, endpoint)
                data = call_rpc(host, "Shelly.GetStatus")
                self._safe_after(self._on_cmd_ok, data, label, gen)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                self._safe_after(self._on_cmd_err, format_rpc_error(exc, f"{label} başarısız"), gen)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_data(self, data: dict) -> None:
        sw = data.get("switch:0") or {}
        wifi = data.get("wifi") or {}
        sys_info = data.get("sys") or {}

        is_on = sw.get("output")
        if is_on is True:
            self.lbl_state.configure(text="AÇIK", bg=GREEN)
        elif is_on is False:
            self.lbl_state.configure(text="KAPALI", bg=RED)
        else:
            self.lbl_state.configure(text="BİLİNMİYOR", bg=BORDER)

        self.fields["apower"].configure(text=fmt_num(sw.get("apower"), "W", 2))
        self.fields["voltage"].configure(text=fmt_num(sw.get("voltage"), "V", 1))
        self.fields["current"].configure(text=fmt_num(sw.get("current"), "A", 3))
        aenergy = sw.get("aenergy") or {}
        self.fields["energy"].configure(text=fmt_energy(aenergy.get("total")))

        pf_title, pf_val = fmt_pf(sw)
        self.card_titles["pf"].configure(text=pf_title)
        self.fields["pf"].configure(text=pf_val)

        self.fields["freq"].configure(text=fmt_num(sw.get("freq"), "Hz", 1))
        temp = sw.get("temperature") or {}
        self.fields["temp"].configure(text=fmt_num(temp.get("tC"), "°C", 1))
        rssi = wifi.get("rssi")
        self.fields["rssi"].configure(text=f"{rssi} dBm" if rssi is not None else "—")
        self.fields["uptime"].configure(text=fmt_uptime(sys_info.get("uptime")))
        self.fields["source"].configure(text=str(sw.get("source") or "—"))

        errors = sw.get("errors") or []
        if errors:
            self.lbl_errors.configure(text=", ".join(str(e) for e in errors), fg="#f87171")
        else:
            self.lbl_errors.configure(text="Yok", fg=TEXT_MAIN)

    def _on_status_ok(self, data: dict, gen: int) -> None:
        if gen != self._data_gen:
            return
        self._poll_busy = False
        self._apply_data(data)
        now = datetime.now().strftime("%H:%M:%S")
        self.lbl_status.configure(text=f"Son güncelleme: {now}", fg=TEXT_MUTED)
        self._schedule_next()

    def _on_error(self, msg: str, gen: int) -> None:
        if gen != self._data_gen:
            return
        self._poll_busy = False
        self.lbl_state.configure(text="BAĞLANTI YOK", bg="#4b5563")
        self.lbl_status.configure(text=msg, fg="#f87171")
        self._schedule_next()

    def _on_cmd_ok(self, data: dict, label: str, gen: int) -> None:
        if gen != self._data_gen:
            return
        self._cmd_busy = False
        self._set_action_buttons(True)
        self._apply_data(data)
        now = datetime.now().strftime("%H:%M:%S")
        self.lbl_status.configure(text=f"{label} tamamlandı ({now})", fg=GREEN_TEXT)
        self._schedule_next()

    def _on_cmd_err(self, msg: str, gen: int) -> None:
        if gen != self._data_gen:
            return
        self._cmd_busy = False
        self._set_action_buttons(True)
        self.lbl_status.configure(text=msg, fg="#f87171")
        self._schedule_next()

    def _on_close(self) -> None:
        self._closing = True
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
        self.hotkeys.stop()
        self.root.destroy()


def resolve_cli_device(cfg: dict, target_name: str | None, target_ip: str | None) -> tuple[str, str] | None:
    if target_ip:
        host = normalize_host(target_ip)
        return (host, host) if is_valid_host(host) else None

    devices = cfg["devices"]
    if target_name:
        needle = target_name.strip().lower()
        for d in devices:
            if d["name"].lower() == needle or d["ip"].lower() == needle or d["id"].lower() == needle:
                return d["name"], d["ip"]
        return None

    for d in devices:
        if d["id"] == cfg["default_id"]:
            return d["name"], d["ip"]
    return devices[0]["name"], devices[0]["ip"]


def run_cli(args: list[str]) -> bool:
    routes = {
        "--on": ("Switch.Set?id=0&on=true", "Acildi"),
        "--off": ("Switch.Set?id=0&on=false", "Kapatildi"),
        "--toggle": ("Switch.Toggle?id=0", "Degistirildi"),
        "--status": ("Switch.GetStatus?id=0", None),
    }

    action = None
    list_mode = False
    target_name = None
    target_ip = None

    i = 0
    while i < len(args):
        token = args[i]
        low = token.lower()
        if low in routes:
            action = low
        elif low == "--list":
            list_mode = True
        elif low == "--device" and i + 1 < len(args):
            target_name = args[i + 1]
            i += 1
        elif low == "--ip" and i + 1 < len(args):
            target_ip = args[i + 1]
            i += 1
        else:
            return False
        i += 1

    if not list_mode and action is None:
        return False

    cfg, _ = load_config()

    if list_mode:
        if sys.stdout is not None:
            for d in cfg["devices"]:
                mark = " (varsayilan)" if d["id"] == cfg["default_id"] else ""
                print(f"- {d['name']} [{d['ip']}]{mark}")
        return True

    resolved = resolve_cli_device(cfg, target_name, target_ip)
    if resolved is None:
        if sys.stdout is not None:
            print("Hata: Belirtilen cihaz bulunamadi (--list ile kayitli cihazlari gor).")
        sys.exit(1)

    name, host = resolved
    endpoint, msg = routes[action]
    try:
        data = call_rpc(host, endpoint)
        if sys.stdout is not None:
            if msg is not None:
                print(f"{name} ({host}): {msg} (onceki: {data.get('was_on')})")
            else:
                durum = "ACIK" if data.get("output") else "KAPALI"
                print(f"{name} ({host}): {durum} | {data.get('apower', '-')} W | {data.get('voltage', '-')} V")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        if sys.stdout is not None:
            print(f"{name} ({host}) -> {format_rpc_error(exc, 'Hata')}")
        sys.exit(1)
    return True


def main() -> None:
    if len(sys.argv) > 1 and run_cli(sys.argv[1:]):
        return
    root = tk.Tk()
    ShellyGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()