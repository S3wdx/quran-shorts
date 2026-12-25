# Quran Shorts bot

Twice a day this makes a vertical Quran recitation video and sends it to you on Telegram.
Nothing is posted until you tap **✅ Post it**. Then it goes to Instagram and TikTok through Zernio.

Each video is different:
- **Passage:** one of 75 meaningful passages in `data/passages.json`. None repeats until all have been used.
- **Reciter:** one of 20 famous reciters in `data/reciters.json`, never the same as the last 3 videos.
- **Background:** real stock footage from Pixabay, chosen by the **AI Creative Director** (below), never the same clip twice.
- **Caption:** in Arabic: the verses themselves, the surah and verse numbers, the reciter and Arabic hashtags.
- **Look:** a random colour grade, slow camera drift and accent colour.

The recitation is always a real recording (everyayah.com), and the text is the Uthmani script with the
Sahih International translation (alquran.cloud). Nothing about the Quran is written or voiced by AI.

Everything runs for free on GitHub Actions, so your computer can stay off.

### The AI Creative Director (agent)

An AI agent chooses the background for every video, and checks the video before you see it:

1. It reads what the verses mean (the English translation).
2. It searches Pixabay itself with its own words (e.g. "rain clouds" for verses about rain and mercy),
   looks at the clips it found as a numbered picture, and chooses one, or searches again if none fit.
3. After the video is made, it looks at 3 frames. If it sees a person, an animal, another religion's
   symbol or unreadable text, it rejects the video and chooses another background (once).
4. The Telegram message tells you why it chose the scene and what the check found.

The brain is Google's Gemma 4 vision model on **Cloudflare Workers AI**, reached through your listener
(`listener/worker.js`, `POST /ai`). The free allowance is 10,000 units a day; one video uses about
50–200. No extra key is needed. The agent only chooses and checks pictures: it never writes or changes the
Quran text or the recitation. If the AI is unavailable, the bot picks a background at random as before.
To turn the agent off, add the variable `AI_DIRECTOR` = `off`. Code: `bot/director.py`.

---

## One-time setup (about 20 minutes)

### 1. Pixabay key (free)
1. Make a free account at https://pixabay.com/accounts/register/
2. While logged in, open https://pixabay.com/api/docs/
3. Scroll to **Parameters**. On the `key (required)` line, your key is shown in green ("Your API key: ..."). Copy it.

(Pexels also works if you already have a Pexels key: add it as `PEXELS_API_KEY` instead. New Pexels keys are paused for now.)

### 2. Zernio key (free for 2 accounts)
1. Log in at https://zernio.com
2. Connect **Instagram** and **TikTok** (Instagram must be a Professional account: Instagram → Settings →
   Account type and tools → Switch to professional account).
3. Open https://zernio.com/dashboard/api-keys → **Create API key**. Copy it right away (it starts with `sk_`);
   Zernio shows it only once.

### 3. A Telegram bot for this project
Use a **new** bot. Your n8n bot is already connected to n8n and can't be shared.
1. In Telegram, open **@BotFather** → send `/newbot` → choose a name, e.g. "Quran Shorts Approvals".
2. BotFather gives you a **token** like `123456789:AA...`. Copy it.
3. Open your new bot and press **Start**. This is needed, or the bot can't message you.
4. Your **chat id** is the number of your Telegram account. Find it by messaging **@userinfobot**.

### 4. Put the keys into GitHub
In this repository: **Settings → Secrets and variables → Actions → New repository secret**. Add these 4:

| Name | Value |
|---|---|
| `PIXABAY_API_KEY` | your Pixabay key |
| `ZERNIO_API_KEY` | your Zernio key (`sk_...`) |
| `TELEGRAM_BOT_TOKEN` | the token from BotFather |
| `TELEGRAM_CHAT_ID` | your chat id number |

### 5. Turn it on and test
1. Open the **Actions** tab. If GitHub asks, click **I understand my workflows, go ahead and enable them**.
2. Click **Make video** → **Run workflow** → **Run workflow**.
3. After about 3 to 5 minutes, the video arrives on Telegram with the buttons.

### 6. A reliable timer (recommended, free)
GitHub's own timer often runs late or skips runs. A free outside timer, cron-job.org, can start the check
every 10 minutes instead. The check also makes the 08:05 and 20:05 videos if GitHub skipped them.

**a) A GitHub token that can only start this bot**
1. Open https://github.com/settings/personal-access-tokens/new
2. Name: `cron-job quran-shorts`. Expiration: choose **No expiration** (or 1 year and renew it).
3. **Repository access:** Only select repositories → `S3wdx/quran-shorts`.
4. **Permissions → Repository permissions → Actions:** **Read and write**. Leave everything else as is.
5. **Generate token** and copy it (it starts with `github_pat_`).

**b) The timer**
1. Make a free account at https://console.cron-job.org/signup
2. **Create cronjob**:
   - Title: `Quran Shorts check`
   - URL: `https://api.github.com/repos/S3wdx/quran-shorts/actions/workflows/check-approval.yml/dispatches`
   - Execution schedule: **Every 10 minutes**
