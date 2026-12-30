import ctypes
from ctypes import wintypes
import json
import os
import re
import sys
import threading
import time

try:
    import winreg
except ImportError:
    winreg = None

import keyboard
import pyperclip
import requests
import uiautomation as auto

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QConicalGradient,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


# ==========================================
# APP PATHS, .ENV LOADER & LOGGING
# ==========================================
APP_NAME = "OutlookGlassReplyOverlay"
STARTUP_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def get_app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def load_local_env():
    """Loads KEY=VALUE pairs from a .env file next to the script (needed for silent Windows startup)."""
    env_path = os.path.join(get_app_dir(), ".env")
    if not os.path.isfile(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key:
                    os.environ.setdefault(key, val)
    except Exception:
        pass


def log(msg: str):
    """Safe print that never crashes when running silently under pythonw.exe."""
    if sys.stdout is not None:
        try:
            print(msg, flush=True)
        except Exception:
            pass


load_local_env()

# ==========================================
# CONFIGURATION
# ==========================================
LLM_API_URL = os.getenv("LLM_API_URL", "https://openrouter.ai/api/v1/chat/completions")
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
LLM_MODEL = os.getenv("LLM_MODEL", "openrouter/free")

HOTKEY_MANUAL_OPEN = "ctrl+alt+r"
HOTKEY_SPELL_FIX = "ctrl+alt+f"

LANGUAGETOOL_URL = "https://api.languagetool.org/v2/check"
SPELLING_ONLY = True
REPLY_ARM_WINDOW_SEC = 6.0

_tls = threading.local()


def get_http_session() -> requests.Session:
    if not hasattr(_tls, "session"):
        _tls.session = requests.Session()
    return _tls.session


# ==========================================
# WINDOWS STARTUP & SINGLE-INSTANCE HELPERS
# ==========================================
def acquire_single_instance_mutex():
    """Prevents launching multiple background copies fighting over hotkeys."""
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, f"{APP_NAME}_SingleInstance_Mutex")
    ERROR_ALREADY_EXISTS = 183
    if ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        return None
    return mutex


def get_startup_command() -> str:
    """Returns a windowless launch command for Windows Registry Run key."""
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}"'

    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    pythonw = os.path.join(exe_dir, "pythonw.exe")
    launcher = pythonw if os.path.isfile(pythonw) else os.path.abspath(sys.executable)
    script_path = os.path.abspath(__file__)
    return f'"{launcher}" "{script_path}"'


def is_startup_enabled() -> bool:
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_startup_enabled(enable: bool) -> bool:
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, get_startup_command())
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


def create_tray_icon() -> QIcon:
    """Draws a crisp monochrome white sparkle tray icon in memory (no external .ico file needed)."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)

    # Dark circular badge with subtle white ring
    p.setBrush(QColor(22, 24, 29, 245))
    p.setPen(QPen(QColor(255, 255, 255, 220), 3.0))
    p.drawEllipse(QRectF(4, 4, 56, 56))

    # Crisp 4-point white AI star
    star = QPainterPath()
    cx, cy = 32.0, 32.0
    outer, inner = 16.5, 4.2
    star.moveTo(cx, cy - outer)
    star.quadTo(cx + inner, cy - inner, cx + outer, cy)
    star.quadTo(cx + inner, cy + inner, cx, cy + outer)
    star.quadTo(cx - inner, cy + inner, cx - outer, cy)
    star.quadTo(cx - inner, cy - inner, cx, cy - outer)
    star.closeSubpath()

    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 255, 255, 248))
    p.drawPath(star)
    p.end()
    return QIcon(pm)


# ==========================================
# SPELL-CHECK & STREAMING AI GENERATOR
# ==========================================
def fix_spelling(text: str):
    """Uses LanguageTool's free API to fix misspelled words in place."""
    if not text.strip():
        return text, []

    resp = get_http_session().post(
        LANGUAGETOOL_URL,
        data={"text": text, "language": "en-US"},
        timeout=8,
    )
    resp.raise_for_status()
    matches = resp.json().get("matches", [])

    valid = []
    for m in matches:
        replacements = m.get("replacements", [])
        if not replacements:
            continue
        rule = m.get("rule", {})
        issue_type = rule.get("issueType", "")
        cat_id = rule.get("category", {}).get("id", "")

        if SPELLING_ONLY:
            if issue_type != "misspelling" and cat_id != "TYPOS":
                continue
        else:
            if cat_id in ("STYLE", "WHITESPACE", "TYPOGRAPHY"):
                continue
        valid.append(m)

    valid.sort(key=lambda m: m["offset"], reverse=True)
    fixed = text
    changes = []
    last_start = len(text)

    for m in valid:
        start = m["offset"]
        end = start + m["length"]
        if end > last_start:
            continue
        orig = fixed[start:end]
        repl = m["replacements"][0]["value"]
        if orig != repl:
            fixed = fixed[:start] + repl + fixed[end:]
            changes.append(f"{orig} -> {repl}")
            last_start = start

    changes.reverse()
    return fixed, changes


def stream_reply_base(email_text: str, tone: str, steer: str, on_chunk, is_cancelled_fn):
    """Streams an email reply base token-by-token from OpenRouter, respecting optional steer direction."""
    if not email_text.strip() and not steer.strip():
        msg = "Couldn't read this email's body automatically. Type a direction below or copy the email and press Ctrl+Alt+R."
        on_chunk(msg)
        return msg

    if not LLM_API_KEY or LLM_API_KEY == "YOUR_API_KEY_HERE":
        note = f" (Steer: {steer})" if steer.strip() else ""
        demo = (
            "Hi,\n\n"
            f"Thanks for reaching out. I received your message and will follow up shortly.{note}\n\n"
            "Best,\n[Your Name]\n\n"
            "(Add LLM_API_KEY to .env or run `python setup_key.py` to stream live OpenRouter replies.)"
        )
        for word in demo.split(" "):
            if is_cancelled_fn():
                return ""
            on_chunk(word + " ")
            time.sleep(0.014)
        return demo

    system_prompt = (
        "You draft concise, natural email reply starters. "
        "Reply specifically to the most recent incoming email provided below. "
        "If the user provides a specific direction/instruction, follow it closely. "
        "Output ONLY the reply body ready to paste into Outlook—no subject line, "
        "no markdown, no quotes, and no commentary. "
        "Use short placeholders like [Date] or [Your Name] only when needed."
    )
    steer_block = f"\nUser's specific direction for this reply: {steer.strip()}" if steer.strip() else ""
    email_block = email_text[:4000] if email_text.strip() else "(No incoming email body captured—draft directly from the user's direction.)"
    user_prompt = f"Tone: {tone}{steer_block}\n\nEmail to reply to:\n{email_block}"

    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
        "HTTP-Referer": "http://localhost",
        "X-Title": "Outlook Reply Overlay",
    }
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.35,
        "max_tokens": 240,
        "stream": True,
    }

    full_parts = []
    try:
        with get_http_session().post(
            LLM_API_URL, headers=headers, json=payload, stream=True, timeout=20
        ) as resp:
            resp.raise_for_status()
            for raw_line in resp.iter_lines(decode_unicode=True):
                if is_cancelled_fn():
                    return ""
                if not raw_line or not raw_line.startswith("data:"):
                    continue
                data_str = raw_line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk_json = json.loads(data_str)
                    delta = chunk_json["choices"][0].get("delta", {})
                    piece = delta.get("content", "")
                    if piece:
                        full_parts.append(piece)
                        on_chunk(piece)
                except Exception:
                    continue
    except Exception as exc:
        err = f"[OpenRouter request failed: {exc}]"
        on_chunk(err)
        return err

    return "".join(full_parts).strip()


