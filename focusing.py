# -*- coding: utf-8 -*-
"""
Discord 勉強・作業ステータス (Windows 11 用) v5.6.1
Discord のゲームステータス (Rich Presence) に状態を表示します。

- 勉強 / 作業モードを切り替えられ、ウィンドウ内の表記と履歴がモードごとに分かれます。
- 開始: 「<内容>ー<詳細>」(内容の初期値は「勉強中」/「作業中」、どちらも編集可能)
- 休憩: 「休憩中」 / 離席: 「離席中」(ボタンで切り替え)
- サイクル: 勉強・作業と休憩を指定した分数で自動切り替え (例: 25分→休憩5分)
- 合計時間: 勉強・作業時間 / 休憩時間 / 離席時間 / 休憩+離席 / 全体の合計を表示
  (選択したリセット時刻 15時 / 0時 / 3時 / 5時 / 7時 にリセットされます)
- 現在の日時を秒単位で表示し、履歴 (開始〜終了・時間・内容-詳細) を保存します。
  履歴は復元・編集・複数選択削除ができ、編集・削除は合計時間にも反映されます。
- 最前面固定・半透明化・メインカラーの変更・メモ欄があります。
- Application ID の入力欄は折りたたみ可能で、画面共有時に隠せます。

外部ライブラリ不要 (Python 標準ライブラリのみ)。
Discord デスクトップアプリが起動している必要があります。
"""
import csv
import glob
import datetime
import json
import os
import queue
import shutil
import subprocess
import struct
import sys
import threading
import time
import unicodedata
import uuid

APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))


def _data_dir():
    """設定・履歴の保存先。Windows では %APPDATA%\Focusing に固定し、
    バージョンアップしても自動で引き継がれるようにする。"""
    appdata = os.environ.get("APPDATA")
    if sys.platform.startswith("win") and appdata:
        path = os.path.join(appdata, "Focusing")
        try:
            os.makedirs(path, exist_ok=True)
            return path
        except Exception:
            pass
    return APP_DIR


DATA_DIR = _data_dir()
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
# 旧バージョン (アプリフォルダ内 config.json) からの引き継ぎ
if DATA_DIR != APP_DIR and not os.path.exists(CONFIG_PATH):
    _legacy = os.path.join(APP_DIR, "config.json")
    if os.path.exists(_legacy):
        try:
            import shutil as _shutil
            _shutil.copyfile(_legacy, CONFIG_PATH)
        except Exception:
            pass

STUDY = "study"
BREAK = "break"
AWAY = "away"
STATE_LABELS = {STUDY: "勉強中", BREAK: "休憩中", AWAY: "離席中"}

MODE_STUDY = "study"
MODE_WORK = "work"
MODE_LABELS = {MODE_STUDY: "勉強", MODE_WORK: "作業"}
DEFAULT_MAIN_COLOR = "#f0f0f0"


# ---------------------------------------------------------------- Discord IPC
class DiscordIPC:
    """Discord デスクトップアプリのローカル IPC (名前付きパイプ) クライアント。"""

    def __init__(self, client_id: str):
        self.client_id = client_id.strip()
        self.pipe = None

    def connect(self):
        last_err = None
        for i in range(10):
            path = rf"\\.\pipe\discord-ipc-{i}"
            try:
                self.pipe = open(path, "r+b", buffering=0)
                break
            except OSError as e:  # Discord 未起動 / パイプ無し
                last_err = e
                self.pipe = None
        if self.pipe is None:
            raise ConnectionError(
                "Discord に接続できませんでした。Discord デスクトップアプリを起動してから、もう一度試してください。"
            ) from last_err
        # ハンドシェイク
        self._send(0, {"v": 1, "client_id": self.client_id})
        opcode, data = self._recv()
        if data.get("evt") == "ERROR":
            msg = (data.get("data") or {}).get("message", "不明なエラー")
            self.close()
            raise ConnectionError(f"Discord が接続を拒否しました: {msg}\nClient ID (Application ID) が正しいか確認してください。")
        return data

    def _send(self, opcode: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.pipe.write(struct.pack("<II", opcode, len(body)) + body)
        self.pipe.flush()

    def _recv(self):
        header = self.pipe.read(8)
        if not header or len(header) < 8:
            raise ConnectionError("Discord との接続が切れました。")
        opcode, length = struct.unpack("<II", header)
        body = b""
        while len(body) < length:
            chunk = self.pipe.read(length - len(body))
            if not chunk:
                raise ConnectionError("Discord との接続が切れました。")
            body += chunk
        return opcode, json.loads(body.decode("utf-8"))

    def set_activity(self, details: str, start_ts: int):
        activity = {
            "type": 0,  # Playing
            "details": details[:128],
            "timestamps": {"start": start_ts},
            "instance": False,
        }
        self._send(1, {
            "cmd": "SET_ACTIVITY",
            "args": {"pid": os.getpid(), "activity": activity},
            "nonce": str(uuid.uuid4()),
        })
        _opcode, data = self._recv()
        if data.get("evt") == "ERROR":
            msg = (data.get("data") or {}).get("message", "不明なエラー")
            raise ConnectionError(f"ステータスの設定に失敗しました: {msg}")
        return data

    def clear_activity(self):
        if self.pipe is None:
            return
        try:
            self._send(1, {
                "cmd": "SET_ACTIVITY",
                "args": {"pid": os.getpid(), "activity": None},
                "nonce": str(uuid.uuid4()),
            })
            self._recv()
        except Exception:
            pass

    def close(self):
        if self.pipe is not None:
            try:
                self.pipe.close()
            except Exception:
                pass
            self.pipe = None


def load_config() -> dict:
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg: dict):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def build_details(prefix: str, content: str) -> str:
    """勉強中の表示文字列を作る。前半・内容のどちらかが空なら「ー」を付けない。"""
    p = prefix.strip()
    c = content.strip()
    if p and c:
        return f"{p}ー{c}"
    if p:
        return p
    if c:
        return c
    return "勉強中"


def format_duration(sec: float) -> str:
    sec = max(0, int(sec + 0.5))
    return f"{sec // 3600}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"


RESET_HOURS = (0, 3, 5, 7, 12, 15)


def totals_day(now: datetime.datetime, reset_hour: int) -> str:
    """リセット時刻を境にした「今日」の日付 (YYYY-MM-DD) を返す。

    例: リセット時刻が5時の場合、深夜0〜4時台は前日の合計として扱う。
    リセット時刻が15時の場合、0〜14時台は前日の合計として扱う。
    """
    day = now.date()
    if now.hour < reset_hour:
        day -= datetime.timedelta(days=1)
    return day.isoformat()


def fullwidth_digits(text) -> str:
    """数字を全角数字に変換する。"""
    return str(text).translate(str.maketrans("0123456789", "０１２３４５６７８９"))


def totals_title(day_iso: str, mode_label: str = "勉強") -> str:
    """合計時間の見出し。例: 2026-12-18 -> 「１２月１８日の勉強時間」"""
    day = datetime.date.fromisoformat(day_iso)
    return f"{fullwidth_digits(f'{day.month:02d}')}月{fullwidth_digits(f'{day.day:02d}')}日の{mode_label}時間"


def char_weight(ch: str) -> float:
    """全角は1文字、半角は0.25文字として数える。"""
    if ord(ch) < 128:
        return 0.25
    if unicodedata.east_asian_width(ch) in ("W", "F", "A"):
        return 1.0
    return 0.25


def weighted_length(text: str) -> float:
    return sum(char_weight(ch) for ch in text)


def truncate_weighted(text: str, limit: float = 10.0) -> str:
    """全角=1・半角=0.25 で数えて limit 文字分までに切り詰める。"""
    result = []
    total = 0.0
    for ch in text:
        weight = char_weight(ch)
        if total + weight > limit + 1e-9:
            break
        result.append(ch)
        total += weight
    return "".join(result)


def history_label_text(prefix: str, detail: str) -> str:
    """履歴に残す「内容-詳細」の文字列を作る。"""
    p = prefix.strip()
    d = detail.strip()
    if p and d:
        return f"{p}-{d}"
    return p or d or "勉強中"


def format_history_entry(entry: dict) -> str:
    """履歴1件を「開始日時〜終了日時　時間　内容-詳細」の形にする。"""
    try:
        start = datetime.datetime.fromisoformat(str(entry.get("start", "")))
        end = datetime.datetime.fromisoformat(str(entry.get("end", "")))
        seconds = float(entry.get("seconds", 0) or 0)
    except (TypeError, ValueError):
        return str(entry.get("label", ""))
    return (
        f"{start:%Y/%m/%d %H:%M:%S}〜{end:%Y/%m/%d %H:%M:%S}"
        f"　{format_duration(seconds)}　{entry.get('label', '')}"
    )


def totals_window(day_iso: str, reset_hour: int):
    """合計時間が属する日の開始・終了日時 (リセット時刻基準) を返す。"""
    start = datetime.datetime.combine(datetime.date.fromisoformat(day_iso), datetime.time(hour=reset_hour))
    return start, start + datetime.timedelta(days=1)


def overlap_seconds(start, end, window_start, window_end) -> float:
    """区間 [start, end] と [window_start, window_end] の重なりの秒数。"""
    lo = max(start, window_start)
    hi = min(end, window_end)
    return max(0.0, (hi - lo).total_seconds())


def parse_datetime_input(text):
    """「2026/12/18 15:00:00」などの日時入力を読み取る。不正なら None。"""
    text = str(text).strip()
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse_duration_input(text):
    """「1:30:00」(時:分:秒) / 「1:30」(時:分) / 数字のみ (分) を秒に変換する。不正なら None。"""
    text = str(text).strip()
    if not text:
        return None
    parts = text.split(":")
    try:
        if len(parts) == 1:
            minutes = float(parts[0])
            return minutes * 60 if minutes > 0 else None
        if len(parts) == 2:
            hours, minutes = int(parts[0]), int(parts[1])
            if hours < 0 or not (0 <= minutes < 60):
                return None
            total = hours * 3600 + minutes * 60
        elif len(parts) == 3:
            hours, minutes, seconds = int(parts[0]), int(parts[1]), int(parts[2])
            if hours < 0 or not (0 <= minutes < 60) or not (0 <= seconds < 60):
                return None
            total = hours * 3600 + minutes * 60 + seconds
        else:
            return None
    except ValueError:
        return None
    return float(total) if total > 0 else None


def normalize_hex_color(text):
    """「#rrggbb」形式にそろえる。不正なら None。"""
    text = str(text).strip().lstrip("#")
    if len(text) != 6:
        return None
    try:
        int(text, 16)
    except ValueError:
        return None
    return f"#{text.lower()}"


def shade_color(hex_color: str, factor: float) -> str:
    """色を factor 倍に明るく/暗くする。"""
    color = normalize_hex_color(hex_color) or DEFAULT_MAIN_COLOR
    channels = [min(255, max(0, round(int(color[i:i + 2], 16) * factor))) for i in (1, 3, 5)]
    return "#" + "".join(f"{c:02x}" for c in channels)


def mix_color(hex_a: str, hex_b: str, ratio_b: float) -> str:
    """2色を混ぜる。ratio_b は hex_b の割合。"""
    a = normalize_hex_color(hex_a) or DEFAULT_MAIN_COLOR
    b = normalize_hex_color(hex_b) or "#000000"
    channels = []
    for i in (1, 3, 5):
        va, vb = int(a[i:i + 2], 16), int(b[i:i + 2], 16)
        channels.append(min(255, max(0, round(va * (1 - ratio_b) + vb * ratio_b))))
    return "#" + "".join(f"{c:02x}" for c in channels)


def contrast_text_color(hex_color: str) -> str:
    """背景色に対して読みやすい文字色 (黒か白) を返す。"""
    color = normalize_hex_color(hex_color) or DEFAULT_MAIN_COLOR
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    luminance = 0.299 * r + 0.587 * g + 0.114 * b
    return "#000000" if luminance >= 140 else "#ffffff"