3. Open the **Advanced** tab:
   - Request method: **POST**
   - Headers (add 3):
     - `Authorization` = `Bearer github_pat_...` (your token)
     - `Accept` = `application/vnd.github+json`
     - `Content-Type` = `application/json`
   - Request body: `{"ref":"main"}`
4. Save, then press **Test run**. A good result is **204 No Content**, and a new "Check approval" run appears
   in the Actions tab.

---

## Daily use

- A new video arrives **twice a day, at 08:05 and 20:05 UAE time**.
- Tap **✅ Post it** to publish to Instagram and TikTok, **🔄 Make another** for a different one, or **❌ Skip**.
- Buttons are checked every 10 minutes, so the post goes out within about 10 to 20 minutes of your tap.
  You'll get a message with the links when it's live.
- Send `/new` to the bot to make an extra video any time, or `/status` to see what is waiting.
- If GitHub skips the 08:05 or 20:05 run, the next check makes that video instead.
- If you haven't answered within 10 hours, the next run makes a fresh video; sooner than that, it reminds you instead.

## Changing things

| What | Where |
|---|---|
| Posting times | `.github/workflows/make-video.yml`, the `cron` lines (time is UTC; UAE = UTC+4) |
| Passages | `data/passages.json` (`s` = surah, `from`/`to` = verses) |
| Reciters | `data/reciters.json` (folder names from https://everyayah.com/recitations_ayat.html) |
| Background scenes | `data/scenes.json` (search ideas for the AI director; also used when the AI is off) |
| AI director on/off | variable `AI_DIRECTOR` = `off` (default on) |
| Only Instagram, or only TikTok | Settings → Secrets and variables → Actions → **Variables** → add `POST_PLATFORMS` = `instagram` |
| Maximum length (seconds) | same place, variable `MAX_SECONDS` (default 100) |

## Adhkar Stories (Instagram)

A second, separate robot posts silent reminder Stories to Instagram only: morning, evening and sleep adhkar every day,
two reminders on Friday (one is a short al-Kahf recitation), and Islamic occasions. It never touches the Quran videos.

**On and off:** Actions > Adhkar tools > Run workflow > *turn ON* or *turn OFF* > Run workflow. Turning it off also
cancels today's Stories that are already waiting in Zernio. The switch is `"live"` in `data/adhkar_config.json`.

| File | What it holds |
|---|---|
| `data/adhkar_config.json` | on/off, city, default times and time limits |
| `data/adhkar.json` | the texts, their sources, and which are approved (an edited text loses its approval) |
| `data/occasions.json` | each occasion: on/off, when, time limits, design |
| `data/hijri.json` | the first day of each Hijri month; months under `month_starts` are confirmed |
| `data/prayer_times_dubai.json` | official Dubai times until the end of 2027; after that AlAdhan is used, then a calculation |
| `state/adhkar/plans/` | every day's plan with the reason for each time |
| `state/adhkar/ledger.json` | the result of every Story |

- Every day after midnight the AI may suggest times, and code checks them. Texts are only ever read from the file.
- Ramadan, the two Eids, Dhul Hijjah and Ashura are posted only when their month is confirmed. The bot asks on Telegram.
- **Actions > Adhkar tools > Run workflow**: turn the robot on or off, confirm a Hijri month, approve texts, do a dry run, or post one test Story.
- It runs after every "Check approval" run, so it uses the same outside timer (step 6 above). If that timer stops, the
  Stories can be late or missed.
- With more than one Instagram account in Zernio, set the repository variable `ADHKAR_IG_USERNAME`.
- For a new city, change `place` in the config. The official table is for Dubai only, so other cities use AlAdhan; the
  minutes in `adjust_minutes` were measured for Dubai, so set them to 0.
- Tests: `python -m unittest discover tests` (they use no internet and post nothing).

## Good to know

- The repository is public, so GitHub Actions minutes are free and unlimited. Your keys stay hidden: secrets
  are never shown, even in a public repository. If you make it private again, change the check in
  `.github/workflows/check-approval.yml` to every 30 minutes (`*/30 * * * *`) to stay within the 2,000 free minutes.
- Clips tagged with people, animals or religious symbols of other faiths are skipped, but tags aren't
  perfect: look before tapping ✅, and tap 🔄 if you want another.
- TikTok must allow posting from Zernio. If the TikTok post fails with a privacy error, add a variable
  `TIKTOK_PRIVACY` = `SELF_ONLY` to test privately first.
- `state/state.json` is the bot's memory (what's waiting, what was used). The bot updates it by itself.

Quran text of the adhkar Stories: Tanzil Project (https://tanzil.net), Uthmani text, CC BY 3.0, unchanged. Hadith texts: the source
and number are on every picture.

Fonts: Amiri and Amiri Quran by Khaled Hosny, SIL Open Font License.
