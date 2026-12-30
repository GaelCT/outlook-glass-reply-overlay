import os
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
import keyboard
import pyperclip
import requests


# ==========================================
# LOAD LOCAL .env FILE (no extra packages needed)
# ==========================================
def load_env_file(env_path: Path):
    """Loads KEY=VALUE pairs from a local .env file into os.environ if not already set."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env_file(Path(__file__).resolve().parent / ".env")

# ==========================================
# CONFIGURATION
# ==========================================
# Works with any OpenAI-compatible endpoint:
#   - Ollama (local):     "http://localhost:11434/v1/chat/completions" (key: "ollama")
#   - LM Studio (local):  "http://localhost:1234/v1/chat/completions"  (key: "lm-studio")
#   - OpenRouter:         "https://openrouter.ai/api/v1/chat/completions"
#   - Gemini (OpenAI API):"https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
LLM_API_URL = os.getenv("LLM_API_URL", "https://openrouter.ai/api/v1/chat/completions")
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
LLM_MODEL = os.getenv("LLM_MODEL", "openrouter/free")

# Hotkeys
HOTKEY_REPLY = "ctrl+alt+r"
HOTKEY_SPELL = "ctrl+alt+f"

# True = only fix misspelled words & typos (keeps your phrasing intact)
# False = also fix grammar mistakes
SPELLING_ONLY = True

LANGUAGETOOL_URL = "https://api.languagetool.org/v2/check"

# Minimal dark palette
BG = "#141416"
SURFACE = "#1c1c20"
BORDER = "#2d2d33"
TEXT = "#ececef"
MUTED = "#94949e"
ACCENT = "#e4e4e7"
ACCENT_TEXT = "#111113"


# ==========================================
# API HELPERS
# ==========================================
def wait_for_keys_release(keys):
    """Prevents held modifier keys from colliding with simulated Ctrl+C / Ctrl+V."""
    deadline = time.time() + 1.0
    while time.time() < deadline:
        if not any(keyboard.is_pressed(k) for k in keys):
            break
        time.sleep(0.02)
    time.sleep(0.04)


def generate_reply_base(email_text: str, tone: str = "Professional", steer: str = "") -> str:
    if not LLM_API_KEY or LLM_API_KEY == "YOUR_API_KEY_HERE":
        return (
            "API key not set. Add your LLM_API_KEY in the .env file "
            "(or run: python setup_key.py), then restart outlook_helper.py."
        )

    steer_block = f"\nSpecific direction from user: {steer}" if steer.strip() else ""
    system_prompt = (
        "You draft concise, natural starting replies to emails. "
        "Output ONLY the email reply body ready to paste—no subject line, no quotes, "
        "no markdown formatting, and no introductory commentary. "
        "Leave short bracketed placeholders like [Date] only if essential details are missing."
    )
    user_prompt = (
        f"Tone: {tone}{steer_block}\n\n"
        f"Incoming email:\n{email_text[:4000]}"
    )

    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.4,
    }

    try:
        resp = requests.post(LLM_API_URL, headers=headers, json=payload, timeout=20)
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"].strip()
    except Exception as exc:
        return f"[AI generation failed: {exc}]"


def check_and_fix_spelling(text: str):
    """Calls LanguageTool's free public API and fixes spelling matches in place."""
    resp = requests.post(
        LANGUAGETOOL_URL,
        data={"text": text, "language": "en-US"},
        timeout=10,
    )
    resp.raise_for_status()
    matches = resp.json().get("matches", [])

    valid_matches = []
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

        valid_matches.append(m)

    # Apply replacements right-to-left so character offsets stay accurate
    valid_matches.sort(key=lambda m: m["offset"], reverse=True)
    fixed = text
    changes = []
    last_start = len(text)

    for m in valid_matches:
        start = m["offset"]
        end = start + m["length"]
        if end > last_start:
            continue
        original = fixed[start:end]
        replacement = m["replacements"][0]["value"]
        if original != replacement:
            fixed = fixed[:start] + replacement + fixed[end:]
            changes.append(f"{original} → {replacement}")
            last_start = start

    changes.reverse()
    return fixed, changes