def parse_minutes(text) -> float | None:
    """分数の入力を秒に変換する。不正な値なら None。"""
    try:
        minutes = float(str(text).strip())
    except (TypeError, ValueError):
        return None
    if not (0 < minutes <= 999):
        return None
    return minutes * 60


def kill_leftover_game_time_helpers():
    """前回の待機プロセスだけを止める (Windows のみ)。

    本体も待機プロセスも Focusing.exe という名前のため、名前だけで
    taskkill すると本体まで終了してしまう。自分の PID と本体の実行
    ファイルそのものは除外し、待機プロセスの置き場所 (%APPDATA%\\Focusing
    またはアプリフォルダ) にある Focusing.exe と、旧名 StudyGameTime.exe
    だけを対象にする。
    """
    if not sys.platform.startswith("win"):
        return
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if snapshot == -1:
        return
    own_pid = os.getpid()
    own_exe = os.path.normcase(os.path.abspath(sys.executable))
    helper_dirs = {os.path.normcase(os.path.abspath(d)) for d in (DATA_DIR, APP_DIR)}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            pid = entry.th32ProcessID
            name = entry.szExeFile
            if pid != own_pid and name.lower() in ("focusing.exe", "studygametime.exe"):
                # PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
                handle = kernel32.OpenProcess(0x0001 | 0x1000, False, pid)
                if handle:
                    try:
                        buf = ctypes.create_unicode_buffer(32768)
                        size = wintypes.DWORD(len(buf))
                        path = ""
                        if kernel32.QueryFullProcessImageNameW(
                                handle, 0, buf, ctypes.byref(size)):
                            path = buf.value
                        norm = os.path.normcase(os.path.abspath(path)) if path else ""
                        is_helper = (
                            name.lower() == "studygametime.exe"
                            or (norm and norm != own_exe
                                and os.path.dirname(norm) in helper_dirs)
                        )
                        if is_helper:
                            kernel32.TerminateProcess(handle, 0)
                    finally:
                        kernel32.CloseHandle(handle)
            entry.dwSize = ctypes.sizeof(entry)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)


