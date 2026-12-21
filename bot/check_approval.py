"""Read Telegram button taps and act on them: post the waiting video, skip it, or make another.

Also answers two text commands from you: /new (make a video now) and /status.
"""
import os
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402
import make_video  # noqa: E402


def close_buttons(job, note):
    try:
        c.tg("editMessageReplyMarkup", chat_id=c.env("TELEGRAM_CHAT_ID"), message_id=job["tg_message_id"],
             reply_markup={"inline_keyboard": [[{"text": note, "callback_data": "done"}]]})
    except Exception as e:
        print("could not update buttons:", e)


def restore_buttons(job):
    try:
        c.tg("editMessageReplyMarkup", chat_id=c.env("TELEGRAM_CHAT_ID"), message_id=job["tg_message_id"],
             reply_markup=make_video.keyboard(job["id"]))
    except Exception as e:
        print("could not restore buttons:", e)


def publish(state, job):
    close_buttons(job, "⏳ Posting…")
    c.tg_text(f"⏳ Posting {job['title_en']} {job['ref']} to {', '.join(c.PLATFORMS)}…")
    try:
        post, accounts = c.zernio_post(job["video_url"], job["caption"], key=f"quran-{job['id']}",
                                       cover_ms=job.get("cover_ms") or 2500)
    except Exception:
        restore_buttons(job)  # so you can tap ✅ again
        raise
    job["zernio_post_id"] = post["id"]
    job["status"] = "posting"
    state["pending"] = None
    state["history"].append(job)
    c.save_state(state)  # saved before waiting, so a slow platform never causes a second post

    final = c.zernio_wait(post["id"])
    lines, ok = [], True
    for leg in final.get("platforms", []):
        st = leg.get("status")
        ok &= st == "published"
        err = leg.get("error")
        err = (err.get("message") if isinstance(err, dict) else err) or ""
        lines.append(f"• {leg.get('platform')}: {st}" + (f" {leg.get('platformPostUrl')}" if leg.get("platformPostUrl") else "")
                     + (f" ({err})" if err and st != "published" else ""))
    job["status"] = "posted" if ok else "post_problem"
    close_buttons(job, "✅ Posted" if ok else "⚠️ Check results")
    head = "✅ Posted!" if ok else "⚠️ Posting finished with problems (still in progress = it may finish later):"
    c.tg_text(head + "\n" + "\n".join(lines))


def handle(state, data, from_chat, acked=False):
    if str(from_chat) != c.env("TELEGRAM_CHAT_ID"):
        return
    action, _, job_id = data.partition(":")
    job = state["pending"]
    if action in ("post", "skip", "new") and (not job or job["id"] != job_id):
        c.tg_text("That video is no longer waiting (already handled, replaced or expired).")
        return
    if action == "post":
        publish(state, job)
    elif action == "skip":
        job["status"] = "skipped"
        state["history"].append(job)
        state["pending"] = None
        close_buttons(job, "❌ Skipped")
        c.tg_text("Skipped. Send /new any time for another video; otherwise the next one comes on schedule.")
    elif action == "new":
        close_buttons(job, "🔄 Replaced")
        if not acked:
            c.tg_text("🔄 Making another video, it takes a few minutes…")
        c.save_state(state)
        make_video.run(force=True)
        state.update(c.load_state())


def get_updates(offset):
    """Taps and messages after `offset`: from the Cloudflare listener when it is set up, else from Telegram."""
    if c.listener_url():
        # a run started by a tap waits a little: the saved tap can take a few seconds to be visible
        tries = 6 if os.environ.get("WAIT_FOR_TAP") == "true" else 1
        for i in range(tries):
            updates = c.listener_updates(offset)
            if updates or i == tries - 1:
                print(f"listener returned {len(updates)} new update(s) after id {offset}")
                return updates
            time.sleep(10)
    try:
        updates = c.tg("getUpdates", offset=offset + 1, timeout=0, allowed_updates=["callback_query", "message"])
    except RuntimeError as e:
        if "webhook" in str(e).lower() or "conflict" in str(e).lower():
            raise SystemExit("This Telegram bot is connected to a webhook, but no listener is set in "
                             "data/listener.json. Run the 'Connect listener' workflow, or create a new bot.")
        raise
    print(f"Telegram returned {len(updates)} new update(s) after id {offset}")
    return updates


def main():
    state = c.load_state()
    updates = get_updates(state["tg_offset"])
    try:
        for u in updates:
            state["tg_offset"] = u["update_id"]
            c.save_state(state)  # each tap is handled at most once
            if "callback_query" in u:
                q = u["callback_query"]
                if not u.get("_acked"):  # the listener already answered it
                    try:
                        c.tg("answerCallbackQuery", callback_query_id=q["id"], text="Got it")
                    except Exception:
                        pass  # taps older than a few minutes can no longer be answered
                handle(state, q.get("data", ""), q["message"]["chat"]["id"], acked=bool(u.get("_acked")))
            elif "message" in u:
                m = u["message"]
                if str(m["chat"]["id"]) != c.env("TELEGRAM_CHAT_ID"):
                    continue
                text = (m.get("text") or "").strip().lower()
                if text.startswith("/new"):
                    if not u.get("_acked"):
                        c.tg_text("🔄 Making a new video, it takes a few minutes…")
                    make_video.run(force=True)
                    state.update(c.load_state())
                elif text.startswith("/status"):
                    p = state["pending"]
                    c.tg_text(f"Waiting for approval: {p['title_en']} {p['ref']} ({p['reciter']})" if p
                              else "Nothing is waiting. Send /new to make a video now.")
                elif text.startswith("/start") or text.startswith("/help"):
                    c.tg_text(f"Your chat id is {m['chat']['id']}.\n/new: make a video now\n/status: what is waiting")
            c.save_state(state)
        if make_video.slot_is_due(state):
            make_video.run(slot=make_video.current_slot())
            state.update(c.load_state())
    except Exception as e:
        traceback.print_exc()
        c.tg_safe(f"⚠️ Something went wrong:\n{e}")
        c.save_state(state)
        sys.exit(1)
    c.save_state(state)


if __name__ == "__main__":
    main()