# ==========================================
# FLOATING OVERLAY UI
# ==========================================
class OutlookOverlayApp:
    def __init__(self):
        self.ui_queue = queue.Queue()
        self.current_email = ""
        self.current_tone = "Professional"
        self.drag_offset = (0, 0)
        self.toast_window = None
        self.toast_after_id = None

        self.root = tk.Tk()
        self.root.title("Reply Helper")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=BORDER)

        self._build_ui()
        self.root.withdraw()  # Start hidden in background

        # Keyboard bindings inside the overlay
        self.root.bind("<Escape>", lambda e: self.hide_overlay())
        self.root.bind("<Control-Return>", self._on_paste_shortcut)

        # Register global hotkeys
        keyboard.add_hotkey(HOTKEY_REPLY, self._hotkey_reply_base)
        keyboard.add_hotkey(HOTKEY_SPELL, self._hotkey_spell_fix)

        self.root.after(40, self._poll_queue)

    def _build_ui(self):
        container = tk.Frame(self.root, bg=BG, padx=14, pady=12)
        container.pack(fill="both", expand=True, padx=1, pady=1)

        # Draggable header
        header = tk.Frame(container, bg=BG, cursor="fleur")
        header.pack(fill="x", pady=(0, 8))
        header.bind("<ButtonPress-1>", self._start_drag)
        header.bind("<B1-Motion>", self._do_drag)

        title = tk.Label(
            header, text="REPLY BASE", bg=BG, fg=MUTED,
            font=("Segoe UI", 8, "bold")
        )
        title.pack(side="left")
        title.bind("<ButtonPress-1>", self._start_drag)
        title.bind("<B1-Motion>", self._do_drag)

        close_btn = tk.Label(
            header, text="✕", bg=BG, fg=MUTED,
            font=("Segoe UI", 9), cursor="hand2", padx=4
        )
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", lambda e: self.hide_overlay())

        # Tone selector row
        tone_row = tk.Frame(container, bg=BG)
        tone_row.pack(fill="x", pady=(0, 8))

        self.tone_buttons = {}
        for tone in ("Concise", "Professional", "Friendly"):
            btn = tk.Button(
                tone_row,
                text=tone,
                command=lambda t=tone: self._set_tone(t),
                relief="flat",
                bd=0,
                padx=10,
                pady=3,
                font=("Segoe UI", 8),
                cursor="hand2",
            )
            btn.pack(side="left", padx=(0, 6))
            self.tone_buttons[tone] = btn
        self._refresh_tone_styles()

        # Quick steer input (optional direction + Enter to regenerate)
        self.steer_entry = tk.Entry(
            container,
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            font=("Segoe UI", 9),
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor="#52525b",
        )
        self.steer_entry.pack(fill="x", ipady=5, pady=(0, 8))
        self.steer_entry.insert(0, "Optional: steer reply (e.g., 'say yes, ask for Friday') + Enter")
        self.steer_entry.config(fg=MUTED)
        self.steer_entry.bind("<FocusIn>", self._clear_placeholder)
        self.steer_entry.bind("<Return>", lambda e: self._regenerate())

        # Editable draft box
        self.draft_box = tk.Text(
            container,
            height=9,
            width=52,
            wrap="word",
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            font=("Segoe UI", 10),
            padx=10,
            pady=8,
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor="#52525b",
        )
        self.draft_box.pack(fill="both", expand=True, pady=(0, 10))
        self.draft_box.bind("<Control-Return>", self._on_paste_shortcut)

        # Footer buttons & status
        footer = tk.Frame(container, bg=BG)
        footer.pack(fill="x")

        self.status_label = tk.Label(
            footer, text="Esc to close", bg=BG, fg=MUTED, font=("Segoe UI", 8)
        )
        self.status_label.pack(side="left")

        paste_btn = tk.Button(
            footer,
            text="Paste to Outlook (Ctrl+Enter)",
            command=self.paste_and_close,
            bg=ACCENT,
            fg=ACCENT_TEXT,
            activebackground="#ffffff",
            activeforeground=ACCENT_TEXT,
            relief="flat",
            bd=0,
            padx=12,
            pady=5,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        )
        paste_btn.pack(side="right")

        spell_btn = tk.Button(
            footer,
            text="Fix Spelling",
            command=self._spellcheck_overlay_text,
            bg=SURFACE,
            fg=TEXT,
            activebackground=BORDER,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=10,
            pady=5,
            font=("Segoe UI", 8),
            cursor="hand2",
        )
        spell_btn.pack(side="right", padx=(0, 6))

    # --- Window helpers ---
    def _start_drag(self, event):
        self.drag_offset = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _do_drag(self, event):
        x = event.x_root - self.drag_offset[0]
        y = event.y_root - self.drag_offset[1]
        self.root.geometry(f"+{x}+{y}")

    def _position_bottom_right(self):
        self.root.update_idletasks()
        w = self.root.winfo_reqwidth()
        h = self.root.winfo_reqheight()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f"{w}x{h}+{sw - w - 28}+{sh - h - 72}")

    def _clear_placeholder(self, event):
        if self.steer_entry.cget("fg") == MUTED:
            self.steer_entry.delete(0, "end")
            self.steer_entry.config(fg=TEXT)

    def _get_steer_text(self):
        if self.steer_entry.cget("fg") == MUTED:
            return ""
        return self.steer_entry.get().strip()

    def _refresh_tone_styles(self):
        for tone, btn in self.tone_buttons.items():
            active = tone == self.current_tone
            btn.config(
                bg=ACCENT if active else SURFACE,
                fg=ACCENT_TEXT if active else MUTED,
            )

    def _set_tone(self, tone: str):
        self.current_tone = tone
        self._refresh_tone_styles()
        self._regenerate()

    def hide_overlay(self):
        self.root.withdraw()

    def _on_paste_shortcut(self, event=None):
        self.paste_and_close()
        return "break"

    def paste_and_close(self):
        draft = self.draft_box.get("1.0", "end-1c").strip()
        if not draft:
            self.hide_overlay()
            return

        pyperclip.copy(draft)
        self.hide_overlay()

        # Paste once overlay hides and Outlook regains focus
        def do_paste():
            wait_for_keys_release(["ctrl", "enter", "alt"])
            time.sleep(0.12)
            keyboard.send("ctrl+v")

        threading.Thread(target=do_paste, daemon=True).start()

    def _regenerate(self):
        if not self.current_email:
            return
        self.status_label.config(text="Drafting reply...")
        self.draft_box.delete("1.0", "end")
        self.draft_box.insert("1.0", "Generating base...")
        steer = self._get_steer_text()
        tone = self.current_tone

        def worker():
            reply = generate_reply_base(self.current_email, tone=tone, steer=steer)
            self.ui_queue.put(("set_draft", reply))

        threading.Thread(target=worker, daemon=True).start()

    def _spellcheck_overlay_text(self):
        text = self.draft_box.get("1.0", "end-1c")
        if not text.strip():
            return
        self.status_label.config(text="Checking spelling...")

        def worker():
            try:
                fixed, changes = check_and_fix_spelling(text)
                self.ui_queue.put(("overlay_spell_done", (fixed, changes)))
            except Exception as exc:
                self.ui_queue.put(("status", f"Spell check error: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    # --- Global Hotkey Handlers (run on background thread) ---
    def _hotkey_reply_base(self):
        def worker():
            wait_for_keys_release(["ctrl", "alt", "r"])
            prev_clip = pyperclip.paste()
            keyboard.send("ctrl+c")
            time.sleep(0.12)
            email_text = pyperclip.paste().strip() or prev_clip.strip()

            if not email_text:
                self.ui_queue.put(("toast", "Copy or highlight an email first."))
                return

            self.ui_queue.put(("open_reply", email_text))

        threading.Thread(target=worker, daemon=True).start()

    def _hotkey_spell_fix(self):
        def worker():
            wait_for_keys_release(["ctrl", "alt", "f"])
            old_clip = pyperclip.paste()
            pyperclip.copy("")
            keyboard.send("ctrl+c")
            time.sleep(0.12)
            selected = pyperclip.paste()

            if not selected.strip():
                pyperclip.copy(old_clip)
                self.ui_queue.put(("toast", "Highlight your draft text first."))
                return

            try:
                fixed, changes = check_and_fix_spelling(selected)
            except Exception as exc:
                pyperclip.copy(old_clip)
                self.ui_queue.put(("toast", f"Spell check failed: {exc}"))
                return

            if not changes:
                pyperclip.copy(old_clip)
                self.ui_queue.put(("toast", "Spelling looks clean."))
                return

            pyperclip.copy(fixed)
            keyboard.send("ctrl+v")
            time.sleep(0.15)
            pyperclip.copy(old_clip)

            summary = " • ".join(changes[:3])
            extra = f" (+{len(changes) - 3} more)" if len(changes) > 3 else ""
            self.ui_queue.put(("toast", f"Fixed: {summary}{extra}"))

        threading.Thread(target=worker, daemon=True).start()

    # --- Toast Notification ---
    def _show_toast(self, message: str):
        if self.toast_window and self.toast_window.winfo_exists():
            self.toast_window.destroy()

        tw = tk.Toplevel(self.root)
        tw.overrideredirect(True)
        tw.attributes("-topmost", True)
        tw.configure(bg=BORDER)

        lbl = tk.Label(
            tw, text=message, bg=BG, fg=TEXT,
            font=("Segoe UI", 9), padx=14, pady=8
        )
        lbl.pack(padx=1, pady=1)

        tw.update_idletasks()
        w = tw.winfo_reqwidth()
        h = tw.winfo_reqheight()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        tw.geometry(f"{w}x{h}+{sw - w - 28}+{sh - h - 72}")

        self.toast_window = tw
        if self.toast_after_id:
            self.root.after_cancel(self.toast_after_id)
        self.toast_after_id = self.root.after(2800, tw.destroy)

    # --- Thread-safe UI Queue ---
    def _poll_queue(self):
        try:
            while True:
                action, payload = self.ui_queue.get_nowait()
                if action == "open_reply":
                    self.current_email = payload
                    self._position_bottom_right()
                    self.root.deiconify()
                    self.root.lift()
                    self.draft_box.focus_set()
                    self._regenerate()
                elif action == "set_draft":
                    self.draft_box.delete("1.0", "end")
                    self.draft_box.insert("1.0", payload)
                    self.status_label.config(text="Ctrl+Enter to paste • Esc to close")
                elif action == "overlay_spell_done":
                    fixed, changes = payload
                    self.draft_box.delete("1.0", "end")
                    self.draft_box.insert("1.0", fixed)
                    msg = f"Fixed {len(changes)} word(s)" if changes else "Spelling looks clean"
                    self.status_label.config(text=msg)
                elif action == "status":
                    self.status_label.config(text=payload)
                elif action == "toast":
                    self._show_toast(payload)
        except queue.Empty:
            pass
        self.root.after(40, self._poll_queue)

    def run(self):
        print("Running in background:")
        print(f"  [{HOTKEY_REPLY.upper()}] -> Generate AI reply base")
        print(f"  [{HOTKEY_SPELL.upper()}] -> Fix spelling on highlighted text")
        print(f"  Model: {LLM_MODEL}")
        print(f"  API Key configured: {'Yes' if LLM_API_KEY else 'No (run python setup_key.py or edit .env)'}")
        self.root.mainloop()


if __name__ == "__main__":
    OutlookOverlayApp().run()