# ---------------------------------------------------------------- GUI
def main():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    cfg = load_config()
    reset_hour = cfg.get("reset_hour", 0)
    if reset_hour not in RESET_HOURS:
        reset_hour = 0
    today = totals_day(datetime.datetime.now(), reset_hour)

    # 勉強 / 作業モード。「次回以降も保持する」にチェックがなければ次回は「勉強」
    keep_mode = bool(cfg.get("keep_mode", False))
    mode = cfg.get("mode", MODE_STUDY) if keep_mode else MODE_STUDY
    if mode not in MODE_LABELS:
        mode = MODE_STUDY

    # サイクル設定は勉強 / 作業で別々。「次回以降も保持する」がなければ次回はデフォルト分数
    def cycle_defaults(m):
        return {
            "enabled": False,
            "sound": True,
            "study_minutes": "25" if m == MODE_STUDY else "60",
            "break_minutes": "5",
            "keep": False,
        }

    cycle_settings = {}
    saved_cycle = cfg.get("cycle_settings") if isinstance(cfg.get("cycle_settings"), dict) else {}
    for m in (MODE_STUDY, MODE_WORK):
        defaults = cycle_defaults(m)
        saved = saved_cycle.get(m) if isinstance(saved_cycle.get(m), dict) else None
        if saved is None and m == MODE_STUDY and "study_minutes" in cfg:
            # v5.1 以前の共通設定を引き継ぐ (保持チェックはオフから始まる)
            saved = {
                "enabled": bool(cfg.get("cycle_enabled", False)),
                "sound": bool(cfg.get("cycle_sound", True)),
                "study_minutes": str(cfg.get("study_minutes", "25")),
                "break_minutes": str(cfg.get("break_minutes", "5")),
                "keep": False,
            }
            cycle_settings[m] = {**defaults, **saved}
        elif saved is not None and saved.get("keep"):
            cycle_settings[m] = {**defaults, **saved, "keep": True}
        else:
            cycle_settings[m] = defaults

    # その日の合計時間 (リセット時刻を過ぎていたらリセット)
    totals = {STUDY: 0.0, BREAK: 0.0, AWAY: 0.0}
    if cfg.get("totals_date") == today and isinstance(cfg.get("totals"), dict):
        for key in totals:
            try:
                totals[key] = float(cfg["totals"].get(key, 0) or 0)
            except (TypeError, ValueError):
                totals[key] = 0.0

    # 履歴 (休憩・離席は含まない)。勉強 / 作業で別枠。config.json に保存される。
    history = []
    if isinstance(cfg.get("history"), list):
        for entry in cfg["history"]:
            if isinstance(entry, dict) and entry.get("start") and entry.get("end"):
                history.append({
                    "start": str(entry["start"]),
                    "end": str(entry["end"]),
                    "seconds": float(entry.get("seconds", 0) or 0),
                    "label": str(entry.get("label", "")),
                    "mode": entry.get("mode") if entry.get("mode") in MODE_LABELS else MODE_STUDY,
                    "edited": bool(entry.get("edited", False)),
                    "prefix": str(entry.get("prefix", "")),
                    "detail": str(entry.get("detail", "")),
                })
    history.sort(key=lambda e: e["start"])

    main_color = normalize_hex_color(cfg.get("main_color", "")) or DEFAULT_MAIN_COLOR
    try:
        opacity = min(100, max(40, int(cfg.get("opacity", 100))))
    except (TypeError, ValueError):
        opacity = 100

    app = {
        "client": None,
        "running": False,
        "busy": False,
        "state": STUDY,
        "mode": mode,
        "segment_start": None,
        "state_since": None,
        "cycle_since": None,
        "study_elapsed_base": 0.0,
        "cycle_paused_elapsed": None,
        "cycle_paused_state": None,
        "game_time_proc": None,
        "discord_start": None,
        "tick_count": 0,
        "totals_day": today,
        "history_start": None,
        "history_label": "",
        "history_mode": mode,
        "history_confirmed": False,
        "displayed_history": [],   # 履歴リスト表示順に対応する history の添字
        "main_color": main_color,
        "ui_bg": main_color,
        "topmost": bool(cfg.get("topmost", False)),
        "opacity": opacity,
        "save_timer": None,
        "ipc_generation": 0,
    }
    ipc_queue = queue.Queue()

    root = tk.Tk()
    root.title("Focusing")
    root.minsize(500, 700)
    root.geometry("560x980")
    style = ttk.Style(root)
    # v4 / v5 と同じ標準テーマ (Windows では vista) をデフォルトの雰囲気にする。
    # メインカラーをカスタム色にしたときだけ、色が反映される clam テーマに切り替える。
    default_theme = style.theme_use()

    simple_scrollbars = []

    class SimpleScrollbar(tk.Canvas):
        """枠とシンプルな Thumb だけの縦スクロールバー。"""

        def __init__(self, parent, command=None, width=14):
            super().__init__(parent, width=width, highlightthickness=0, cursor="hand2")
            self.command = command
            self.first = 0.0
            self.last = 1.0
            self._drag_offset = None
            self._no_drag_scroll = True
            simple_scrollbars.append(self)
            self.bind("<Configure>", lambda _e: self.redraw())
            self.bind("<Button-1>", self._press)
            self.bind("<B1-Motion>", self._drag)

        def set(self, first, last):
            self.first = float(first)
            self.last = float(last)
            self.redraw()

        def _thumb_bounds(self):
            height = max(1, self.winfo_height())
            y0 = height * self.first
            y1 = height * self.last
            if y1 - y0 < 30:
                mid = (y0 + y1) / 2
                y0 = max(0, mid - 15)
                y1 = min(height, y0 + 30)
                y0 = max(0, y1 - 30)
            return y0, y1

        def redraw(self):
            if not self.winfo_exists():
                return
            width = max(1, self.winfo_width())
            height = max(1, self.winfo_height())
            bg = app["ui_bg"]
            outline = shade_color(bg, 0.75) if contrast_text_color(bg) == "#000000" else shade_color(bg, 1.5)
            self.delete("all")
            self.configure(bg=bg)
            self.create_rectangle(1, 1, width - 2, height - 2, outline=outline, fill=bg)
            if self.last - self.first >= 0.999:
                return
            y0, y1 = self._thumb_bounds()
            x0, x1 = 3, width - 4
            radius = (x1 - x0) / 2
            thumb = "#9aa0a6"
            self.create_oval(x0, y0, x1, y0 + radius * 2, fill=thumb, outline=thumb)
            self.create_oval(x0, y1 - radius * 2, x1, y1, fill=thumb, outline=thumb)
            self.create_rectangle(x0, y0 + radius, x1, y1 - radius, fill=thumb, outline=thumb)

        def _press(self, event):
            y0, y1 = self._thumb_bounds()
            if y0 <= event.y <= y1:
                self._drag_offset = event.y - y0
            elif self.command is not None:
                self.command("scroll", -1 if event.y < y0 else 1, "pages")

        def _drag(self, event):
            if self._drag_offset is None or self.command is None:
                return
            height = max(1, self.winfo_height())
            y0, y1 = self._thumb_bounds()
            thumb_height = y1 - y0
            new_y0 = min(max(0, event.y - self._drag_offset), max(0, height - thumb_height))
            span = max(0.0, 1.0 - (self.last - self.first))
            if span > 0:
                self.command("moveto", span * new_y0 / max(1, height - thumb_height))

    # 最前面固定 / 半透明化のバーは上部に固定し、それ以外はスクロールできるようにする
    header = ttk.Frame(root, padding=(12, 10, 12, 0))
    header.pack(fill="x")
    container = ttk.Frame(root)
    container.pack(fill="both", expand=True)
    canvas = tk.Canvas(container, highlightthickness=0)
    canvas.pack(side="left", fill="both", expand=True)
    main_scroll = SimpleScrollbar(container, command=canvas.yview)
    main_scroll.pack(side="right", fill="y")
    canvas.configure(yscrollcommand=main_scroll.set)
    frm = ttk.Frame(canvas, padding=12)
    inner_id = canvas.create_window((0, 0), window=frm, anchor="nw")

    def _on_canvas_configure(event):
        canvas.itemconfigure(inner_id, width=event.width)
        canvas.configure(scrollregion=canvas.bbox("all"))

    canvas.bind("<Configure>", _on_canvas_configure)
    frm.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))

    wheel_state = {"accum": 0}

    def _scroll_main(delta):
        # 高精度ホイール / タッチパッドの小さい delta もためてスクロールする
        wheel_state["accum"] += delta
        units = int(wheel_state["accum"] / 120)
        if units:
            wheel_state["accum"] -= units * 120
            canvas.yview_scroll(-units, "units")

    def _on_mousewheel(event):
        widget = event.widget
        try:
            if widget.winfo_toplevel() is not root:
                return
        except Exception:
            return
        # 履歴 / メモ欄の上では、そちらがスクロールできるときだけ内部スクロールに任せる
        node = widget
        while node is not None:
            if node.winfo_class() in ("Listbox", "Text"):
                first, last = node.yview()
                if last - first < 0.999:
                    return
                break
            node = node.master
        _scroll_main(event.delta)
        return "break"

    root.bind_all("<MouseWheel>", _on_mousewheel)
    root.bind_all("<Button-4>", lambda _e: _scroll_main(120))
    root.bind_all("<Button-5>", lambda _e: _scroll_main(-120))
    try:
        root.bind_all("<<TouchpadScroll>>", _on_mousewheel)
    except Exception:
        pass

    # タッチパネル / マウスドラッグでもスクロールできるようにする。
    # ボタンや入力欄などの操作部品の上ではドラッグスクロールしない。
    drag_state = {"y": None, "view": None, "active": False}

    def _drag_scrollable(widget):
        try:
            if widget.winfo_toplevel() is not root:
                return False
        except Exception:
            return False
        if getattr(widget, "_no_drag_scroll", False):
            return False
        return widget.winfo_class() in (
            "TLabel", "Label", "TFrame", "Frame", "TLabelframe", "Canvas")

    def _on_drag_press(event):
        if _drag_scrollable(event.widget):
            drag_state["y"] = event.y_root
            drag_state["view"] = canvas.yview()[0]
            drag_state["active"] = False
        else:
            drag_state["y"] = None

    def _on_drag_motion(event):
        if drag_state["y"] is None:
            return
        dy = event.y_root - drag_state["y"]
        if abs(dy) < 4 and not drag_state["active"]:
            return
        drag_state["active"] = True
        total = max(1, frm.winfo_height())
        canvas.yview_moveto(max(0.0, min(1.0, drag_state["view"] - dy / total)))

    def _on_drag_release(_event):
        drag_state["y"] = None
        drag_state["active"] = False

    root.bind_all("<ButtonPress-1>", _on_drag_press, add="+")
    root.bind_all("<B1-Motion>", _on_drag_motion, add="+")
    root.bind_all("<ButtonRelease-1>", _on_drag_release, add="+")
    frm.columnconfigure(0, weight=1)
    frm.rowconfigure(18, weight=1)   # 履歴
    frm.rowconfigure(20, weight=2)   # メモ欄
    muted_labels = []
    toggle_widgets = []

    def muted_label(parent, **kwargs):
        label = ttk.Label(parent, **kwargs)
        muted_labels.append(label)
        return label

    def _toggle_widget(kind, parent, text="", variable=None, value=None):
        # 標準部品のチェック印はカスタム色で見えなくなることがあるため、
        # 枠と印を自分で描く。どの色でも白い枠に黒い印で表示される。
        frame = tk.Frame(parent, bg=app["ui_bg"], cursor="hand2")
        mark = tk.Canvas(frame, width=18, height=18, highlightthickness=0,
                         bg=app["ui_bg"], takefocus=1)
        mark._no_drag_scroll = True
        mark.pack(side="left")
        label = tk.Label(frame, text=text, bg=app["ui_bg"],
                         fg=contrast_text_color(app["ui_bg"]))
        label.pack(side="left", padx=(4, 0))

        def selected():
            try:
                return bool(variable.get()) if kind == "check" else variable.get() == value
            except Exception:
                return False

        def redraw(*_):
            if not frame.winfo_exists():
                return
            bg = app["ui_bg"]
            fg = contrast_text_color(bg)
            frame.configure(bg=bg)
            mark.configure(bg=bg)
            label.configure(bg=bg, fg=fg)
            mark.delete("all")
            if kind == "check":
                mark.create_rectangle(2, 2, 16, 16, fill="#ffffff", outline=fg, width=1)
                if selected():
                    mark.create_line(4, 9, 8, 13, fill="#000000", width=2,
                                     capstyle="round", joinstyle="round")
                    mark.create_line(8, 13, 14, 5, fill="#000000", width=2,
                                     capstyle="round", joinstyle="round")
            else:
                mark.create_oval(2, 2, 16, 16, fill="#ffffff", outline=fg, width=1)
                if selected():
                    mark.create_oval(6, 6, 12, 12, fill="#000000", outline="#000000")

        def activate(_event=None):
            if kind == "check":
                variable.set(not bool(variable.get()))
            else:
                variable.set(value)
            redraw()
            return "break"

        for widget in (frame, mark, label):
            widget.bind("<Button-1>", activate)
        mark.bind("<space>", activate)
        mark.bind("<Return>", activate)
        if variable is not None:
            variable.trace_add("write", redraw)
        frame.redraw_toggle = redraw
        toggle_widgets.append(frame)
        redraw()
        return frame

    def checkbutton(parent, **kwargs):
        return _toggle_widget("check", parent, **kwargs)

    def radiobutton(parent, **kwargs):
        return _toggle_widget("radio", parent, **kwargs)

    # --- 最前面固定 / 半透明化 (タイトルバーの代わりにウィンドウ最上部に配置) ---
    topbar = ttk.Frame(header)
    topbar.pack(fill="x", pady=(0, 6))
    switch_canvas = tk.Canvas(topbar, width=46, height=24, highlightthickness=0, cursor="hand2")
    switch_canvas._no_drag_scroll = True
    switch_canvas.pack(side="left")
    topmost_label = ttk.Label(topbar, text="最前面固定", cursor="hand2")
    topmost_label.pack(side="left", padx=(4, 0))
    opacity_canvas = tk.Canvas(topbar, width=140, height=28, highlightthickness=0, cursor="hand2")
    opacity_canvas._no_drag_scroll = True
    opacity_canvas.pack(side="right")

    # --- 勉強 / 作業モード ---
    mode_frame = ttk.Frame(frm)
    mode_frame.grid(row=1, column=0, sticky="ew", pady=(0, 2))
    mode_btns = {}
    for i, m in enumerate((MODE_STUDY, MODE_WORK)):
        btn = ttk.Button(mode_frame, text=MODE_LABELS[m])
        btn.pack(side="left", expand=True, fill="x", padx=(0, 6) if i == 0 else 0)
        mode_btns[m] = btn
    keep_mode_var = tk.BooleanVar(value=keep_mode)
    checkbutton(frm, text="次回以降も保持する", variable=keep_mode_var).grid(
        row=2, column=0, sticky="w", pady=(0, 6))

    # --- Application ID (折りたたみ可能。画面共有時に隠せる) ---
    client_id_var = tk.StringVar(value=cfg.get("client_id", ""))
    id_collapsed = {"value": True}  # 起動時は常に折りたたむ
    id_frame = ttk.Frame(frm)
    id_frame.columnconfigure(0, weight=1)
    ttk.Label(id_frame, text="Discord Application ID (Client ID)").grid(row=0, column=0, sticky="w")
    client_id_entry = ttk.Entry(id_frame, textvariable=client_id_var)
    client_id_entry.grid(row=1, column=0, sticky="ew", pady=(2, 8))

    # --- 現在の日時 (秒単位) ---
    now_var = tk.StringVar(value="")
    elapsed_var = tk.StringVar(value="")
    status_var = tk.StringVar(value="未接続")
    now_frame = ttk.Frame(frm)
    now_frame.grid(row=5, column=0, sticky="w", pady=(0, 8))
    ttk.Label(now_frame, textvariable=now_var, font=("", 18, "bold")).pack(anchor="w")
    ttk.Label(now_frame, textvariable=elapsed_var, font=("", 14, "bold")).pack(anchor="w")

    # --- 内容 / 詳細 ---
    content_header = ttk.Frame(frm)
    content_header.grid(row=6, column=0, sticky="w")
    ttk.Label(content_header, text="内容（勉強中、作業中、など）").pack(side="left")
    restore_latest_btn = ttk.Button(content_header, text="復元")
    restore_latest_btn.pack(side="left", padx=(12, 0))
    content_by_mode = {MODE_STUDY: ["勉強中", ""], MODE_WORK: ["作業中", ""]}
    prefix_var = tk.StringVar(value=content_by_mode[mode][0])
    prefix_entry = ttk.Entry(frm, textvariable=prefix_var)
    prefix_entry.grid(row=7, column=0, sticky="ew", pady=(2, 8))

    ttk.Label(frm, text="詳細（数学、英単語、など）").grid(row=8, column=0, sticky="w")
    content_var = tk.StringVar(value=content_by_mode[mode][1])
    content_entry = ttk.Entry(frm, textvariable=content_var)
    content_entry.grid(row=9, column=0, sticky="ew", pady=(2, 4))

    preview_var = tk.StringVar()
    display_var = tk.StringVar(value="")
    muted_label(frm, textvariable=display_var).grid(row=10, column=0, sticky="w", pady=(0, 8))

    def update_display(*_):
        status = status_var.get()
        if status and status != "未接続":
            display_var.set(status)
        else:
            display_var.set(preview_var.get())

    status_var.trace_add("write", update_display)
    preview_var.trace_add("write", update_display)

    # --- 状態ボタン (開始 / 休憩 / 離席) ---
    state_btns_frame = ttk.Frame(frm)
    state_btns_frame.grid(row=11, column=0, sticky="ew", pady=(0, 6))
    state_btns = {}
    for i, state in enumerate((STUDY, BREAK, AWAY)):
        btn = ttk.Button(state_btns_frame, text={STUDY: "開始", BREAK: "休憩", AWAY: "離席"}[state])
        btn.pack(side="left", expand=True, fill="x", padx=(0, 6) if i < 2 else 0)
        state_btns[state] = btn

    btns = ttk.Frame(frm)
    btns.grid(row=12, column=0, sticky="ew", pady=(0, 8))
    update_btn = ttk.Button(btns, text="更新", state="disabled")
    update_btn.pack(side="left", expand=True, fill="x", padx=(0, 6))
    end_btn = ttk.Button(btns, text="終了", state="disabled")
    end_btn.pack(side="left", expand=True, fill="x")

    # --- サイクル設定 (折りたたみ可能。残り時間は常に表示) ---
    cycle_collapsed = {"value": True}  # 起動時は常に折りたたむ
    cycle_header = ttk.Frame(frm)
    cycle_header.grid(row=13, column=0, sticky="w", pady=(0, 2))
    cycle_toggle_btn = ttk.Button(cycle_header)
    cycle_toggle_btn.pack(side="left")
    cycle_subtitle_label = ttk.Label(cycle_header, text=f"({MODE_LABELS[mode]}⇄休憩の自動切り替え)")
    cycle_subtitle_label.pack(side="left", padx=(6, 0))
    cycle_frame = ttk.LabelFrame(frm, text="", padding=8)
    cycle_frame.grid(row=15, column=0, sticky="ew", pady=(0, 4))
    _cycle = cycle_settings[mode]
    cycle_enabled_var = tk.BooleanVar(value=bool(_cycle["enabled"]))
    cycle_sound_var = tk.BooleanVar(value=bool(_cycle["sound"]))
    study_minutes_var = tk.StringVar(value=str(_cycle["study_minutes"]))
    break_minutes_var = tk.StringVar(value=str(_cycle["break_minutes"]))
    cycle_keep_var = tk.BooleanVar(value=bool(_cycle["keep"]))
    checkbutton(cycle_frame, text="サイクルを有効にする", variable=cycle_enabled_var).grid(
        row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
    checkbutton(cycle_frame, text="次回以降も保持する", variable=cycle_keep_var).grid(
        row=0, column=3, columnspan=3, sticky="w", padx=(12, 0), pady=(0, 6))
    cycle_study_label = ttk.Label(cycle_frame, text="勉強")
    cycle_study_label.grid(row=1, column=0, sticky="e")
    ttk.Spinbox(cycle_frame, textvariable=study_minutes_var, from_=1, to=180, increment=1, width=5).grid(
        row=1, column=1, padx=(4, 2))
    ttk.Label(cycle_frame, text="分 → 休憩").grid(row=1, column=2)
    ttk.Spinbox(cycle_frame, textvariable=break_minutes_var, from_=1, to=180, increment=1, width=5).grid(
        row=1, column=3, padx=(4, 2))
    ttk.Label(cycle_frame, text="分").grid(row=1, column=4)
    checkbutton(cycle_frame, text="切替時に音", variable=cycle_sound_var).grid(
        row=1, column=5, sticky="w", padx=(12, 0))

    countdown_var = tk.StringVar(value="")
    muted_label(frm, textvariable=countdown_var).grid(row=14, column=0, sticky="w", pady=(0, 6))

    # --- 合計時間 ---
    totals_frame = ttk.LabelFrame(frm, text=totals_title(today, MODE_LABELS[mode]), padding=8)
    totals_frame.grid(row=16, column=0, sticky="ew", pady=(0, 8))
    totals_frame.columnconfigure(1, weight=1)
    totals_frame.columnconfigure(3, weight=1)
    study_total_var = tk.StringVar(value="0:00:00")
    break_total_var = tk.StringVar(value="0:00:00")
    away_total_var = tk.StringVar(value="0:00:00")
    rest_total_var = tk.StringVar(value="0:00:00")
    grand_total_var = tk.StringVar(value="0:00:00")
    study_total_label = ttk.Label(totals_frame, text="勉強時間（合計）")
    study_total_label.grid(row=0, column=0, sticky="w", pady=2)
    ttk.Label(totals_frame, textvariable=study_total_var, font=("", 12, "bold")).grid(row=0, column=1, sticky="w", padx=(8, 0))
    ttk.Label(totals_frame, text="休憩時間").grid(row=1, column=0, sticky="w", pady=2)
    ttk.Label(totals_frame, textvariable=break_total_var).grid(row=1, column=1, sticky="w", padx=(8, 0))
    ttk.Label(totals_frame, text="離席時間").grid(row=1, column=2, sticky="w", pady=2)
    ttk.Label(totals_frame, textvariable=away_total_var).grid(row=1, column=3, sticky="w", padx=(8, 0))
    ttk.Label(totals_frame, text="休憩＋離席（合計）").grid(row=2, column=0, sticky="w", pady=2)
    ttk.Label(totals_frame, textvariable=rest_total_var, font=("", 12, "bold")).grid(row=2, column=1, sticky="w", padx=(8, 0))
    ttk.Label(totals_frame, text="全体の合計時間（休憩・離席含む）").grid(row=3, column=0, sticky="w", pady=2)
    ttk.Label(totals_frame, textvariable=grand_total_var, font=("", 12, "bold")).grid(row=3, column=1, sticky="w", padx=(8, 0))
    reset_hour_var = tk.IntVar(value=reset_hour)

    # --- 履歴 (折りたたみ可能。勉強 / 作業で別枠) ---
    history_collapsed = {"value": True}  # 起動時は常に折りたたむ
    history_toggle_btn = ttk.Button(frm)
    history_toggle_btn.grid(row=17, column=0, sticky="w", pady=(0, 4))
    history_frame = ttk.LabelFrame(frm, text="履歴", padding=8)
    history_frame.grid(row=18, column=0, sticky="nsew", pady=(0, 8))
    history_frame.columnconfigure(0, weight=1)
    history_frame.rowconfigure(0, weight=1)
    history_list = tk.Listbox(history_frame, height=4, activestyle="dotbox", selectmode="extended")
    history_list.grid(row=0, column=0, sticky="nsew")
    history_scroll = SimpleScrollbar(history_frame, command=history_list.yview)
    history_scroll.grid(row=0, column=1, sticky="ns")
    history_list.configure(yscrollcommand=history_scroll.set)
    history_btns = ttk.Frame(history_frame)
    history_btns.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
    for col in range(4):
        history_btns.columnconfigure(col, weight=1, uniform="history_btns")
    restore_history_btn = ttk.Button(history_btns, text="内容・詳細を復元")
    restore_history_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6))
    edit_history_btn = ttk.Button(history_btns, text="編集")
    edit_history_btn.grid(row=0, column=1, sticky="ew", padx=(0, 6))
    export_history_btn = ttk.Button(history_btns, text="書き出し")
    export_history_btn.grid(row=0, column=2, sticky="ew", padx=(0, 6))
    delete_history_btn = ttk.Button(history_btns, text="削除")
    delete_history_btn.grid(row=0, column=3, sticky="ew")

    # --- メモ欄 / メインカラー ---
    memo_header = ttk.Frame(frm)
    memo_header.grid(row=19, column=0, sticky="ew", pady=(0, 4))
    ttk.Label(memo_header, text="メモ欄").pack(side="left")
    style.configure("Undo.TButton", padding=(2, 2), font=("Yu Gothic UI", 12), anchor="center")
    memo_undo_btn = ttk.Button(memo_header, text="↩", width=3, style="Undo.TButton")
    memo_undo_btn.pack(side="left", padx=(12, 0))
    memo_copy_btn = ttk.Button(memo_header, text="コピー")
    memo_copy_btn.pack(side="left", padx=(6, 0))
    memo_frame = ttk.Frame(frm)
    memo_frame.grid(row=20, column=0, sticky="nsew", pady=(0, 8))
    memo_frame.columnconfigure(0, weight=1)
    memo_frame.rowconfigure(0, weight=1)
    memo_text = tk.Text(memo_frame, height=6, wrap="word", undo=False, font=("Yu Gothic UI", 13))
    memo_text.grid(row=0, column=0, sticky="nsew")
    memo_scroll = SimpleScrollbar(memo_frame, command=memo_text.yview)
    memo_scroll.grid(row=0, column=1, sticky="ns")
    memo_text.configure(yscrollcommand=memo_scroll.set)
    _memo_by_mode = cfg.get("memo_by_mode") if isinstance(cfg.get("memo_by_mode"), dict) else {}
    memo_by_mode = {
        MODE_STUDY: str(_memo_by_mode.get(MODE_STUDY, cfg.get("memo", "") or "")),
        MODE_WORK: str(_memo_by_mode.get(MODE_WORK, "")),
    }
    if memo_by_mode[mode]:
        memo_text.insert("1.0", memo_by_mode[mode])
    # メモの元に戻す履歴 (勉強 / 作業それぞれ最大20回分)
    memo_undo_history = {MODE_STUDY: [], MODE_WORK: []}
    memo_current = dict(memo_by_mode)

    muted_label(
        frm,
        text="※ Discord デスクトップアプリを起動し、設定 → アクティビティのプライバシーで\n「検出されたアクティビティを共有」をオンにしてください。",
    ).grid(row=22, column=0, sticky="w")
    bottom_btns = ttk.Frame(frm)
    bottom_btns.grid(row=24, column=0, sticky="w", pady=(8, 0))
    id_toggle_btn = ttk.Button(bottom_btns)
    id_toggle_btn.pack(side="left")
    reset_collapsed = {"value": True}  # 起動時は常に折りたたむ
    reset_toggle_btn = ttk.Button(bottom_btns)
    reset_toggle_btn.pack(side="left", padx=(6, 0))
    color_btn = ttk.Button(bottom_btns, text="メインカラーを変更")
    color_btn.pack(side="left", padx=(6, 0))
    reset_hour_frame = ttk.Frame(frm)
    reset_hour_frame.grid(row=26, column=0, sticky="w", pady=(8, 0))
    for hour in RESET_HOURS:
        radiobutton(
            reset_hour_frame, text=f"{str(hour).translate(str.maketrans('0123456789', '０１２３４５６７８９'))}時",
            value=hour, variable=reset_hour_var,
        ).pack(side="left", padx=(0, 12))

    # ---------------------------------------------------------------- helpers
    def mode_label():
        return MODE_LABELS[app["mode"]]

    def details_for(state):
        if state == STUDY:
            return build_details(prefix_var.get(), content_var.get())
        return STATE_LABELS[state]

    def current_totals():
        result = dict(totals)
        if app["running"] and app["segment_start"] is not None:
            result[app["state"]] += max(0.0, time.time() - app["segment_start"])
        return result

    def refresh_totals():
        cur = current_totals()
        study_total_var.set(format_duration(cur[STUDY]))
        break_total_var.set(format_duration(cur[BREAK]))
        away_total_var.set(format_duration(cur[AWAY]))
        rest_total_var.set(format_duration(cur[BREAK] + cur[AWAY]))
        grand_total_var.set(format_duration(cur[STUDY] + cur[BREAK] + cur[AWAY]))
        totals_frame.configure(text=f" {totals_title(app['totals_day'], mode_label())} ")
        study_total_label.configure(text=f"{mode_label()}時間（合計）")

    def refresh_preview(*_):
        state = app["state"] if app["running"] else STUDY
        preview_var.set(f"表示プレビュー: {details_for(state)}")

    def refresh_buttons():
        studying = app["running"] and app["state"] in (STUDY, AWAY)
        for m, btn in mode_btns.items():
            active = app["mode"] == m
            btn.configure(
                text=f"● {MODE_LABELS[m]}" if active else MODE_LABELS[m],
                state="disabled" if (active or studying) else "normal",
            )
        # 開始ボタン: 開始 (選択前) / ● 勉強中・● 作業中 (選択後) / 再開 (休憩・離席中)
        if app["running"] and app["state"] == STUDY:
            study_text = f"● {mode_label()}中"
        elif app["running"]:
            study_text = "再開"
        else:
            study_text = "開始"
        state_btns[STUDY].configure(
            text=study_text,
            state="disabled" if (app["running"] and app["state"] == STUDY) else "normal",
        )
        for state in (BREAK, AWAY):
            active = app["running"] and app["state"] == state
            state_btns[state].configure(
                text=f"● {STATE_LABELS[state]}" if active else {BREAK: "休憩", AWAY: "離席"}[state],
                state="disabled" if active else "normal",
            )
        update_btn.configure(state="normal" if app["running"] else "disabled")
        end_btn.configure(state="normal" if app["running"] else "disabled")

    def refresh_mode_labels():
        cycle_subtitle_label.configure(text=f"({mode_label()}⇄休憩の自動切り替え)")
        cycle_study_label.configure(text=mode_label())
        history_frame.configure(text=f"履歴（{mode_label()}）")
        refresh_totals()
        refresh_history_list()
        apply_collapsibles()

    def store_mode_inputs():
        if app.get("switching_mode"):
            return
        content_by_mode[app["mode"]] = [prefix_var.get(), content_var.get()]
        memo_by_mode[app["mode"]] = memo_text.get("1.0", "end-1c")

    def load_mode_inputs():
        prefix, detail = content_by_mode[app["mode"]]
        prefix_var.set(prefix)
        content_var.set(detail)
        memo_text.delete("1.0", "end")
        if memo_by_mode[app["mode"]]:
            memo_text.insert("1.0", memo_by_mode[app["mode"]])
        memo_current[app["mode"]] = memo_by_mode[app["mode"]]

    def accumulate(now=None):
        if app["running"] and app["segment_start"] is not None:
            now = time.time() if now is None else now
            totals[app["state"]] += max(0.0, now - app["segment_start"])
            app["segment_start"] = now

    def refresh_history_list():
        history_list.delete(0, "end")
        app["displayed_history"] = []
        for index in range(len(history) - 1, -1, -1):  # 新しい履歴を上に表示する
            entry = history[index]
            if entry.get("mode", MODE_STUDY) != app["mode"]:
                continue
            app["displayed_history"].append(index)
            history_list.insert("end", format_history_entry(entry))

    def start_history(now, label):
        app["history_start"] = now
        app["history_label"] = label
        app["history_prefix"] = prefix_var.get().strip()
        app["history_detail"] = content_var.get().strip()
        app["history_mode"] = app["mode"]
        app["history_confirmed"] = False

    def finish_history(now):
        """進行中の勉強・作業区間を履歴に残す。"""
        if app["history_start"] is None:
            return
        start = app["history_start"]
        label = app["history_label"]
        entry_mode = app["history_mode"]
        app["history_start"] = None
        app["history_label"] = ""
        app["history_confirmed"] = False
        if now <= start:
            return
        history.append({
            "start": datetime.datetime.fromtimestamp(start).isoformat(timespec="seconds"),
            "end": datetime.datetime.fromtimestamp(now).isoformat(timespec="seconds"),
            "seconds": round(now - start, 1),
            "label": label,
            "mode": entry_mode,
            "edited": False,
            "prefix": app.get("history_prefix", ""),
            "detail": app.get("history_detail", ""),
        })
        history.sort(key=lambda e: e["start"])
        refresh_history_list()

    def sync_cycle_settings():
        cycle_settings[app["mode"]] = {
            "enabled": bool(cycle_enabled_var.get()),
            "sound": bool(cycle_sound_var.get()),
            "study_minutes": study_minutes_var.get().strip(),
            "break_minutes": break_minutes_var.get().strip(),
            "keep": bool(cycle_keep_var.get()),
        }

    def load_cycle_settings():
        settings = cycle_settings[app["mode"]]
        cycle_enabled_var.set(bool(settings["enabled"]))
        cycle_sound_var.set(bool(settings["sound"]))
        study_minutes_var.set(str(settings["study_minutes"]))
        break_minutes_var.set(str(settings["break_minutes"]))
        cycle_keep_var.set(bool(settings["keep"]))

    def save_all(snapshot=False):
        store_mode_inputs()
        cfg["client_id"] = client_id_var.get().strip()
        cfg["last_prefix"] = prefix_var.get().strip()
        cfg["last_content"] = content_var.get().strip()
        cfg["id_collapsed"] = id_collapsed["value"]
        cfg["history_collapsed"] = history_collapsed["value"]
        cfg["reset_collapsed"] = reset_collapsed["value"]
        cfg["cycle_collapsed"] = cycle_collapsed["value"]
        sync_cycle_settings()
        cfg["cycle_settings"] = cycle_settings
        cfg["cycle_enabled"] = bool(cycle_enabled_var.get())
        cfg["cycle_sound"] = bool(cycle_sound_var.get())
        cfg["study_minutes"] = study_minutes_var.get().strip()
        cfg["break_minutes"] = break_minutes_var.get().strip()
        cfg["reset_hour"] = int(reset_hour_var.get())
        cfg["totals_date"] = app["totals_day"]
        cfg["totals"] = current_totals() if snapshot else dict(totals)
        cfg["history"] = history
        cfg["mode"] = app["mode"]
        cfg["keep_mode"] = bool(keep_mode_var.get())
        cfg["memo"] = memo_by_mode[app["mode"]]
        cfg["memo_by_mode"] = dict(memo_by_mode)
        cfg["main_color"] = app["main_color"]
        cfg["topmost"] = app["topmost"]
        cfg["opacity"] = app["opacity"]
        save_config(cfg)

    def schedule_save():
        if app["save_timer"] is not None:
            root.after_cancel(app["save_timer"])
        app["save_timer"] = root.after(800, lambda: save_all(snapshot=app["running"]))

    # --- メインカラー ---
    def draw_switch():
        switch_canvas.delete("all")
        switch_canvas.configure(bg=app["ui_bg"])
        track = "#4a90d9" if app["topmost"] else "#bbbbbb"
        switch_canvas.create_oval(2, 2, 24, 22, fill=track, outline=track)
        switch_canvas.create_oval(22, 2, 44, 22, fill=track, outline=track)
        switch_canvas.create_rectangle(13, 2, 33, 22, fill=track, outline=track)
        knob_x = 25 if app["topmost"] else 4
        switch_canvas.create_oval(knob_x, 4, knob_x + 17, 20, fill="#ffffff", outline="#999999")

    def draw_opacity_slider():
        # Material Design のスライダー風: アクティブ/非アクティブのトラック + 丸いつまみ
        opacity_canvas.delete("all")
        opacity_canvas.configure(bg=app["ui_bg"])
        x0, x1, y = 12, 128, 14
        ratio = (app["opacity"] - 40) / 60
        thumb_x = x0 + (x1 - x0) * ratio
        inactive = shade_color(app["ui_bg"], 0.82) if contrast_text_color(app["ui_bg"]) == "#000000" else shade_color(app["ui_bg"], 1.6)
        opacity_canvas.create_line(x0, y, x1, y, fill=inactive, width=6, capstyle="round")
        if thumb_x > x0:
            opacity_canvas.create_line(x0, y, thumb_x, y, fill="#4a90d9", width=6, capstyle="round")
        opacity_canvas.create_oval(thumb_x - 10, y - 10, thumb_x + 10, y + 10,
                                   fill="#ffffff", outline="#4a90d9", width=2)

    def apply_main_color(color):
        color = normalize_hex_color(color) or DEFAULT_MAIN_COLOR
        app["main_color"] = color
        fg = contrast_text_color(color)
        if color == DEFAULT_MAIN_COLOR:
            # デフォルト色では v4 / v5 と同じ標準テーマの雰囲気に戻す
            try:
                style.theme_use(default_theme)
            except tk.TclError:
                pass
            muted_fg = "#555555"
        else:
            # カスタム色のときだけ、色が反映される clam テーマにする
            try:
                style.theme_use("clam")
            except tk.TclError:
                pass
            muted_fg = mix_color(color, fg, 0.62)
            button_bg = shade_color(color, 0.94) if fg == "#000000" else shade_color(color, 1.25)
            for name in ("TFrame", "TLabel", "TLabelframe", "TCheckbutton", "TRadiobutton"):
                style.configure(name, background=color, foreground=fg)
            style.configure("TLabelframe.Label", background=color, foreground=fg)
            style.configure("TButton", background=button_bg, foreground=fg)
            style.map("TButton",
                      background=[("active", shade_color(button_bg, 0.9)), ("disabled", button_bg)],
                      foreground=[("disabled", mix_color(button_bg, fg, 0.45))])
            style.configure("Undo.TButton", background=button_bg, foreground=fg)
            style.map("Undo.TButton",
                      background=[("active", shade_color(button_bg, 0.9)), ("disabled", button_bg)],
                      foreground=[("disabled", mix_color(button_bg, fg, 0.45))])
            style.configure("TEntry", fieldbackground="#ffffff", foreground="#000000")
            style.configure("TSpinbox", fieldbackground="#ffffff", foreground="#000000")
            style.configure("Horizontal.TScale", background=color)
            style.configure("Vertical.TScrollbar", background=button_bg)
        app["ui_bg"] = (style.lookup("TFrame", "background") or color) if color == DEFAULT_MAIN_COLOR else color
        root.configure(bg=app["ui_bg"])
        canvas.configure(bg=app["ui_bg"])
        muted_labels[:] = [label for label in muted_labels if label.winfo_exists()]
        for label in muted_labels:
            label.configure(foreground=muted_fg)
        history_list.configure(bg="#ffffff", fg="#000000", selectbackground="#4a90d9", selectforeground="#ffffff")
        memo_text.configure(bg="#ffffff", fg="#000000", insertbackground="#000000")
        toggle_widgets[:] = [w for w in toggle_widgets if w.winfo_exists()]
        for widget in toggle_widgets:
            widget.redraw_toggle()
        simple_scrollbars[:] = [sb for sb in simple_scrollbars if sb.winfo_exists()]
        for scrollbar in simple_scrollbars:
            scrollbar.redraw()
        draw_switch()
        draw_opacity_slider()
        apply_titlebar_color(color, fg)
        # 起動直後はウィンドウが表示前でタイトルバー色が反映されないことがあるため、
        # 表示後にもう一度適用する
        root.after(200, lambda c=color, f=fg: apply_titlebar_color(c, f))

    def apply_titlebar_color(color, fg):
        # Windows 11 のタイトルバー色をメインカラーに合わせる。
        # 文字・アイコン・操作ボタンが見にくくならないよう、文字色は背景と反対色にする。
        if not sys.platform.startswith("win"):
            return
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()

            def colorref(hex_color):
                r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
                return r | (g << 8) | (b << 16)

            default = 0xFFFFFFFF  # DWMWA_COLOR_DEFAULT
            caption = default if color == DEFAULT_MAIN_COLOR else colorref(color)
            text = default if color == DEFAULT_MAIN_COLOR else colorref(fg)
            border = default if color == DEFAULT_MAIN_COLOR else colorref(mix_color(color, fg, 0.25))
            for attr, value in ((35, caption), (36, text), (34, border)):
                # DWMWA_CAPTION_COLOR / DWMWA_TEXT_COLOR / DWMWA_BORDER_COLOR
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(ctypes.c_uint(value)), ctypes.sizeof(ctypes.c_uint))
        except Exception:
            pass

    # --- 折りたたみ ---
    def apply_collapsibles():
        if cycle_collapsed["value"]:
            cycle_frame.grid_remove()
            cycle_toggle_btn.configure(text="▶ サイクル")
        else:
            cycle_frame.grid(row=15, column=0, sticky="ew", pady=(0, 4))
            cycle_toggle_btn.configure(text="▼ サイクル")
        if id_collapsed["value"]:
            id_frame.grid_remove()
            id_toggle_btn.configure(text="▶ Application ID")
        else:
            id_frame.grid(row=25, column=0, sticky="ew", pady=(8, 0))
            id_toggle_btn.configure(text="▼ Application ID")
        if history_collapsed["value"]:
            history_frame.grid_remove()
            history_toggle_btn.configure(text="▶ 履歴")
        else:
            history_frame.grid(row=18, column=0, sticky="nsew", pady=(0, 8))
            history_toggle_btn.configure(text="▼ 履歴")
        if reset_collapsed["value"]:
            reset_hour_frame.grid_remove()
            reset_toggle_btn.configure(text="▶ 日付変更時間の変更")
        else:
            reset_hour_frame.grid(row=26, column=0, sticky="w", pady=(8, 0))
            reset_toggle_btn.configure(text="▼ 日付変更時間の変更")

    def fit_window():
        # 折りたたみの開閉ではウィンドウサイズを変えず、スクロール範囲だけ更新する
        root.update_idletasks()
        canvas.configure(scrollregion=canvas.bbox("all"))

    id_scroll_restore = {"value": None}

    def scroll_to_widget(widget):
        root.update_idletasks()
        canvas.configure(scrollregion=canvas.bbox("all"))
        total = max(1, frm.winfo_height())
        target = max(0.0, min(1.0, (widget.winfo_y() - 8) / total))
        canvas.yview_moveto(target)

    def toggle_id():
        if id_collapsed["value"]:
            # 開く: 今の位置を覚えて、入力欄まで自動スクロールする
            id_scroll_restore["value"] = canvas.yview()[0]
            id_collapsed["value"] = False
            apply_collapsibles()
            fit_window()
            scroll_to_widget(id_frame)
            client_id_entry.focus_set()
        else:
            # 閉じる: 開く前の位置まで自動で戻る
            id_collapsed["value"] = True
            apply_collapsibles()
            fit_window()
            if id_scroll_restore["value"] is not None:
                canvas.yview_moveto(id_scroll_restore["value"])
                id_scroll_restore["value"] = None
        save_all(snapshot=app["running"])

    reset_scroll_restore = {"value": None}

    def toggle_reset():
        if reset_collapsed["value"]:
            reset_scroll_restore["value"] = canvas.yview()[0]
            reset_collapsed["value"] = False
            apply_collapsibles()
            fit_window()
            scroll_to_widget(reset_hour_frame)
        else:
            reset_collapsed["value"] = True
            apply_collapsibles()
            fit_window()
            if reset_scroll_restore["value"] is not None:
                canvas.yview_moveto(reset_scroll_restore["value"])
                reset_scroll_restore["value"] = None
        save_all(snapshot=app["running"])

    def make_toggle(collapsed):
        def toggle():
            collapsed["value"] = not collapsed["value"]
            apply_collapsibles()
            fit_window()
            save_all(snapshot=app["running"])
        return toggle

    def validate_id():
        client_id = client_id_var.get().strip()
        if client_id.isdigit() and 17 <= len(client_id) <= 20:
            return client_id
        if id_collapsed["value"]:
            toggle_id()
        messagebox.showerror(
            "入力エラー",
            "Application ID は数字のみで入力してください。\n"
            "Discord Developer Portal で作ったアプリの「Application ID」です。\n"
            "作り方は README を見てください。",
        )
        return None

    # --- 履歴の編集・削除を合計時間へ反映する ---
    def entry_contribution(entry):
        """その履歴が現在の合計時間の日 (リセット時刻基準) に含まれる秒数。"""
        try:
            start = datetime.datetime.fromisoformat(str(entry.get("start", "")))
            end = datetime.datetime.fromisoformat(str(entry.get("end", "")))
        except ValueError:
            return 0.0
        win_start, win_end = totals_window(app["totals_day"], int(reset_hour_var.get()))
        return overlap_seconds(start, end, win_start, win_end)

    def recompute_study_total():
        """現在の合計時間の日 (リセット時刻基準) の範囲で、勉強・作業時間の合計を履歴から数え直す。"""
        win_start, win_end = totals_window(app["totals_day"], int(reset_hour_var.get()))
        total = 0.0
        for entry in history:
            try:
                start = datetime.datetime.fromisoformat(str(entry.get("start", "")))
                end = datetime.datetime.fromisoformat(str(entry.get("end", "")))
            except ValueError:
                continue
            total += overlap_seconds(start, end, win_start, win_end)
        totals[STUDY] = total
        if app["running"] and app["state"] == STUDY and app["segment_start"] is not None:
            # 進行中の区間は、日の範囲に入る分だけを合計に数える
            app["segment_start"] = max(app["segment_start"], win_start.timestamp())

    def adjust_totals(old_entries, new_entries):
        recompute_study_total()
        refresh_totals()

    # ---------------------------------------------------------------- actions
    # Discord への送信は専用スレッドのキューで直列化する。
    # 送信が遅れてもウィンドウのボタンは押せる (以前は送信完了までボタンが無効化されていた)。
    def ipc_worker():
        while True:
            task = ipc_queue.get()
            # たまっている古い指示は捨てて、最新の指示だけを実行する
            while True:
                try:
                    task = ipc_queue.get_nowait()
                except queue.Empty:
                    break
            kind, generation, client_id, details, discord_start, auto = task
            try:
                if kind == "clear":
                    if app["client"] is not None:
                        app["client"].clear_activity()
                        app["client"].close()
                        app["client"] = None
                    continue
                if app["client"] is None or app["client"].client_id != client_id:
                    if app["client"] is not None:
                        app["client"].close()
                    client = DiscordIPC(client_id)
                    client.connect()
                    app["client"] = client
                app["client"].set_activity(details, discord_start)
            except Exception as e:
                if app["client"] is not None:
                    try:
                        app["client"].close()
                    except Exception:
                        pass
                    app["client"] = None
                msg = str(e)
                root.after(0, lambda g=generation, m=msg: on_ipc_error(g, m))
                continue
            if kind == "set":
                root.after(0, lambda g=generation, d=details, a=auto: on_ipc_ok(g, d, a))

    def play_switch_sound():
        """切替音: 同じフォルダの switch.mp3 を鳴らす (無ければベル)。"""
        candidates = [os.path.join(APP_DIR, "switch.mp3"), os.path.join(APP_DIR, "switch.wav")]
        if getattr(sys, "_MEIPASS", None):
            candidates.append(os.path.join(sys._MEIPASS, "switch.wav"))
            candidates.append(os.path.join(sys._MEIPASS, "switch.mp3"))
        path = next((c for c in candidates if os.path.exists(c)), candidates[0])
        if os.path.exists(path) and sys.platform.startswith("win"):
            try:
                import ctypes
                winmm = ctypes.windll.winmm
                winmm.mciSendStringW("close switch_sound", None, 0, None)
                winmm.mciSendStringW(f'open "{path}" type mpegvideo alias switch_sound', None, 0, None)
                winmm.mciSendStringW("play switch_sound from 0", None, 0, None)
                return
            except Exception:
                pass
        root.bell()

    def on_ipc_ok(generation, details, auto):
        if generation != app["ipc_generation"] or not app["running"]:
            return
        if app["state"] == STUDY and app["history_start"] is not None:
            app["history_confirmed"] = True
        status_var.set(f"表示中: {details}")
        refresh_buttons()
        refresh_preview()
        refresh_totals()
        save_all(snapshot=True)
        if auto and cycle_sound_var.get():
            play_switch_sound()

    def on_ipc_error(generation, msg):
        if generation != app["ipc_generation"] or not app["running"]:
            return
        if app["state"] == STUDY and not app["history_confirmed"]:
            app["history_start"] = None
            app["history_label"] = ""
        elif app["state"] == STUDY:
            finish_history(time.time())
        accumulate()
        app["running"] = False
        app["segment_start"] = None
        app["state_since"] = None
        app["cycle_since"] = None
        app["study_elapsed_base"] = 0.0
        status_var.set("未接続")
        elapsed_var.set("")
        sync_game_time_helper()
        refresh_buttons()
        refresh_preview()
        refresh_totals()
        save_all()
        messagebox.showerror("接続エラー", msg)

    threading.Thread(target=ipc_worker, daemon=True).start()

    def sync_game_time_helper():
        """勉強・作業中だけゲーム時間加算用の待機プロセスを起動する。"""
        want = app["running"] and app["state"] == STUDY
        proc = app.get("game_time_proc")
        alive = proc is not None and proc.poll() is None
        if want and not alive and sys.platform.startswith("win"):
            try:
                helper_path = os.path.join(DATA_DIR, "Focusing.exe")
                env = dict(os.environ)
                if getattr(sys, "frozen", False):
                    if (not os.path.exists(helper_path)
                            or os.path.getmtime(sys.executable) > os.path.getmtime(helper_path)):
                        shutil.copyfile(sys.executable, helper_path)
                    args = [helper_path, "--gametime-helper", str(os.getpid())]
                else:
                    # pythonw.exe のコピーは単体では python315.dll 等を見つけられないため、
                    # 必要な DLL も同じフォルダにコピーする
                    candidate_dirs = []
                    for _dir in (sys.prefix, getattr(sys, "base_prefix", ""),
                                 os.path.dirname(sys.executable)):
                        if _dir and _dir not in candidate_dirs:
                            candidate_dirs.append(_dir)
                    pythonw = ""
                    for _dir in candidate_dirs:
                        _candidate = os.path.join(_dir, "pythonw.exe")
                        if os.path.exists(_candidate):
                            pythonw = _candidate
                            break
                    source = pythonw or sys.executable
                    if not os.path.exists(helper_path):
                        shutil.copyfile(source, helper_path)
                    for _dir in candidate_dirs:
                        for _pattern in ("python*.dll", "vcruntime*.dll"):
                            for _dll in glob.glob(os.path.join(_dir, _pattern)):
                                _dest = os.path.join(DATA_DIR, os.path.basename(_dll))
                                if not os.path.exists(_dest):
                                    try:
                                        shutil.copyfile(_dll, _dest)
                                    except Exception:
                                        pass
                    env["PYTHONHOME"] = sys.prefix
                    env["PATH"] = os.pathsep.join(candidate_dirs + [env.get("PATH", "")])
                    code = (
                        "import sys,ctypes,tkinter as tk;"
                        "pid=int(sys.argv[1]);"
                        "root=tk.Tk();root.title('Focusing');root.geometry('180x40');"
                        "tk.Label(root,text='Focusing').pack(expand=True);"
                        "root.after(300,root.iconify);"
                        "\ndef check():\n"
                        " h=ctypes.windll.kernel32.OpenProcess(0x1000,False,pid)\n"
                        " if not h:\n  root.destroy();return\n"
                        " c=ctypes.c_ulong(0)\n"
                        " ctypes.windll.kernel32.GetExitCodeProcess(h,ctypes.byref(c))\n"
                        " ctypes.windll.kernel32.CloseHandle(h)\n"
                        " if c.value!=259:\n  root.destroy();return\n"
                        " root.after(2000,check)\n"
                        "root.after(2000,check);root.mainloop()\n"
                    )
                    args = [helper_path, "-c", code, str(os.getpid())]
                app["game_time_proc"] = subprocess.Popen(
                    args, cwd=DATA_DIR, env=env,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception as e:
                app["game_time_proc"] = None
                try:
                    with open(os.path.join(DATA_DIR, "gametime.log"), "a", encoding="utf-8") as _f:
                        _f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} 起動失敗: {e}\n")
                except Exception:
                    pass
        elif not want:
            if alive:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            app["game_time_proc"] = None
            # 前回の残りが起動したままだと未使用時にも表示されるため止める。
            # 本体も Focusing.exe なので、名前だけの taskkill は使わない。
            try:
                kill_leftover_game_time_helpers()
            except Exception:
                pass

    def apply_state(target, auto=False, update_only=False):
        """状態を開始 / 切り替え / 文言だけ更新して Discord に反映する。"""
        client_id = validate_id()
        if client_id is None:
            return
        now = time.time()
        new_history_label = history_label_text(prefix_var.get(), content_var.get())
        if app["running"] and not update_only and target != app["state"]:
            prev_state = app["state"]
            accumulate(now)
            if prev_state == STUDY:
                finish_history(now)
                if target == AWAY and app["state_since"] is not None:
                    # 離席前の勉強・作業時間を覚えておき、再開時に続きから数える
                    app["study_elapsed_base"] = max(0.0, now - app["state_since"])
            if target == AWAY and prev_state in (STUDY, BREAK):
                # 離席中はサイクルを一時停止し、戻ったときに残り時間から再開する
                app["cycle_paused_elapsed"] = max(0.0, now - app["cycle_since"]) if app["cycle_since"] else 0.0
                app["cycle_paused_state"] = prev_state
            app["state"] = target
            app["segment_start"] = now
            if prev_state == AWAY and app["cycle_paused_state"] == target \
                    and app["cycle_paused_elapsed"] is not None:
                app["cycle_since"] = now - app["cycle_paused_elapsed"]
                app["cycle_paused_elapsed"] = None
                app["cycle_paused_state"] = None
            else:
                app["cycle_since"] = now
                if target != AWAY:
                    app["cycle_paused_elapsed"] = None
                    app["cycle_paused_state"] = None
            if prev_state == AWAY and target == STUDY:
                app["state_since"] = now - app["study_elapsed_base"]
            else:
                if target == BREAK or prev_state == BREAK:
                    app["study_elapsed_base"] = 0.0
                app["state_since"] = now
            app["discord_start"] = int(app["state_since"])
            if target == STUDY:
                start_history(now, new_history_label)
        elif not app["running"]:
            app["state"] = target
            app["running"] = True
            app["segment_start"] = now
            app["state_since"] = now
            app["cycle_since"] = now
            app["cycle_paused_elapsed"] = None
            app["cycle_paused_state"] = None
            app["study_elapsed_base"] = 0.0
            app["discord_start"] = int(now)
            if target == STUDY:
                start_history(now, new_history_label)
        elif app["state"] == STUDY and new_history_label != app["history_label"]:
            finish_history(now)
            start_history(now, new_history_label)

        details = details_for(app["state"])
        app["ipc_generation"] += 1
        ipc_queue.put(("set", app["ipc_generation"], client_id, details, app["discord_start"], auto))
        status_var.set(f"表示中: {details}")
        sync_game_time_helper()
        refresh_buttons()
        refresh_preview()
        refresh_totals()
        save_all(snapshot=True)

    def do_end():
        if not app["running"]:
            return
        if app["state"] == STUDY:
            finish_history(time.time())
        accumulate()
        app["running"] = False
        app["segment_start"] = None
        app["state_since"] = None
        app["cycle_since"] = None
        app["study_elapsed_base"] = 0.0
        app["ipc_generation"] += 1
        ipc_queue.put(("clear", app["ipc_generation"], None, None, None, False))
        status_var.set("未接続")
        elapsed_var.set("")
        sync_game_time_helper()
        refresh_buttons()
        refresh_preview()
        refresh_totals()
        save_all()

    def switch_mode(new_mode):
        if new_mode == app["mode"]:
            return
        if app["running"] and app["state"] in (STUDY, AWAY):
            return
        sync_cycle_settings()
        now = time.time()
        if app["running"] and app["state"] != STUDY:
            # 休憩・離席中に切り替えたら、一度終了した扱いにする。
            # 次に開始ボタンを押したモードの履歴として残る。
            accumulate(now)
            app["running"] = False
            app["segment_start"] = None
            app["state_since"] = None
            app["cycle_since"] = None
            app["study_elapsed_base"] = 0.0
            app["ipc_generation"] += 1
            ipc_queue.put(("clear", app["ipc_generation"], None, None, None, False))
            status_var.set("未接続")
            elapsed_var.set("")
            sync_game_time_helper()
        was_studying = app["running"] and app["state"] == STUDY
        confirmed = app["history_confirmed"]
        if was_studying:
            finish_history(now)   # 旧モードの履歴として区切る
        store_mode_inputs()
        app["switching_mode"] = True
        app["mode"] = new_mode
        load_cycle_settings()
        load_mode_inputs()
        app["switching_mode"] = False
        if was_studying:
            start_history(now, history_label_text(prefix_var.get(), content_var.get()))
            app["history_confirmed"] = confirmed
        refresh_mode_labels()
        refresh_buttons()
        refresh_preview()
        save_all(snapshot=app["running"])
        if was_studying:
            apply_state(STUDY, update_only=True)

    def selected_history_indices():
        return [app["displayed_history"][i] for i in history_list.curselection()
                if i < len(app["displayed_history"])]

    def do_restore_latest():
        """現在のモードの最新の履歴から内容・詳細を復元する。"""
        latest = None
        for entry in reversed(history):
            if entry.get("mode", MODE_STUDY) == app["mode"]:
                latest = entry
                break
        if latest is None:
            messagebox.showinfo("復元", f"{mode_label()}の履歴がまだありません。")
            return
        label = latest.get("label", "")
        if "-" in label:
            prefix, detail = label.split("-", 1)
        else:
            prefix, detail = label, ""
        prefix_var.set(prefix)
        content_var.set(detail)
        status_var.set("最新の履歴から内容・詳細を復元しました")
        refresh_preview()
        schedule_save()

    def do_restore_history():
        indices = selected_history_indices()
        if len(indices) != 1:
            messagebox.showinfo("内容・詳細を復元", "復元する履歴を1件だけ選択してください。")
            return
        label = history[indices[0]].get("label", "")
        if "-" in label:
            prefix, detail = label.split("-", 1)
        else:
            prefix, detail = label, ""
        prefix_var.set(prefix)
        content_var.set(detail)
        status_var.set("履歴から内容・詳細を復元しました")
        refresh_preview()
        schedule_save()

    def do_delete_history():
        indices = selected_history_indices()
        if not indices:
            messagebox.showinfo("履歴の削除", "削除する履歴を選択してください。\n（Ctrlキーを押しながらクリックすると複数選択できます）")
            return
        old_entries = [dict(history[i]) for i in indices]
        if len(indices) == 1:
            message = f"この履歴を削除しますか？\n\n{format_history_entry(history[indices[0]])}"
        else:
            message = f"選択した{len(indices)}件の履歴を削除しますか？"
        if not messagebox.askyesno("履歴の削除", message):
            return
        for i in sorted(indices, reverse=True):
            del history[i]
        adjust_totals(old_entries, [])
        refresh_history_list()
        save_all(snapshot=app["running"])

    def do_edit_history():
        indices = selected_history_indices()
        if len(indices) != 1:
            messagebox.showinfo("履歴の編集", "編集する履歴を1件だけ選択してください。")
            return
        index = indices[0]
        entry = history[index]
        start_dt = parse_datetime_input(str(entry.get("start", "")).replace("T", " "))
        end_dt = parse_datetime_input(str(entry.get("end", "")).replace("T", " "))
        if start_dt is None or end_dt is None:
            messagebox.showerror("履歴の編集", "この履歴の日時は編集できません。")
            return

        dialog = tk.Toplevel(root)
        dialog.configure(bg=app["ui_bg"])
        dialog.title("履歴を編集")
        dialog.transient(root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=14)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)

        start_var = tk.StringVar(value=start_dt.strftime("%Y/%m/%d %H:%M:%S"))
        end_var = tk.StringVar(value=end_dt.strftime("%Y/%m/%d %H:%M:%S"))
        duration_var = tk.StringVar(value=format_duration(entry.get("seconds", 0)))
        label_var = tk.StringVar(value=entry.get("label", ""))
        entry_mode_var = tk.StringVar(value=entry.get("mode", MODE_STUDY))
        end_mode_var = tk.StringVar(value="end")

        ttk.Label(body, text="開始日時").grid(row=0, column=0, sticky="e", pady=3)
        ttk.Entry(body, textvariable=start_var, width=24).grid(row=0, column=1, sticky="ew", pady=3)
        radiobutton(body, text="終了日時", value="end", variable=end_mode_var).grid(row=1, column=0, sticky="e", pady=3)
        end_entry = ttk.Entry(body, textvariable=end_var, width=24)
        end_entry.grid(row=1, column=1, sticky="ew", pady=3)
        radiobutton(body, text="時間", value="duration", variable=end_mode_var).grid(row=2, column=0, sticky="e", pady=3)
        duration_entry = ttk.Entry(body, textvariable=duration_var, width=24)
        duration_entry.grid(row=2, column=1, sticky="ew", pady=3)
        muted_label(body, text="日時は 2026/12/18 15:00:00、時間は 1:30:00（時:分:秒）の形式で入力してください。").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(2, 6))
        ttk.Label(body, text="内容-詳細").grid(row=4, column=0, sticky="e", pady=3)
        ttk.Entry(body, textvariable=label_var, width=24).grid(row=4, column=1, sticky="ew", pady=3)
        ttk.Label(body, text="モード").grid(row=5, column=0, sticky="e", pady=3)
        mode_row = ttk.Frame(body)
        mode_row.grid(row=5, column=1, sticky="w", pady=3)
        for m in (MODE_STUDY, MODE_WORK):
            radiobutton(mode_row, text=MODE_LABELS[m], value=m, variable=entry_mode_var).pack(side="left", padx=(0, 12))

        def sync_end_mode(*_):
            end_entry.configure(state="normal" if end_mode_var.get() == "end" else "disabled")
            duration_entry.configure(state="normal" if end_mode_var.get() == "duration" else "disabled")
        end_mode_var.trace_add("write", sync_end_mode)
        sync_end_mode()

        def do_save():
            new_start = parse_datetime_input(start_var.get())
            if new_start is None:
                messagebox.showerror("入力エラー", "開始日時を 2026/12/18 15:00:00 の形式で入力してください。", parent=dialog)
                return
            if end_mode_var.get() == "end":
                new_end = parse_datetime_input(end_var.get())
                if new_end is None:
                    messagebox.showerror("入力エラー", "終了日時を 2026/12/18 15:00:00 の形式で入力してください。", parent=dialog)
                    return
                seconds = (new_end - new_start).total_seconds()
                if seconds <= 0:
                    messagebox.showerror("入力エラー", "終了日時は開始日時より後にしてください。", parent=dialog)
                    return
            else:
                seconds = parse_duration_input(duration_var.get())
                if seconds is None:
                    messagebox.showerror("入力エラー", "時間を 1:30:00（時:分:秒）の形式で入力してください。", parent=dialog)
                    return
                new_end = new_start + datetime.timedelta(seconds=seconds)
            new_label = label_var.get().strip() or f"{MODE_LABELS[entry_mode_var.get()]}中"
            if "-" in new_label:
                new_prefix, new_detail = new_label.split("-", 1)
            else:
                new_prefix, new_detail = new_label, ""
            new_entry = {
                "start": new_start.isoformat(timespec="seconds"),
                "end": new_end.isoformat(timespec="seconds"),
                "seconds": round(seconds, 1),
                "label": new_label,
                "mode": entry_mode_var.get(),
                "edited": True,
                "prefix": new_prefix.strip(),
                "detail": new_detail.strip(),
            }
            old_entry = dict(history[index])
            history[index] = new_entry
            history.sort(key=lambda e: e["start"])
            adjust_totals([old_entry], [new_entry])
            refresh_history_list()
            save_all(snapshot=app["running"])
            dialog.destroy()

        buttons = ttk.Frame(body)
        buttons.grid(row=6, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="キャンセル", command=dialog.destroy).pack(side="right")
        ttk.Button(buttons, text="保存", command=do_save).pack(side="right", padx=(0, 8))
        dialog.grab_set()
        dialog.focus_set()

    def do_export_history():
        entries = [e for e in history if e.get("mode", MODE_STUDY) == app["mode"]]
        if not entries:
            messagebox.showinfo("履歴の書き出し", f"{mode_label()}の履歴がまだありません。")
            return
        path = filedialog.asksaveasfilename(
            title="履歴を書き出す",
            defaultextension=".csv",
            filetypes=[("CSVファイル", "*.csv")],
            initialfile=f"履歴_{mode_label()}_{datetime.datetime.now():%Y%m%d}.csv",
        )
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow(["開始時刻", "終了時刻", "時間", "内容", "詳細", "備考"])
                for entry in entries:  # 古い順
                    try:
                        start = datetime.datetime.fromisoformat(str(entry.get("start", "")))
                        end = datetime.datetime.fromisoformat(str(entry.get("end", "")))
                        start_text = f"{start:%Y/%m/%d %H:%M:%S}"
                        end_text = f"{end:%Y/%m/%d %H:%M:%S}"
                    except ValueError:
                        start_text = str(entry.get("start", ""))
                        end_text = str(entry.get("end", ""))
                    prefix = str(entry.get("prefix", "")).strip()
                    detail = str(entry.get("detail", "")).strip()
                    if not prefix and not detail:
                        label = str(entry.get("label", ""))
                        if "-" in label:
                            prefix, detail = (part.strip() for part in label.split("-", 1))
                        else:
                            prefix = label
                    writer.writerow([
                        start_text,
                        end_text,
                        format_duration(float(entry.get("seconds", 0) or 0)),
                        prefix,
                        detail,
                        "編集済み" if entry.get("edited") else "",
                    ])
        except OSError as e:
            messagebox.showerror("履歴の書き出し", f"書き出せませんでした。\n{e}")
            return
        messagebox.showinfo("履歴の書き出し", f"{mode_label()}の履歴{len(entries)}件を書き出しました。\n{path}")

    def do_choose_color():
        dialog = tk.Toplevel(root)
        dialog.configure(bg=app["ui_bg"])
        dialog.title("メインカラーを変更")
        dialog.transient(root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=14)
        body.pack(fill="both", expand=True)

        hex_var = tk.StringVar(value=app["main_color"])
        preview = tk.Label(body, text="プレビュー", width=28, height=2)
        preview.grid(row=0, column=0, columnspan=6, sticky="ew", pady=(0, 10))

        palette = ["#f0f0f0", "#ffffff", "#ffe9ec", "#ffd6dd", "#ffe8cc", "#fff3bf",
                   "#e6f4ea", "#d3f9d8", "#e7f5ff", "#d0ebff", "#e5dbff", "#f3d9fa",
                   "#868e96", "#495057", "#212529", "#1971c2", "#2b8a3e", "#e8590c"]
        syncing = {"value": False}
        sliders = {}

        def set_color(color, from_slider=False):
            color = normalize_hex_color(color)
            if color is None:
                return
            hex_var.set(color)
            preview.configure(bg=color, fg=contrast_text_color(color))
            if not from_slider:
                syncing["value"] = True
                for i, key in enumerate(("r", "g", "b")):
                    sliders[key].set(int(color[1 + i * 2:3 + i * 2], 16))
                syncing["value"] = False

        for i, color in enumerate(palette):
            tk.Button(body, bg=color, width=4, height=2, relief="groove",
                      command=lambda c=color: set_color(c)).grid(row=1 + i // 6, column=i % 6, padx=2, pady=2)

        slider_frame = ttk.Frame(body)
        slider_frame.grid(row=4, column=0, columnspan=6, sticky="ew", pady=(10, 0))
        slider_frame.columnconfigure(1, weight=1)
        for row, (key, label) in enumerate((("r", "赤"), ("g", "緑"), ("b", "青"))):
            ttk.Label(slider_frame, text=label).grid(row=row, column=0, sticky="e", padx=(0, 6))
            scale = ttk.Scale(slider_frame, from_=0, to=255, orient="horizontal")
            scale.grid(row=row, column=1, sticky="ew")
            sliders[key] = scale

        def on_slider(_value=None):
            if syncing["value"]:
                return
            color = "#" + "".join(f"{round(sliders[k].get()):02x}" for k in ("r", "g", "b"))
            set_color(color, from_slider=True)
        for scale in sliders.values():
            scale.configure(command=on_slider)

        hex_row = ttk.Frame(body)
        hex_row.grid(row=5, column=0, columnspan=6, sticky="ew", pady=(10, 0))
        ttk.Label(hex_row, text="カラーコード").pack(side="left")
        hex_entry = ttk.Entry(hex_row, textvariable=hex_var, width=12)
        hex_entry.pack(side="left", padx=(6, 0))
        hex_entry.bind("<Return>", lambda _e: set_color(hex_var.get()))
        hex_entry.bind("<FocusOut>", lambda _e: set_color(hex_var.get()))

        def do_apply():
            color = normalize_hex_color(hex_var.get())
            if color is None:
                messagebox.showerror("入力エラー", "カラーコードを #rrggbb の形式で入力してください。", parent=dialog)
                return
            apply_main_color(color)
            save_all(snapshot=app["running"])
            dialog.destroy()

        buttons = ttk.Frame(body)
        buttons.grid(row=6, column=0, columnspan=6, sticky="ew", pady=(12, 0))
        ttk.Button(buttons, text="デフォルト色に戻す",
                   command=lambda: set_color(DEFAULT_MAIN_COLOR)).pack(side="left")
        ttk.Button(buttons, text="キャンセル", command=dialog.destroy).pack(side="right")
        ttk.Button(buttons, text="決定", command=do_apply).pack(side="right", padx=(0, 8))

        set_color(app["main_color"])
        dialog.grab_set()
        dialog.focus_set()

    def do_update():
        apply_state(app["state"], update_only=True)

    def cycle_duration(state):
        if state == STUDY:
            return parse_minutes(study_minutes_var.get())
        if state == BREAK:
            return parse_minutes(break_minutes_var.get())
        return None

    def tick():
        root.after(500, tick)
        app["tick_count"] += 1
        now = time.time()
        now_var.set(datetime.datetime.now().strftime("%Y年%m月%d日 %H:%M:%S"))

        current_day = totals_day(datetime.datetime.now(), int(reset_hour_var.get()))
        if current_day != app["totals_day"]:
            if app["running"] and app["state"] == STUDY and app["history_start"] is not None:
                boundary = datetime.datetime.combine(
                    datetime.date.fromisoformat(current_day),
                    datetime.time(hour=int(reset_hour_var.get())),
                ).timestamp()
                label = app["history_label"]
                confirmed = app["history_confirmed"]
                finish_history(boundary)
                start_history(boundary, label)
                app["history_confirmed"] = confirmed
            accumulate(now)
            for key in totals:
                totals[key] = 0.0
            if app["running"]:
                app["segment_start"] = now
            app["totals_day"] = current_day
            refresh_totals()
            save_all()

        if app["running"] and app["state_since"] is not None:
            elapsed = now - app["state_since"]
            state_label = f"{mode_label()}中" if app["state"] == STUDY else STATE_LABELS[app["state"]]
            elapsed_var.set(f"{state_label} {format_duration(elapsed)} ")
        refresh_totals()

        if not cycle_enabled_var.get():
            countdown_var.set("サイクル: オフ")
        elif not app["running"]:
            countdown_var.set(f"{mode_label()}を開始すると自動で切り替わります。")
        elif app["state"] == AWAY:
            countdown_var.set(f"サイクル: 離席中は一時停止（{mode_label()}か休憩に戻ると再開します）")
        else:
            duration = cycle_duration(app["state"])
            if duration is None:
                countdown_var.set("サイクル: 時間は 0 より大きい数字（分）で入力してください")
            else:
                elapsed = now - app["cycle_since"] if app["cycle_since"] else 0
                remaining = duration - elapsed
                next_state = BREAK if app["state"] == STUDY else STUDY
                if remaining <= 0:
                    apply_state(next_state, auto=True)
                else:
                    remaining = max(0, int(remaining + 0.999))
                    next_label = "再開" if next_state == STUDY else "休憩"
                    countdown_var.set(
                        f"サイクル: {next_label}まで {remaining // 60}:{remaining % 60:02d}")

        if app["running"] and app["tick_count"] % 20 == 0:
            save_all(snapshot=True)

    # ---------------------------------------------------------------- wiring
    def toggle_topmost(_event=None):
        app["topmost"] = not app["topmost"]
        root.attributes("-topmost", app["topmost"])
        draw_switch()
        save_all(snapshot=app["running"])

    def on_opacity_event(event):
        x0, x1 = 12, 128
        ratio = min(1.0, max(0.0, (event.x - x0) / (x1 - x0)))
        app["opacity"] = round(40 + ratio * 60)
        try:
            root.attributes("-alpha", app["opacity"] / 100)
        except tk.TclError:
            pass
        draw_opacity_slider()
        schedule_save()

    switch_canvas.bind("<Button-1>", toggle_topmost)
    topmost_label.bind("<Button-1>", toggle_topmost)
    opacity_canvas.bind("<Button-1>", on_opacity_event)
    opacity_canvas.bind("<B1-Motion>", on_opacity_event)
    for m, btn in mode_btns.items():
        btn.configure(command=lambda mm=m: switch_mode(mm))
    keep_mode_var.trace_add("write", lambda *_: save_all(snapshot=app["running"]))
    id_toggle_btn.configure(command=toggle_id)
    cycle_toggle_btn.configure(command=make_toggle(cycle_collapsed))
    history_toggle_btn.configure(command=make_toggle(history_collapsed))
    reset_toggle_btn.configure(command=toggle_reset)
    for state, btn in state_btns.items():
        btn.configure(command=lambda s=state: apply_state(s))
    update_btn.configure(command=do_update)
    end_btn.configure(command=do_end)
    restore_history_btn.configure(command=do_restore_history)
    restore_latest_btn.configure(command=do_restore_latest)
    edit_history_btn.configure(command=do_edit_history)
    delete_history_btn.configure(command=do_delete_history)
    export_history_btn.configure(command=do_export_history)
    history_list.bind("<Double-Button-1>", lambda _e: do_restore_history())
    color_btn.configure(command=do_choose_color)

    def do_copy_memo():
        text = memo_text.get("1.0", "end-1c")
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        status_var.set("メモをコピーしました")

    memo_copy_btn.configure(command=do_copy_memo)

    def record_memo_change():
        text = memo_text.get("1.0", "end-1c")
        if text != memo_current[app["mode"]]:
            history_stack = memo_undo_history[app["mode"]]
            history_stack.append(memo_current[app["mode"]])
            del history_stack[:-20]
            memo_current[app["mode"]] = text

    def do_undo_memo(_event=None):
        record_memo_change()
        history_stack = memo_undo_history[app["mode"]]
        if not history_stack:
            return "break"
        text = history_stack.pop()
        memo_text.delete("1.0", "end")
        if text:
            memo_text.insert("1.0", text)
        memo_current[app["mode"]] = text
        memo_by_mode[app["mode"]] = text
        schedule_save()
        return "break"

    memo_undo_btn.configure(command=do_undo_memo)
    memo_text.bind("<Control-z>", do_undo_memo)
    memo_text.bind("<Control-Z>", do_undo_memo)
    # 日本語入力の変換中 (IME) に <<Modified>> 処理が割り込むと変換中の文字が
    # 表示されなくなるため、保存はキー入力後の遅延保存とフォーカス外し時のみ行う
    def on_memo_key_release(_event=None):
        record_memo_change()
        schedule_save()

    memo_text.bind("<KeyRelease>", on_memo_key_release)
    memo_text.bind("<FocusOut>", lambda _e: save_all(snapshot=app["running"]))

    def on_enter(_event=None):
        if app["running"]:
            do_update()
        else:
            apply_state(STUDY)

    prefix_entry.bind("<Return>", on_enter)
    content_entry.bind("<Return>", on_enter)

    def on_reset_hour_change(*_):
        hour = int(reset_hour_var.get())
        app["totals_day"] = totals_day(datetime.datetime.now(), hour)
        recompute_study_total()
        refresh_totals()
        apply_collapsibles()
        save_all(snapshot=app["running"])

    reset_hour_var.trace_add("write", on_reset_hour_change)
    prefix_var.trace_add("write", refresh_preview)
    content_var.trace_add("write", refresh_preview)
    for var in (cycle_enabled_var, cycle_sound_var, study_minutes_var, break_minutes_var, cycle_keep_var):
        var.trace_add("write", lambda *_: save_all(snapshot=app["running"]))

    apply_main_color(app["main_color"])
    root.bind("<Map>", lambda _e: root.after(
        50, lambda: apply_titlebar_color(app["main_color"], contrast_text_color(app["main_color"]))), add="+")
    root.attributes("-topmost", app["topmost"])
    try:
        root.attributes("-alpha", app["opacity"] / 100)
    except tk.TclError:
        pass
    refresh_mode_labels()
    refresh_preview()
    refresh_buttons()
    refresh_totals()
    now_var.set(datetime.datetime.now().strftime("%Y年%m月%d日 %H:%M:%S"))
    root.after(500, tick)

    def on_close():
        if app["running"]:
            if app["state"] == STUDY:
                finish_history(time.time())
            accumulate()
            app["running"] = False
        sync_game_time_helper()
        save_all()
        app["ipc_generation"] += 1
        ipc_queue.put(("clear", app["ipc_generation"], None, None, None, False))
        root.after(300, root.destroy)

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


def game_time_helper(parent_pid):
    """Discord のゲーム時間に加算させるための待機プロセス。

    勉強・作業中だけ起動し、休憩・離席・終了で止める。
    Discord の追加候補にアプリ本体と別に出るよう、専用の小さい
    ウィンドウ (タイトル「Focusing」) を持つ。
    """
    import tkinter as tk
    root = tk.Tk()
    root.title("Focusing")
    root.geometry("180x40")
    tk.Label(root, text="Focusing").pack(expand=True)
    root.after(300, root.iconify)

    def check_parent():
        try:
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, parent_pid)
            if not handle:
                root.destroy()
                return
            code = ctypes.c_ulong(0)
            ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(handle)
            if code.value != 259:  # STILL_ACTIVE 以外は親が終了している
                root.destroy()
                return
        except Exception:
            root.destroy()
            return
        root.after(2000, check_parent)

    root.after(2000, check_parent)
    root.mainloop()


if __name__ == "__main__":
    if "--gametime-helper" in sys.argv:
        _idx = sys.argv.index("--gametime-helper")
        game_time_helper(int(sys.argv[_idx + 1]) if len(sys.argv) > _idx + 1 else 0)
        raise SystemExit(0)
    print("Discord Study Status v5.6.1 starting...", flush=True)
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
        print()
        print("An error occurred. Please send a screenshot of this window.")
        try:
            input("Press Enter to close...")
        except EOFError:
            pass
        raise SystemExit(1)
