import ctypes
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if sys.platform == "win32":
    from ctypes import wintypes

DEFAULT_PORT = 8765
SHARED_MEM_NAME = "AIDA64_SensorValues"
FILE_MAP_READ = 0x0004
MAX_CONFIG_BYTES = 65536

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = SCRIPT_DIR / "aida_layout.json"
CONFIG_REV = 1

VALID_DESIGNS = ("hud", "studio", "reactor", "forge")

DEFAULT_HW_LABELS = {
    "cpu": "Ryzen 5 5600",
    "gpu": "RTX 4060 Ti 8GB",
    "ram": "32 GB DDR4",
    "display": "MSI G2412 • 170Hz",
    "displayHz": "170 Hz",
    "displayRes": "1920×1080",
    "owner": "SYSTEMS MONITOR",
}

DEFAULT_CONFIG = {
    "design": "hud",        # "hud" | "studio" | "reactor" | "forge"
    "hudAccent": "cyber",   # "cyber" | "amber"
    "view": "design",       # "design" | "all"
    "intervalMs": 1500,
    "uiScale": 1.0,         # 0.85 - 1.50
    "wakeUrl": "",          # Opsiyonel: PC acilinca GM 8 uyandirma URL'si (MacroDroid)
    "overrides": {},        # role -> AIDA64 sensor id
    "hwLabels": dict(DEFAULT_HW_LABELS),
}

OVERRIDE_ROLES = (
    "cpuUti",
    "cpuTemp",
    "cpuClk",
    "cpuPwr",
    "cpuFan",
    "gpuUti",
    "gpuTemp",
    "gpuHot",
    "gpuClk",
    "gpuPwr",
    "gpuFan",
    "vramUsed",
    "ramUti",
    "ramUsed",
    "ramFree",
    "netDl",
    "netUl",
    "fps",
)


def _clean_config(raw: dict) -> dict:
    design = raw.get("design") if raw.get("design") in VALID_DESIGNS else "hud"
    hud_accent = raw.get("hudAccent") if raw.get("hudAccent") in ("cyber", "amber") else "cyber"
    view = raw.get("view") if raw.get("view") in ("design", "all") else "design"
    try:
        interval = int(raw.get("intervalMs", 1500))
    except (TypeError, ValueError):
        interval = 1500
    interval = max(500, min(10000, interval))

    try:
        ui_scale = float(raw.get("uiScale", 1.0))
    except (TypeError, ValueError):
        ui_scale = 1.0
    ui_scale = round(max(0.85, min(1.50, ui_scale)), 2)

    wake_raw = str(raw.get("wakeUrl") or "").strip()
    wake_url = wake_raw[:256] if wake_raw.lower().startswith(("http://", "https://")) else ""

    raw_ov = raw.get("overrides") if isinstance(raw.get("overrides"), dict) else {}
    overrides = {}
    for role in OVERRIDE_ROLES:
        val = str(raw_ov.get(role) or "").strip()
        if val:
            overrides[role] = val[:64]

    raw_hw = raw.get("hwLabels") if isinstance(raw.get("hwLabels"), dict) else {}
    hw_labels = {}
    for key, fallback in DEFAULT_HW_LABELS.items():
        val = str(raw_hw.get(key) or "").strip()
        hw_labels[key] = val[:32] if val else fallback

    return {
        "design": design,
        "hudAccent": hud_accent,
        "view": view,
        "intervalMs": interval,
        "uiScale": ui_scale,
        "wakeUrl": wake_url,
        "overrides": overrides,
        "hwLabels": hw_labels,
    }


def load_layout_config() -> dict:
    if not CONFIG_FILE.exists():
        return _clean_config(DEFAULT_CONFIG)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return _clean_config(DEFAULT_CONFIG)
        return _clean_config(raw)
    except (OSError, json.JSONDecodeError):
        return _clean_config(DEFAULT_CONFIG)


def save_layout_config(cfg: dict) -> dict:
    global CONFIG_REV
    clean = _clean_config(cfg)
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(clean, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_FILE)
    CONFIG_REV += 1
    return clean


def fire_wake_url(url: str) -> None:
    if not url or not url.lower().startswith(("http://", "https://")):
        return

    def worker() -> None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for attempt in range(3):
            try:
                with opener.open(url, timeout=4) as resp:
                    resp.read(64)
                return
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt < 2:
                    time.sleep(4)

    threading.Thread(target=worker, daemon=True).start()


def _read_raw_shared_memory() -> tuple[str | None, str | None]:
    if sys.platform != "win32":
        return None, "Bu servis yalnızca Windows üzerinde AIDA64 Shared Memory okur."

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenFileMappingW.restype = wintypes.HANDLE
    kernel32.MapViewOfFile.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    kernel32.UnmapViewOfFile.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = None
    last_errors = []
    for name in (SHARED_MEM_NAME, f"Global\\{SHARED_MEM_NAME}"):
        ctypes.set_last_error(0)
        h = kernel32.OpenFileMappingW(FILE_MAP_READ, False, name)
        if h:
            handle = h
            break
        last_errors.append(f"{name} -> Win32 kod {ctypes.get_last_error()}")

    if not handle:
        detail = " | ".join(last_errors)
        return (
            None,
            f"Shared Memory açılamadı ({detail}). Kod 2: kayıt yok/kaydedilmedi, Kod 5: yetki (Yönetici) uyuşmazlığı.",
        )

    ptr = None
    try:
        ptr = kernel32.MapViewOfFile(handle, FILE_MAP_READ, 0, 0, 0)
        if not ptr:
            err = ctypes.get_last_error()
            return None, f"MapViewOfFile hatası (Win32 kod {err})."
        raw_bytes = ctypes.string_at(ptr)
    finally:
        if ptr:
            kernel32.UnmapViewOfFile(ptr)
        kernel32.CloseHandle(handle)

    if not raw_bytes:
        return None, "AIDA64 henüz sensör verisi yazmadı."

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("cp1252", errors="replace")

    return text, None


def read_aida64_sensors() -> dict:
    last_err = None
    for attempt in range(3):
        text, err = _read_raw_shared_memory()
        if err:
            return {
                "ok": False,
                "error": err,
                "sensors": [],
                "configRev": CONFIG_REV,
                "timestamp": datetime.now().strftime("%H:%M:%S"),
            }

        cleaned = "".join(ch for ch in text if ch >= " " or ch in "\t\r\n")
        try:
            root = ET.fromstring(f"<root>{cleaned}</root>")
        except ET.ParseError as exc:
            last_err = f"XML ayrıştırma hatası (yeniden denendi): {exc}"
            if attempt < 2:
                time.sleep(0.03)
                continue
            return {
                "ok": False,
                "error": last_err,
                "sensors": [],
                "configRev": CONFIG_REV,
                "timestamp": datetime.now().strftime("%H:%M:%S"),
            }

        sensors = []
        for elem in root:
            cat = (elem.tag or "").strip().lower()
            sid = (elem.findtext("id") or "").strip()
            label = (elem.findtext("label") or sid).strip()
            value = (elem.findtext("value") or "").strip()
            if not sid and not label:
                continue
            sensors.append({"category": cat, "id": sid, "label": label, "value": value})

        return {
            "ok": True,
            "error": None,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "configRev": CONFIG_REV,
            "count": len(sensors),
            "sensors": sensors,
        }

    return {"ok": False, "error": last_err or "Bilinmeyen okuma hatası", "configRev": CONFIG_REV, "sensors": []}


