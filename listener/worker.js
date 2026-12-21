// Quran Shorts listener (Cloudflare Worker).
//
// Telegram sends every button tap and message here the moment it happens. The listener:
//   1. answers you within a second, so you know the tap worked,
//   2. saves the tap in Workers KV, so no tap can be lost,
//   3. starts the GitHub "Check approval" workflow right away.
// The GitHub bot then reads the saved taps from GET /updates (same shape as Telegram's getUpdates).
//
// Secrets (Cloudflare dashboard → the worker → Settings → Variables and Secrets):
//   TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, GITHUB_TOKEN (fine-grained, Actions: read and write on the repo)
// Plain variable: GITHUB_REPO (owner/name). KV binding: QUEUE. Workers AI binding: AI.
//
// POST /ai is the "brain" of the Creative Director agent: the GitHub bot sends it a model name and
// the chat input, and it runs the model on Cloudflare's free Workers AI allowance.

const enc = new TextEncoder();

async function sha256hex(text) {
  const d = await crypto.subtle.digest("SHA-256", enc.encode(text));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// Both shared keys are derived from the bot token, which GitHub and the listener both hold.
const webhookKey = (env) => sha256hex("quran-shorts:webhook:" + env.TELEGRAM_BOT_TOKEN);
const queueKey = (env) => sha256hex("quran-shorts:queue:" + env.TELEGRAM_BOT_TOKEN);
const aiKey = (env) => sha256hex("quran-shorts:ai:" + env.TELEGRAM_BOT_TOKEN);

async function tg(env, method, body) {
  const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  return r.json();
}

async function startGitHubCheck(env) {
  const r = await fetch(
    `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/check-approval.yml/dispatches`,
    {
      method: "POST",
      headers: {
        authorization: `Bearer ${env.GITHUB_TOKEN}`,
        accept: "application/vnd.github+json",
        "content-type": "application/json",
        "user-agent": "quran-shorts-listener",
        "x-github-api-version": "2022-11-28",
      },
      body: JSON.stringify({ ref: "main", inputs: { wait: "true" } }),
    },
  );
  if (r.status !== 204) console.log("GitHub dispatch failed", r.status, await r.text());
  return r.status === 204;
}

// Keep only what the bot needs, small enough for KV metadata (1 KB).
function slim(u) {
  const out = { update_id: u.update_id, _acked: true };
  if (u.callback_query) {
    const q = u.callback_query;
    out.callback_query = {
      id: q.id,
      data: q.data || "",
      message: { message_id: q.message?.message_id, chat: { id: q.message?.chat?.id } },
    };
  } else if (u.message) {
    out.message = { text: (u.message.text || "").slice(0, 200), chat: { id: u.message.chat?.id } };
  }
  return out;
}

const REPLIES = {
  post: ["✅ Got it! Posting in 1–2 minutes…", "⏳ Posting…"],
  new: ["🔄 Got it! Making a new video, about 4 minutes…", "🔄 Making another…"],
  skip: ["❌ Got it, skipped.", "❌ Skipped"],
};

async function statusText(env) {
  try {
    const r = await fetch(`https://raw.githubusercontent.com/${env.GITHUB_REPO}/main/state/state.json`, {
      cf: { cacheTtl: 0 },
    });
    const s = await r.json();
    const p = s.pending;
    return p
      ? `Waiting for approval: ${p.title_en} ${p.ref} (${p.reciter}). Tap ✅ on that video to post it.`
      : "Nothing is waiting. Send /new to make a video now.";
  } catch (e) {
    return "I couldn't read the status right now. Try again in a minute.";
  }
}

async function onTelegram(request, env, ctx) {
  if (request.headers.get("x-telegram-bot-api-secret-token") !== (await webhookKey(env))) {
    return new Response("forbidden", { status: 403 });
  }
  const u = await request.json();
  const chatId = String(u.callback_query?.message?.chat?.id ?? u.message?.chat?.id ?? "");
  if (chatId !== String(env.TELEGRAM_CHAT_ID)) return new Response("ok"); // not you: ignore

  let queue = true;
  if (u.callback_query) {
    const q = u.callback_query;
    const action = (q.data || "").split(":")[0];
    const reply = REPLIES[action];
    await tg(env, "answerCallbackQuery", {
      callback_query_id: q.id,
      text: reply ? reply[0] : "Already done ✅",
      show_alert: false,
    });
    if (reply) {
      await tg(env, "editMessageReplyMarkup", {
        chat_id: q.message.chat.id,
        message_id: q.message.message_id,
        reply_markup: { inline_keyboard: [[{ text: reply[1], callback_data: "done" }]] },
      });
    } else {
      queue = false; // a tap on an old "done" button: nothing to do
    }
  } else if (u.message) {
    const text = (u.message.text || "").trim().toLowerCase();
    if (text.startsWith("/status")) {
      await tg(env, "sendMessage", { chat_id: chatId, text: await statusText(env) });
      queue = false;
    } else if (text.startsWith("/new")) {
      await tg(env, "sendMessage", { chat_id: chatId, text: "🔄 Got it! Making a new video, about 4 minutes…" });
    } else {
      await tg(env, "sendMessage", {
        chat_id: chatId,
        text: "Commands:\n/new: make a video now\n/status: what is waiting\nOr tap the buttons under a video.",
      });
      queue = false;
    }
  }
  if (queue) {
    await env.QUEUE.put(`u:${String(u.update_id).padStart(12, "0")}`, "1", {
      metadata: slim(u),
      expirationTtl: 3 * 24 * 3600,
    });
    ctx.waitUntil(startGitHubCheck(env));
  }
  return new Response("ok");
}

// GET /updates?after=N → saved taps with update_id > N; taps up to N are deleted (handled).
async function onUpdates(request, env) {
  if (request.headers.get("x-queue-key") !== (await queueKey(env))) {
    return new Response("forbidden", { status: 403 });
  }
  const after = Number(new URL(request.url).searchParams.get("after") || 0);
  const result = [];
  const done = [];
  let cursor;
  do {
    const page = await env.QUEUE.list({ prefix: "u:", cursor });
    for (const k of page.keys) {
      const m = k.metadata;
      if (!m) continue;
      if (m.update_id > after) result.push(m);
      else done.push(k.name);
    }
    cursor = page.list_complete ? undefined : page.cursor;
  } while (cursor);
  await Promise.all(done.map((k) => env.QUEUE.delete(k)));
  result.sort((a, b) => a.update_id - b.update_id);
  return Response.json({ ok: true, result });
}

// POST /ai {model, input} → {ok, result}. GET /ai/models lists the text models (for setup checks).
async function onAI(request, env) {
  if (request.headers.get("x-ai-key") !== (await aiKey(env))) {
    return new Response("forbidden", { status: 403 });
  }
  try {
    if (request.method === "GET") {
      const models = await env.AI.models({ task: "Text Generation", per_page: 200 });
      return Response.json({ ok: true, result: models.map((m) => ({ name: m.name, properties: m.properties })) });
    }
    const { model, input } = await request.json();
    if (typeof model !== "string" || !model.startsWith("@cf/")) {
      return Response.json({ ok: false, error: "unknown model" }, { status: 400 });
    }
    const t = Date.now();
    const result = await env.AI.run(model, input);
    return Response.json({ ok: true, ms: Date.now() - t, result });
  } catch (e) {
    return Response.json({ ok: false, error: String(e?.message || e) }, { status: 502 });
  }
}

export default {
  async fetch(request, env, ctx) {
    const { pathname } = new URL(request.url);
    if (request.method === "POST" && pathname === "/telegram") return onTelegram(request, env, ctx);
    if (request.method === "GET" && pathname === "/updates") return onUpdates(request, env);
    if (pathname === "/ai" || pathname === "/ai/models") return onAI(request, env);
    if (pathname === "/") return new Response("Quran Shorts listener is running.");
    return new Response("not found", { status: 404 });
  },
};