# ==========================================
# WINDOWS & ACCURATE EMAIL EXTRACTION
# ==========================================
UI_NOISE_EXACT = {
    "send", "discard", "reply", "reply all", "forward", "to", "cc", "bcc",
    "from", "attach", "insert", "options", "format text", "draft", "saved",
    "undo", "redo", "bold", "italic", "underline", "more options", "more actions",
    "show more", "show less", "close", "pop out", "expand", "collapse",
    "type / to insert files and more", "add a subject", "signature", "encrypt",
    "sensitivity", "check accessibility", "editor", "copilot", "draft with copilot",
}

SKIP_CONTROL_TYPES = {
    "ToolBarControl",
    "MenuBarControl",
    "MenuControl",
    "MenuItemControl",
    "ButtonControl",
    "SplitButtonControl",
    "ComboBoxControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "TabControl",
    "TabItemControl",
    "ScrollBarControl",
    "SliderControl",
    "ThumbControl",
    "ImageControl",
    "TreeControl",
    "TreeItemControl",
}


def wait_keys_released(keys):
    deadline = time.time() + 0.7
    while time.time() < deadline:
        if not any(keyboard.is_pressed(k) for k in keys):
            break
        time.sleep(0.02)
    time.sleep(0.03)


def get_process_name_for_hwnd(hwnd: int) -> str:
    if not hwnd:
        return ""
    pid = ctypes.c_ulong()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid.value)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(260)
        size = ctypes.c_ulong(260)
        if ctypes.windll.kernel32.QueryFullProcessImageNameW(
            handle, 0, buf, ctypes.byref(size)
        ):
            return os.path.basename(buf.value).lower()
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    return ""


def get_dpi_scale_for_hwnd(hwnd: int) -> float:
    try:
        if hwnd and hasattr(ctypes.windll.user32, "GetDpiForWindow"):
            dpi = ctypes.windll.user32.GetDpiForWindow(hwnd)
            if dpi > 0:
                return dpi / 96.0
    except Exception:
        pass
    screen = QApplication.primaryScreen()
    return (screen.devicePixelRatio() if screen else 1.0) or 1.0


def is_outlook_window(hwnd: int, win_title: str = "") -> bool:
    proc = get_process_name_for_hwnd(hwnd)
    return proc in ("olk.exe", "outlook.exe") or "outlook" in win_title.lower()


def _safe_runtime_id(ctrl):
    try:
        rid = ctrl.GetRuntimeId()
        return tuple(rid) if rid else None
    except Exception:
        return None


def _read_control_text(ctrl) -> str:
    try:
        tp = ctrl.GetTextPattern()
        if tp:
            txt = tp.DocumentRange.GetText(4500)
            if txt and txt.strip():
                return txt.strip()
    except Exception:
        pass
    try:
        vp = ctrl.GetValuePattern()
        if vp and vp.Value and vp.Value.strip():
            return vp.Value.strip()
    except Exception:
        pass
    return ""


def _control_is_readonly(ctrl) -> bool:
    try:
        vp = ctrl.GetValuePattern()
        if vp and vp.IsReadOnly:
            return True
    except Exception:
        pass
    return False


def _clean_text_block(text: str) -> str:
    lines = []
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if not line:
            continue
        if line.lower() in UI_NOISE_EXACT:
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _extract_via_classic_outlook_com():
    try:
        import pythoncom
        import win32com.client
    except Exception:
        return "", ""

    try:
        pythoncom.CoInitialize()
        outlook = win32com.client.GetActiveObject("Outlook.Application")

        insp = outlook.ActiveInspector()
        if insp is not None:
            item = insp.CurrentItem
            subj = (getattr(item, "Subject", "") or "").strip()
            to_field = (getattr(item, "To", "") or "").strip()
            body = (getattr(item, "Body", "") or "").strip()
            if body:
                label = subj or to_field
                ctx = f"Subject: {subj}\nReplying to: {to_field}\n\n{body[:3800]}"
                return label, ctx

        exp = outlook.ActiveExplorer()
        if exp is not None:
            inline = getattr(exp, "ActiveInlineResponse", None)
            if inline is not None:
                subj = (getattr(inline, "Subject", "") or "").strip()
                to_field = (getattr(inline, "To", "") or "").strip()
                body = (getattr(inline, "Body", "") or "").strip()
                if body:
                    label = subj or to_field
                    ctx = f"Subject: {subj}\nReplying to: {to_field}\n\n{body[:3800]}"
                    return label, ctx

            sel = exp.Selection
            if sel is not None and sel.Count >= 1:
                item = sel.Item(1)
                subj = (getattr(item, "Subject", "") or "").strip()
                sender = (getattr(item, "SenderName", "") or "").strip()
                body = (getattr(item, "Body", "") or "").strip()
                if body:
                    label = subj or sender
                    ctx = f"Subject: {subj}\nFrom: {sender}\n\n{body[:3800]}"
                    return label, ctx
    except Exception:
        pass
    finally:
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass
    return "", ""


