"""Point the Telegram bot at the Cloudflare listener (or back to polling with --disconnect)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402


def main():
    if "--disconnect" in sys.argv:
        c.tg("deleteWebhook", drop_pending_updates=False)
        print("Telegram now keeps taps for the 10-minute check (no listener).")
        return
    url = c.listener_url()
    if not url:
        raise SystemExit("No listener address in data/listener.json")
    c.tg("setWebhook", url=f"{url}/telegram", secret_token=c.shared_key("webhook"),
         allowed_updates=["callback_query", "message"], drop_pending_updates=False)
    info = c.tg("getWebhookInfo")
    print("Telegram sends taps to:", info.get("url"), "| waiting:", info.get("pending_update_count"),
          "| last error:", info.get("last_error_message") or "none")
    c.tg_text("🔗 Listener connected. Taps now get an instant reply. Send /status to try it.")


if __name__ == "__main__":
    main()
