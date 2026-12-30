# Outlook Glass Reply Overlay ✦

A lightweight, frosted-glass AI reply assistant for **Outlook Desktop** on Windows.  
Click **Reply**, watch a concise draft stream in with a monochrome border sweep, tweak it with a one-line steer bar if you want, and press **`Space`** or **`Enter`** to drop it straight into your email.

<p align="center">
  <img src="assets/preview.png" alt="Outlook Glass Reply Overlay preview" width="760">
</p>

---

## ✨ Features

- **Translucent Frosted Glass UI** — Built with PySide6 (Qt6), featuring a tight monochrome white border sweep and glass shimmer that animate *only* while generating, then fade to a crisp static edge.
- **Strict Reply-Only Auto-Detection** — Arms only when you click **Reply / Reply All** or press **`Ctrl+R` / `Ctrl+Shift+R`** in Outlook Desktop (Classic & New Outlook). Reading emails or clicking around your inbox won't trigger popups.
- **Column-Locked Email Extraction** — Reads strictly from the active Reading Pane column (or Classic Outlook COM when `pywin32` is available) and filters out offscreen/cached DOM nodes and Inbox list items. Shows a `Re: ...` badge so you can confirm at a glance it's replying to the right thread.
- **Real-Time Streaming** — Streams tokens live over a persistent keep-alive HTTP session so drafts appear immediately.
- **One-Line Steer Bar** — Press **`Tab`**, type a quick instruction (e.g., `"decline politely, suggest Friday"`), and hit **`Enter`** to rewrite on the fly.
- **Built-in Spell-Check** — Uses LanguageTool's free public API in the background after streaming finishes, plus a global **`Ctrl+Alt+F`** hotkey to fix spelling on highlighted text anywhere in Windows.
- **Silent Background Mode & System Tray** — Runs windowlessly with `pythonw.exe`, guards against duplicate instances with a mutex, and puts a crisp white **`✦`** icon in your system tray with a **Start Silently with Windows** toggle.
- **Private Local Config** — Loads your API key from a git-ignored `.env` file (never hard-coded in source).

---

## 🚀 Quick Start

### 1. Requirements
- **Windows 10 / 11**
- **Python 3.10+**
- **Outlook Desktop** (New Outlook `olk.exe` or Classic Outlook `outlook.exe`)

### 2. Install Dependencies
```powershell
pip install -r requirements.txt
```

*(Optional)* For exact COM extraction in **Classic Outlook** (`outlook.exe`):
```powershell
pip install pywin32
```

### 3. Add Your API Key (Privately)
Copy `.env.example` to `.env` and fill in your key—or run the hidden-input helper:

```powershell
python setup_key.py
```

By default, `.env` is configured for **OpenRouter's free auto-router** (`openrouter/free`):
```env
LLM_API_URL=https://openrouter.ai/api/v1/chat/completions
LLM_MODEL=openrouter/free
LLM_API_KEY=sk-or-v1-your-key-here
```

> `.env` is listed in `.gitignore`, so your API key stays local and is never committed.

### 4. Run Silently in the Background
```powershell
pythonw outlook_glass_overlay.py
```

Look for the white **`✦`** icon in your bottom-right system tray (click `^` if hidden). Right-click it to:
- Open the overlay manually
- Pause / resume Outlook auto-reply detection
- Toggle **Start Silently with Windows** (writes a per-user `HKCU\...\Run` entry—no admin rights needed)
- Quit cleanly

*(For debugging with console logs, run `python outlook_glass_overlay.py` instead.)*

---

## ⌨️ Controls & Shortcuts

| Action | Shortcut / Trigger |
|---|---|
| Auto-open overlay for active email | Click **Reply** / **Reply All** or press **`Ctrl+R`** / **`Ctrl+Shift+R`** in Outlook |
| Insert draft into Outlook & close | **`Space`** or **`Enter`** (when Ready) |
| Edit draft text directly | Click inside the draft box (**`Ctrl+Enter`** to insert) |
| Steer / rewrite reply | **`Tab`**, type direction, **`Enter`** |
| Switch tone | Click **Professional**, **Friendly**, or **Concise** |
| Dismiss overlay | **`Esc`** |
| Manually summon overlay anytime | **`Ctrl+Alt+R`** |
| Fix spelling on highlighted text (global) | **`Ctrl+Alt+F`** |

---

## 🤖 Supported AI Backends

The app works with any **OpenAI-compatible** chat completions endpoint. Just edit `LLM_API_URL`, `LLM_MODEL`, and `LLM_API_KEY` in `.env`:

| Provider | `LLM_API_URL` | `LLM_MODEL` example |
|---|---|---|
| **OpenRouter (Free)** | `https://openrouter.ai/api/v1/chat/completions` | `openrouter/free` |
| **OpenRouter (Fast Paid)** | `https://openrouter.ai/api/v1/chat/completions` | `google/gemini-2.5-flash-lite` |
| **Ollama (Local & Free)** | `http://localhost:11434/v1/chat/completions` | `llama3.1:8b` *(key: `ollama`)* |
| **LM Studio (Local & Free)** | `http://localhost:1234/v1/chat/completions` | local model name *(key: `lm-studio`)* |
| **Gemini (OpenAI API)** | `https://generativelanguage.googleapis.com/v1beta/openai/chat/completions` | `gemini-2.5-flash` |

### OpenRouter Free Tier Limits
- **20 requests/minute** across free models.
- **50 requests/day** with no credit purchase, or **1,000 requests/day** after purchasing at least \$10 in lifetime credits (resets at **00:00 UTC**).
- Note: Free models are routed through third-party providers—avoid sending sensitive/confidential emails unless you've configured OpenRouter's data privacy settings.

---

## 📦 Optional: Build a Standalone `.exe`

```powershell
pip install pyinstaller
pyinstaller --noconsole --onefile --name OutlookReplyOverlay outlook_glass_overlay.py
```

Place your `.env` file next to `dist\OutlookReplyOverlay.exe`, launch it, and toggle **Start Silently with Windows** from the tray icon.

---

## 📁 Project Structure

```text
outlook_helper/
├── assets/
│   └── preview.png            # Preview screenshot for README
├── outlook_glass_overlay.py   # Main PySide6 frosted-glass overlay + tray app
├── outlook_helper.py          # Lightweight legacy tkinter version
├── setup_key.py               # Hidden-input helper to save LLM_API_KEY to .env
├── requirements.txt           # Python dependencies
├── .env.example               # Config template (safe to commit)
├── .gitignore                 # Ignores .env, __pycache__, build artifacts
└── README.md
```

---

## 🛠️ Troubleshooting

- **Nothing appears when running `pythonw`:** Run `python outlook_glass_overlay.py` in a terminal to see any startup errors or `[Reply Locked]` / `[Context]` logs.
- **Auto-popup doesn't capture an email:** Press **`Ctrl+Alt+R`** to manually summon it (it will fall back to your clipboard if UI Automation can't read the pane).
- **Duplicate instance won't open:** Check your system tray (`^`)—if the **`✦`** icon is already running, right-click to open or quit it.
- **Upstream `429 Too Many Requests` on OpenRouter:** Shared free models occasionally hit capacity; wait a moment or switch `LLM_MODEL` in `.env`.