def _find_reading_pane_container(focused_ctrl, reply_rect):
    reply_w = reply_rect.right - reply_rect.left
    best = focused_ctrl
    cur = focused_ctrl

    for _ in range(12):
        try:
            parent = cur.GetParentControl()
        except Exception:
            break
        if not parent:
            break

        ctype = parent.ControlTypeName or ""
        if ctype == "WindowControl":
            pr = parent.BoundingRectangle
            if pr and (pr.right - pr.left) <= reply_w + 260:
                best = parent
            break

        pr = parent.BoundingRectangle
        if not pr:
            cur = parent
            continue

        pw = pr.right - pr.left
        if pr.left < reply_rect.left - 170:
            break
        if pw > reply_w + 280:
            break

        best = parent
        cur = parent

    return best


def _collect_reading_pane_blocks(container, focused_rid, reply_rect):
    col_left = reply_rect.left - 160
    col_right = reply_rect.right + 160
    reply_w = reply_rect.right - reply_rect.left

    blocks = []
    seen_texts = set()
    visited = 0
    max_nodes = 320

    def walk(node, depth: int):
        nonlocal visited
        if visited >= max_nodes or depth > 14 or not node:
            return
        visited += 1

        rid = _safe_runtime_id(node)
        if focused_rid is not None and rid == focused_rid:
            return

        ctype = node.ControlTypeName or ""
        if ctype in SKIP_CONTROL_TYPES:
            return

        try:
            if getattr(node, "IsOffscreen", False):
                return
        except Exception:
            pass

        r = node.BoundingRectangle
        if r:
            w = r.right - r.left
            h = r.bottom - r.top
            if w < 10 or h < 8:
                return
            if r.right <= reply_rect.left + 15 or r.left < col_left or r.left > col_right:
                return
            if ctype == "ListControl":
                lname = (node.Name or "").lower()
                if any(k in lname for k in ("message list", "inbox", "folder", "mail list")):
                    return

        nname = (node.Name or "").strip()
        nlower = nname.lower()
        if ctype in ("PaneControl", "GroupControl") and any(
            k in nlower for k in ("formatting", "compose toolbar", "ribbon", "command bar")
        ):
            return

        if ctype == "DocumentControl" and r and (r.right - r.left) <= reply_w + 260:
            doc_txt = _clean_text_block(_read_control_text(node))
            if len(doc_txt) >= 15 and doc_txt not in seen_texts:
                seen_texts.add(doc_txt)
                blocks.append((r.top, doc_txt, True))
                return

        if ctype == "TextControl" and r:
            txt = _clean_text_block(nname)
            if len(txt) >= 3 and txt not in seen_texts:
                inside_reply = (
                    r.top >= reply_rect.top - 4
                    and r.bottom <= reply_rect.bottom + 4
                    and r.left >= reply_rect.left - 4
                    and r.right <= reply_rect.right + 4
                )
                if not inside_reply:
                    seen_texts.add(txt)
                    blocks.append((r.top, txt, False))
            return

        try:
            children = node.GetChildren()
        except Exception:
            return
        for child in children:
            if visited >= max_nodes:
                break
            walk(child, depth + 1)

    walk(container, 0)
    blocks.sort(key=lambda item: item[0])

    doc_texts = [t for _, t, is_doc in blocks if is_doc]
    final_lines = []
    for _, txt, is_doc in blocks:
        if not is_doc and any(txt in dt for dt in doc_texts):
            continue
        final_lines.append(txt)

    return final_lines


def extract_active_reply_email(focused_ctrl, hwnd: int):
    proc = get_process_name_for_hwnd(hwnd)

    if proc == "outlook.exe":
        label, ctx = _extract_via_classic_outlook_com()
        if ctx:
            return label[:42], ctx

    if focused_ctrl:
        editor_txt = _clean_text_block(_read_control_text(focused_ctrl))
        if len(editor_txt) >= 40:
            subj_match = re.search(r"(?im)^subject:\s*(.+)$", editor_txt)
            from_match = re.search(r"(?im)^from:\s*(.+)$", editor_txt)
            label = (
                (subj_match.group(1).strip() if subj_match else "")
                or (from_match.group(1).strip() if from_match else "")
                or editor_txt.splitlines()[0]
            )
            return label[:42], editor_txt[:4000]

    if focused_ctrl and focused_ctrl.BoundingRectangle:
        reply_rect = focused_ctrl.BoundingRectangle
        focused_rid = _safe_runtime_id(focused_ctrl)
        container = _find_reading_pane_container(focused_ctrl, reply_rect)
        lines = _collect_reading_pane_blocks(container, focused_rid, reply_rect)

        if lines:
            subject_guess = ""
            for line in lines[:5]:
                if 3 <= len(line) <= 110 and "\n" not in line:
                    subject_guess = line
                    break

            joined = "\n\n".join(lines).strip()
            if len(joined) > 3800:
                head = f"Subject: {subject_guess}\n\n" if subject_guess else ""
                joined = head + joined[-(3800 - len(head)):]

            return subject_guess[:42], joined[:4000]

    return "", ""


def _is_reply_button_control(ctrl) -> bool:
    cur = ctrl
    for _ in range(5):
        if not cur:
            break
        ctype = cur.ControlTypeName or ""
        name = (cur.Name or "").strip().lower()
        auto_id = (getattr(cur, "AutomationId", "") or "").strip().lower()
        help_txt = (getattr(cur, "HelpText", "") or "").strip().lower()

        if ctype in (
            "ButtonControl",
            "MenuItemControl",
            "SplitButtonControl",
            "HyperlinkControl",
            "TextControl",
            "ImageControl",
        ):
            for field in (name, auto_id, help_txt):
                if not field:
                    continue
                if "auto" in field or "reply base" in field or "forward" in field:
                    continue
                if (
                    field == "reply"
                    or field.startswith("reply ")
                    or field.startswith("reply(")
                    or "reply all" in field
                    or "replyall" in field
                    or "reply_all" in field
                ):
                    return True
        try:
            cur = cur.GetParentControl()
        except Exception:
            break
    return False


# ==========================================
# QT SIGNALS & STRICT REPLY-ONLY WATCHER
# ==========================================
class AppSignals(QObject):
    open_overlay = Signal(object, str, str, int)
    stream_chunk = Signal(int, str)
    stream_done = Signal(int, str)
    spell_updated = Signal(int, str, str)
    toast_message = Signal(str)


