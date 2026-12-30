"""Save your API key to .env without echoing it to the terminal."""
from getpass import getpass
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parent / ".env"

def main():
    print("This saves your API key locally to .env (typing is hidden).")
    api_key = getpass("Paste your OpenRouter API key and press Enter: ").strip()
    if not api_key:
        print("No key entered. Nothing was changed.")
        return

    lines = []
    found_key = False
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("LLM_API_KEY="):
                lines.append(f"LLM_API_KEY={api_key}")
                found_key = True
            else:
                lines.append(line)

    if not found_key:
        if not ENV_PATH.exists():
            lines.append("LLM_API_URL=https://openrouter.ai/api/v1/chat/completions")
            lines.append("LLM_MODEL=openrouter/free")
        lines.append(f"LLM_API_KEY={api_key}")

    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Saved! You can now run: python outlook_helper.py")

if __name__ == "__main__":
    main()