def get_lan_ips() -> list[str]:
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                ips.add(ip)
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if not ip.startswith("127."):
            ips.add(ip)
    except OSError:
        pass

    def sort_key(ip: str):
        if ip.startswith("192.168."):
            return (0, ip)
        if ip.startswith("10."):
            return (1, ip)
        return (2, ip)

    return sorted(ips, key=sort_key)


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>AIDA64 Panel — GM 8</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 100%; height: 100%; overflow: hidden;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    -webkit-tap-highlight-color: transparent; user-select: none;
  }
  .shell { display: flex; flex-direction: column; width: 100%; height: 100%; padding: 5px; }
  .error-banner {
    display: none; padding: 4px 10px; border-radius: 6px; font-size: 11px; margin-bottom: 4px;
    background: rgba(239,68,68,0.16); border: 1px solid #ef4444; color: inherit; flex-shrink: 0;
  }
  .view-stage { flex: 1; min-height: 0; position: relative; overflow: hidden; }
  .tnum { font-variant-numeric: tabular-nums; }
  .ic { display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; line-height: 0; }
  .ic svg { width: 100%; height: 100%; display: block; }
  .btn-pill {
    border: 1px solid transparent; background: transparent; color: inherit;
    font-size: 9px; font-weight: 800; letter-spacing: 0.04em;
    padding: 3px 6px; border-radius: 5px; cursor: pointer; white-space: nowrap;
  }
  .dot-live {
    width: 7px; height: 7px; border-radius: 50%; display: inline-block;
    flex-shrink: 0; margin-right: 5px; background: #f59e0b;
  }
  .dot-live.ok { background: #22c55e; box-shadow: 0 0 6px #22c55e; }
  .dot-live.bad { background: #ef4444; box-shadow: 0 0 6px #ef4444; }

  /* ===================== 1: CYBER / MECHA HUD ===================== */
  body.design-hud {
    --hud-bg: #050911; --hud-panel: #0a1220; --hud-panel-2: #0d182b; --hud-line: #1a3552;
    --hud-text: #eef6ff; --hud-muted: #7893b0;
    --hud-c1: #00e5ff; --hud-c2: #ff9d1c; --hud-c3: #ff2e88; --hud-c4: #7c8cff; --hud-fps: #22e58b;
    background:
      radial-gradient(circle at 50% 48%, rgba(0,229,255,0.11), transparent 52%),
      radial-gradient(circle at 12% 20%, rgba(255,157,28,0.07), transparent 40%),
      radial-gradient(circle at 88% 80%, rgba(255,46,136,0.08), transparent 42%),
      linear-gradient(rgba(0,229,255,0.025) 1px, transparent 1px),
      linear-gradient(90deg, rgba(0,229,255,0.025) 1px, transparent 1px),
      var(--hud-bg);
    background-size: auto, auto, auto, 24px 24px, 24px 24px, auto;
    color: var(--hud-text);
  }
  body.design-hud.hud-amber {
    --hud-bg: #070604; --hud-panel: #100d09; --hud-panel-2: #17120c; --hud-line: #5b3610;
    --hud-text: #fff7ed; --hud-muted: #b08f6a;
    --hud-c1: #ff9500; --hud-c2: #ff6a00; --hud-c3: #ffb703; --hud-c4: #fb8500; --hud-fps: #4ade80;
    background:
      radial-gradient(circle at 50% 50%, rgba(255,149,0,0.11), transparent 56%),
      linear-gradient(rgba(255,149,0,0.03) 1px, transparent 1px),
      linear-gradient(90deg, rgba(255,149,0,0.03) 1px, transparent 1px),
      var(--hud-bg);
    background-size: auto, 26px 26px, 26px 26px, auto;
  }
  .hud-root { display: flex; flex-direction: column; width: 100%; height: 100%; }
  .hud-top {
    display: flex; align-items: center; justify-content: space-between; height: 26px; padding: 0 7px;
    margin-bottom: 5px; flex-shrink: 0; border: 1px solid var(--hud-line); border-top: 2px solid var(--hud-c1);
    background: linear-gradient(90deg, rgba(10,18,32,0.96), rgba(14,26,46,0.92), rgba(10,18,32,0.96));
    clip-path: polygon(0 0, 100% 0, calc(100% - 7px) 100%, 7px 100%);
  }
  body.design-hud.hud-amber .hud-top { background: linear-gradient(90deg, #120d08, #1c130a, #120d08); }
  .hud-brand { display: flex; align-items: center; font-size: 9px; font-weight: 800; letter-spacing: 0.08em; color: var(--hud-c1); white-space: nowrap; }
  .hud-brand .sub { color: var(--hud-muted); margin-left: 5px; font-weight: 600; }
  .hud-eq-wrap { display: flex; align-items: center; height: 16px; padding: 0 6px; border-left: 1px solid var(--hud-line); border-right: 1px solid var(--hud-line); }
  .hud-eq-lbl { font-size: 7px; font-weight: 700; color: var(--hud-muted); letter-spacing: 0.06em; margin-right: 5px; }
  .hud-eq { display: flex; align-items: flex-end; height: 13px; width: 76px; }
  .eq-bar { flex: 1; margin: 0 1px; background: var(--hud-c1); min-height: 2px; height: 12%; transition: height 0.25s linear; }
  .hud-nav { display: flex; align-items: center; }
  .hud-nav .btn-pill { color: var(--hud-muted); margin-left: 2px; }
  .hud-nav .btn-pill.active { color: var(--hud-bg); background: var(--hud-c1); }
  .hud-mid { flex: 1; min-height: 0; display: grid; grid-template-columns: 1.08fr 0.88fr 1.08fr; grid-gap: 5px; }
  .hud-panel {
    position: relative; background: linear-gradient(160deg, var(--hud-panel-2), var(--hud-panel));
    border: 1px solid var(--hud-line); padding: 6px 8px; display: flex; flex-direction: column;
    justify-content: space-between; min-width: 0; min-height: 0; overflow: hidden;
    clip-path: polygon(9px 0, calc(100% - 9px) 0, 100% 9px, 100% calc(100% - 9px), calc(100% - 9px) 100%, 9px 100%, 0 calc(100% - 9px), 0 9px);
  }
  .hud-panel.accent-cpu { border-top: 2px solid var(--hud-c2); }
  .hud-panel.accent-gpu { border-top: 2px solid var(--hud-c3); }
  .hud-panel.accent-mid { border-top: 2px solid var(--hud-c1); align-items: center; padding: 5px 7px; }
  .hud-phead { display: flex; align-items: center; justify-content: space-between; padding-bottom: 3px; border-bottom: 1px solid rgba(255,255,255,0.06); flex-shrink: 0; }
  .hud-ptitle { display: flex; align-items: center; font-size: 10px; font-weight: 800; letter-spacing: 0.08em; white-space: nowrap; }
  .hazards { display: inline-block; width: 22px; height: 6px; margin-left: 5px; background: repeating-linear-gradient(-55deg, var(--hud-c2), var(--hud-c2) 3px, transparent 3px, transparent 6px); opacity: 0.85; }
  .accent-gpu .hazards { background: repeating-linear-gradient(-55deg, var(--hud-c3), var(--hud-c3) 3px, transparent 3px, transparent 6px); }
  .hud-pchip { font-size: 9px; font-weight: 700; color: var(--hud-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin-left: 4px; }
  .hud-body { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: space-between; padding: 2px 0; }
  .gauge-box { position: relative; height: 100%; max-height: 150px; aspect-ratio: 1 / 1; flex-shrink: 0; display: flex; align-items: center; justify-content: center; }
  .gauge-box svg { width: 100%; height: 100%; display: block; }
  .gauge-center { position: absolute; text-align: center; pointer-events: none; line-height: 1; }
  .gauge-val { font-size: 27px; font-weight: 800; letter-spacing: -0.02em; }
  .gauge-unit { font-size: 8px; font-weight: 700; letter-spacing: 0.1em; color: var(--hud-muted); margin-top: 2px; }
  .hud-stats { flex: 1; min-width: 0; display: flex; flex-direction: column; justify-content: center; padding-left: 7px; }
  .hstat { display: flex; align-items: center; justify-content: space-between; border-bottom: 1px dashed rgba(255,255,255,0.08); padding: 2px 0; }
  .hstat:last-child { border-bottom: none; }
  .hstat-l { display: flex; align-items: center; min-width: 0; }
  .hstat-ic { width: 11px; height: 11px; margin-right: 4px; color: var(--hud-c1); }
  .accent-cpu .hstat-ic { color: var(--hud-c2); }
  .hstat-k { font-size: 8px; font-weight: 700; letter-spacing: 0.06em; color: var(--hud-muted); white-space: nowrap; }
  .hstat-v { font-size: 13px; font-weight: 800; color: var(--hud-text); white-space: nowrap; margin-left: 4px; }
  .hstat-v.c-cpu { color: var(--hud-c2); }
  .hstat-v.c-gpu { color: var(--hud-c1); }
  .hstat-v.c-hot { color: var(--hud-c3); }
  .hud-spark { height: 26px; width: 100%; flex-shrink: 0; background: rgba(0,0,0,0.28); border: 1px solid rgba(255,255,255,0.05); border-radius: 3px; overflow: hidden; }
  .hud-spark svg { width: 100%; height: 100%; display: block; }
  .core-wrap { position: relative; flex: 1; min-height: 0; width: 100%; display: flex; align-items: center; justify-content: center; }
  .core-wrap svg { height: 100%; max-height: 162px; max-width: 100%; display: block; }
  .core-center { position: absolute; text-align: center; pointer-events: none; line-height: 1.05; }
  .core-fps-row { display: inline-flex; align-items: baseline; justify-content: center; }
  .core-fps-val { font-size: 27px; font-weight: 900; color: var(--hud-fps); text-shadow: 0 0 10px rgba(34,229,139,0.45); letter-spacing: -0.02em; }
  .core-fps-val.idle { color: var(--hud-muted); text-shadow: none; }
  .core-fps-u { font-size: 8px; font-weight: 800; letter-spacing: 0.1em; color: var(--hud-fps); margin-left: 2px; }
  .core-clock { font-size: 13px; font-weight: 800; letter-spacing: 0.04em; color: var(--hud-text); margin-top: 2px; }
  .core-ram-pct { font-size: 8px; font-weight: 800; letter-spacing: 0.08em; color: var(--hud-c1); margin-bottom: 1px; }
  .core-date { font-size: 7px; color: var(--hud-muted); margin-top: 1px; }
  .ram-seg-box { width: 100%; flex-shrink: 0; margin-top: 2px; }
  .ram-seg-meta { display: flex; justify-content: space-between; font-size: 8px; font-weight: 700; color: var(--hud-muted); margin-bottom: 2px; }
  .ram-seg-meta b { color: var(--hud-text); }
  .seg-bar { display: flex; height: 8px; width: 100%; }
  .seg-cell { flex: 1; margin: 0 1px; background: rgba(255,255,255,0.08); transform: skewX(-18deg); }
  .seg-cell.on { background: var(--hud-c1); box-shadow: 0 0 4px rgba(0,229,255,0.45); }
  body.design-hud.hud-amber .seg-cell.on { box-shadow: 0 0 4px rgba(255,149,0,0.45); }
  .hud-bot { display: grid; grid-template-columns: 1fr 1.25fr 1fr; grid-gap: 5px; height: 50px; margin-top: 5px; flex-shrink: 0; }
  .hud-dock-card { background: var(--hud-panel); border: 1px solid var(--hud-line); border-left: 3px solid var(--hud-c1); padding: 4px 7px; display: flex; flex-direction: column; justify-content: center; min-width: 0; overflow: hidden; }
  .hud-dock-card.dk-cool { border-left-color: var(--hud-c2); }
  .hud-dock-card.dk-disk { border-left-color: var(--hud-c4); }
  .dk-title { display: flex; align-items: center; font-size: 8px; font-weight: 800; letter-spacing: 0.08em; color: var(--hud-muted); margin-bottom: 2px; white-space: nowrap; }
  .dk-title .ic { width: 10px; height: 10px; margin-right: 4px; color: var(--hud-c1); }
  .dk-cool .dk-title .ic { color: var(--hud-c2); }
  .dk-disk .dk-title .ic { color: var(--hud-c4); }
  .dk-row { display: flex; align-items: center; justify-content: space-between; font-size: 10px; font-weight: 700; white-space: nowrap; }
  .dk-m { display: inline-flex; align-items: center; }
  .dk-m .ic { width: 10px; height: 10px; margin-right: 3px; color: var(--hud-c2); }
  .net-dock { display: flex; align-items: center; height: 100%; width: 100%; }
  .net-nums { width: 92px; flex-shrink: 0; padding-right: 6px; }
  .net-line { display: flex; align-items: center; justify-content: space-between; font-size: 10px; font-weight: 800; white-space: nowrap; }
  .net-line.dl { color: var(--hud-c1); }
  .net-line.ul { color: var(--hud-c3); margin-top: 1px; }
  .net-wave { flex: 1; height: 34px; background: rgba(0,0,0,0.28); border: 1px solid rgba(255,255,255,0.05); border-radius: 3px; overflow: hidden; }
  .net-wave svg { width: 100%; height: 100%; display: block; }
  .disk-pills { display: flex; align-items: center; justify-content: space-between; }
  .dpill { flex: 1; min-width: 0; margin-right: 6px; }
  .dpill:last-child { margin-right: 0; }
  .dpill-txt { display: flex; justify-content: space-between; font-size: 9px; font-weight: 700; white-space: nowrap; margin-bottom: 2px; }
  .dpill-track { height: 5px; background: rgba(255,255,255,0.09); border-radius: 2px; overflow: hidden; }
  .dpill-fill { height: 100%; background: var(--hud-c4); width: 0%; }

  /* ===================== 2: WHITE STUDIO RGB ===================== */
  body.design-studio {
    --st-bg: #eef2f6; --st-card: #ffffff; --st-ink: #111827; --st-muted: #64748b;
    --st-border: #e2e8f0; --st-dark: #10151f;
    background-color: var(--st-bg);
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='260' height='260' viewBox='0 0 260 260'%3E%3Cg fill='none' stroke='%23cbd5e1' stroke-width='0.9' opacity='0.55'%3E%3Cpath d='M-20 40 C40 10, 90 70, 150 40 S230 10, 290 45'/%3E%3Cpath d='M-20 75 C50 45, 95 105, 160 72 S240 42, 295 80'/%3E%3Cpath d='M-20 120 C35 90, 110 155, 175 115 S245 95, 295 128'/%3E%3Cpath d='M-20 165 C55 135, 120 198, 185 158 S250 138, 295 170'/%3E%3Cpath d='M-20 212 C45 182, 110 245, 180 205 S245 188, 295 218'/%3E%3Cpath d='M10 -15 C45 35, 15 80, 55 130 S30 210, 75 275'/%3E%3Cpath d='M195 -15 C165 40, 225 90, 185 145 S235 215, 195 275'/%3E%3C/g%3E%3C/svg%3E");
    background-size: 260px 260px; color: var(--st-ink);
  }
  .st-root { display: flex; flex-direction: column; width: 100%; height: 100%; }
  .st-top { display: flex; align-items: center; justify-content: space-between; height: 28px; padding: 0 7px 0 4px; margin-bottom: 5px; background: var(--st-card); border: 1px solid var(--st-border); border-radius: 10px; box-shadow: 0 2px 8px rgba(15,23,42,0.05); flex-shrink: 0; }
  .st-badge { display: flex; align-items: center; background: var(--st-dark); color: #f8fafc; border-radius: 7px; padding: 3px 8px; font-size: 9px; font-weight: 800; letter-spacing: 0.03em; white-space: nowrap; }
  .st-badge .sep { color: #64748b; margin: 0 4px; font-weight: 400; }
  .st-nav { display: flex; align-items: center; }
  .st-nav .btn-pill { color: var(--st-muted); margin-left: 2px; border-radius: 6px; }
  .st-nav .btn-pill.active { background: var(--st-dark); color: #ffffff; }
  .st-grid { flex: 1; min-height: 0; display: grid; grid-template-columns: 1fr 1fr 0.96fr; grid-gap: 6px; }
  .st-card { position: relative; background: var(--st-card); border: 1px solid var(--st-border); border-radius: 13px; padding: 7px 9px; box-shadow: 0 4px 12px rgba(15,23,42,0.06); display: flex; flex-direction: column; justify-content: space-between; min-width: 0; min-height: 0; overflow: hidden; }
  .st-rgb-bar { position: absolute; top: 0; left: 0; right: 0; height: 4px; }
  .rgb-aio { background: linear-gradient(90deg, #38bdf8, #a855f7); }
  .rgb-psu { background: linear-gradient(90deg, #ec4899, #fb923c); }
  .rgb-fan { background: linear-gradient(90deg, #f59e0b, #facc15); }
  .rgb-mem { background: linear-gradient(90deg, #38bdf8, #818cf8); }
  .st-head { display: flex; align-items: center; justify-content: space-between; margin-top: 2px; flex-shrink: 0; }
  .st-title { display: flex; align-items: center; font-size: 9px; font-weight: 800; letter-spacing: 0.06em; color: var(--st-muted); text-transform: uppercase; white-space: nowrap; }
  .st-title .ic { width: 11px; height: 11px; margin-right: 4px; }
  .st-model { font-size: 9px; font-weight: 700; color: var(--st-ink); background: #f1f5f9; padding: 2px 6px; border-radius: 99px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 140px; }
  .st-hero { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: space-between; padding: 2px 0; }
  .st-ring { position: relative; height: 100%; max-height: 136px; aspect-ratio: 1 / 1; display: flex; align-items: center; justify-content: center; flex-shrink: 0; }
  .st-ring svg { width: 100%; height: 100%; display: block; }
  .st-ring-mid { position: absolute; text-align: center; pointer-events: none; line-height: 1; }
  .st-ring-val { font-size: 26px; font-weight: 800; color: var(--st-ink); }
  .st-ring-lbl { font-size: 7px; font-weight: 700; color: var(--st-muted); letter-spacing: 0.08em; margin-top: 2px; }
  .st-metrics { flex: 1; min-width: 0; padding-left: 8px; display: flex; flex-direction: column; justify-content: center; }
  .st-temp-row { display: flex; align-items: center; margin-bottom: 3px; }
  .st-temp-row .ic { width: 18px; height: 18px; margin-right: 3px; color: #8b5cf6; }
  .st-temp-row.gpu .ic { color: #ec4899; }
  .st-temp-big { font-size: 26px; font-weight: 800; line-height: 1.05; color: var(--st-ink); white-space: nowrap; }
  .st-chip-grid { display: grid; grid-template-columns: 1fr 1fr; grid-gap: 4px; }
  .st-chip { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 7px; padding: 3px 5px; min-width: 0; }
  .st-chip-k { display: flex; align-items: center; font-size: 7px; font-weight: 700; color: var(--st-muted); letter-spacing: 0.04em; }
  .st-chip-k .ic { width: 9px; height: 9px; margin-right: 2px; color: #64748b; }
  .st-chip-v { font-size: 11px; font-weight: 800; color: var(--st-ink); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .st-spark { height: 28px; width: 100%; flex-shrink: 0; background: #f8fafc; border: 1px solid #edf2f7; border-radius: 8px; overflow: hidden; }
  .st-spark svg { width: 100%; height: 100%; display: block; }
  .st-side { display: flex; flex-direction: column; min-height: 0; height: 100%; }
  .st-side > .st-card { flex: 1; margin-bottom: 6px; }
  .st-side > .st-card:last-child { margin-bottom: 0; }
  .st-ram-row { display: flex; align-items: baseline; justify-content: space-between; }
  .st-ram-big { font-size: 21px; font-weight: 800; color: var(--st-ink); }
  .st-ram-sub { font-size: 9px; font-weight: 700; color: var(--st-muted); }
  .st-bar { height: 8px; background: #e2e8f0; border-radius: 99px; overflow: hidden; margin-top: 3px; }
  .st-bar-fill { height: 100%; width: 0%; background: linear-gradient(90deg, #38bdf8, #a855f7); border-radius: 99px; transition: width 0.25s linear; }
  .st-cool-grid { display: grid; grid-template-columns: 1fr 1fr; grid-gap: 4px; margin-top: 2px; }
  .st-cool-item { background: #fffbeb; border: 1px solid #fde68a; border-radius: 7px; padding: 3px 6px; display: flex; align-items: center; justify-content: space-between; font-size: 10px; font-weight: 700; white-space: nowrap; }
  .st-cool-item span { display: inline-flex; align-items: center; color: #92400e; font-size: 8px; }
  .st-cool-item span .ic { width: 9px; height: 9px; margin-right: 3px; color: #d97706; }
  .st-card.st-dark-card { background: linear-gradient(145deg, #161d2b, #0e131d); border-color: #1f2937; color: #f8fafc; box-shadow: 0 6px 16px rgba(15,23,42,0.22); }
  .st-dark-top { display: flex; align-items: center; justify-content: space-between; gap: 4px; }
  .st-clock { font-size: 20px; font-weight: 800; letter-spacing: 0.03em; color: #f8fafc; line-height: 1; }
  .st-fps-pill {
    display: inline-flex; align-items: center; font-size: 11px; font-weight: 900;
    padding: 2px 7px; border-radius: 99px; white-space: nowrap;
    background: rgba(148,163,184,0.14); color: #94a3b8; border: 1px solid rgba(148,163,184,0.25);
  }
  .st-fps-pill.active {
    background: rgba(34,197,94,0.18); color: #4ade80; border-color: rgba(74,222,128,0.45);
    box-shadow: 0 0 8px rgba(34,197,94,0.28);
  }
  .st-fps-pill .ic { width: 10px; height: 10px; margin-right: 3px; }
  .st-date { font-size: 8px; color: #94a3b8; font-weight: 600; display: flex; justify-content: space-between; align-items: center; }
  .st-net-row { display: flex; align-items: center; justify-content: space-between; font-size: 10px; font-weight: 700; margin-top: 2px; }
  .st-net-dl { display: inline-flex; align-items: center; color: #38bdf8; }
  .st-net-ul { display: inline-flex; align-items: center; color: #f472b6; }
  .st-net-dl .ic, .st-net-ul .ic { width: 10px; height: 10px; margin-right: 3px; }

  /* ===================== 3: REACTOR CORE ===================== */
  body.design-reactor {
    --rx-bg: #030a18; --rx-panel: rgba(5,19,40,0.78);
    --rx-cyan: #00e5ff; --rx-sky: #38bdf8; --rx-mag: #ff2e93;
    --rx-line: rgba(0,229,255,0.34); --rx-muted: #7dd3fc; --rx-text: #eafaff;
    background:
      radial-gradient(circle at 50% 52%, rgba(0,229,255,0.16) 0%, rgba(14,42,84,0.22) 28%, transparent 56%),
      radial-gradient(circle at 15% 45%, rgba(255,46,147,0.07), transparent 40%),
      radial-gradient(circle at 85% 45%, rgba(0,229,255,0.08), transparent 40%),
      linear-gradient(rgba(0,229,255,0.03) 1px, transparent 1px),
      linear-gradient(90deg, rgba(0,229,255,0.03) 1px, transparent 1px),
      var(--rx-bg);
    background-size: auto, auto, auto, 28px 28px, 28px 28px, auto;
    color: var(--rx-text);
  }
  .rx-root { display: flex; flex-direction: column; width: 100%; height: 100%; border: 1px solid rgba(0,229,255,0.28); border-radius: 6px; padding: 5px 6px; background: radial-gradient(circle at 50% 52%, transparent 45%, rgba(0,5,16,0.55) 100%); }
  .rx-top { display: flex; align-items: center; justify-content: space-between; gap: 5px; height: 34px; margin-bottom: 4px; flex-shrink: 0; }
  .rx-owner { display: flex; align-items: center; padding: 2px 8px 2px 3px; height: 100%; background: var(--rx-panel); border: 1px solid var(--rx-line); clip-path: polygon(0 0, calc(100% - 8px) 0, 100% 8px, 100% 100%, 8px 100%, 0 calc(100% - 8px)); flex-shrink: 0; }
  .rx-avatar { width: 26px; height: 26px; border-radius: 50%; border: 1.5px solid var(--rx-cyan); display: flex; align-items: center; justify-content: center; margin-right: 6px; background: radial-gradient(circle, rgba(0,229,255,0.25), rgba(5,19,40,0.9)); color: var(--rx-cyan); }
  .rx-avatar .ic { width: 14px; height: 14px; }
  .rx-owner-txt { line-height: 1.1; }
  .rx-owner-k { font-size: 7px; font-weight: 800; letter-spacing: 0.1em; color: var(--rx-cyan); }
  .rx-owner-v { font-size: 9px; font-weight: 800; color: #f0f9ff; white-space: nowrap; }
  .rx-drives { flex: 1; min-width: 0; display: flex; align-items: center; justify-content: center; gap: 4px; height: 100%; overflow: hidden; }
  .rx-drv { flex: 0 1 92px; min-width: 60px; height: 28px; display: flex; align-items: center; justify-content: space-between; padding: 0 7px; background: linear-gradient(135deg, rgba(0,229,255,0.12), rgba(5,19,40,0.88)); border: 1px solid rgba(0,229,255,0.45); clip-path: polygon(7px 0, 100% 0, calc(100% - 7px) 100%, 0 100%); }
  .rx-drv.hot { border-color: rgba(255,46,147,0.65); background: linear-gradient(135deg, rgba(255,46,147,0.16), rgba(5,19,40,0.88)); }
  .rx-drv-pct { font-size: 13px; font-weight: 800; color: #ffffff; line-height: 1; }
  .rx-drv-meta { text-align: right; line-height: 1.05; font-size: 7px; font-weight: 700; color: var(--rx-muted); }
  .rx-drv-meta b { display: block; color: var(--rx-cyan); font-size: 8px; }
  .rx-ssd { display: flex; align-items: center; padding: 0 7px; height: 28px; flex-shrink: 0; background: var(--rx-panel); border: 1px solid var(--rx-line); border-radius: 4px; }
  .rx-ssd .ic { width: 13px; height: 13px; color: var(--rx-cyan); margin-right: 4px; }
  .rx-ssd-val { font-size: 12px; font-weight: 800; color: #ffffff; white-space: nowrap; }
  .rx-nav { display: flex; align-items: center; flex-shrink: 0; }
  .rx-nav .btn-pill { color: rgba(186,230,253,0.75); border: 1px solid rgba(0,229,255,0.18); margin-left: 2px; padding: 2px 5px; font-size: 8px; }
  .rx-nav .btn-pill.active { background: var(--rx-cyan); color: #030a18; border-color: var(--rx-cyan); }
  .rx-main { flex: 1; min-height: 0; display: grid; grid-template-columns: 1.12fr 0.96fr 1.12fr; grid-gap: 6px; }
  .rx-col { display: flex; flex-direction: column; justify-content: space-between; min-width: 0; min-height: 0; }
  .rx-mini-row { display: grid; grid-template-columns: repeat(3, 1fr); grid-gap: 5px; height: 42px; flex-shrink: 0; }
  .rx-mchart { display: flex; flex-direction: column; justify-content: space-between; background: rgba(5,19,40,0.52); border: 1px solid rgba(0,229,255,0.2); border-radius: 4px; padding: 3px 5px; min-width: 0; }
  .rx-mbars { display: flex; align-items: flex-end; height: 19px; gap: 2px; }
  .rx-mb { flex: 1; background: linear-gradient(180deg, var(--rx-cyan), rgba(0,229,255,0.25)); min-height: 2px; border-radius: 1px 1px 0 0; }
  .rx-mb.hi { background: linear-gradient(180deg, var(--rx-mag), rgba(255,46,147,0.35)); }
  .rx-mval { display: flex; align-items: center; justify-content: space-between; font-size: 8px; font-weight: 800; color: var(--rx-cyan); white-space: nowrap; }
  .rx-mval span { color: rgba(186,230,253,0.7); font-size: 7px; }
  .rx-hw-block { flex: 1; min-height: 0; display: flex; flex-direction: column; justify-content: center; padding: 3px 2px; }
  .rx-hw-head { display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid rgba(0,229,255,0.25); padding-bottom: 2px; margin-bottom: 4px; }
  .rx-hw-brand { display: flex; align-items: center; font-size: 11px; font-weight: 800; letter-spacing: 0.05em; color: var(--rx-cyan); white-space: nowrap; }
  .rx-hw-brand .ic { width: 14px; height: 14px; margin-right: 4px; color: var(--rx-sky); }
  .rx-hw-model { font-size: 9px; font-weight: 800; color: #f0f9ff; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin-left: 6px; }
  .rx-hw-row { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: space-between; gap: 5px; }
  .rx-ring-wrap { position: relative; display: flex; align-items: center; justify-content: center; flex-shrink: 0; aspect-ratio: 1 / 1; }
  .rx-sm-ring { height: 64px; width: 64px; }
  .rx-lg-ring { height: 92px; width: 92px; }
  .rx-ring-wrap svg { width: 100%; height: 100%; display: block; }
  .rx-ring-c { position: absolute; text-align: center; line-height: 1; pointer-events: none; }
  .rx-ring-v-sm { font-size: 13px; font-weight: 800; color: #ffffff; }
  .rx-ring-v-lg { font-size: 23px; font-weight: 800; color: #ffffff; }
  .rx-ring-k { font-size: 6px; font-weight: 700; letter-spacing: 0.08em; color: var(--rx-muted); margin-top: 1px; }
  .rx-ic-badge { width: 16px; height: 16px; border-radius: 50%; border: 1px solid rgba(0,229,255,0.45); background: rgba(0,229,255,0.1); display: flex; align-items: center; justify-content: center; color: var(--rx-cyan); margin-left: -6px; align-self: flex-end; margin-bottom: 4px; flex-shrink: 0; }
  .rx-ic-badge .ic { width: 9px; height: 9px; }
  .rx-hw-mid { flex: 1; min-width: 0; display: flex; flex-direction: column; justify-content: center; gap: 3px; }
  .rx-clk-big { font-size: 13px; font-weight: 800; color: #ffffff; white-space: nowrap; }
  .rx-stat-line { display: flex; align-items: center; font-size: 9px; font-weight: 700; color: #bae6fd; white-space: nowrap; }
  .rx-stat-line .ic { width: 10px; height: 10px; margin-right: 3px; color: var(--rx-cyan); }
  .rx-stat-line.pwr .ic { color: #fbbf24; }
  .rx-hist { height: 24px; width: 100%; background: rgba(0,10,26,0.62); border: 1px solid rgba(0,229,255,0.25); border-radius: 3px; overflow: hidden; }
  .rx-hist svg { width: 100%; height: 100%; display: block; }
  .rx-core-col { display: flex; flex-direction: column; align-items: center; justify-content: space-between; min-width: 0; min-height: 0; }
  .rx-reactor { position: relative; flex: 1; min-height: 0; width: 100%; display: flex; align-items: center; justify-content: center; }
  .rx-reactor svg { height: 100%; max-height: 225px; max-width: 100%; display: block; }
  .rx-core-mid { position: absolute; text-align: center; pointer-events: none; line-height: 1; }
  .rx-core-val { font-size: 40px; font-weight: 800; color: var(--rx-mag); text-shadow: 0 0 14px rgba(255,46,147,0.65); }
  .rx-core-lbl { font-size: 9px; font-weight: 800; letter-spacing: 0.14em; color: var(--rx-cyan); margin-top: 2px; }
  .rx-core-sub { font-size: 8px; font-weight: 700; color: #bae6fd; margin-top: 3px; }
  .rx-net-center { width: 100%; flex-shrink: 0; display: flex; flex-direction: column; align-items: center; padding-top: 2px; }
  .rx-net-row { display: flex; align-items: center; justify-content: space-between; width: 100%; font-size: 9px; font-weight: 800; padding: 0 4px; }
  .rx-net-side { display: inline-flex; align-items: center; white-space: nowrap; }
  .rx-net-side.ul { color: var(--rx-mag); }
  .rx-net-side.dl { color: var(--rx-cyan); }
  .rx-net-side .ic { width: 10px; height: 10px; margin: 0 2px; }
  .rx-net-cloud { color: var(--rx-cyan); width: 18px; height: 14px; }
  .rx-net-wave { width: 100%; height: 18px; margin-top: 2px; }
  .rx-net-wave svg { width: 100%; height: 100%; display: block; }
  .rx-sub-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; height: 70px; flex-shrink: 0; background: rgba(5,19,40,0.6); border: 1px solid rgba(0,229,255,0.26); border-radius: 5px; padding: 4px 8px; }
  .rx-ram-info { flex: 1; min-width: 0; }
  .rx-sub-title { font-size: 10px; font-weight: 800; letter-spacing: 0.08em; color: var(--rx-cyan); }
  .rx-sub-model { font-size: 8px; color: #bae6fd; margin-bottom: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .rx-bar-line { display: flex; align-items: center; gap: 5px; margin-top: 2px; }
  .rx-bar-tr { flex: 1; height: 6px; background: rgba(255,255,255,0.08); border-radius: 2px; overflow: hidden; }
  .rx-bar-fl { height: 100%; width: 0%; background: var(--rx-cyan); }
  .rx-bar-fl.mag { background: var(--rx-mag); }
  .rx-bar-lbl { font-size: 8px; font-weight: 800; color: #e0f2fe; white-space: nowrap; min-width: 48px; text-align: right; }
  .rx-clock-box { flex: 1; min-width: 0; text-align: right; line-height: 1.12; }
  .rx-clock { font-size: 18px; font-weight: 800; color: #f0f9ff; letter-spacing: 0.03em; }
  .rx-date { font-size: 8px; font-weight: 700; color: var(--rx-muted); margin-bottom: 1px; }
  .rx-info-line { display: flex; align-items: center; justify-content: flex-end; font-size: 8px; font-weight: 700; color: #e0f2fe; white-space: nowrap; }
  .rx-info-line .ic { width: 9px; height: 9px; margin-right: 3px; color: var(--rx-cyan); }
  .rx-info-line b { color: var(--rx-cyan); margin-left: 4px; }
  .rx-info-line.fps b { color: #22e58b; text-shadow: 0 0 6px rgba(34,229,139,0.45); }

  /* ===================== 4: INDUSTRIAL AMBER FORGE ===================== */
  body.design-forge {
    --fg-bg: #070504; --fg-orange: #ff8c00; --fg-amber: #ffae00; --fg-text: #f8fafc;
    background:
      repeating-linear-gradient(135deg, rgba(255,140,0,0.025) 0px, rgba(255,140,0,0.025) 2px, transparent 2px, transparent 8px),
      radial-gradient(circle at 50% 0%, rgba(255,140,0,0.14), transparent 55%),
      radial-gradient(circle at 50% 100%, rgba(217,93,0,0.12), transparent 50%),
      var(--fg-bg);
    color: var(--fg-text);
  }
  .fg-root { display: flex; flex-direction: column; width: 100%; height: 100%; }
  .fg-topbar { display: flex; align-items: center; justify-content: space-between; height: 22px; padding: 0 6px; margin-bottom: 4px; flex-shrink: 0; border-bottom: 1px solid rgba(255,140,0,0.28); background: rgba(12,9,6,0.9); }
  .fg-brand { display: flex; align-items: center; font-size: 9px; font-weight: 800; letter-spacing: 0.08em; color: var(--fg-amber); white-space: nowrap; }
  .fg-brand .sub { color: #a8a29e; margin-left: 6px; font-weight: 600; }
  .fg-nav { display: flex; align-items: center; }
  .fg-nav .btn-pill { color: #d6d3d1; padding: 1px 6px; margin-left: 2px; font-size: 8px; }
  .fg-nav .btn-pill.active { background: linear-gradient(180deg, #ffae00, #ea580c); color: #0b0704; }
  .fg-grid { flex: 1; min-height: 0; display: flex; flex-direction: column; gap: 6px; }
  .fg-row-top { flex: 1.38; min-height: 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); grid-gap: 6px; }
  .fg-row-bot { flex: 1; min-height: 0; display: grid; grid-template-columns: 1.08fr 0.96fr 0.96fr; grid-gap: 6px; }
  .fg-frame {
    padding: 2px; min-width: 0; min-height: 0; display: flex;
    background: linear-gradient(145deg, #ffb703 0%, #c2410c 26%, #3f2209 50%, #ff8c00 76%, #7c2d12 100%);
    clip-path: polygon(10px 0, calc(100% - 10px) 0, 100% 10px, 100% calc(100% - 10px), calc(100% - 10px) 100%, 10px 100%, 0 calc(100% - 10px), 0 10px);
  }
  .fg-inner {
    flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; justify-content: space-between;
    padding: 6px 9px 5px; overflow: hidden;
    background: linear-gradient(180deg, rgba(255,140,0,0.08) 0%, transparent 24%, transparent 78%, rgba(255,106,0,0.08) 100%), radial-gradient(circle at 20% 25%, rgba(255,255,255,0.03), transparent 55%), #0c0a08;
    clip-path: polygon(9px 0, calc(100% - 9px) 0, 100% 9px, 100% calc(100% - 9px), calc(100% - 9px) 100%, 9px 100%, 0 calc(100% - 9px), 0 9px);
  }
  .fg-head { display: flex; align-items: center; justify-content: space-between; flex-shrink: 0; border-bottom: 1px solid rgba(255,140,0,0.22); padding-bottom: 2px; }
  .fg-title { display: flex; align-items: center; font-size: 13px; font-weight: 900; font-style: italic; letter-spacing: 0.06em; color: #f5f5f4; text-shadow: 0 0 8px rgba(255,140,0,0.3); white-space: nowrap; }
  .fg-title .ic { width: 13px; height: 13px; margin-right: 5px; color: #f5f5f4; }
  .fg-slashes { display: inline-block; width: 28px; height: 8px; margin-left: 7px; background: repeating-linear-gradient(-55deg, #ff8c00, #ff8c00 4px, transparent 4px, transparent 8px); }
  .fg-subtag { font-size: 8px; font-weight: 700; color: #fbbf24; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin-left: 5px; }
  .fg-body { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: space-between; padding: 3px 0; gap: 6px; }
  .fg-gauge { position: relative; height: 100%; max-height: 118px; aspect-ratio: 1 / 1; flex-shrink: 0; display: flex; align-items: center; justify-content: center; }
  .fg-gauge svg { width: 100%; height: 100%; display: block; }
  .fg-gmid { position: absolute; text-align: center; pointer-events: none; line-height: 1; }
  .fg-gval { font-size: 25px; font-weight: 900; color: #ffffff; }
  .fg-glbl { font-size: 8px; font-weight: 800; letter-spacing: 0.1em; color: var(--fg-amber); margin-top: 2px; }
  .fg-rows { flex: 1; min-width: 0; display: flex; flex-direction: column; justify-content: center; gap: 5px; }
  .fg-row { display: flex; align-items: center; min-width: 0; }
  .fg-ic { width: 17px; height: 17px; color: var(--fg-orange); margin-right: 6px; flex-shrink: 0; }
  .fg-txt { min-width: 0; line-height: 1.05; }
  .fg-val { font-size: 14px; font-weight: 900; color: #ffffff; white-space: nowrap; }
  .fg-val.fps-live { color: #4ade80; text-shadow: 0 0 8px rgba(74,222,128,0.4); }
  .fg-lbl { font-size: 7px; font-weight: 800; letter-spacing: 0.08em; color: var(--fg-amber); white-space: nowrap; }
  .fg-spark { height: 26px; width: 100%; flex-shrink: 0; border-top: 1px solid rgba(255,140,0,0.22); padding-top: 2px; }
  .fg-spark svg { width: 100%; height: 100%; display: block; }
  .fg-seg-wrap { display: flex; align-items: center; gap: 6px; height: 18px; flex-shrink: 0; }
  .fg-segs { flex: 1; display: flex; height: 11px; gap: 2px; padding: 1px; border: 1px solid rgba(255,140,0,0.45); background: #070504; }
  .fg-seg { flex: 1; background: rgba(255,140,0,0.12); }
  .fg-seg.on { background: linear-gradient(180deg, #ffbe0b, #ea580c); box-shadow: 0 0 4px rgba(255,140,0,0.45); }
  .fg-seg-pct { font-size: 12px; font-weight: 900; color: #ffffff; white-space: nowrap; }
  .fg-cool-row { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: space-around; gap: 4px; }
  .fg-metric-h { display: flex; align-items: center; min-width: 0; }
  .fg-metric-h .fg-ic { width: 17px; height: 17px; margin-right: 4px; }
  .fg-disp-row { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: space-between; gap: 4px; }
  .fg-deco-bar { height: 7px; flex-shrink: 0; background: repeating-linear-gradient(-55deg, rgba(255,140,0,0.65), rgba(255,140,0,0.65) 14px, rgba(255,140,0,0.15) 14px, rgba(255,140,0,0.15) 22px); border-radius: 2px; }
  .fg-timenet { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: space-between; gap: 5px; }
  .fg-clock { font-size: 18px; font-weight: 900; color: #ffffff; letter-spacing: 0.02em; line-height: 1.05; white-space: nowrap; }
  .fg-date { font-size: 8px; font-weight: 700; color: #d6d3d1; margin-top: 2px; white-space: nowrap; }
  .fg-net-col { display: flex; flex-direction: column; gap: 3px; text-align: right; }
  .fg-net-item { display: flex; align-items: center; justify-content: flex-end; font-size: 10px; font-weight: 900; color: #ffffff; white-space: nowrap; }
  .fg-net-item .ic { width: 11px; height: 11px; margin-right: 3px; }
  .fg-net-item.ul .ic { color: #22c55e; }
  .fg-net-item.dl .ic { color: #38bdf8; }

  /* ===================== ALL SENSORS & MODAL ===================== */
  .all-wrap { display: flex; flex-direction: column; width: 100%; height: 100%; border-radius: 10px; overflow: hidden; border: 1px solid #334155; background: #0f172a; color: #f1f5f9; }
  body.design-studio .all-wrap { background: #ffffff; border-color: #cbd5e1; color: #0f172a; }
  .all-bar { display: flex; align-items: center; padding: 6px 8px; border-bottom: 1px solid rgba(148,163,184,0.25); flex-shrink: 0; }
  .all-search { flex: 1; border: 1px solid rgba(148,163,184,0.4); background: transparent; color: inherit; border-radius: 6px; padding: 5px 8px; font-size: 12px; outline: none; }
  .all-scroll { flex: 1; overflow-y: auto; min-height: 0; }
  .all-tbl { width: 100%; border-collapse: collapse; font-size: 11px; }
  .all-tbl th, .all-tbl td { padding: 5px 8px; border-bottom: 1px solid rgba(148,163,184,0.16); text-align: left; }
  .all-tbl th { position: sticky; top: 0; background: #1e293b; color: #94a3b8; font-size: 10px; }
  body.design-studio .all-tbl th { background: #f1f5f9; color: #475569; }
  .all-tbl td.v { text-align: right; font-weight: 700; white-space: nowrap; }

  .modal-bg { display: none; position: fixed; top: 0; left: 0; right: 0; bottom: 0; background: rgba(2,6,23,0.74); z-index: 99; align-items: center; justify-content: center; padding: 10px; }
  .modal-bg.open { display: flex; }
  .modal-box { width: 100%; max-width: 700px; max-height: 92%; display: flex; flex-direction: column; background: #0f172a; color: #f8fafc; border: 1px solid #334155; border-radius: 12px; overflow: hidden; }
  body.design-studio .modal-box { background: #ffffff; color: #0f172a; border-color: #cbd5e1; }
  .modal-h { display: flex; align-items: center; justify-content: space-between; padding: 8px 12px; border-bottom: 1px solid rgba(148,163,184,0.25); font-size: 13px; font-weight: 800; }
  .modal-b { padding: 10px 12px; overflow-y: auto; flex: 1; }
  .modal-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); grid-gap: 7px; margin-bottom: 10px; }
  .mf label { display: block; font-size: 10px; font-weight: 700; opacity: 0.72; margin-bottom: 2px; }
  .mf select, .mf input { width: 100%; padding: 4px 6px; border-radius: 6px; border: 1px solid rgba(148,163,184,0.35); background: rgba(148,163,184,0.08); color: inherit; font-size: 11px; }
  .mf select option { background: #0f172a; color: #f8fafc; }
  .modal-f { display: flex; justify-content: flex-end; padding: 8px 12px; border-top: 1px solid rgba(148,163,184,0.25); }
  .mbtn { border: 1px solid rgba(148,163,184,0.35); background: transparent; color: inherit; padding: 5px 12px; border-radius: 7px; font-size: 11px; font-weight: 700; margin-left: 6px; cursor: pointer; }
  .mbtn.primary { background: #2563eb; border-color: #2563eb; color: #ffffff; }

  /* ===================== GM 8 COMPACT LANDSCAPE ===================== */
  @media (max-height: 460px) and (min-width: 560px) {
    .shell { padding: 3px; }
    .hud-top { height: 22px; margin-bottom: 3px; }
    .hud-eq-wrap { display: none; }
    .gauge-box { max-height: 110px; }
    .gauge-val { font-size: 21px; }
    .hstat-v { font-size: 11px; }
    .hud-spark { height: 18px; }
    .core-wrap svg { max-height: 118px; }
    .core-fps-val { font-size: 21px; }
    .core-clock { font-size: 11px; }
    .hud-bot { height: 40px; margin-top: 3px; }
    .net-wave { height: 24px; }

    .st-top { height: 24px; margin-bottom: 3px; }
    .st-ring { max-height: 100px; }
    .st-ring-val { font-size: 20px; }
    .st-temp-big { font-size: 20px; }
    .st-chip-v { font-size: 9px; }
    .st-spark { height: 20px; }
    .st-ram-big { font-size: 15px; }
    .st-clock { font-size: 15px; }
    .st-fps-pill { font-size: 9px; padding: 1px 5px; }

    .rx-root { padding: 3px 5px; }
    .rx-top { height: 28px; margin-bottom: 3px; }
    .rx-avatar { width: 22px; height: 22px; }
    .rx-drv { height: 24px; padding: 0 5px; }
    .rx-drv-pct { font-size: 11px; }
    .rx-ssd { height: 24px; padding: 0 5px; }
    .rx-mini-row { height: 32px; }
    .rx-mbars { height: 14px; }
    .rx-lg-ring { height: 76px; width: 76px; }
    .rx-sm-ring { height: 52px; width: 52px; }
    .rx-ring-v-lg { font-size: 18px; }
    .rx-ring-v-sm { font-size: 11px; }
    .rx-reactor svg { max-height: 168px; }
    .rx-core-val { font-size: 32px; }
    .rx-sub-row { height: 56px; padding: 3px 6px; }
    .rx-clock { font-size: 14px; }
    .rx-hist { height: 18px; }

    .fg-topbar { height: 20px; margin-bottom: 3px; }
    .fg-grid { gap: 4px; }
    .fg-row-top, .fg-row-bot { grid-gap: 4px; }
    .fg-inner { padding: 4px 6px 3px; }
    .fg-title { font-size: 11px; }
    .fg-gauge { max-height: 86px; }
    .fg-gval { font-size: 19px; }
    .fg-rows { gap: 2px; }
    .fg-ic { width: 13px; height: 13px; margin-right: 4px; }
    .fg-val { font-size: 11px; }
    .fg-spark { height: 18px; }
    .fg-clock { font-size: 14px; }
    .fg-net-item { font-size: 9px; }
    .fg-metric-h .fg-ic { width: 13px; height: 13px; margin-right: 3px; }
  }

  @media (max-height: 325px) and (min-width: 560px) {
    .hud-spark, .st-spark, .rx-mini-row, .rx-hist, .fg-spark { display: none; }
    .rx-lg-ring { height: 68px; width: 68px; }
    .rx-sm-ring { height: 46px; width: 46px; }
    .fg-gauge { max-height: 76px; }
  }

  /* ===================== DESKTOP / BIGGER SCREENS ===================== */
  @media (min-width: 980px) and (min-height: 500px) {
    .shell { padding: 9px; }
    .hud-top, .st-top { height: 34px; margin-bottom: 8px; }
    .gauge-box { max-height: 210px; }
    .gauge-val { font-size: 38px; }
    .hstat-v { font-size: 18px; }
    .core-wrap svg { max-height: 240px; }
    .core-fps-val { font-size: 40px; }
    .core-clock { font-size: 19px; }
    .hud-bot { height: 68px; }
    .st-ring { max-height: 200px; }
    .st-ring-val { font-size: 38px; }
    .st-temp-big { font-size: 38px; }
    .st-fps-pill { font-size: 14px; padding: 3px 10px; }
    .rx-top { height: 46px; margin-bottom: 8px; }
    .rx-lg-ring { height: 132px; width: 132px; }
    .rx-sm-ring { height: 86px; width: 86px; }
    .rx-ring-v-lg { font-size: 30px; }
    .rx-core-val { font-size: 58px; }
    .rx-reactor svg { max-height: 320px; }
    .rx-sub-row { height: 96px; }
    .rx-clock { font-size: 25px; }
    .fg-topbar { height: 28px; margin-bottom: 7px; }
    .fg-grid { gap: 10px; }
    .fg-row-top, .fg-row-bot { grid-gap: 10px; }
    .fg-title { font-size: 18px; }
    .fg-gauge { max-height: 168px; }
    .fg-gval { font-size: 36px; }
    .fg-val { font-size: 19px; }
    .fg-ic { width: 20px; height: 20px; }
    .fg-spark { height: 38px; }
    .fg-clock { font-size: 25px; }
    .fg-net-item { font-size: 14px; }
  }

  /* ===================== PORTRAIT FALLBACK ===================== */
  @media (max-width: 559px) {
    html, body { overflow-y: auto; height: auto; min-height: 100%; }
    .shell { height: auto; min-height: 100vh; }
    .view-stage { overflow: visible; }
    .hud-mid, .st-grid, .rx-main, .fg-row-top, .fg-row-bot { grid-template-columns: 1fr; }
    .hud-bot { grid-template-columns: 1fr; height: auto; }
    .hud-eq-wrap, .rx-drives { display: none; }
    .modal-grid { grid-template-columns: 1fr; }
  }

  /* ===================== DİNAMİK TEMA ÖLÇEĞİ (--s) ===================== */
  :root { --s: 1; }

  @media (max-height: 499px) and (min-width: 560px) {
    /* 1. HUD */
    .hud-ptitle, .hud-pchip { font-size: calc(9px * var(--s)); }
    .gauge-box { max-height: calc(116px * var(--s)); }
    .gauge-val { font-size: calc(22px * var(--s)); }
    .gauge-unit { font-size: calc(8px * var(--s)); }
    .hud-stats { padding-left: 5px; }
    .hstat-ic { width: calc(11px * var(--s)); height: calc(11px * var(--s)); }
    .hstat-k { font-size: calc(7.5px * var(--s)); }
    .hstat-v { font-size: calc(12px * var(--s)); }
    .core-wrap svg { max-height: calc(124px * var(--s)); }
    .core-fps-val { font-size: calc(22px * var(--s)); }
    .core-clock { font-size: calc(12px * var(--s)); }
    .core-ram-pct, .core-date, .ram-seg-meta { font-size: calc(8px * var(--s)); }
    .hud-bot { height: calc(43px * var(--s)); }
    .dk-row, .net-line, .dpill-txt { font-size: calc(9.5px * var(--s)); }

    /* 2. SETUP (White Studio) */
    .st-title, .st-model { font-size: calc(9px * var(--s)); }
    .st-ring { max-height: calc(108px * var(--s)); }
    .st-ring-val { font-size: calc(22px * var(--s)); }
    .st-ring-lbl { font-size: calc(7px * var(--s)); }
    .st-metrics { padding-left: 5px; }
    .st-temp-row .ic { width: calc(16px * var(--s)); height: calc(16px * var(--s)); }
    .st-temp-big { font-size: calc(22px * var(--s)); }
    .st-chip { padding: 2px 4px; }
    .st-chip-k { font-size: calc(7px * var(--s)); }
    .st-chip-v { font-size: calc(10px * var(--s)); }
    .st-ram-big { font-size: calc(17px * var(--s)); }
    .st-ram-sub, .st-cool-item, .st-net-row { font-size: calc(9.5px * var(--s)); }
    .st-clock { font-size: calc(17px * var(--s)); }
    .st-fps-pill { font-size: calc(10px * var(--s)); }

    /* 3. CORE (Reactor) */
    .rx-drv-pct { font-size: calc(11px * var(--s)); }
    .rx-ssd-val { font-size: calc(11px * var(--s)); }
    .rx-mval { font-size: calc(8px * var(--s)); }
    .rx-hw-brand, .rx-hw-model { font-size: calc(9.5px * var(--s)); }
    .rx-lg-ring { height: calc(78px * var(--s)); width: calc(78px * var(--s)); }
    .rx-sm-ring { height: calc(54px * var(--s)); width: calc(54px * var(--s)); }
    .rx-ring-v-lg { font-size: calc(19px * var(--s)); }
    .rx-ring-v-sm { font-size: calc(11.5px * var(--s)); }
    .rx-clk-big { font-size: calc(11.5px * var(--s)); }
    .rx-stat-line, .rx-net-row { font-size: calc(8.5px * var(--s)); }
    .rx-reactor svg { max-height: calc(172px * var(--s)); }
    .rx-core-val { font-size: calc(33px * var(--s)); }
    .rx-core-lbl, .rx-core-sub { font-size: calc(8px * var(--s)); }
    .rx-sub-row { height: calc(58px * var(--s)); }
    .rx-clock { font-size: calc(15px * var(--s)); }
    .rx-info-line, .rx-bar-lbl { font-size: calc(8px * var(--s)); }

    /* 4. FORGE (Amber) */
    .fg-title { font-size: calc(11.5px * var(--s)); }
    .fg-subtag { font-size: calc(8px * var(--s)); }
    .fg-gauge { max-height: calc(92px * var(--s)); }
    .fg-gval { font-size: calc(20px * var(--s)); }
    .fg-glbl, .fg-lbl { font-size: calc(7px * var(--s)); }
    .fg-ic, .fg-metric-h .fg-ic { width: calc(14px * var(--s)); height: calc(14px * var(--s)); }
    .fg-val { font-size: calc(12px * var(--s)); }
    .fg-disp-row .fg-val { font-size: calc(10.5px * var(--s)); }
    .fg-clock { font-size: calc(15px * var(--s)); }
    .fg-date { font-size: calc(7.5px * var(--s)); }
    .fg-net-item { font-size: calc(9.5px * var(--s)); }
    .fg-seg-pct { font-size: calc(11px * var(--s)); }
  }

  @media (min-width: 980px) and (min-height: 500px) {
    .gauge-val { font-size: calc(38px * var(--s)); }
    .hstat-v { font-size: calc(18px * var(--s)); }
    .core-fps-val { font-size: calc(40px * var(--s)); }
    .st-ring-val, .st-temp-big { font-size: calc(38px * var(--s)); }
    .rx-core-val { font-size: calc(58px * var(--s)); }
    .fg-gval { font-size: calc(36px * var(--s)); }
    .fg-val { font-size: calc(19px * var(--s)); }
  }
</style>
</head><body class="design-hud">
<div class="shell">
  <div id="errorBanner" class="error-banner"></div>
  <div id="stage" class="view-stage"></div>
</div>

<div id="settingsModal" class="modal-bg">
  <div class="modal-box">
    <div class="modal-h">
      <span>Panel Ayarları (aida_layout.json)</span>
      <button class="mbtn" onclick="closeSettings()">Kapat</button>
    </div>
    <div class="modal-b">
      <div class="modal-grid" style="grid-template-columns: repeat(2, minmax(0, 1fr));">
        <div class="mf">
          <label for="cfgDesign">Ana Tasarım</label>
          <select id="cfgDesign">
            <option value="hud">1 • Cyber / Mecha HUD</option>
            <option value="studio">2 • Beyaz Stüdyo RGB</option>
            <option value="reactor">3 • Reactor Core (Cyan/Magenta)</option>
            <option value="forge">4 • Amber Forge (Siyah/Turuncu)</option>
          </select>
        </div>
        <div class="mf">
          <label for="cfgAccent">HUD Renk Paleti (1. Tema)</label>
          <select id="cfgAccent">
            <option value="cyber">Cyber (Cyan + Amber + Magenta)</option>
            <option value="amber">Amber (Siyah + Turuncu)</option>
          </select>
        </div>
        <div class="mf">
          <label for="cfgInterval">Yenileme Hızı</label>
          <select id="cfgInterval">
            <option value="1000">1 sn</option>
            <option value="1500">1.5 sn</option>
            <option value="2000">2 sn</option>
            <option value="3000">3 sn</option>
            <option value="5000">5 sn</option>
          </select>
        </div>
        <div class="mf">
          <label for="cfgScale">Tema / Yazı Boyutu</label>
          <select id="cfgScale">
            <option value="0.9">%90 (Küçük)</option>
            <option value="1">%100 (Varsayılan)</option>
            <option value="1.15">%115 (Orta Büyük)</option>
            <option value="1.25">%125 (Büyük — GM 8 Önerilen)</option>
            <option value="1.35">%135 (Çok Büyük)</option>
            <option value="1.45">%145 (Maksimum)</option>
          </select>
        </div>
      </div>

      <div class="modal-grid">
        <div class="mf"><label for="hwCpu">CPU Etiketi</label><input id="hwCpu" type="text"></div>
        <div class="mf"><label for="hwGpu">GPU Etiketi</label><input id="hwGpu" type="text"></div>
        <div class="mf"><label for="hwRam">RAM Etiketi</label><input id="hwRam" type="text"></div>
        <div class="mf"><label for="hwDisp">Monitör Etiketi</label><input id="hwDisp" type="text"></div>
        <div class="mf"><label for="hwDispHz">Yenileme (Forge)</label><input id="hwDispHz" type="text"></div>
        <div class="mf"><label for="hwDispRes">Çözünürlük (Forge)</label><input id="hwDispRes" type="text"></div>
      </div>

      <div class="modal-grid" style="grid-template-columns: 1fr 1.6fr;">
        <div class="mf"><label for="hwOwner">Başlık / Kullanıcı (Reactor)</label><input id="hwOwner" type="text"></div>
        <div class="mf"><label for="cfgWakeUrl">PC Açılış Uyandırma URL (MacroDroid)</label><input id="cfgWakeUrl" type="text" placeholder="http://GM8_IP:PORT/wake"></div>
      </div>

      <div style="font-size:10px; font-weight:700; opacity:0.75; margin:6px 0;">
        Sensör Eşleştirmeleri (boş/otomatik bırakırsan AIDA64 ID'lerinden kendi bulur)
      </div>
      <div id="overrideGrid" class="modal-grid"></div>
    </div>
    <div class="modal-f">
      <button class="mbtn" onclick="testWakeUrl()">Uyandırmayı Test Et</button>
      <button class="mbtn" onclick="resetOverrides()">Otomatiğe Sıfırla</button>
      <button class="mbtn primary" onclick="saveSettings()">Kaydet</button>
    </div>
  </div>
</div>

<script>
var HISTORY_LEN = 26;
var CIRC_42 = 2 * Math.PI * 42;
var ARC_240 = CIRC_42 * (240 / 360);
var CIRC_68 = 2 * Math.PI * 68;
var ARC_270 = CIRC_68 * 0.75;
var CIRC_36 = 2 * Math.PI * 36;
var ARC_36_270 = CIRC_36 * 0.75;
var CIRC_72 = 2 * Math.PI * 72;
var CIRC_54 = 2 * Math.PI * 54;

var ICONS = {
  therm: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 14.76V3.5a2.5 2.5 0 0 0-5 0v11.26a4.5 4.5 0 1 0 5 0z"/><circle cx="11.5" cy="17.5" r="1.8" fill="currentColor" stroke="none"/></svg>',
  bolt: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M13 2L4 14h6l-1 8 9-12h-6l1-8z"/></svg>',
  pulse: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="2 12 6 12 9 4 14 20 17 12 22 12"/></svg>',
  chip: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9.5" y="9.5" width="5" height="5" fill="currentColor" stroke="none"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/></svg>',
  fan: '<svg viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="12" r="2.2"/><path d="M12 2c2.5 0 4.2 1.8 3.6 4.2-.4 1.6-1.8 2.6-2.9 3.2A3 3 0 0 0 9.8 8C9 5.3 9.7 2 12 2zm10 10c0 2.5-1.8 4.2-4.2 3.6-1.6-.4-2.6-1.8-3.2-2.9a3 3 0 0 0 1.4-2.9c2.7-.8 6-.1 6 2.2zM12 22c-2.5 0-4.2-1.8-3.6-4.2.4-1.6 1.8-2.6 2.9-3.2a3 3 0 0 0 2.9 1.4c.8 2.7.1 6-2.2 6zM2 12c0-2.5 1.8-4.2 4.2-3.6 1.6.4 2.6 1.8 3.2 2.9a3 3 0 0 0-1.4 2.9c-2.7.8-6 .1-6-2.2z"/></svg>',
  snow: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 2v20M2 12h20M4.9 4.9l14.2 14.2M19.1 4.9L4.9 19.1M10 4l2 2 2-2M10 20l2-2 2 2M4 10l2 2-2 2M20 10l-2 2 2 2"/></svg>',
  waves: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"><path d="M3 7c2.5-2 5.5-2 8 0s5.5 2 10 0M3 12c2.5-2 5.5-2 8 0s5.5 2 10 0M3 17c2.5-2 5.5-2 8 0s5.5 2 10 0"/></svg>',
  ram: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="7" width="20" height="9" rx="1.5"/><path d="M6 16v3M10 16v3M14 16v3M18 16v3M6 10h2v3H6zM11 10h2v3h-2zM16 10h2v3h-2z"/></svg>',
  db: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><ellipse cx="12" cy="5.5" rx="8" ry="3"/><path d="M4 5.5v13c0 1.66 3.58 3 8 3s8-1.34 8-3v-13M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3"/></svg>',
  monitor: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/></svg>',
  expand: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7M9 3H3v6M15 21h6v-6"/></svg>',
  globe: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a13 13 0 0 1 0 18M12 3a13 13 0 0 0 0 18"/></svg>',
  up: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 3l7 8h-4.5v10h-5V11H5l7-8z"/></svg>',
  down: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 21l-7-8h4.5V3h5v10H19l-7 8z"/></svg>',
  cloud: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M6.5 19h11a4.5 4.5 0 0 0 .9-8.9A6 6 0 0 0 7 8.5a4 4 0 0 0-.5 10.5z"/></svg>',
  disk: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 14h18"/><circle cx="16.5" cy="17" r="1" fill="currentColor"/></svg>',
  user: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="8" r="4"/><path d="M4 20c0-4 3.6-6.5 8-6.5s8 2.5 8 6.5"/></svg>',
  power: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M12 3v8M7.05 6.05a7 7 0 1 0 9.9 0"/></svg>',
  gpu: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="6" width="20" height="12" rx="2"/><circle cx="8.5" cy="12" r="2.7"/><circle cx="16" cy="12" r="2.7"/><path d="M6 18v2M10 18v2M14 18v2"/></svg>',
  fps: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 16.5a8.5 8.5 0 1 1 15 0"/><path d="M12 13l4-4"/><circle cx="12" cy="14" r="1.5" fill="currentColor" stroke="none"/></svg>'
};

function iconSpan(name, cls) {
  return '<span class="ic' + (cls ? ' ' + cls : '') + '">' + (ICONS[name] || '') + '</span>';
}

var ROLE_LABELS = [
  ['cpuUti', 'CPU Yük (%)'],
  ['cpuTemp', 'CPU Sıcaklık'],
  ['cpuClk', 'CPU Saat'],
  ['cpuPwr', 'CPU Güç (W)'],
  ['cpuFan', 'CPU Fan (RPM)'],
  ['gpuUti', 'GPU Yük (%)'],
  ['gpuTemp', 'GPU Sıcaklık'],
  ['gpuHot', 'GPU Hotspot'],
  ['gpuClk', 'GPU Saat'],
  ['gpuPwr', 'GPU Güç (W)'],
  ['gpuFan', 'GPU Fan (RPM)'],
  ['vramUsed', 'GPU VRAM'],
  ['ramUti', 'RAM Yük (%)'],
  ['ramUsed', 'RAM Kullanılan'],
  ['ramFree', 'RAM Boş'],
  ['netDl', 'İndirme (DL)'],
  ['netUl', 'Yükleme (UL)'],
  ['fps', 'FPS (RTSS / AIDA)']
];

var state = {
  config: {
    design: 'hud',
    hudAccent: 'cyber',
    view: 'design',
    intervalMs: 1500,
    uiScale: 1.0,
    wakeUrl: '',
    overrides: {},
    hwLabels: {
      cpu: 'Ryzen 5 5600',
      gpu: 'RTX 4060 Ti 8GB',
      ram: '32 GB DDR4',
      display: 'MSI G2412 • 170Hz',
      displayHz: '170 Hz',
      displayRes: '1920×1080',
      owner: 'SYSTEMS MONITOR'
    }
  },
  sensors: [],
  byId: {},
  ok: false,
  error: null,
  timestamp: '--:--:--',
  configRev: null,
  urlLocked: false,
  modalOpen: false,
  builtMode: null,
  timer: null,
  searchQuery: '',
  hist: { cpu: [], gpu: [], dl: [], ul: [], cool: [] }
};

function pushHist(arr, val) {
  var v = isNaN(val) ? 0 : val;
  arr.push(v);
  while (arr.length > HISTORY_LEN) arr.shift();
}

function numOf(s) {
  if (!s || s.value === undefined || s.value === null) return NaN;
  var n = parseFloat(String(s.value).replace(',', '.'));
  return isNaN(n) ? NaN : n;
}

function findFirst(pred) {
  for (var i = 0; i < state.sensors.length; i++) {
    if (pred(state.sensors[i])) return state.sensors[i];
  }
  return null;
}

function pickSensor(role, preds) {
  var ov = (state.config.overrides || {})[role];
  if (ov && state.byId[ov]) return state.byId[ov];
  for (var p = 0; p < preds.length; p++) {
    var hit = findFirst(preds[p]);
    if (hit) return hit;
  }
  return null;
}

function resolveAll() {
  var r = {};
  r.cpuUti = pickSensor('cpuUti', [
    function(s) { return s.id === 'SCPUUTI'; },
    function(s) { return s.category === 'sys' && /^cpu utilization$/i.test(s.label); }
  ]);
  r.cpuTemp = pickSensor('cpuTemp', [
    function(s) { return s.id === 'TCPU'; },
    function(s) { return s.id === 'TCPUPKG'; },
    function(s) { return s.id === 'TCPUTCTL'; },
    function(s) { return s.id === 'TCCD1'; },
    function(s) { return s.category === 'temp' && /\bcpu\b/i.test(s.label); }
  ]);
  r.cpuClk = pickSensor('cpuClk', [
    function(s) { return s.id === 'SCPUCLK'; },
    function(s) { return /cpu clock/i.test(s.label); }
  ]);
  r.cpuPwr = pickSensor('cpuPwr', [
    function(s) { return s.id === 'PCPUPKG'; },
    function(s) { return s.category === 'pwr' && /cpu package/i.test(s.label); },
    function(s) { return s.category === 'pwr' && /\bcpu\b/i.test(s.label); }
  ]);
  r.cpuFan = pickSensor('cpuFan', [
    function(s) { return s.id === 'FCPU'; },
    function(s) { return s.category === 'fan' && /cpu/i.test(s.label); },
    function(s) { return s.category === 'fan'; }
  ]);

  r.gpuUti = pickSensor('gpuUti', [
    function(s) { return s.id === 'SGPU1UTI'; },
    function(s) { return /gpu\d* utilization/i.test(s.label); }
  ]);
  r.gpuTemp = pickSensor('gpuTemp', [
    function(s) { return s.id === 'TGPU1DIO'; },
    function(s) { return s.id === 'TGPU1'; },
    function(s) { return s.category === 'temp' && /gpu/i.test(s.label) && !/hot/i.test(s.label); }
  ]);
  r.gpuHot = pickSensor('gpuHot', [
    function(s) { return s.id === 'TGPU1HOT'; },
    function(s) { return s.category === 'temp' && /gpu.*hot/i.test(s.label); }
  ]);
  r.gpuClk = pickSensor('gpuClk', [
    function(s) { return s.id === 'SGPU1CLK'; },
    function(s) { return /gpu\d* clock/i.test(s.label) && !/mem|shd/i.test(s.label); }
  ]);
  r.gpuPwr = pickSensor('gpuPwr', [
    function(s) { return s.id === 'PGPU1'; },
    function(s) { return s.category === 'pwr' && /gpu/i.test(s.label); }
  ]);
  r.gpuFan = pickSensor('gpuFan', [
    function(s) { return s.id === 'FGPU1'; },
    function(s) { return s.category === 'fan' && /gpu/i.test(s.label); }
  ]);
  r.vramUsed = pickSensor('vramUsed', [
    function(s) { return s.id === 'SGPU1USEDDEMEM'; },
    function(s) { return s.id === 'SUSEDVMEM'; },
    function(s) { return /used.*video memory|dedicated memory/i.test(s.label); }
  ]);
  r.vramUti = findFirst(function(s) {
    return s.id === 'SGPU1MCUTI' || /gpu\d* memory.*utilization/i.test(s.label);
  });

  r.ramUti = pickSensor('ramUti', [
    function(s) { return s.id === 'SMEMUTI'; },
    function(s) { return /memory utilization/i.test(s.label); }
  ]);
  r.ramUsed = pickSensor('ramUsed', [
    function(s) { return s.id === 'SUSEDMEM'; },
    function(s) { return /used memory/i.test(s.label); }
  ]);
  r.ramFree = pickSensor('ramFree', [
    function(s) { return s.id === 'SFREEMEM'; },
    function(s) { return /free memory/i.test(s.label); }
  ]);

  var dlOv = (state.config.overrides || {}).netDl;
  var ulOv = (state.config.overrides || {}).netUl;
  r.netDl = (dlOv && state.byId[dlOv]) || null;
  r.netUl = (ulOv && state.byId[ulOv]) || null;
  if (!r.netDl || !r.netUl) {
    var bestNic = 0, bestSum = -1;
    for (var n = 1; n <= 6; n++) {
      var d = state.byId['SNIC' + n + 'DLRATE'];
      var u = state.byId['SNIC' + n + 'ULRATE'];
      if (d || u) {
        var sum = (isNaN(numOf(d)) ? 0 : numOf(d)) + (isNaN(numOf(u)) ? 0 : numOf(u));
        if (sum > bestSum) { bestSum = sum; bestNic = n; }
      }
    }
    if (bestNic > 0) {
      if (!r.netDl) r.netDl = state.byId['SNIC' + bestNic + 'DLRATE'] || null;
      if (!r.netUl) r.netUl = state.byId['SNIC' + bestNic + 'ULRATE'] || null;
    }
  }

  r.fps = pickSensor('fps', [
    function(s) { return s.id === 'SRTSSFPS'; },
    function(s) { return s.id === 'SFPS'; },
    function(s) { return s.id === 'SAIDAFPS'; },
    function(s) { return /rtss\s*fps|aida\s*fps|\bfps\b/i.test(s.label); }
  ]);
  r.uptime = findFirst(function(s) { return s.id === 'SUPTIMENS' || s.id === 'SUPTIME'; });
  r.moboTemp = findFirst(function(s) { return s.category === 'temp' && /motherboard|chipset|system|aux/i.test(s.label); });
  r.pumpOrFlow = findFirst(function(s) { return s.category === 'flow' || (s.category === 'fan' && /pump|aio|water/i.test(s.label)); });

  r.threads = [];
  for (var t = 1; t <= 16; t++) {
    var ts = state.byId['SCPU' + t + 'UTI'];
    if (ts) r.threads.push(numOf(ts));
  }

  var drivesMap = {};
  var ssdTemps = [];
  for (var i = 0; i < state.sensors.length; i++) {
    var s = state.sensors[i];
    var m = /^SDRV([A-Z])(UTI|USEDSPC|FREESPC)$/.exec(s.id || '');
    if (m) {
      var l = m[1];
      if (!drivesMap[l]) drivesMap[l] = { letter: l, uti: NaN, used: NaN, free: NaN };
      var nv = numOf(s);
      if (m[2] === 'UTI') drivesMap[l].uti = nv;
      else if (m[2] === 'USEDSPC') drivesMap[l].used = nv;
      else if (m[2] === 'FREESPC') drivesMap[l].free = nv;
    }
    if (s.category === 'temp' && /ssd|nvme|hdd|disk|samsung|kingston|wd|crucial|kioxia/i.test(s.label)) {
      ssdTemps.push(s);
    }
  }
  var letters = Object.keys(drivesMap).sort();
  r.drives = [];
  for (var k = 0; k < letters.length; k++) r.drives.push(drivesMap[letters[k]]);
  r.ssdTemps = ssdTemps;

  r.fans = [];
  for (var fi = 0; fi < state.sensors.length; fi++) {
    if (state.sensors[fi].category === 'fan') r.fans.push(state.sensors[fi]);
  }
  return r;
}

function fmtClk(s) {
  var n = numOf(s);
  if (isNaN(n)) return '—';
  if (n >= 1000) return (n / 1000).toFixed(2) + ' GHz';
  return Math.round(n) + ' MHz';
}
function fmtClkMHz(s) {
  var n = numOf(s);
  return isNaN(n) ? '—' : Math.round(n) + ' MHz';
}
function fmtPwr(s) {
  var n = numOf(s);
  return isNaN(n) ? '—' : (n >= 10 ? Math.round(n) : n.toFixed(1)) + ' W';
}
function fmtTemp(s) {
  var n = numOf(s);
  return isNaN(n) ? '—' : Math.round(n) + ' °C';
}
function fmtFan(s) {
  var n = numOf(s);
  return isNaN(n) ? '—' : Math.round(n) + ' RPM';
}
function fmtMemGB(s) {
  var n = numOf(s);
  if (isNaN(n)) return '—';
  return (n >= 500 ? (n / 1024).toFixed(1) : n.toFixed(1)) + ' GB';
}
function fmtMemMB(s) {
  var n = numOf(s);
  return isNaN(n) ? '—' : Math.round(n) + ' MB';
}
function fmtRate(s) {
  var n = numOf(s);
  if (isNaN(n)) return '—';
  if (n >= 1024) return (n / 1024).toFixed(1) + ' MB/s';
  return n.toFixed(0) + ' KB/s';
}
function getFpsInfo(s) {
  var n = numOf(s);
  if (isNaN(n) || n <= 0) return { active: false, num: '—', text: '— FPS' };
  var v = Math.round(n);
  return { active: true, num: String(v), text: v + ' FPS' };
}

function setText(id, text) {
  var el = document.getElementById(id);
  if (el) el.textContent = text;
}
function setArc(id, pct, arcLen, circLen) {
  var el = document.getElementById(id);
  if (!el) return;
  var p = Math.max(0, Math.min(100, isNaN(pct) ? 0 : pct));
  el.setAttribute('stroke-dasharray', ((arcLen * p) / 100).toFixed(2) + ' ' + circLen.toFixed(2));
}
function setArc240(id, pct) { setArc(id, pct, ARC_240, CIRC_42); }
function setArc270(id, pct) { setArc(id, pct, ARC_270, CIRC_68); }
function setArc36(id, pct) { setArc(id, pct, ARC_36_270, CIRC_36); }

function buildSparkPath(arr, w, h, maxVal, fillArea) {
  if (!arr || arr.length < 2) return '';
  var m = maxVal > 0 ? maxVal : 1;
  var step = w / (HISTORY_LEN - 1);
  var startX = w - (arr.length - 1) * step;
  var d = '';
  for (var i = 0; i < arr.length; i++) {
    var x = startX + i * step;
    var ratio = Math.max(0, Math.min(1, arr[i] / m));
    var y = h - 2 - ratio * (h - 5);
    d += (i === 0 ? 'M' : ' L') + x.toFixed(1) + ' ' + y.toFixed(1);
  }
  if (fillArea) {
    d += ' L' + w.toFixed(1) + ' ' + h.toFixed(1) + ' L' + startX.toFixed(1) + ' ' + h.toFixed(1) + ' Z';
  }
  return d;
}

function pad2(n) { return n < 10 ? '0' + n : String(n); }

function getNowClock() {
  var d = new Date();
  var hms = pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  var days = ['Paz', 'Pzt', 'Sal', 'Çar', 'Per', 'Cum', 'Cmt'];
  var months = ['Oca', 'Şub', 'Mar', 'Nis', 'May', 'Haz', 'Tem', 'Ağu', 'Eyl', 'Eki', 'Kas', 'Ara'];
  return {
    hms: hms,
    hm: pad2(d.getHours()) + ':' + pad2(d.getMinutes()),
    dateStr: days[d.getDay()] + ', ' + d.getDate() + ' ' + months[d.getMonth()] + ' ' + d.getFullYear(),
    shortDate: pad2(d.getDate()) + '/' + pad2(d.getMonth() + 1) + '/' + d.getFullYear()
  };
}

function navButtonsHtml(activeView) {
  var d = state.config.design;
  var v = activeView || state.config.view;
  return (
    '<button class="btn-pill' + (v === 'design' && d === 'hud' ? ' active' : '') + '" onclick="switchDesign(\'hud\')">HUD</button>' +
    '<button class="btn-pill' + (v === 'design' && d === 'studio' ? ' active' : '') + '" onclick="switchDesign(\'studio\')">SETUP</button>' +
    '<button class="btn-pill' + (v === 'design' && d === 'reactor' ? ' active' : '') + '" onclick="switchDesign(\'reactor\')">CORE</button>' +
    '<button class="btn-pill' + (v === 'design' && d === 'forge' ? ' active' : '') + '" onclick="switchDesign(\'forge\')">FORGE</button>' +
    '<button class="btn-pill' + (v === 'all' ? ' active' : '') + '" onclick="switchView(\'all\')">Tümü</button>' +
    '<button class="btn-pill" onclick="openSettings()" title="Ayarlar">⚙</button>' +
    '<button class="btn-pill" onclick="toggleFullscreen()" title="Tam Ekran">⛶</button>'
  );
}

/* ==================== 1: HUD SKELETON ==================== */
function hudSkeleton() {
  var segs = '';
  for (var i = 0; i < 16; i++) segs += '<div class="seg-cell" id="hSeg' + i + '"></div>';
  var eqs = '';
  for (var j = 0; j < 12; j++) eqs += '<div class="eq-bar" id="hEq' + j + '"></div>';

  return (
    '<div class="hud-root">' +
      '<div class="hud-top">' +
        '<div class="hud-brand"><span id="hDot" class="dot-live"></span><span>SYS // HUD</span><span class="sub" id="hBrandSub">AIDA64</span></div>' +
        '<div class="hud-eq-wrap"><span class="hud-eq-lbl">CORES</span><div class="hud-eq">' + eqs + '</div></div>' +
        '<div class="hud-nav">' + navButtonsHtml('design') + '</div>' +
      '</div>' +
      '<div class="hud-mid">' +
        '<div class="hud-panel accent-cpu">' +
          '<div class="hud-phead"><div class="hud-ptitle"><span>CPU</span><span class="hazards"></span></div><div class="hud-pchip" id="hCpuName"></div></div>' +
          '<div class="hud-body">' +
            '<div class="gauge-box">' +
              '<svg viewBox="0 0 100 100">' +
                '<defs><linearGradient id="gCpu" x1="0%" y1="100%" x2="100%" y2="0%"><stop offset="0%" stop-color="#ff9d1c"/><stop offset="100%" stop-color="#ff3b5c"/></linearGradient></defs>' +
                '<circle cx="50" cy="50" r="48" fill="none" stroke="rgba(255,255,255,0.08)" stroke-width="1" stroke-dasharray="2 4"/>' +
                '<circle cx="50" cy="50" r="42" fill="none" stroke="rgba(255,255,255,0.10)" stroke-width="8" stroke-dasharray="' + ARC_240.toFixed(2) + ' ' + CIRC_42.toFixed(2) + '" transform="rotate(150 50 50)"/>' +
                '<circle id="hCpuArc" cx="50" cy="50" r="42" fill="none" stroke="url(#gCpu)" stroke-width="8" stroke-dasharray="0 ' + CIRC_42.toFixed(2) + '" transform="rotate(150 50 50)"/>' +
                '<circle cx="50" cy="50" r="34" fill="none" stroke="rgba(255,157,28,0.22)" stroke-width="1"/>' +
              '</svg>' +
              '<div class="gauge-center"><div class="gauge-val tnum" id="hCpuPct">—</div><div class="gauge-unit">YÜK %</div></div>' +
            '</div>' +
            '<div class="hud-stats">' +
              '<div class="hstat"><span class="hstat-l">' + iconSpan('therm', 'hstat-ic') + '<span class="hstat-k">SICAKLIK</span></span><span class="hstat-v c-cpu tnum" id="hCpuTmp">—</span></div>' +
              '<div class="hstat"><span class="hstat-l">' + iconSpan('pulse', 'hstat-ic') + '<span class="hstat-k">SAAT</span></span><span class="hstat-v tnum" id="hCpuClk">—</span></div>' +
              '<div class="hstat"><span class="hstat-l">' + iconSpan('bolt', 'hstat-ic') + '<span class="hstat-k">GÜÇ</span></span><span class="hstat-v tnum" id="hCpuPwr">—</span></div>' +
              '<div class="hstat"><span class="hstat-l">' + iconSpan('fan', 'hstat-ic') + '<span class="hstat-k">FAN</span></span><span class="hstat-v tnum" id="hCpuFan">—</span></div>' +
            '</div>' +
          '</div>' +
          '<div class="hud-spark"><svg viewBox="0 0 200 32" preserveAspectRatio="none"><path id="hCpuArea" fill="rgba(255,157,28,0.18)"/><path id="hCpuLine" fill="none" stroke="#ff9d1c" stroke-width="1.8"/></svg></div>' +
        '</div>' +

        '<div class="hud-panel accent-mid">' +
          '<div class="hud-phead" style="width:100%;"><div class="hud-ptitle"><span>SYNCHRO</span></div><div class="hud-pchip" id="hRamName"></div></div>' +
          '<div class="core-wrap">' +
            '<svg viewBox="0 0 180 180">' +
              '<defs><linearGradient id="gRam" x1="0%" y1="100%" x2="100%" y2="0%"><stop offset="0%" stop-color="#00e5ff"/><stop offset="100%" stop-color="#ff2e88"/></linearGradient></defs>' +
              '<circle cx="90" cy="90" r="82" fill="none" stroke="rgba(0,229,255,0.18)" stroke-width="2" stroke-dasharray="3 6"/>' +
              '<circle cx="90" cy="90" r="68" fill="none" stroke="rgba(255,255,255,0.10)" stroke-width="9" stroke-dasharray="' + ARC_270.toFixed(2) + ' ' + CIRC_68.toFixed(2) + '" transform="rotate(135 90 90)"/>' +
              '<circle id="hRamArc" cx="90" cy="90" r="68" fill="none" stroke="url(#gRam)" stroke-width="9" stroke-dasharray="0 ' + CIRC_68.toFixed(2) + '" transform="rotate(135 90 90)"/>' +
              '<circle cx="90" cy="90" r="55" fill="none" stroke="rgba(0,229,255,0.28)" stroke-width="1.2" stroke-dasharray="14 6"/>' +
            '</svg>' +
            '<div class="core-center">' +
              '<div class="core-ram-pct tnum" id="hRamPct">RAM —%</div>' +
              '<div class="core-fps-row"><span class="core-fps-val idle tnum" id="hFpsVal">—</span><span class="core-fps-u">FPS</span></div>' +
              '<div class="core-clock tnum" id="hClock">--:--:--</div>' +
              '<div class="core-date" id="hDate">—</div>' +
            '</div>' +
          '</div>' +
          '<div class="ram-seg-box"><div class="ram-seg-meta"><span>BELLEK: <b id="hRamUsed">—</b></span><span>BOŞ: <b id="hRamFree">—</b></span></div><div class="seg-bar">' + segs + '</div></div>' +
        '</div>' +

        '<div class="hud-panel accent-gpu">' +
          '<div class="hud-phead"><div class="hud-ptitle"><span>GPU</span><span class="hazards"></span></div><div class="hud-pchip" id="hGpuName"></div></div>' +
          '<div class="hud-body">' +
            '<div class="gauge-box">' +
              '<svg viewBox="0 0 100 100">' +
                '<defs><linearGradient id="gGpu" x1="0%" y1="100%" x2="100%" y2="0%"><stop offset="0%" stop-color="#00e5ff"/><stop offset="100%" stop-color="#ff2e88"/></linearGradient></defs>' +
                '<circle cx="50" cy="50" r="48" fill="none" stroke="rgba(255,255,255,0.08)" stroke-width="1" stroke-dasharray="2 4"/>' +
                '<circle cx="50" cy="50" r="42" fill="none" stroke="rgba(255,255,255,0.10)" stroke-width="8" stroke-dasharray="' + ARC_240.toFixed(2) + ' ' + CIRC_42.toFixed(2) + '" transform="rotate(150 50 50)"/>' +
                '<circle id="hGpuArc" cx="50" cy="50" r="42" fill="none" stroke="url(#gGpu)" stroke-width="8" stroke-dasharray="0 ' + CIRC_42.toFixed(2) + '" transform="rotate(150 50 50)"/>' +
                '<circle cx="50" cy="50" r="34" fill="none" stroke="rgba(0,229,255,0.22)" stroke-width="1"/>' +
              '</svg>' +
              '<div class="gauge-center"><div class="gauge-val tnum" id="hGpuPct">—</div><div class="gauge-unit">YÜK %</div></div>' +
            '</div>' +
            '<div class="hud-stats">' +
              '<div class="hstat"><span class="hstat-l">' + iconSpan('therm', 'hstat-ic') + '<span class="hstat-k">SICAKLIK</span></span><span class="hstat-v c-gpu tnum" id="hGpuTmp">—</span></div>' +
              '<div class="hstat"><span class="hstat-l">' + iconSpan('bolt', 'hstat-ic') + '<span class="hstat-k" id="hGpuAuxK">HOTSPOT</span></span><span class="hstat-v c-hot tnum" id="hGpuAuxV">—</span></div>' +
              '<div class="hstat"><span class="hstat-l">' + iconSpan('chip', 'hstat-ic') + '<span class="hstat-k">SAAT</span></span><span class="hstat-v tnum" id="hGpuClk">—</span></div>' +
              '<div class="hstat"><span class="hstat-l">' + iconSpan('db', 'hstat-ic') + '<span class="hstat-k">VRAM</span></span><span class="hstat-v tnum" id="hGpuVram">—</span></div>' +
            '</div>' +
          '</div>' +
          '<div class="hud-spark"><svg viewBox="0 0 200 32" preserveAspectRatio="none"><path id="hGpuArea" fill="rgba(0,229,255,0.16)"/><path id="hGpuLine" fill="none" stroke="#00e5ff" stroke-width="1.8"/></svg></div>' +
        '</div>' +
      '</div>' +

      '<div class="hud-bot">' +
        '<div class="hud-dock-card dk-cool">' +
          '<div class="dk-title">' + iconSpan('snow') + '<span>SOĞUTMA / SİSTEM</span></div>' +
          '<div class="dk-row"><span class="dk-m">' + iconSpan('therm') + '<span id="hCool1" class="tnum">—</span></span><span class="dk-m">' + iconSpan('fan') + '<span id="hCool2" class="tnum">—</span></span></div>' +
          '<div class="dk-row" style="font-size:8px; color:var(--hud-muted); margin-top:1px;"><span id="hDispLbl"></span><span id="hUpLbl" class="tnum"></span></div>' +
        '</div>' +
        '<div class="hud-dock-card">' +
          '<div class="net-dock">' +
            '<div class="net-nums">' +
              '<div class="dk-title">' + iconSpan('globe') + '<span>AĞ TRAFİĞİ</span></div>' +
              '<div class="net-line dl tnum">' + iconSpan('down') + '<span id="hNetDl">—</span></div>' +
              '<div class="net-line ul tnum">' + iconSpan('up') + '<span id="hNetUl">—</span></div>' +
            '</div>' +
            '<div class="net-wave"><svg viewBox="0 0 180 38" preserveAspectRatio="none"><path id="hDlArea" fill="rgba(0,229,255,0.18)"/><path id="hDlLine" fill="none" stroke="#00e5ff" stroke-width="1.6"/><path id="hUlLine" fill="none" stroke="#ff2e88" stroke-width="1.4"/></svg></div>' +
          '</div>' +
        '</div>' +
        '<div class="hud-dock-card dk-disk">' +
          '<div class="dk-title">' + iconSpan('disk') + '<span>DEPOLAMA / DİSKLER</span></div>' +
          '<div class="disk-pills" id="hDiskPills"></div>' +
        '</div>' +
      '</div>' +
    '</div>'
  );
}

/* ==================== 2: WHITE STUDIO RGB SKELETON ==================== */
function studioSkeleton() {
  return (
    '<div class="st-root">' +
      '<div class="st-top">' +
        '<div class="st-badge"><span id="sDot" class="dot-live"></span><span id="sBadgeCpu"></span><span class="sep">•</span><span id="sBadgeGpu"></span></div>' +
        '<div class="st-nav">' + navButtonsHtml('design') + '</div>' +
      '</div>' +
      '<div class="st-grid">' +
        '<div class="st-card">' +
          '<div class="st-rgb-bar rgb-aio"></div>' +
          '<div class="st-head"><span class="st-title">' + iconSpan('chip') + '<span>İŞLEMCİ • AIO</span></span><span class="st-model" id="sCpuName"></span></div>' +
          '<div class="st-hero">' +
            '<div class="st-ring">' +
              '<svg viewBox="0 0 100 100">' +
                '<defs><linearGradient id="sgCpu" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="#38bdf8"/><stop offset="100%" stop-color="#a855f7"/></linearGradient></defs>' +
                '<circle cx="50" cy="50" r="42" fill="none" stroke="#e2e8f0" stroke-width="9" stroke-linecap="round" stroke-dasharray="' + ARC_240.toFixed(2) + ' ' + CIRC_42.toFixed(2) + '" transform="rotate(150 50 50)"/>' +
                '<circle id="sCpuArc" cx="50" cy="50" r="42" fill="none" stroke="url(#sgCpu)" stroke-width="9" stroke-linecap="round" stroke-dasharray="0 ' + CIRC_42.toFixed(2) + '" transform="rotate(150 50 50)"/>' +
              '</svg>' +
              '<div class="st-ring-mid"><div class="st-ring-val tnum" id="sCpuPct">—</div><div class="st-ring-lbl">KULLANIM %</div></div>' +
            '</div>' +
            '<div class="st-metrics">' +
              '<div class="st-temp-row">' + iconSpan('therm') + '<div class="st-temp-big tnum" id="sCpuTmp">—</div></div>' +
              '<div class="st-chip-grid">' +
                '<div class="st-chip"><div class="st-chip-k">' + iconSpan('pulse') + '<span>SAAT</span></div><div class="st-chip-v tnum" id="sCpuClk">—</div></div>' +
                '<div class="st-chip"><div class="st-chip-k">' + iconSpan('bolt') + '<span>GÜÇ</span></div><div class="st-chip-v tnum" id="sCpuPwr">—</div></div>' +
                '<div class="st-chip"><div class="st-chip-k">' + iconSpan('fan') + '<span>FAN</span></div><div class="st-chip-v tnum" id="sCpuFan">—</div></div>' +
                '<div class="st-chip"><div class="st-chip-k">' + iconSpan('snow') + '<span>SİSTEM</span></div><div class="st-chip-v tnum" id="sMoboTmp">—</div></div>' +
              '</div>' +
            '</div>' +
          '</div>' +
          '<div class="st-spark"><svg viewBox="0 0 200 34" preserveAspectRatio="none"><path id="sCpuArea" fill="rgba(168,85,247,0.16)"/><path id="sCpuLine" fill="none" stroke="#8b5cf6" stroke-width="2"/></svg></div>' +
        '</div>' +

        '<div class="st-card">' +
          '<div class="st-rgb-bar rgb-psu"></div>' +
          '<div class="st-head"><span class="st-title">' + iconSpan('gpu') + '<span>EKRAN KARTI</span></span><span class="st-model" id="sGpuName"></span></div>' +
          '<div class="st-hero">' +
            '<div class="st-ring">' +
              '<svg viewBox="0 0 100 100">' +
                '<defs><linearGradient id="sgGpu" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="#ec4899"/><stop offset="100%" stop-color="#fb923c"/></linearGradient></defs>' +
                '<circle cx="50" cy="50" r="42" fill="none" stroke="#e2e8f0" stroke-width="9" stroke-linecap="round" stroke-dasharray="' + ARC_240.toFixed(2) + ' ' + CIRC_42.toFixed(2) + '" transform="rotate(150 50 50)"/>' +
                '<circle id="sGpuArc" cx="50" cy="50" r="42" fill="none" stroke="url(#sgGpu)" stroke-width="9" stroke-linecap="round" stroke-dasharray="0 ' + CIRC_42.toFixed(2) + '" transform="rotate(150 50 50)"/>' +
              '</svg>' +
              '<div class="st-ring-mid"><div class="st-ring-val tnum" id="sGpuPct">—</div><div class="st-ring-lbl">KULLANIM %</div></div>' +
            '</div>' +
            '<div class="st-metrics">' +
              '<div class="st-temp-row gpu">' + iconSpan('therm') + '<div class="st-temp-big tnum" id="sGpuTmp">—</div></div>' +
              '<div class="st-chip-grid">' +
                '<div class="st-chip"><div class="st-chip-k">' + iconSpan('chip') + '<span>SAAT</span></div><div class="st-chip-v tnum" id="sGpuClk">—</div></div>' +
                '<div class="st-chip"><div class="st-chip-k">' + iconSpan('db') + '<span>VRAM</span></div><div class="st-chip-v tnum" id="sGpuVram">—</div></div>' +
                '<div class="st-chip"><div class="st-chip-k">' + iconSpan('bolt') + '<span id="sGpuAuxK">GÜÇ</span></div><div class="st-chip-v tnum" id="sGpuAuxV">—</div></div>' +
                '<div class="st-chip"><div class="st-chip-k">' + iconSpan('fan') + '<span>FAN</span></div><div class="st-chip-v tnum" id="sGpuFan">—</div></div>' +
              '</div>' +
            '</div>' +
          '</div>' +
          '<div class="st-spark"><svg viewBox="0 0 200 34" preserveAspectRatio="none"><path id="sGpuArea" fill="rgba(236,72,153,0.16)"/><path id="sGpuLine" fill="none" stroke="#ec4899" stroke-width="2"/></svg></div>' +
        '</div>' +

        '<div class="st-side">' +
          '<div class="st-card">' +
            '<div class="st-rgb-bar rgb-mem"></div>' +
            '<div class="st-head"><span class="st-title">' + iconSpan('ram') + '<span>BELLEK</span></span><span class="st-model" id="sRamName"></span></div>' +
            '<div class="st-ram-row"><div class="st-ram-big tnum" id="sRamPct">—%</div><div class="st-ram-sub tnum" id="sRamTxt">—</div></div>' +
            '<div class="st-bar"><div class="st-bar-fill" id="sRamBar"></div></div>' +
          '</div>' +
          '<div class="st-card">' +
            '<div class="st-rgb-bar rgb-fan"></div>' +
            '<div class="st-head"><span class="st-title">' + iconSpan('disk') + '<span>DİSK &amp; SOĞUTMA</span></span><span class="st-model" id="sSsdTmp">—</span></div>' +
            '<div class="st-cool-grid" id="sDiskGrid"></div>' +
          '</div>' +
          '<div class="st-card st-dark-card">' +
            '<div class="st-dark-top"><div class="st-clock tnum" id="sClock">--:--</div><div id="sFpsPill" class="st-fps-pill tnum">' + iconSpan('fps') + '<span id="sFpsTxt">— FPS</span></div></div>' +
            '<div class="st-date"><span id="sDate">—</span><span id="sDispLbl"></span></div>' +
            '<div class="st-net-row tnum"><span class="st-net-dl">' + iconSpan('down') + '<span id="sNetDl">—</span></span><span class="st-net-ul">' + iconSpan('up') + '<span id="sNetUl">—</span></span></div>' +
          '</div>' +
        '</div>' +
      '</div>' +
    '</div>'
  );
}

/* ==================== 3: REACTOR CORE SKELETON ==================== */
function rxRingSvg(arcId, gradId, c1, c2, strokeW) {
  return (
    '<svg viewBox="0 0 88 88">' +
      '<defs><linearGradient id="' + gradId + '" x1="0%" y1="100%" x2="100%" y2="0%"><stop offset="0%" stop-color="' + c1 + '"/><stop offset="100%" stop-color="' + c2 + '"/></linearGradient></defs>' +
      '<circle cx="44" cy="44" r="42" fill="none" stroke="rgba(0,229,255,0.22)" stroke-width="1" stroke-dasharray="2 3"/>' +
      '<circle cx="44" cy="44" r="36" fill="none" stroke="rgba(255,255,255,0.10)" stroke-width="' + strokeW + '" stroke-dasharray="' + ARC_36_270.toFixed(2) + ' ' + CIRC_36.toFixed(2) + '" transform="rotate(135 44 44)"/>' +
      '<circle id="' + arcId + '" cx="44" cy="44" r="36" fill="none" stroke="url(#' + gradId + ')" stroke-width="' + strokeW + '" stroke-dasharray="0 ' + CIRC_36.toFixed(2) + '" transform="rotate(135 44 44)"/>' +
      '<circle cx="44" cy="44" r="28" fill="none" stroke="rgba(0,229,255,0.25)" stroke-width="1"/>' +
    '</svg>'
  );
}

function rxMiniCard(idPrefix, title) {
  var bars = '';
  for (var i = 0; i < 8; i++) bars += '<div class="rx-mb" id="' + idPrefix + 'b' + i + '"></div>';
  return (
    '<div class="rx-mchart">' +
      '<div class="rx-mbars">' + bars + '</div>' +
      '<div class="rx-mval tnum"><span>' + title + '</span><b id="' + idPrefix + 'v">—</b></div>' +
    '</div>'
  );
}

function reactorSkeleton() {
  return (
    '<div class="rx-root">' +
      '<div class="rx-top">' +
        '<div class="rx-owner">' +
          '<div class="rx-avatar">' + iconSpan('user') + '</div>' +
          '<div class="rx-owner-txt"><div class="rx-owner-k"><span id="rDot" class="dot-live" style="width:6px;height:6px;"></span>SYSTEMS MONITOR</div><div class="rx-owner-v" id="rOwner">AIDA64</div></div>' +
        '</div>' +
        '<div class="rx-drives" id="rDrives"></div>' +
        '<div class="rx-ssd">' + iconSpan('disk') + '<span class="rx-ssd-val tnum" id="rSsdTmp">—</span></div>' +
        '<div class="rx-nav">' + navButtonsHtml('design') + '</div>' +
      '</div>' +

      '<div class="rx-main">' +
        '<div class="rx-col">' +
          '<div class="rx-mini-row">' + rxMiniCard('rML0', 'CPU') + rxMiniCard('rML1', 'SYS') + rxMiniCard('rML2', 'SSD') + '</div>' +
          '<div class="rx-hw-block">' +
            '<div class="rx-hw-head"><span class="rx-hw-brand">' + iconSpan('chip') + '<span>CPU CORE</span></span><span class="rx-hw-model" id="rCpuModel"></span></div>' +
            '<div class="rx-hw-row">' +
              '<div class="rx-ring-wrap rx-sm-ring">' + rxRingSvg('rCpuFanArc', 'rgCF', '#00e5ff', '#38bdf8', 5) + '<div class="rx-ring-c"><div class="rx-ring-v-sm tnum" id="rCpuFanVal">—</div><div class="rx-ring-k">RPM</div></div></div>' +
              '<div class="rx-hw-mid">' +
                '<div class="rx-clk-big tnum" id="rCpuClk">—</div>' +
                '<div class="rx-stat-line pwr tnum">' + iconSpan('bolt') + '<span id="rCpuPwr">—</span></div>' +
                '<div class="rx-hist"><svg viewBox="0 0 120 24" preserveAspectRatio="none"><path id="rCpuHistArea" fill="rgba(255,46,147,0.22)"/><path id="rCpuHistLine" fill="none" stroke="#ff2e93" stroke-width="1.5"/></svg></div>' +
              '</div>' +
              '<div class="rx-ring-wrap rx-lg-ring">' + rxRingSvg('rCpuTmpArc', 'rgCT', '#00e5ff', '#ff2e93', 7) + '<div class="rx-ring-c"><div class="rx-ring-v-lg tnum" id="rCpuTmpVal">—</div><div class="rx-ring-k">CPU °C</div></div></div>' +
              '<div class="rx-ic-badge">' + iconSpan('therm') + '</div>' +
            '</div>' +
          '</div>' +
          '<div class="rx-sub-row">' +
            '<div class="rx-ram-info">' +
              '<div class="rx-sub-title">RAM STATUS</div>' +
              '<div class="rx-sub-model" id="rRamModel"></div>' +
              '<div class="rx-bar-line"><div class="rx-bar-tr"><div class="rx-bar-fl" id="rRamFreeBar"></div></div><div class="rx-bar-lbl tnum" id="rRamFreeVal">—</div></div>' +
              '<div class="rx-bar-line"><div class="rx-bar-tr"><div class="rx-bar-fl mag" id="rRamUsedBar"></div></div><div class="rx-bar-lbl tnum" id="rRamUsedVal">—</div></div>' +
            '</div>' +
            '<div class="rx-ring-wrap rx-sm-ring">' + rxRingSvg('rRamArc', 'rgRM', '#00e5ff', '#ff2e93', 6) + '<div class="rx-ring-c"><div class="rx-ring-v-sm tnum" id="rRamPct">—</div><div class="rx-ring-k">RAM %</div></div></div>' +
          '</div>' +
        '</div>' +

        '<div class="rx-core-col">' +
          '<div class="rx-reactor">' +
            '<svg viewBox="0 0 200 200">' +
              '<defs>' +
                '<linearGradient id="rgCoreOut" x1="0%" y1="100%" x2="100%" y2="0%"><stop offset="0%" stop-color="#00e5ff"/><stop offset="100%" stop-color="#ff2e93"/></linearGradient>' +
                '<linearGradient id="rgCoreIn" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="#38bdf8"/><stop offset="100%" stop-color="#00e5ff"/></linearGradient>' +
              '</defs>' +
              '<circle cx="100" cy="100" r="94" fill="none" stroke="rgba(0,229,255,0.16)" stroke-width="1.5" stroke-dasharray="4 7"/>' +
              '<circle cx="100" cy="100" r="85" fill="none" stroke="rgba(0,229,255,0.28)" stroke-width="2" stroke-dasharray="28 10 8 10"/>' +
              '<circle cx="100" cy="100" r="72" fill="none" stroke="rgba(255,255,255,0.09)" stroke-width="11" stroke-dasharray="3 2"/>' +
              '<circle id="rCoreOuterArc" cx="100" cy="100" r="72" fill="none" stroke="url(#rgCoreOut)" stroke-width="11" stroke-dasharray="0 ' + CIRC_72.toFixed(2) + '" transform="rotate(-90 100 100)"/>' +
              '<circle cx="100" cy="100" r="54" fill="none" stroke="rgba(0,229,255,0.18)" stroke-width="7"/>' +
              '<circle id="rCoreInnerArc" cx="100" cy="100" r="54" fill="none" stroke="url(#rgCoreIn)" stroke-width="7" stroke-dasharray="0 ' + CIRC_54.toFixed(2) + '" transform="rotate(135 100 100)"/>' +
              '<circle cx="100" cy="100" r="42" fill="rgba(4,16,38,0.86)" stroke="rgba(0,229,255,0.45)" stroke-width="1.5"/>' +
              '<polygon points="100,12 95,22 105,22" fill="#00e5ff"/>' +
              '<polygon points="100,188 95,178 105,178" fill="#00e5ff"/>' +
            '</svg>' +
            '<div class="rx-core-mid">' +
              '<div class="rx-core-val tnum" id="rCoreVal">—</div>' +
              '<div class="rx-core-lbl">CPU %</div>' +
              '<div class="rx-core-sub tnum" id="rCoreSub">GPU —%</div>' +
            '</div>' +
          '</div>' +
          '<div class="rx-net-center">' +
            '<div class="rx-net-row tnum">' +
              '<span class="rx-net-side ul">' + iconSpan('up') + '<span id="rNetUl">—</span></span>' +
              iconSpan('cloud', 'rx-net-cloud') +
              '<span class="rx-net-side dl"><span id="rNetDl">—</span>' + iconSpan('down') + '</span>' +
            '</div>' +
            '<div class="rx-net-wave"><svg viewBox="0 0 180 20" preserveAspectRatio="none"><path id="rNetWaveDl" fill="rgba(0,229,255,0.22)" stroke="#00e5ff" stroke-width="1.3"/><path id="rNetWaveUl" fill="none" stroke="#ff2e93" stroke-width="1.2"/></svg></div>' +
          '</div>' +
        '</div>' +

        '<div class="rx-col">' +
          '<div class="rx-mini-row">' + rxMiniCard('rMR0', 'GPU') + rxMiniCard('rMR1', 'HOT') + rxMiniCard('rMR2', 'PWR') + '</div>' +
          '<div class="rx-hw-block">' +
            '<div class="rx-hw-head"><span class="rx-hw-model" id="rGpuModel" style="margin-left:0;"></span><span class="rx-hw-brand">' + iconSpan('gpu') + '<span>GPU</span></span></div>' +
            '<div class="rx-hw-row">' +
              '<div class="rx-ring-wrap rx-lg-ring">' + rxRingSvg('rGpuUtiArc', 'rgGU', '#00e5ff', '#ff2e93', 7) + '<div class="rx-ring-c"><div class="rx-ring-v-lg tnum" id="rGpuUtiVal">—</div><div class="rx-ring-k">GPU %</div></div></div>' +
              '<div class="rx-hw-mid">' +
                '<div class="rx-stat-line tnum">' + iconSpan('db') + '<span id="rGpuVram">—</span></div>' +
                '<div class="rx-stat-line tnum">' + iconSpan('fan') + '<span id="rGpuFan">—</span></div>' +
                '<div class="rx-clk-big tnum" id="rGpuClk">—</div>' +
                '<div class="rx-hist"><svg viewBox="0 0 120 24" preserveAspectRatio="none"><path id="rGpuHistArea" fill="rgba(0,229,255,0.22)"/><path id="rGpuHistLine" fill="none" stroke="#00e5ff" stroke-width="1.5"/></svg></div>' +
              '</div>' +
              '<div class="rx-ring-wrap rx-sm-ring">' + rxRingSvg('rGpuTmpArc', 'rgGT', '#00e5ff', '#ff2e93', 5) + '<div class="rx-ring-c"><div class="rx-ring-v-sm tnum" id="rGpuTmpVal">—</div><div class="rx-ring-k">°C</div></div></div>' +
            '</div>' +
          '</div>' +
          '<div class="rx-sub-row">' +
            '<div class="rx-ring-wrap rx-sm-ring">' + rxRingSvg('rVramArc', 'rgVR', '#00e5ff', '#ff2e93', 6) + '<div class="rx-ring-c"><div class="rx-ring-v-sm tnum" id="rVramPct">—</div><div class="rx-ring-k">PWR</div></div></div>' +
            '<div class="rx-clock-box">' +
              '<div class="rx-clock tnum" id="rClock">--:--:--</div>' +
              '<div class="rx-date" id="rDate">—</div>' +
              '<div class="rx-info-line fps tnum">' + iconSpan('fps') + '<span>RTSS FPS</span><b id="rFpsVal">—</b></div>' +
              '<div class="rx-info-line tnum">' + iconSpan('power') + '<span>UPTIME</span><b id="rUptime">—</b></div>' +
            '</div>' +
          '</div>' +
        '</div>' +
      '</div>' +
    '</div>'
  );
}

/* ==================== 4: AMBER FORGE SKELETON ==================== */
function fgGaugeSvg(arcId, gradId) {
  return (
    '<svg viewBox="0 0 100 100">' +
      '<defs><linearGradient id="' + gradId + '" x1="0%" y1="100%" x2="100%" y2="0%"><stop offset="0%" stop-color="#ff3d00"/><stop offset="55%" stop-color="#ff8c00"/><stop offset="100%" stop-color="#ffd166"/></linearGradient></defs>' +
      '<circle cx="50" cy="50" r="47" fill="none" stroke="rgba(255,255,255,0.22)" stroke-width="1.4"/>' +
      '<circle cx="50" cy="50" r="42" fill="none" stroke="rgba(255,140,0,0.14)" stroke-width="9" stroke-linecap="round" stroke-dasharray="' + ARC_240.toFixed(2) + ' ' + CIRC_42.toFixed(2) + '" transform="rotate(150 50 50)"/>' +
      '<circle id="' + arcId + '" cx="50" cy="50" r="42" fill="none" stroke="url(#' + gradId + ')" stroke-width="9" stroke-linecap="round" stroke-dasharray="0 ' + CIRC_42.toFixed(2) + '" transform="rotate(150 50 50)"/>' +
      '<circle cx="50" cy="50" r="33" fill="rgba(0,0,0,0.48)" stroke="rgba(255,255,255,0.08)" stroke-width="1"/>' +
    '</svg>'
  );
}

function forgeSkeleton() {
  var fSegs = '';
  for (var i = 0; i < 16; i++) fSegs += '<div class="fg-seg" id="fSeg' + i + '"></div>';

  return (
    '<div class="fg-root">' +
      '<div class="fg-topbar">' +
        '<div class="fg-brand"><span id="fDot" class="dot-live"></span><span>AMBER FORGE</span><span class="sub" id="fBrandSub">AIDA64</span></div>' +
        '<div class="fg-nav">' + navButtonsHtml('design') + '</div>' +
      '</div>' +
      '<div class="fg-grid">' +
        '<div class="fg-row-top">' +
          '<div class="fg-frame"><div class="fg-inner">' +
            '<div class="fg-head"><div class="fg-title"><span>CPU</span><span class="fg-slashes"></span></div><div class="fg-subtag" id="fCpuTag"></div></div>' +
            '<div class="fg-body">' +
              '<div class="fg-gauge">' + fgGaugeSvg('fCpuArc', 'fgGC') + '<div class="fg-gmid"><div class="fg-gval tnum" id="fCpuPct">—%</div><div class="fg-glbl">USAGE</div></div></div>' +
              '<div class="fg-rows">' +
                '<div class="fg-row">' + iconSpan('chip', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fCpuTmp">—</div><div class="fg-lbl">TEMP</div></div></div>' +
                '<div class="fg-row">' + iconSpan('bolt', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fCpuPwr">—</div><div class="fg-lbl">POWER</div></div></div>' +
                '<div class="fg-row">' + iconSpan('pulse', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fCpuClk">—</div><div class="fg-lbl">CLOCK</div></div></div>' +
              '</div>' +
            '</div>' +
            '<div class="fg-spark"><svg viewBox="0 0 200 28" preserveAspectRatio="none"><path id="fCpuArea" fill="rgba(255,140,0,0.24)"/><path id="fCpuLine" fill="none" stroke="#ff9d1c" stroke-width="1.8"/></svg></div>' +
          '</div></div>' +

          '<div class="fg-frame"><div class="fg-inner">' +
            '<div class="fg-head"><div class="fg-title"><span>GPU</span><span class="fg-slashes"></span></div><div class="fg-subtag" id="fGpuTag"></div></div>' +
            '<div class="fg-body">' +
              '<div class="fg-gauge">' + fgGaugeSvg('fGpuArc', 'fgGG') + '<div class="fg-gmid"><div class="fg-gval tnum" id="fGpuPct">—%</div><div class="fg-glbl">USAGE</div></div></div>' +
              '<div class="fg-rows">' +
                '<div class="fg-row">' + iconSpan('therm', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fGpuTmp">—</div><div class="fg-lbl">TEMP</div></div></div>' +
                '<div class="fg-row">' + iconSpan('bolt', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fGpuPwr">—</div><div class="fg-lbl">POWER</div></div></div>' +
                '<div class="fg-row">' + iconSpan('chip', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fGpuClk">—</div><div class="fg-lbl">CLOCK</div></div></div>' +
              '</div>' +
            '</div>' +
            '<div class="fg-spark"><svg viewBox="0 0 200 28" preserveAspectRatio="none"><path id="fGpuArea" fill="rgba(255,140,0,0.24)"/><path id="fGpuLine" fill="none" stroke="#ff9d1c" stroke-width="1.8"/></svg></div>' +
          '</div></div>' +

          '<div class="fg-frame"><div class="fg-inner">' +
            '<div class="fg-head"><div class="fg-title"><span>MEM</span><span class="fg-slashes"></span></div><div class="fg-subtag" id="fRamTag"></div></div>' +
            '<div class="fg-body">' +
              '<div class="fg-gauge">' + fgGaugeSvg('fRamArc', 'fgGM') + '<div class="fg-gmid"><div class="fg-gval tnum" id="fRamPct">—%</div><div class="fg-glbl">USED</div></div></div>' +
              '<div class="fg-rows">' +
                '<div class="fg-row">' + iconSpan('ram', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fRamUsed">—</div><div class="fg-lbl">USED</div></div></div>' +
                '<div class="fg-row">' + iconSpan('db', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fRamFree">—</div><div class="fg-lbl">AVAILABLE</div></div></div>' +
                '<div class="fg-row">' + iconSpan('disk', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fRamTotal">—</div><div class="fg-lbl">TOTAL</div></div></div>' +
              '</div>' +
            '</div>' +
            '<div class="fg-seg-wrap"><div class="fg-segs">' + fSegs + '</div><div class="fg-seg-pct tnum" id="fRamPct2">—%</div></div>' +
          '</div></div>' +
        '</div>' +

        '<div class="fg-row-bot">' +
          '<div class="fg-frame"><div class="fg-inner">' +
            '<div class="fg-head"><div class="fg-title">' + iconSpan('snow') + '<span>COOLING</span></div></div>' +
            '<div class="fg-cool-row">' +
              '<div class="fg-metric-h">' + iconSpan('therm', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fCoolTmp">—</div><div class="fg-lbl">AVG TEMP</div></div></div>' +
              '<div class="fg-metric-h">' + iconSpan('fan', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fCoolFan">—</div><div class="fg-lbl">AVG FAN</div></div></div>' +
              '<div class="fg-metric-h">' + iconSpan('waves', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fCoolAuxVal">—</div><div class="fg-lbl" id="fCoolAuxLbl">SYS / SSD</div></div></div>' +
            '</div>' +
            '<div class="fg-spark"><svg viewBox="0 0 220 26" preserveAspectRatio="none"><path id="fCoolArea" fill="rgba(255,140,0,0.22)"/><path id="fCoolLine" fill="none" stroke="#ff9d1c" stroke-width="1.6"/></svg></div>' +
          '</div></div>' +

          '<div class="fg-frame"><div class="fg-inner">' +
            '<div class="fg-head"><div class="fg-title">' + iconSpan('monitor') + '<span>DISPLAY / FPS</span></div></div>' +
            '<div class="fg-disp-row">' +
              '<div class="fg-metric-h">' + iconSpan('fps', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fFpsVal">—</div><div class="fg-lbl">LIVE FPS</div></div></div>' +
              '<div class="fg-metric-h">' + iconSpan('monitor', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fDispHz">—</div><div class="fg-lbl">REFRESH</div></div></div>' +
              '<div class="fg-metric-h">' + iconSpan('expand', 'fg-ic') + '<div class="fg-txt"><div class="fg-val tnum" id="fDispRes">—</div><div class="fg-lbl">RES</div></div></div>' +
            '</div>' +
            '<div class="fg-deco-bar"></div>' +
          '</div></div>' +

          '<div class="fg-frame"><div class="fg-inner">' +
            '<div class="fg-head"><div class="fg-title">' + iconSpan('globe') + '<span>TIME / NETWORK</span></div></div>' +
            '<div class="fg-timenet">' +
              '<div><div class="fg-clock tnum" id="fClock">--:--:--</div><div class="fg-date" id="fDate">—</div></div>' +
              '<div class="fg-net-col">' +
                '<div class="fg-net-item ul tnum">' + iconSpan('up') + '<span id="fNetUl">—</span></div>' +
                '<div class="fg-net-item dl tnum">' + iconSpan('down') + '<span id="fNetDl">—</span></div>' +
              '</div>' +
            '</div>' +
            '<div class="fg-spark"><svg viewBox="0 0 200 26" preserveAspectRatio="none"><path id="fNetArea" fill="rgba(255,140,0,0.24)"/><path id="fNetLine" fill="none" stroke="#ff9d1c" stroke-width="1.6"/></svg></div>' +
          '</div></div>' +
        '</div>' +
      '</div>' +
    '</div>'
  );
}

function allSensorsSkeleton() {
  return (
    '<div class="all-wrap">' +
      '<div class="all-bar">' +
        '<input id="allSearch" class="all-search" type="text" placeholder="Sensör ara (cpu, gpu, fps, temp, fan, nic, drv)...">' +
        '<div style="display:flex; margin-left:6px;">' + navButtonsHtml('all') + '</div>' +
      '</div>' +
      '<div class="all-scroll"><table class="all-tbl">' +
        '<thead><tr><th>Kat.</th><th>ID</th><th>Etiket</th><th style="text-align:right;">Değer</th></tr></thead>' +
        '<tbody id="allRows"></tbody>' +
      '</table></div>' +
    '</div>'
  );
}

function applyBodyClass() {
  var d = state.config.design;
  if (d !== 'studio' && d !== 'reactor' && d !== 'forge') d = 'hud';
  var cls = 'design-' + d;
  if (d === 'hud' && state.config.hudAccent === 'amber') cls += ' hud-amber';
  document.body.className = cls;
  var sc = parseFloat(state.config.uiScale);
  if (isNaN(sc) || sc < 0.85 || sc > 1.50) sc = 1.0;
  document.documentElement.style.setProperty('--s', String(sc));
}

function ensureSkeleton() {
  var mode = state.config.view === 'all' ? 'all' : state.config.design;
  if (state.builtMode === mode) return;
  applyBodyClass();
  var stage = document.getElementById('stage');
  if (mode === 'all') {
    stage.innerHTML = allSensorsSkeleton();
    var inp = document.getElementById('allSearch');
    if (inp) {
      inp.value = state.searchQuery;
      inp.oninput = function() { state.searchQuery = inp.value; renderAllRows(); };
    }
  } else if (mode === 'studio') {
    stage.innerHTML = studioSkeleton();
  } else if (mode === 'reactor') {
    stage.innerHTML = reactorSkeleton();
  } else if (mode === 'forge') {
    stage.innerHTML = forgeSkeleton();
  } else {
    stage.innerHTML = hudSkeleton();
  }
  state.builtMode = mode;
}

function renderAllRows() {
  var tbody = document.getElementById('allRows');
  if (!tbody) return;
  while (tbody.firstChild) tbody.removeChild(tbody.firstChild);
  var q = (state.searchQuery || '').toLowerCase();
  for (var i = 0; i < state.sensors.length; i++) {
    var s = state.sensors[i];
    if (q) {
      var hay = (s.category + ' ' + s.id + ' ' + s.label).toLowerCase();
      if (hay.indexOf(q) === -1) continue;
    }
    var tr = document.createElement('tr');
    var c1 = document.createElement('td'); c1.textContent = s.category;
    var c2 = document.createElement('td'); c2.textContent = s.id;
    var c3 = document.createElement('td'); c3.textContent = s.label;
    var c4 = document.createElement('td'); c4.className = 'v tnum'; c4.textContent = s.value;
    tr.appendChild(c1); tr.appendChild(c2); tr.appendChild(c3); tr.appendChild(c4);
    tbody.appendChild(tr);
  }
}

/* ==================== RENDERERS ==================== */
function renderHud(r, clk) {
  var hw = state.config.hwLabels || {};
  var dot = document.getElementById('hDot');
  if (dot) dot.className = 'dot-live ' + (state.ok ? 'ok' : 'bad');
  setText('hBrandSub', state.timestamp);
  setText('hCpuName', hw.cpu || 'CPU');
  setText('hGpuName', hw.gpu || 'GPU');
  setText('hRamName', hw.ram || 'RAM');
  setText('hDispLbl', hw.display || '');

  for (var b = 0; b < 12; b++) {
    var barEl = document.getElementById('hEq' + b);
    if (!barEl) continue;
    var tv = b < r.threads.length ? r.threads[b] : numOf(r.cpuUti);
    var p = isNaN(tv) ? 8 : Math.max(8, Math.min(100, tv));
    barEl.style.height = p + '%';
    barEl.style.background = p >= 85 ? '#ff3b5c' : (p >= 60 ? '#ff9d1c' : 'var(--hud-c1)');
  }

  var cpuU = numOf(r.cpuUti);
  setText('hCpuPct', isNaN(cpuU) ? '—' : Math.round(cpuU));
  setArc240('hCpuArc', cpuU);
  setText('hCpuTmp', fmtTemp(r.cpuTemp));
  setText('hCpuClk', fmtClk(r.cpuClk));
  setText('hCpuPwr', fmtPwr(r.cpuPwr));
  setText('hCpuFan', fmtFan(r.cpuFan));
  var cpuL = document.getElementById('hCpuLine'), cpuA = document.getElementById('hCpuArea');
  if (cpuL) cpuL.setAttribute('d', buildSparkPath(state.hist.cpu, 200, 32, 100, false));
  if (cpuA) cpuA.setAttribute('d', buildSparkPath(state.hist.cpu, 200, 32, 100, true));

  var gpuU = numOf(r.gpuUti);
  setText('hGpuPct', isNaN(gpuU) ? '—' : Math.round(gpuU));
  setArc240('hGpuArc', gpuU);
  setText('hGpuTmp', fmtTemp(r.gpuTemp));
  if (r.gpuHot) { setText('hGpuAuxK', 'HOTSPOT'); setText('hGpuAuxV', fmtTemp(r.gpuHot)); }
  else if (r.gpuPwr) { setText('hGpuAuxK', 'GÜÇ'); setText('hGpuAuxV', fmtPwr(r.gpuPwr)); }
  else { setText('hGpuAuxK', 'FAN'); setText('hGpuAuxV', fmtFan(r.gpuFan)); }
  setText('hGpuClk', fmtClk(r.gpuClk));
  setText('hGpuVram', fmtMemGB(r.vramUsed));
  var gpuL = document.getElementById('hGpuLine'), gpuA = document.getElementById('hGpuArea');
  if (gpuL) gpuL.setAttribute('d', buildSparkPath(state.hist.gpu, 200, 32, 100, false));
  if (gpuA) gpuA.setAttribute('d', buildSparkPath(state.hist.gpu, 200, 32, 100, true));

  var ramU = numOf(r.ramUti);
  setArc270('hRamArc', ramU);
  setText('hRamPct', 'RAM ' + (isNaN(ramU) ? '—' : Math.round(ramU)) + '%');
  var fps = getFpsInfo(r.fps);
  var hFpsEl = document.getElementById('hFpsVal');
  if (hFpsEl) {
    hFpsEl.textContent = fps.num;
    hFpsEl.className = 'core-fps-val tnum' + (fps.active ? '' : ' idle');
  }
  setText('hClock', clk.hms);
  setText('hDate', clk.dateStr);
  setText('hRamUsed', fmtMemGB(r.ramUsed));
  setText('hRamFree', fmtMemGB(r.ramFree));
  var lit = isNaN(ramU) ? 0 : Math.round((Math.max(0, Math.min(100, ramU)) / 100) * 16);
  for (var si = 0; si < 16; si++) {
    var seg = document.getElementById('hSeg' + si);
    if (seg) seg.className = 'seg-cell' + (si < lit ? ' on' : '');
  }

  setText('hCool1', r.moboTemp ? ('SYS ' + fmtTemp(r.moboTemp)) : (r.ssdTemps[0] ? ('SSD ' + fmtTemp(r.ssdTemps[0])) : 'SYS —'));
  setText('hCool2', r.fans[0] ? fmtFan(r.fans[0]) : (r.gpuPwr ? ('GPU ' + fmtPwr(r.gpuPwr)) : '—'));
  setText('hUpLbl', r.uptime ? ('UP ' + r.uptime.value) : '');

  setText('hNetDl', fmtRate(r.netDl));
  setText('hNetUl', fmtRate(r.netUl));
  var netMax = 100;
  for (var ni = 0; ni < state.hist.dl.length; ni++) {
    if (state.hist.dl[ni] > netMax) netMax = state.hist.dl[ni];
    if (state.hist.ul[ni] > netMax) netMax = state.hist.ul[ni];
  }
  var dlL = document.getElementById('hDlLine'), dlA = document.getElementById('hDlArea'), ulL = document.getElementById('hUlLine');
  if (dlL) dlL.setAttribute('d', buildSparkPath(state.hist.dl, 180, 38, netMax, false));
  if (dlA) dlA.setAttribute('d', buildSparkPath(state.hist.dl, 180, 38, netMax, true));
  if (ulL) ulL.setAttribute('d', buildSparkPath(state.hist.ul, 180, 38, netMax, false));

  var dp = document.getElementById('hDiskPills');
  if (dp) {
    while (dp.firstChild) dp.removeChild(dp.firstChild);
    var shown = r.drives.slice(0, 2);
    if (shown.length === 0) {
      var none = document.createElement('span');
      none.style.fontSize = '10px'; none.style.color = 'var(--hud-muted)';
      none.textContent = r.ssdTemps[0] ? ('SSD: ' + fmtTemp(r.ssdTemps[0])) : 'Disk verisi yok';
      dp.appendChild(none);
    } else {
      for (var di = 0; di < shown.length; di++) {
        var drv = shown[di], pct = 0;
        if (!isNaN(drv.used) && !isNaN(drv.free) && (drv.used + drv.free) > 0) pct = (drv.used / (drv.used + drv.free)) * 100;
        else if (!isNaN(drv.uti)) pct = drv.uti;
        var box = document.createElement('div'); box.className = 'dpill';
        var txt = document.createElement('div'); txt.className = 'dpill-txt tnum';
        var s1 = document.createElement('span'); s1.textContent = drv.letter + ':';
        var s2 = document.createElement('span'); s2.textContent = !isNaN(drv.free) ? (Math.round(drv.free) + 'G boş') : (Math.round(pct) + '%');
        txt.appendChild(s1); txt.appendChild(s2);
        var trk = document.createElement('div'); trk.className = 'dpill-track';
        var fl = document.createElement('div'); fl.className = 'dpill-fill'; fl.style.width = Math.max(0, Math.min(100, pct)).toFixed(0) + '%';
        trk.appendChild(fl); box.appendChild(txt); box.appendChild(trk); dp.appendChild(box);
      }
    }
  }
}

function renderStudio(r, clk) {
  var hw = state.config.hwLabels || {};
  var dot = document.getElementById('sDot');
  if (dot) dot.className = 'dot-live ' + (state.ok ? 'ok' : 'bad');
  setText('sBadgeCpu', hw.cpu || 'CPU');
  setText('sBadgeGpu', hw.gpu || 'GPU');
  setText('sCpuName', hw.cpu || 'CPU');
  setText('sGpuName', hw.gpu || 'GPU');
  setText('sRamName', hw.ram || 'RAM');
  setText('sDispLbl', hw.displayHz || '170 Hz');

  var cpuU = numOf(r.cpuUti);
  setArc240('sCpuArc', cpuU);
  setText('sCpuPct', isNaN(cpuU) ? '—' : Math.round(cpuU));
  setText('sCpuTmp', fmtTemp(r.cpuTemp));
  setText('sCpuClk', fmtClk(r.cpuClk));
  setText('sCpuPwr', fmtPwr(r.cpuPwr));
  setText('sCpuFan', fmtFan(r.cpuFan));
  setText('sMoboTmp', r.moboTemp ? fmtTemp(r.moboTemp) : (r.uptime ? r.uptime.value : '—'));
  var sCpuL = document.getElementById('sCpuLine'), sCpuA = document.getElementById('sCpuArea');
  if (sCpuL) sCpuL.setAttribute('d', buildSparkPath(state.hist.cpu, 200, 34, 100, false));
  if (sCpuA) sCpuA.setAttribute('d', buildSparkPath(state.hist.cpu, 200, 34, 100, true));

  var gpuU = numOf(r.gpuUti);
  setArc240('sGpuArc', gpuU);
  setText('sGpuPct', isNaN(gpuU) ? '—' : Math.round(gpuU));
  setText('sGpuTmp', fmtTemp(r.gpuTemp));
  setText('sGpuClk', fmtClk(r.gpuClk));
  setText('sGpuVram', fmtMemGB(r.vramUsed));
  if (r.gpuPwr) { setText('sGpuAuxK', 'GÜÇ'); setText('sGpuAuxV', fmtPwr(r.gpuPwr)); }
  else { setText('sGpuAuxK', 'HOTSPOT'); setText('sGpuAuxV', fmtTemp(r.gpuHot)); }
  setText('sGpuFan', fmtFan(r.gpuFan));
  var sGpuL = document.getElementById('sGpuLine'), sGpuA = document.getElementById('sGpuArea');
  if (sGpuL) sGpuL.setAttribute('d', buildSparkPath(state.hist.gpu, 200, 34, 100, false));
  if (sGpuA) sGpuA.setAttribute('d', buildSparkPath(state.hist.gpu, 200, 34, 100, true));

  var ramU = numOf(r.ramUti);
  setText('sRamPct', (isNaN(ramU) ? '—' : Math.round(ramU)) + '%');
  setText('sRamTxt', fmtMemGB(r.ramUsed) + ' / ' + fmtMemGB(r.ramFree) + ' boş');
  var rb = document.getElementById('sRamBar');
  if (rb) rb.style.width = Math.max(0, Math.min(100, isNaN(ramU) ? 0 : ramU)).toFixed(0) + '%';

  setText('sSsdTmp', r.ssdTemps[0] ? ('SSD ' + fmtTemp(r.ssdTemps[0])) : 'Aktif');
  var dg = document.getElementById('sDiskGrid');
  if (dg) {
    while (dg.firstChild) dg.removeChild(dg.firstChild);
    var items = [];
    for (var i = 0; i < r.drives.length && items.length < 2; i++) {
      var dr = r.drives[i];
      items.push(['disk', dr.letter + ':', !isNaN(dr.free) ? (Math.round(dr.free) + ' GB') : (Math.round(dr.uti) + '%')]);
    }
    for (var f = 0; f < r.fans.length && items.length < 4; f++) {
      items.push(['fan', 'FAN ' + (f + 1), Math.round(numOf(r.fans[f])) + '']);
    }
    if (items.length === 0) items.push(['chip', 'Sensör', String(state.sensors.length)]);
    for (var m = 0; m < items.length; m++) {
      var el = document.createElement('div'); el.className = 'st-cool-item tnum';
      var sp = document.createElement('span'); sp.innerHTML = iconSpan(items[m][0]) + items[m][1];
      var bv = document.createElement('b'); bv.textContent = items[m][2];
      el.appendChild(sp); el.appendChild(bv); dg.appendChild(el);
    }
  }

  var fps = getFpsInfo(r.fps);
  var pill = document.getElementById('sFpsPill');
  if (pill) pill.className = 'st-fps-pill tnum' + (fps.active ? ' active' : '');
  setText('sFpsTxt', fps.text);
  setText('sClock', clk.hm);
  setText('sDate', clk.dateStr);
  setText('sNetDl', fmtRate(r.netDl));
  setText('sNetUl', fmtRate(r.netUl));
}

function updateRxMini(prefix, valText, arr, maxVal) {
  setText(prefix + 'v', valText);
  var slice = arr.slice(-8);
  var m = maxVal > 0 ? maxVal : 100;
  for (var i = 0; i < 8; i++) {
    var b = document.getElementById(prefix + 'b' + i);
    if (!b) continue;
    var v = i < slice.length ? slice[i] : 0;
    var pct = Math.max(12, Math.min(100, (v / m) * 100));
    b.style.height = pct.toFixed(0) + '%';
    b.className = 'rx-mb' + (pct >= 75 ? ' hi' : '');
  }
}

function renderReactor(r, clk) {
  var hw = state.config.hwLabels || {};
  var dot = document.getElementById('rDot');
  if (dot) dot.className = 'dot-live ' + (state.ok ? 'ok' : 'bad');
  setText('rOwner', hw.owner || 'SYSTEMS MONITOR');
  setText('rCpuModel', hw.cpu || 'CPU');
  setText('rGpuModel', hw.gpu || 'GPU');
  setText('rRamModel', hw.ram || 'RAM');
  setText('rSsdTmp', r.ssdTemps[0] ? fmtTemp(r.ssdTemps[0]) : (r.moboTemp ? fmtTemp(r.moboTemp) : '—'));

  var rDrv = document.getElementById('rDrives');
  if (rDrv) {
    while (rDrv.firstChild) rDrv.removeChild(rDrv.firstChild);
    var drvs = r.drives.slice(0, 4);
    if (drvs.length === 0) {
      var sp = document.createElement('span');
      sp.style.fontSize = '9px'; sp.style.color = 'var(--rx-muted)';
      sp.textContent = 'AIDA64 LIVE  •  ' + state.sensors.length + ' SENSÖR';
      rDrv.appendChild(sp);
    } else {
      for (var di = 0; di < drvs.length; di++) {
        var d = drvs[di], pct = 0;
        if (!isNaN(d.used) && !isNaN(d.free) && (d.used + d.free) > 0) pct = (d.used / (d.used + d.free)) * 100;
        else if (!isNaN(d.uti)) pct = d.uti;
        var card = document.createElement('div'); card.className = 'rx-drv' + (pct >= 75 ? ' hot' : '');
        var pEl = document.createElement('div'); pEl.className = 'rx-drv-pct tnum'; pEl.textContent = Math.round(pct) + '%';
        var mEl = document.createElement('div'); mEl.className = 'rx-drv-meta tnum';
        var bEl = document.createElement('b'); bEl.textContent = d.letter + ':';
        var fEl = document.createElement('span'); fEl.textContent = !isNaN(d.free) ? (Math.round(d.free) + 'G') : 'OK';
        mEl.appendChild(bEl); mEl.appendChild(fEl);
        card.appendChild(pEl); card.appendChild(mEl); rDrv.appendChild(card);
      }
    }
  }

  updateRxMini('rML0', fmtTemp(r.cpuTemp), state.hist.cpu, 100);
  updateRxMini('rML1', fmtTemp(r.moboTemp), state.hist.cool, 90);
  updateRxMini('rML2', r.ssdTemps[0] ? fmtTemp(r.ssdTemps[0]) : '—', state.hist.cpu, 100);
  updateRxMini('rMR0', fmtTemp(r.gpuTemp), state.hist.gpu, 100);
  updateRxMini('rMR1', r.gpuHot ? fmtTemp(r.gpuHot) : fmtFan(r.gpuFan), state.hist.gpu, 100);
  updateRxMini('rMR2', fmtPwr(r.gpuPwr || r.cpuPwr), state.hist.gpu, 100);

  var cFan = numOf(r.cpuFan);
  setArc36('rCpuFanArc', isNaN(cFan) ? 0 : (cFan / 2500) * 100);
  setText('rCpuFanVal', isNaN(cFan) ? '—' : Math.round(cFan));
  setText('rCpuClk', fmtClkMHz(r.cpuClk));
  setText('rCpuPwr', fmtPwr(r.cpuPwr));
  var cTmp = numOf(r.cpuTemp);
  setArc36('rCpuTmpArc', cTmp);
  setText('rCpuTmpVal', isNaN(cTmp) ? '—' : Math.round(cTmp));
  var rCL = document.getElementById('rCpuHistLine'), rCA = document.getElementById('rCpuHistArea');
  if (rCL) rCL.setAttribute('d', buildSparkPath(state.hist.cpu, 120, 24, 100, false));
  if (rCA) rCA.setAttribute('d', buildSparkPath(state.hist.cpu, 120, 24, 100, true));

  var ramU = numOf(r.ramUti), usedN = numOf(r.ramUsed), freeN = numOf(r.ramFree);
  var totN = (!isNaN(usedN) && !isNaN(freeN) && (usedN + freeN) > 0) ? (usedN + freeN) : 0;
  setArc36('rRamArc', ramU);
  setText('rRamPct', isNaN(ramU) ? '—' : Math.round(ramU));
  setText('rRamFreeVal', fmtMemMB(r.ramFree));
  setText('rRamUsedVal', fmtMemMB(r.ramUsed));
  var fb = document.getElementById('rRamFreeBar'), ub = document.getElementById('rRamUsedBar');
  if (fb) fb.style.width = (totN ? ((freeN / totN) * 100) : (isNaN(ramU) ? 0 : 100 - ramU)).toFixed(0) + '%';
  if (ub) ub.style.width = (totN ? ((usedN / totN) * 100) : (isNaN(ramU) ? 0 : ramU)).toFixed(0) + '%';

  var cpuU = numOf(r.cpuUti), gpuU = numOf(r.gpuUti);
  setArc('rCoreOuterArc', cpuU, CIRC_72, CIRC_72);
  setArc('rCoreInnerArc', gpuU, CIRC_54 * 0.75, CIRC_54);
  setText('rCoreVal', isNaN(cpuU) ? '—' : Math.round(cpuU));
  setText('rCoreSub', 'GPU ' + (isNaN(gpuU) ? '—' : Math.round(gpuU)) + '%');

  setText('rNetUl', 'UL: ' + fmtRate(r.netUl));
  setText('rNetDl', 'DL: ' + fmtRate(r.netDl));
  var netMax = 100;
  for (var ni = 0; ni < state.hist.dl.length; ni++) {
    if (state.hist.dl[ni] > netMax) netMax = state.hist.dl[ni];
    if (state.hist.ul[ni] > netMax) netMax = state.hist.ul[ni];
  }
  var rND = document.getElementById('rNetWaveDl'), rNU = document.getElementById('rNetWaveUl');
  if (rND) rND.setAttribute('d', buildSparkPath(state.hist.dl, 180, 20, netMax, true));
  if (rNU) rNU.setAttribute('d', buildSparkPath(state.hist.ul, 180, 20, netMax, false));

  setArc36('rGpuUtiArc', gpuU);
  setText('rGpuUtiVal', isNaN(gpuU) ? '—' : Math.round(gpuU));
  setText('rGpuVram', fmtMemMB(r.vramUsed));
  setText('rGpuFan', fmtFan(r.gpuFan));
  setText('rGpuClk', fmtClkMHz(r.gpuClk));
  var gTmp = numOf(r.gpuTemp);
  setArc36('rGpuTmpArc', gTmp);
  setText('rGpuTmpVal', isNaN(gTmp) ? '—' : Math.round(gTmp));
  var rGL = document.getElementById('rGpuHistLine'), rGA = document.getElementById('rGpuHistArea');
  if (rGL) rGL.setAttribute('d', buildSparkPath(state.hist.gpu, 120, 24, 100, false));
  if (rGA) rGA.setAttribute('d', buildSparkPath(state.hist.gpu, 120, 24, 100, true));

  var gPwr = numOf(r.gpuPwr);
  setArc36('rVramArc', isNaN(gPwr) ? numOf(r.vramUti) : (gPwr / 200) * 100);
  setText('rVramPct', !isNaN(gPwr) ? (Math.round(gPwr) + 'W') : (isNaN(numOf(r.vramUti)) ? '—' : Math.round(numOf(r.vramUti)) + '%'));
  setText('rClock', clk.hms);
  setText('rDate', clk.shortDate);
  var fps = getFpsInfo(r.fps);
  setText('rFpsVal', fps.active ? fps.text : 'IDLE');
  setText('rUptime', r.uptime ? r.uptime.value : state.timestamp);
}

function renderForge(r, clk) {
  var hw = state.config.hwLabels || {};
  var dot = document.getElementById('fDot');
  if (dot) dot.className = 'dot-live ' + (state.ok ? 'ok' : 'bad');
  setText('fBrandSub', state.timestamp);
  setText('fCpuTag', hw.cpu || '');
  setText('fGpuTag', hw.gpu || '');
  setText('fRamTag', hw.ram || '');

  var cpuU = numOf(r.cpuUti);
  setArc240('fCpuArc', cpuU);
  setText('fCpuPct', (isNaN(cpuU) ? '—' : Math.round(cpuU)) + '%');
  setText('fCpuTmp', fmtTemp(r.cpuTemp));
  setText('fCpuPwr', fmtPwr(r.cpuPwr));
  setText('fCpuClk', fmtClk(r.cpuClk));
  var fCL = document.getElementById('fCpuLine'), fCA = document.getElementById('fCpuArea');
  if (fCL) fCL.setAttribute('d', buildSparkPath(state.hist.cpu, 200, 28, 100, false));
  if (fCA) fCA.setAttribute('d', buildSparkPath(state.hist.cpu, 200, 28, 100, true));

  var gpuU = numOf(r.gpuUti);
  setArc240('fGpuArc', gpuU);
  setText('fGpuPct', (isNaN(gpuU) ? '—' : Math.round(gpuU)) + '%');
  setText('fGpuTmp', fmtTemp(r.gpuTemp));
  setText('fGpuPwr', fmtPwr(r.gpuPwr));
  setText('fGpuClk', fmtClkMHz(r.gpuClk));
  var fGL = document.getElementById('fGpuLine'), fGA = document.getElementById('fGpuArea');
  if (fGL) fGL.setAttribute('d', buildSparkPath(state.hist.gpu, 200, 28, 100, false));
  if (fGA) fGA.setAttribute('d', buildSparkPath(state.hist.gpu, 200, 28, 100, true));

  var ramU = numOf(r.ramUti), usedN = numOf(r.ramUsed), freeN = numOf(r.ramFree);
  setArc240('fRamArc', ramU);
  var rPctTxt = (isNaN(ramU) ? '—' : Math.round(ramU)) + '%';
  setText('fRamPct', rPctTxt);
  setText('fRamPct2', rPctTxt);
  setText('fRamUsed', fmtMemGB(r.ramUsed));
  setText('fRamFree', fmtMemGB(r.ramFree));
  if (!isNaN(usedN) && !isNaN(freeN) && (usedN + freeN) > 0) {
    var tot = usedN + freeN;
    setText('fRamTotal', (tot >= 500 ? (tot / 1024).toFixed(1) : tot.toFixed(1)) + ' GB');
  } else {
    setText('fRamTotal', hw.ram || '—');
  }
  var lit = isNaN(ramU) ? 0 : Math.round((Math.max(0, Math.min(100, ramU)) / 100) * 16);
  for (var si = 0; si < 16; si++) {
    var seg = document.getElementById('fSeg' + si);
    if (seg) seg.className = 'fg-seg' + (si < lit ? ' on' : '');
  }

  var temps = [numOf(r.cpuTemp), numOf(r.gpuTemp)].filter(function(x) { return !isNaN(x); });
  var avgT = temps.length ? (temps.reduce(function(a, b) { return a + b; }, 0) / temps.length) : NaN;
  setText('fCoolTmp', isNaN(avgT) ? '—' : Math.round(avgT) + ' °C');
  var fanVals = r.fans.map(function(f) { return numOf(f); }).filter(function(x) { return !isNaN(x) && x > 0; });
  var avgFan = fanVals.length ? (fanVals.reduce(function(a, b) { return a + b; }, 0) / fanVals.length) : numOf(r.cpuFan);
  setText('fCoolFan', isNaN(avgFan) ? '—' : Math.round(avgFan) + ' RPM');
  if (r.pumpOrFlow) {
    setText('fCoolAuxVal', r.pumpOrFlow.value + (r.pumpOrFlow.category === 'flow' ? ' L/h' : ' RPM'));
    setText('fCoolAuxLbl', r.pumpOrFlow.category === 'flow' ? 'FLOW' : 'AIO PUMP');
  } else if (r.ssdTemps[0]) {
    setText('fCoolAuxVal', fmtTemp(r.ssdTemps[0]));
    setText('fCoolAuxLbl', 'SSD TEMP');
  } else if (r.moboTemp) {
    setText('fCoolAuxVal', fmtTemp(r.moboTemp));
    setText('fCoolAuxLbl', 'SYS TEMP');
  } else {
    setText('fCoolAuxVal', '—');
    setText('fCoolAuxLbl', 'AUX');
  }
  var fCoL = document.getElementById('fCoolLine'), fCoA = document.getElementById('fCoolArea');
  if (fCoL) fCoL.setAttribute('d', buildSparkPath(state.hist.cool, 220, 26, 95, false));
  if (fCoA) fCoA.setAttribute('d', buildSparkPath(state.hist.cool, 220, 26, 95, true));

  var fps = getFpsInfo(r.fps);
  var fFpsEl = document.getElementById('fFpsVal');
  if (fFpsEl) {
    fFpsEl.textContent = fps.active ? fps.num : '—';
    fFpsEl.className = 'fg-val tnum' + (fps.active ? ' fps-live' : '');
  }
  setText('fDispHz', hw.displayHz || '170 Hz');
  setText('fDispRes', hw.displayRes || '1920×1080');

  setText('fClock', clk.hms);
  setText('fDate', clk.dateStr);
  setText('fNetUl', fmtRate(r.netUl));
  setText('fNetDl', fmtRate(r.netDl));
  var netSum = [], nMax = 100;
  for (var ni = 0; ni < state.hist.dl.length; ni++) {
    var totR = (state.hist.dl[ni] || 0) + (state.hist.ul[ni] || 0);
    netSum.push(totR);
    if (totR > nMax) nMax = totR;
  }
  var fNL = document.getElementById('fNetLine'), fNA = document.getElementById('fNetArea');
  if (fNL) fNL.setAttribute('d', buildSparkPath(netSum, 200, 26, nMax, false));
  if (fNA) fNA.setAttribute('d', buildSparkPath(netSum, 200, 26, nMax, true));
}

function render() {
  ensureSkeleton();
  applyBodyClass();

  var eb = document.getElementById('errorBanner');
  if (!state.ok && state.error) {
    eb.style.display = 'block';
    eb.textContent = state.error;
  } else {
    eb.style.display = 'none';
  }

  if (state.config.view === 'all') {
    renderAllRows();
    return;
  }

  var r = resolveAll();
  var clk = getNowClock();
  if (state.ok) {
    pushHist(state.hist.cpu, numOf(r.cpuUti));
    pushHist(state.hist.gpu, numOf(r.gpuUti));
    pushHist(state.hist.dl, numOf(r.netDl));
    pushHist(state.hist.ul, numOf(r.netUl));
    var cT = numOf(r.cpuTemp), gT = numOf(r.gpuTemp);
    var avgT = (!isNaN(cT) && !isNaN(gT)) ? (cT + gT) / 2 : (!isNaN(cT) ? cT : gT);
    pushHist(state.hist.cool, avgT);
  }

  if (state.config.design === 'studio') renderStudio(r, clk);
  else if (state.config.design === 'reactor') renderReactor(r, clk);
  else if (state.config.design === 'forge') renderForge(r, clk);
  else renderHud(r, clk);
}

function postConfig() {
  fetch('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(state.config)
  })
    .then(function(r) { return r.json(); })
    .then(function(res) {
      if (res && typeof res.configRev === 'number') state.configRev = res.configRev;
    })
    .catch(function() {});
}

function syncRemoteConfig() {
  if (state.modalOpen || state.urlLocked) return;
  fetch('/api/config', { cache: 'no-store' })
    .then(function(r) { return r.json(); })
    .then(function(cfg) {
      if (!cfg || typeof cfg !== 'object') return;
      var oldIv = state.config.intervalMs;
      state.config = cfg;
      state.builtMode = null;
      if (oldIv !== cfg.intervalMs) restartTimer();
      render();
    })
    .catch(function() {});
}

function switchDesign(d) {
  state.urlLocked = false;
  state.config.design = d;
  state.config.view = 'design';
  state.builtMode = null;
  render();
  postConfig();
}

function switchView(v) {
  state.config.view = v;
  state.builtMode = null;
  render();
  postConfig();
}

function toggleFullscreen() {
  var d = document, el = d.documentElement;
  if (!d.fullscreenElement && !d.webkitFullscreenElement) {
    if (el.requestFullscreen) el.requestFullscreen();
    else if (el.webkitRequestFullscreen) el.webkitRequestFullscreen();
  } else {
    if (d.exitFullscreen) d.exitFullscreen();
    else if (d.webkitExitFullscreen) d.webkitExitFullscreen();
  }
}

function openSettings() {
  state.modalOpen = true;
  document.getElementById('cfgDesign').value = state.config.design;
  document.getElementById('cfgAccent').value = state.config.hudAccent;
  document.getElementById('cfgInterval').value = String(state.config.intervalMs || 1500);
  document.getElementById('cfgScale').value = String(Number(state.config.uiScale || 1));
  document.getElementById('cfgWakeUrl').value = state.config.wakeUrl || '';
  var hw = state.config.hwLabels || {};
  document.getElementById('hwCpu').value = hw.cpu || '';
  document.getElementById('hwGpu').value = hw.gpu || '';
  document.getElementById('hwRam').value = hw.ram || '';
  document.getElementById('hwDisp').value = hw.display || '';
  document.getElementById('hwDispHz').value = hw.displayHz || '170 Hz';
  document.getElementById('hwDispRes').value = hw.displayRes || '1920×1080';
  document.getElementById('hwOwner').value = hw.owner || 'SYSTEMS MONITOR';

  var og = document.getElementById('overrideGrid');
  while (og.firstChild) og.removeChild(og.firstChild);
  var ov = state.config.overrides || {};
  for (var i = 0; i < ROLE_LABELS.length; i++) {
    var role = ROLE_LABELS[i][0], title = ROLE_LABELS[i][1];
    var wrap = document.createElement('div'); wrap.className = 'mf';
    var lbl = document.createElement('label'); lbl.textContent = title;
    var sel = document.createElement('select'); sel.id = 'ov_' + role;
    var defOpt = document.createElement('option'); defOpt.value = ''; defOpt.textContent = '(Otomatik)';
    sel.appendChild(defOpt);
    for (var j = 0; j < state.sensors.length; j++) {
      var s = state.sensors[j];
      var o = document.createElement('option');
      o.value = s.id;
      o.textContent = '[' + s.category + '] ' + s.label + ' (' + s.id + ')';
      if (ov[role] === s.id) o.selected = true;
      sel.appendChild(o);
    }
    wrap.appendChild(lbl); wrap.appendChild(sel); og.appendChild(wrap);
  }
  document.getElementById('settingsModal').className = 'modal-bg open';
}

function closeSettings() {
  state.modalOpen = false;
  document.getElementById('settingsModal').className = 'modal-bg';
}

function testWakeUrl() {
  var u = (document.getElementById('cfgWakeUrl').value || '').trim();
  if (!u) return;
  fetch('/api/wake', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ wakeUrl: u })
  }).catch(function() {});
}

function resetOverrides() {
  state.config.overrides = {};
  closeSettings();
  render();
  postConfig();
}

function saveSettings() {
  state.urlLocked = false;
  state.config.design = document.getElementById('cfgDesign').value;
  state.config.hudAccent = document.getElementById('cfgAccent').value;
  state.config.intervalMs = parseInt(document.getElementById('cfgInterval').value, 10) || 1500;
  state.config.uiScale = parseFloat(document.getElementById('cfgScale').value) || 1;
  state.config.wakeUrl = (document.getElementById('cfgWakeUrl').value || '').trim();
  state.config.hwLabels = {
    cpu: document.getElementById('hwCpu').value,
    gpu: document.getElementById('hwGpu').value,
    ram: document.getElementById('hwRam').value,
    display: document.getElementById('hwDisp').value,
    displayHz: document.getElementById('hwDispHz').value,
    displayRes: document.getElementById('hwDispRes').value,
    owner: document.getElementById('hwOwner').value
  };
  var newOv = {};
  for (var i = 0; i < ROLE_LABELS.length; i++) {
    var role = ROLE_LABELS[i][0];
    var sel = document.getElementById('ov_' + role);
    if (sel && sel.value) newOv[role] = sel.value;
  }
  state.config.overrides = newOv;
  state.config.view = 'design';
  state.builtMode = null;
  closeSettings();
  restartTimer();
  render();
  postConfig();
}

function pollSensors() {
  fetch('/api/sensors', { cache: 'no-store' })
    .then(function(r) { return r.json(); })
    .then(function(data) {
      state.ok = !!data.ok;
      state.error = data.error || null;
      state.timestamp = data.timestamp || '--:--:--';
      state.sensors = data.sensors || [];
      var map = {};
      for (var i = 0; i < state.sensors.length; i++) map[state.sensors[i].id] = state.sensors[i];
      state.byId = map;
      if (typeof data.configRev === 'number') {
        if (state.configRev === null) state.configRev = data.configRev;
        else if (data.configRev !== state.configRev) {
          state.configRev = data.configRev;
          syncRemoteConfig();
        }
      }
      render();
    })
    .catch(function() {
      state.ok = false;
      state.error = 'Yerel servise erişilemiyor. PC veya AIDA_Panel kapalı olabilir.';
      render();
    });
}

function restartTimer() {
  if (state.timer) clearInterval(state.timer);
  state.timer = setInterval(pollSensors, state.config.intervalMs || 1500);
}

function getQueryDesign() {
  var m = /[?&]design=(hud|studio|reactor|forge)(?:&|$)/.exec(window.location.search || '');
  return m ? m[1] : null;
}

fetch('/api/config', { cache: 'no-store' })
  .then(function(r) { return r.json(); })
  .then(function(cfg) {
    if (cfg && typeof cfg === 'object') state.config = cfg;
    var qd = getQueryDesign();
    if (qd) {
      state.urlLocked = true;
      state.config.design = qd;
      state.config.view = 'design';
    }
  })
  .catch(function() {})
  .then(function() {
    ensureSkeleton();
    pollSensors();
    restartTimer();
  });
</script>
</body>
</html>
"""


class AidaHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            body = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/sensors":
            self._send_json(200, read_aida64_sensors())
        elif path == "/api/config":
            self._send_json(200, load_layout_config())
        else:
            self._send_json(404, {"ok": False, "error": "Bulunamadi"})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path not in ("/api/config", "/api/wake"):
            self._send_json(404, {"ok": False, "error": "Bulunamadi"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"ok": False, "error": "Gecersiz icerik uzunlugu"})
            return
        if length <= 0 or length > MAX_CONFIG_BYTES:
            self._send_json(400, {"ok": False, "error": "Gecersiz boyut"})
            return
        try:
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Nesne bekleniyordu")
            if path == "/api/wake":
                url = str(payload.get("wakeUrl") or load_layout_config().get("wakeUrl") or "").strip()
                fire_wake_url(url)
                self._send_json(200, {"ok": True})
                return
            saved = save_layout_config(payload)
            saved["configRev"] = CONFIG_REV
            self._send_json(200, saved)
        except (ValueError, json.JSONDecodeError, OSError) as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})


def main() -> None:
    port = DEFAULT_PORT
    if len(sys.argv) >= 2:
        try:
            port = int(sys.argv[1])
        except ValueError:
            print(f"Gecersiz port: {sys.argv[1]}")
            sys.exit(1)

    cfg = load_layout_config()
    if cfg.get("wakeUrl"):
        fire_wake_url(cfg["wakeUrl"])

    ips = get_lan_ips()
    print("AIDA64 Yerel Web Paneli (4 Tema + Canli FPS + Olcek) baslatildi.")
    print(f"PC test: http://127.0.0.1:{port}")
    if ips:
        print("GM 8 adresleri:")
        for ip in ips:
            print(f"  -> http://{ip}:{port}   (canli tema & boyut senkronlu)")
            print(f"     1. HUD   : http://{ip}:{port}/?design=hud")
            print(f"     2. SETUP : http://{ip}:{port}/?design=studio")
            print(f"     3. CORE  : http://{ip}:{port}/?design=reactor")
            print(f"     4. FORGE : http://{ip}:{port}/?design=forge")
    else:
        print(f"Ayni agdaki PC IP'nle ac: http://PC_IP:{port}")
    print("Kapatmak icin bu pencereyi kapat veya Ctrl+C bas.\n")

    server = ThreadingHTTPServer(("0.0.0.0", port), AidaHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nKapatiliyor...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()