class OutlookReplyWatcher(threading.Thread):
    def __init__(self, signals: AppSignals, is_overlay_visible_fn):
        super().__init__(daemon=True)
        self.signals = signals
        self.is_overlay_visible_fn = is_overlay_visible_fn
        self.enabled = True
        self._lock = threading.Lock()
        self.reply_armed_until = 0.0
        self.pre_reply_runtime_id = None
        self.mouse_was_down = False

    def arm_from_hotkey(self):
        if not self.enabled:
            return
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd or not is_outlook_window(hwnd):
            return
        threading.Thread(target=self._record_arm, daemon=True).start()

    def _record_arm(self):
        pre_rid = None
        try:
            with auto.UIAutomationInitializerInThread():
                focused = auto.GetFocusedControl()
                if focused:
                    pre_rid = _safe_runtime_id(focused)
        except Exception:
            pass
        with self._lock:
            self.pre_reply_runtime_id = pre_rid
            self.reply_armed_until = time.time() + REPLY_ARM_WINDOW_SEC

    def run(self):
        with auto.UIAutomationInitializerInThread():
            last_focus_check = 0.0
            while True:
                if not self.enabled or self.is_overlay_visible_fn():
                    self.mouse_was_down = bool(
                        ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000
                    )
                    time.sleep(0.18)
                    continue

                hwnd = ctypes.windll.user32.GetForegroundWindow()
                if not hwnd or not is_outlook_window(hwnd):
                    self.mouse_was_down = bool(
                        ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000
                    )
                    time.sleep(0.16)
                    continue

                mouse_down = bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
                if mouse_down and not self.mouse_was_down:
                    self._handle_outlook_click()
                self.mouse_was_down = mouse_down

                now = time.time()
                with self._lock:
                    armed = now < self.reply_armed_until

                if armed and (now - last_focus_check) >= 0.08:
                    last_focus_check = now
                    try:
                        self._check_for_reply_editor(hwnd)
                    except Exception:
                        pass

                time.sleep(0.025)

    def _handle_outlook_click(self):
        try:
            pt = wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            clicked = auto.ControlFromPoint(pt.x, pt.y)
            if not clicked or not _is_reply_button_control(clicked):
                return

            focused = auto.GetFocusedControl()
            pre_rid = _safe_runtime_id(focused) if focused else None

            with self._lock:
                self.pre_reply_runtime_id = pre_rid
                self.reply_armed_until = time.time() + REPLY_ARM_WINDOW_SEC
        except Exception:
            pass

    def _is_editable_reply_box(self, ctrl) -> bool:
        ctype = ctrl.ControlTypeName
        if ctype not in ("DocumentControl", "EditControl"):
            return False
        if _control_is_readonly(ctrl):
            return False

        rect = ctrl.BoundingRectangle
        if not rect:
            return False
        if (rect.right - rect.left) < 260 or (rect.bottom - rect.top) < 90:
            return False

        name = (ctrl.Name or "").lower()
        if any(bad in name for bad in ("search", "subject", "to ", "cc ", "bcc ")):
            return False

        return True

    def _check_for_reply_editor(self, hwnd: int):
        focused = auto.GetFocusedControl()
        if not focused or not self._is_editable_reply_box(focused):
            return

        rid = _safe_runtime_id(focused)
        with self._lock:
            pre_rid = self.pre_reply_runtime_id

        if pre_rid is not None and rid == pre_rid:
            return

        with self._lock:
            self.reply_armed_until = 0.0
            self.pre_reply_runtime_id = None

        time.sleep(0.22)
        focused = auto.GetFocusedControl() or focused
        rect = focused.BoundingRectangle
        if not rect or (rect.right - rect.left) < 240:
            return

        target_label, email_text = extract_active_reply_email(focused, hwnd)

        preview = email_text.replace("\n", " ")[:180] if email_text else "(empty)"
        log(f"\n[Reply Locked] {target_label or 'Active Email'}")
        log(f"[Context]      {preview}...")

        rect_tuple = (rect.left, rect.top, rect.right, rect.bottom)
        self.signals.open_overlay.emit(rect_tuple, email_text, target_label, hwnd)


# ==========================================
# MINI GLASS TOAST
# ==========================================
class GlassToast(QWidget):
    def __init__(self):
        super().__init__(
            None,
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.label = QLabel("", self)
        self.label.setStyleSheet(
            "color: rgba(255,255,255,238); font-family: 'Segoe UI'; font-size: 12px; padding: 8px 16px;"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.addWidget(self.label)

        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.timeout.connect(self.hide)

    def show_message(self, text: str, ms: int = 2500):
        self.label.setText(text)
        self.adjustSize()
        screen = QApplication.primaryScreen().availableGeometry()
        self.move(screen.right() - self.width() - 28, screen.bottom() - self.height() - 28)
        self.show()
        self.raise_()
        self.hide_timer.start(ms)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setBrush(QColor(22, 24, 28, 228))
        p.setPen(QPen(QColor(255, 255, 255, 72), 1.0))
        p.drawRoundedRect(r, 12, 12)


# ==========================================
# FROSTED GLASS OVERLAY + STEER BAR + WHITE SWEEP
# ==========================================
class GlassReplyOverlay(QWidget):
    GLOW_PAD = 18

    def __init__(self, signals: AppSignals):
        super().__init__(
            None,
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool,
        )
        self.signals = signals
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.StrongFocus)

        self.current_email = ""
        self.current_label = ""
        self.current_tone = "Professional"
        self.target_hwnd = 0
        self.edit_mode = False
        self.has_streamed_text = False
        self.drag_pos = None
        self.request_id = 0

        # Fast AI Overview border sweep (ONLY while generating)
        self.is_generating = False
        self._sweep_angle = 135.0
        self._shimmer_t = 0.0
        self._glow_opacity = 0.0
        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._tick_animation)

        self.steer_input = None
        self._build_ui()
        self.resize(690, 385)

        self.signals.open_overlay.connect(self.open_at_outlook_box)
        self.signals.stream_chunk.connect(self._on_stream_chunk)
        self.signals.stream_done.connect(self._on_stream_done)
        self.signals.spell_updated.connect(self._on_spell_updated)

    def _build_ui(self):
        pad = self.GLOW_PAD
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(pad + 20, pad + 16, pad + 20, pad + 16)
        root_layout.setSpacing(10)

        # --- TOP HEADER BAR ---
        header = QHBoxLayout()
        header.setSpacing(10)

        title = QLabel("✦  AI REPLY BASE")
        title.setStyleSheet(
            "color: rgba(255, 255, 255, 242); font-family: 'Segoe UI'; "
            "font-size: 12px; font-weight: 600; letter-spacing: 0.8px;"
        )
        header.addWidget(title)

        self.status_pill = QLabel("Generating reply...")
        self.status_pill.setStyleSheet(
            "color: rgba(236, 240, 246, 210); background: rgba(255, 255, 255, 20); "
            "border: 1px solid rgba(255, 255, 255, 36); border-radius: 10px; "
            "padding: 3px 10px; font-family: 'Segoe UI'; font-size: 11px;"
        )
        header.addWidget(self.status_pill)
        header.addStretch()

        self.tone_buttons = {}
        for tone in ("Professional", "Friendly", "Concise"):
            btn = QPushButton(tone)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.clicked.connect(lambda checked=False, t=tone: self._set_tone(t))
            header.addWidget(btn)
            self.tone_buttons[tone] = btn
        self._refresh_tone_styles()

        root_layout.addLayout(header)

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet("background: rgba(255, 255, 255, 22); border: none;")
        root_layout.addWidget(line)

        # --- DRAFT BODY ---
        self.draft_edit = QTextEdit()
        self.draft_edit.setFrameStyle(QFrame.NoFrame)
        self.draft_edit.setPlaceholderText("Generating reply...")
        self.draft_edit.setFont(QFont("Segoe UI", 11))
        self.draft_edit.setStyleSheet(
            "QTextEdit {"
            "  background: transparent;"
            "  color: rgba(246, 248, 252, 244);"
            "  selection-background-color: rgba(255, 255, 255, 65);"
            "  padding: 4px 2px;"
            "}"
            "QScrollBar:vertical {"
            "  background: transparent; width: 6px; margin: 2px;"
            "}"
            "QScrollBar::handle:vertical {"
            "  background: rgba(255, 255, 255, 55); border-radius: 3px;"
            "}"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
        )
        self.draft_edit.installEventFilter(self)
        self.draft_edit.viewport().installEventFilter(self)
        root_layout.addWidget(self.draft_edit, 1)

        # --- ONE-LINE STEER BAR ---
        steer_row = QHBoxLayout()
        steer_row.setSpacing(8)

        self.steer_input = QLineEdit()
        self.steer_input.setPlaceholderText(
            "Steer reply (e.g. 'decline politely, suggest Friday') — press [Tab] to type, [Enter] to rewrite"
        )
        self.steer_input.setFont(QFont("Segoe UI", 10))
        self.steer_input.setClearButtonEnabled(True)
        self.steer_input.setStyleSheet(
            "QLineEdit {"
            "  background: rgba(255, 255, 255, 14);"
            "  color: rgba(248, 250, 255, 242);"
            "  border: 1px solid rgba(255, 255, 255, 30);"
            "  border-radius: 10px;"
            "  padding: 6px 12px;"
            "}"
            "QLineEdit:focus {"
            "  background: rgba(255, 255, 255, 22);"
            "  border: 1px solid rgba(255, 255, 255, 150);"
            "}"
        )
        self.steer_input.installEventFilter(self)
        steer_row.addWidget(self.steer_input, 1)

        self.rewrite_btn = QPushButton("Rewrite ↵")
        self.rewrite_btn.setCursor(Qt.PointingHandCursor)
        self.rewrite_btn.setFocusPolicy(Qt.NoFocus)
        self.rewrite_btn.clicked.connect(self._submit_steer)
        self.rewrite_btn.setStyleSheet(
            "QPushButton {"
            "  background: rgba(255, 255, 255, 24);"
            "  color: rgba(245, 247, 252, 235);"
            "  border: 1px solid rgba(255, 255, 255, 42);"
            "  border-radius: 10px;"
            "  padding: 6px 12px;"
            "  font-family: 'Segoe UI';"
            "  font-size: 11px;"
            "  font-weight: 600;"
            "}"
            "QPushButton:hover { background: rgba(255, 255, 255, 42); color: #ffffff; }"
        )
        steer_row.addWidget(self.rewrite_btn)
        root_layout.addLayout(steer_row)

        # --- BOTTOM ACTION BAR ---
        footer = QHBoxLayout()
        footer.setSpacing(10)

        self.insert_btn = QPushButton("Press [Space] or [Enter ↵] to insert draft into email")
        self.insert_btn.setCursor(Qt.PointingHandCursor)
        self.insert_btn.setFocusPolicy(Qt.NoFocus)
        self.insert_btn.clicked.connect(self.insert_and_close)
        self.insert_btn.setStyleSheet(
            "QPushButton {"
            "  background: rgba(255, 255, 255, 244);"
            "  color: #141519;"
            "  border: none;"
            "  border-radius: 13px;"
            "  padding: 6px 14px;"
            "  font-family: 'Segoe UI';"
            "  font-size: 11px;"
            "  font-weight: 600;"
            "}"
            "QPushButton:hover { background: #ffffff; }"
        )
        footer.addWidget(self.insert_btn)

        self.dismiss_btn = QPushButton("Press [Esc] to dismiss")
        self.dismiss_btn.setCursor(Qt.PointingHandCursor)
        self.dismiss_btn.setFocusPolicy(Qt.NoFocus)
        self.dismiss_btn.clicked.connect(self.dismiss)
        self.dismiss_btn.setStyleSheet(
            "QPushButton {"
            "  background: rgba(255, 255, 255, 22);"
            "  color: rgba(240, 242, 248, 228);"
            "  border: 1px solid rgba(255, 255, 255, 38);"
            "  border-radius: 13px;"
            "  padding: 6px 12px;"
            "  font-family: 'Segoe UI';"
            "  font-size: 11px;"
            "}"
            "QPushButton:hover { background: rgba(255, 255, 255, 38); }"
        )
        footer.addWidget(self.dismiss_btn)

        footer.addStretch()

        self.spell_btn = QPushButton("✓ Spelling checked & fixed")
        self.spell_btn.setCursor(Qt.PointingHandCursor)
        self.spell_btn.setFocusPolicy(Qt.NoFocus)
        self.spell_btn.clicked.connect(self._recheck_spelling_in_overlay)
        self.spell_btn.setStyleSheet(
            "QPushButton {"
            "  background: transparent;"
            "  color: rgba(232, 236, 245, 195);"
            "  border: none;"
            "  font-family: 'Segoe UI';"
            "  font-size: 11px;"
            "  padding: 4px 6px;"
            "}"
            "QPushButton:hover { color: #ffffff; }"
        )
        footer.addWidget(self.spell_btn)

        root_layout.addLayout(footer)

    def _refresh_tone_styles(self):
        for tone, btn in self.tone_buttons.items():
            if tone == self.current_tone:
                btn.setStyleSheet(
                    "QPushButton {"
                    "  background: rgba(255, 255, 255, 244); color: #141519;"
                    "  border: none; border-radius: 11px; padding: 4px 12px;"
                    "  font-family: 'Segoe UI'; font-size: 11px; font-weight: 600;"
                    "}"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton {"
                    "  background: rgba(255, 255, 255, 16); color: rgba(235, 238, 245, 198);"
                    "  border: 1px solid rgba(255, 255, 255, 32); border-radius: 11px;"
                    "  padding: 4px 12px; font-family: 'Segoe UI'; font-size: 11px;"
                    "}"
                    "QPushButton:hover { background: rgba(255, 255, 255, 32); color: #ffffff; }"
                )

    def _ready_status_text(self) -> str:
        if self.current_label:
            short = self.current_label[:30] + ("…" if len(self.current_label) > 30 else "")
            return f"Re: {short} • Ready"
        return "Auto-generated on Reply • Ready"

    def _set_edit_mode(self, enabled: bool):
        self.edit_mode = enabled
        self.draft_edit.setReadOnly(not enabled)
        if enabled:
            self.insert_btn.setText("Press [Ctrl+Enter] to insert edited draft")
            self.status_pill.setText("Editing draft")
        else:
            self.insert_btn.setText("Press [Space] or [Enter ↵] to insert draft into email")
            if not self.is_generating:
                self.status_pill.setText(self._ready_status_text())

    def _focus_steer_bar(self):
        self._set_edit_mode(False)
        self.steer_input.setFocus()
        self.steer_input.selectAll()

    def _submit_steer(self):
        self.setFocus()
        self._start_generation()

    # --- FAST AI OVERVIEW BORDER SWEEP ---
    def _start_generating_anim(self):
        self.is_generating = True
        if not self._anim_timer.isActive():
            self._anim_timer.start(16)

    def _stop_generating_anim(self):
        self.is_generating = False

    def _tick_animation(self):
        self._sweep_angle = (self._sweep_angle - 5.4) % 360.0
        self._shimmer_t = (self._shimmer_t + 0.022) % 1.0

        if self.is_generating:
            self._glow_opacity = min(1.0, self._glow_opacity + 0.14)
        else:
            self._glow_opacity = max(0.0, self._glow_opacity - 0.07)
            if self._glow_opacity <= 0.005:
                self._glow_opacity = 0.0
                self._anim_timer.stop()

        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        pad = self.GLOW_PAD
        card = QRectF(pad, pad, self.width() - pad * 2, self.height() - pad * 2)
        radius = 16.0

        card_path = QPainterPath()
        card_path.addRoundedRect(card, radius, radius)

        for i in range(5, 0, -1):
            sr = card.adjusted(-i * 1.4, -i * 1.0 + 2, i * 1.4, i * 1.8 + 2)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 14))
            p.drawRoundedRect(sr, radius + i, radius + i)

        glass_grad = QLinearGradient(card.topLeft(), card.bottomLeft())
        glass_grad.setColorAt(0.0, QColor(44, 47, 54, 210))
        glass_grad.setColorAt(0.5, QColor(28, 30, 36, 218))
        glass_grad.setColorAt(1.0, QColor(20, 22, 27, 226))
        p.fillPath(card_path, glass_grad)

        top_sheen = QLinearGradient(card.topLeft(), QPointF(card.left(), card.top() + 56))
        top_sheen.setColorAt(0.0, QColor(255, 255, 255, 24))
        top_sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillPath(card_path, top_sheen)

        g = self._glow_opacity
        if g > 0.01:
            p.save()
            p.setClipPath(card_path)
            span = card.width() + card.height()
            pos = -card.height() + self._shimmer_t * (span + card.height())
            x1 = card.left() + pos
            y1 = card.top()
            shimmer = QLinearGradient(QPointF(x1 - 160, y1), QPointF(x1 + 160, y1 + 260))
            shimmer.setColorAt(0.00, QColor(255, 255, 255, 0))
            shimmer.setColorAt(0.45, QColor(255, 255, 255, int(24 * g)))
            shimmer.setColorAt(0.55, QColor(255, 255, 255, int(28 * g)))
            shimmer.setColorAt(1.00, QColor(255, 255, 255, 0))
            p.fillRect(card, shimmer)
            p.restore()

        p.setPen(QPen(QColor(255, 255, 255, 58), 1.2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(card_path)

        if g > 0.01:
            cx, cy = card.center().x(), card.center().y()

            def make_beam(peak: int, secondary: int, tail: int):
                grad = QConicalGradient(QPointF(cx, cy), self._sweep_angle)
                grad.setColorAt(0.00, QColor(255, 255, 255, int(peak * g)))
                grad.setColorAt(0.09, QColor(245, 248, 255, int(tail * g)))
                grad.setColorAt(0.24, QColor(220, 226, 238, int(14 * g)))
                grad.setColorAt(0.46, QColor(235, 240, 250, int(tail * 0.75 * g)))
                grad.setColorAt(0.52, QColor(255, 255, 255, int(secondary * g)))
                grad.setColorAt(0.62, QColor(235, 240, 250, int(tail * 0.55 * g)))
                grad.setColorAt(0.78, QColor(220, 226, 238, int(14 * g)))
                grad.setColorAt(0.93, QColor(245, 248, 255, int(tail * 0.85 * g)))
                grad.setColorAt(1.00, QColor(255, 255, 255, int(peak * g)))
                return grad

            for width, peak, secondary, tail in (
                (13.0, 42, 28, 12),
                (7.0, 90, 62, 26),
                (3.4, 175, 130, 56),
                (1.6, 255, 225, 110),
            ):
                pen = QPen(make_beam(peak, secondary, tail), width)
                pen.setCapStyle(Qt.RoundCap)
                pen.setJoinStyle(Qt.RoundJoin)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawPath(card_path)

    # --- POSITIONING & STREAMING ---
    def open_at_outlook_box(self, rect_tuple, email_text: str, target_label: str, target_hwnd: int):
        self.current_email = email_text
        self.current_label = target_label
        self.target_hwnd = target_hwnd
        self.steer_input.clear()
        self._set_edit_mode(False)

        dpr = get_dpi_scale_for_hwnd(target_hwnd)
        avail = QApplication.primaryScreen().availableGeometry()

        if rect_tuple:
            left, top, right, bottom = rect_tuple
            l_left = int(left / dpr)
            l_top = int(top / dpr)
            l_w = int((right - left) / dpr)
            l_h = int((bottom - top) / dpr)

            card_w = max(560, min(l_w - 20, 790))
            card_h = max(295, min(l_h - 16, 390))
            win_w = card_w + self.GLOW_PAD * 2
            win_h = card_h + self.GLOW_PAD * 2

            x = l_left + (l_w - win_w) // 2
            y = l_top + max(4, (l_h - win_h) // 3)
        else:
            win_w, win_h = 690, 370
            x = avail.center().x() - win_w // 2
            y = avail.center().y() - win_h // 2

        x = max(avail.left() + 8, min(x, avail.right() - win_w - 8))
        y = max(avail.top() + 8, min(y, avail.bottom() - win_h - 8))

        self.resize(win_w, win_h)
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

        self._start_generation()

    def _set_tone(self, tone: str):
        if tone == self.current_tone:
            return
        self.current_tone = tone
        self._refresh_tone_styles()
        self.setFocus()
        self._start_generation()

    def _start_generation(self):
        self.request_id += 1
        req_id = self.request_id
        self._set_edit_mode(False)
        self.has_streamed_text = False

        steer = self.steer_input.text().strip()
        self.status_pill.setText("Rewriting reply..." if steer else "Generating reply...")
        self.spell_btn.setText("Spell check queued")
        self.draft_edit.clear()
        self._start_generating_anim()

        email_text = self.current_email
        tone = self.current_tone

        def worker():
            def on_chunk(piece: str):
                if req_id == self.request_id:
                    self.signals.stream_chunk.emit(req_id, piece)

            full_text = stream_reply_base(
                email_text,
                tone,
                steer,
                on_chunk=on_chunk,
                is_cancelled_fn=lambda: req_id != self.request_id,
            )
            if req_id != self.request_id:
                return

            self.signals.stream_done.emit(req_id, full_text)

            try:
                fixed, changes = fix_spelling(full_text)
                if req_id != self.request_id:
                    return
                label = (
                    f"✓ Spelling fixed ({len(changes)})"
                    if changes
                    else "✓ Spelling checked & fixed"
                )
                self.signals.spell_updated.emit(req_id, fixed if changes else "", label)
            except Exception:
                if req_id == self.request_id:
                    self.signals.spell_updated.emit(req_id, "", "✓ Ready")

        threading.Thread(target=worker, daemon=True).start()

    def _on_stream_chunk(self, req_id: int, piece: str):
        if req_id != self.request_id:
            return
        self.has_streamed_text = True
        cursor = self.draft_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(piece)
        self.draft_edit.setTextCursor(cursor)

    def _on_stream_done(self, req_id: int, full_text: str):
        if req_id != self.request_id:
            return
        self._stop_generating_anim()
        if full_text and not self.edit_mode:
            self.draft_edit.setPlainText(full_text)
            self.has_streamed_text = True
        if not self.edit_mode:
            self.status_pill.setText(self._ready_status_text())
        self.spell_btn.setText("Checking spelling...")

    def _on_spell_updated(self, req_id: int, fixed_text: str, status_label: str):
        if req_id != self.request_id:
            return
        if fixed_text and not self.edit_mode:
            self.draft_edit.setPlainText(fixed_text)
        self.spell_btn.setText(status_label)

    def _recheck_spelling_in_overlay(self):
        text = self.draft_edit.toPlainText()
        if not text.strip():
            return
        req_id = self.request_id
        self.spell_btn.setText("Checking...")

        def worker():
            try:
                fixed, changes = fix_spelling(text)
                label = (
                    f"✓ Fixed {len(changes)} word(s)"
                    if changes
                    else "✓ Spelling clean"
                )
                if req_id == self.request_id:
                    self.edit_mode = False
                    self.signals.spell_updated.emit(req_id, fixed, label)
            except Exception:
                self.signals.spell_updated.emit(req_id, "", "Spell check error")

        threading.Thread(target=worker, daemon=True).start()

    def insert_and_close(self):
        draft = self.draft_edit.toPlainText().strip()
        if not draft:
            return
        self.request_id += 1
        hwnd = self.target_hwnd
        self.dismiss()

        def paste_worker():
            old_clip = pyperclip.paste()
            pyperclip.copy(draft)
            wait_keys_released(["space", "enter", "ctrl", "alt"])
            if hwnd:
                try:
                    ctypes.windll.user32.SetForegroundWindow(hwnd)
                except Exception:
                    pass
            time.sleep(0.09)
            keyboard.send("ctrl+v")
            time.sleep(0.15)
            pyperclip.copy(old_clip)

        threading.Thread(target=paste_worker, daemon=True).start()

    def dismiss(self):
        self.request_id += 1
        self.is_generating = False
        self._glow_opacity = 0.0
        self._anim_timer.stop()
        self.hide()

    # --- KEYBOARD & MOUSE SHORTCUTS ---
    def keyPressEvent(self, event):
        key = event.key()
        mods = event.modifiers()

        if key == Qt.Key_Escape:
            self.dismiss()
            return

        if key == Qt.Key_Tab and not self.steer_input.hasFocus():
            self._focus_steer_bar()
            return

        if not self.edit_mode and self.has_streamed_text and key in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self.insert_and_close()
            return

        if self.edit_mode and (mods & Qt.ControlModifier) and key in (Qt.Key_Return, Qt.Key_Enter):
            self.insert_and_close()
            return

        super().keyPressEvent(event)

    def eventFilter(self, obj, event):
        # Steer input: Enter rewrites, Esc returns focus (or dismisses if empty)
        if obj is getattr(self, "steer_input", None) and event.type() == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self._submit_steer()
                return True
            if key == Qt.Key_Escape:
                self.setFocus()
                return True
            return False

        # Draft box: clicking enters edit mode; Tab jumps to steer bar
        if obj in (self.draft_edit, self.draft_edit.viewport()):
            if event.type() == QEvent.MouseButtonPress and not self.edit_mode:
                self._set_edit_mode(True)
                self.draft_edit.setFocus()
                return False

            if event.type() == QEvent.KeyPress:
                key = event.key()
                mods = event.modifiers()
                if key == Qt.Key_Escape:
                    self.dismiss()
                    return True
                if key == Qt.Key_Tab and not self.edit_mode:
                    self._focus_steer_bar()
                    return True
                if not self.edit_mode and self.has_streamed_text and key in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
                    self.insert_and_close()
                    return True
                if self.edit_mode and (mods & Qt.ControlModifier) and key in (Qt.Key_Return, Qt.Key_Enter):
                    self.insert_and_close()
                    return True

        return super().eventFilter(obj, event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton and self.drag_pos is not None:
            self.move(event.globalPosition().toPoint() - self.drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event):
        self.drag_pos = None


# ==========================================
# GLOBAL HOTKEYS & SYSTEM TRAY
# ==========================================
def trigger_manual_open(signals: AppSignals):
    def worker():
        wait_keys_released(["ctrl", "alt", "r"])
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        rect_tuple = None
        label = ""
        email_text = ""

        try:
            with auto.UIAutomationInitializerInThread():
                focused = auto.GetFocusedControl()
                if focused and focused.BoundingRectangle:
                    r = focused.BoundingRectangle
                    if (r.right - r.left) > 240 and (r.bottom - r.top) > 90:
                        rect_tuple = (r.left, r.top, r.right, r.bottom)
                if is_outlook_window(hwnd):
                    label, email_text = extract_active_reply_email(focused, hwnd)
        except Exception:
            pass

        if not email_text:
            email_text = pyperclip.paste().strip()
            label = "Clipboard" if email_text else ""

        signals.open_overlay.emit(rect_tuple, email_text, label, hwnd)

    threading.Thread(target=worker, daemon=True).start()


def register_hotkeys(signals: AppSignals, watcher: OutlookReplyWatcher):
    keyboard.add_hotkey("ctrl+r", watcher.arm_from_hotkey, suppress=False)
    keyboard.add_hotkey("ctrl+shift+r", watcher.arm_from_hotkey, suppress=False)
    keyboard.add_hotkey(HOTKEY_MANUAL_OPEN, lambda: trigger_manual_open(signals))

    def spell_fix_selection():
        def worker():
            wait_keys_released(["ctrl", "alt", "f"])
            old_clip = pyperclip.paste()
            pyperclip.copy("")
            keyboard.send("ctrl+c")
            time.sleep(0.11)
            selected = pyperclip.paste()

            if not selected.strip():
                pyperclip.copy(old_clip)
                signals.toast_message.emit("Highlight your draft text first to fix spelling.")
                return

            try:
                fixed, changes = fix_spelling(selected)
            except Exception as exc:
                pyperclip.copy(old_clip)
                signals.toast_message.emit(f"Spell check failed: {exc}")
                return

            if not changes:
                pyperclip.copy(old_clip)
                signals.toast_message.emit("✓ Spelling looks clean")
                return

            pyperclip.copy(fixed)
            keyboard.send("ctrl+v")
            time.sleep(0.14)
            pyperclip.copy(old_clip)

            summary = " • ".join(changes[:3])
            more = f" (+{len(changes) - 3} more)" if len(changes) > 3 else ""
            signals.toast_message.emit(f"✓ Fixed: {summary}{more}")

        threading.Thread(target=worker, daemon=True).start()

    keyboard.add_hotkey(HOTKEY_SPELL_FIX, spell_fix_selection)


def setup_system_tray(app: QApplication, signals: AppSignals, watcher: OutlookReplyWatcher):
    tray = QSystemTrayIcon(create_tray_icon(), app)
    tray.setToolTip("AI Reply Base — Running in background")

    menu = QMenu()
    menu.setStyleSheet(
        "QMenu { background: #181a1f; color: #eceff4; border: 1px solid #323640; padding: 4px; }"
        "QMenu::item { padding: 6px 20px; border-radius: 4px; }"
        "QMenu::item:selected { background: #2c303a; }"
        "QMenu::separator { height: 1px; background: #2d313b; margin: 4px 8px; }"
    )

    open_action = QAction("Open Overlay Now  (Ctrl+Alt+R)", menu)
    open_action.triggered.connect(lambda: trigger_manual_open(signals))
    menu.addAction(open_action)

    auto_action = QAction("Auto-Detect Outlook Reply", menu)
    auto_action.setCheckable(True)
    auto_action.setChecked(True)

    def toggle_auto(checked: bool):
        watcher.enabled = checked
        status = "enabled" if checked else "paused"
        signals.toast_message.emit(f"Outlook auto-reply {status}")

    auto_action.toggled.connect(toggle_auto)
    menu.addAction(auto_action)

    menu.addSeparator()

    startup_action = QAction("Start Silently with Windows", menu)
    startup_action.setCheckable(True)
    startup_action.setChecked(is_startup_enabled())

    def toggle_startup(checked: bool):
        if set_startup_enabled(checked):
            msg = "✓ Will launch silently when Windows starts" if checked else "Removed from Windows startup"
            signals.toast_message.emit(msg)
        else:
            startup_action.blockSignals(True)
            startup_action.setChecked(not checked)
            startup_action.blockSignals(False)
            signals.toast_message.emit("Couldn't update Windows startup entry")

    startup_action.toggled.connect(toggle_startup)
    menu.addAction(startup_action)

    menu.addSeparator()

    quit_action = QAction("Quit", menu)
    quit_action.triggered.connect(app.quit)
    menu.addAction(quit_action)

    tray.setContextMenu(menu)
    tray.show()
    return tray


def main():
    # Keep a reference to the mutex for the lifetime of the process
    mutex = acquire_single_instance_mutex()
    if mutex is None:
        log("Outlook Glass Reply Overlay is already running in the system tray.")
        sys.exit(0)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    signals = AppSignals()
    overlay = GlassReplyOverlay(signals)
    toast = GlassToast()
    signals.toast_message.connect(toast.show_message)

    watcher = OutlookReplyWatcher(signals, overlay.isVisible)
    register_hotkeys(signals, watcher)
    watcher.start()

    tray = setup_system_tray(app, signals, watcher)
    app._tray_ref = tray
    app._mutex_ref = mutex

    log("Outlook Glass Reply Overlay running in background (look for the ✦ icon in your system tray).")
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
