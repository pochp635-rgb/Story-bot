import asyncio
import html
import logging
import os
from datetime import date

from google import genai
from pydantic import BaseModel
from telegram import BotCommand, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

TEXT_MODEL = os.getenv("TEXT_MODEL", "gemini-3.8-flash")
TTS_MODEL = os.getenv("TTS_MODEL", "gemini-3.8-flash-tts")
DAILY_LIMIT = int(os.getenv("DAILY_LIMIT", "20"))  # ចំនួនប្រើក្នុងមួយថ្ងៃ/ម្នាក់
MAX_READ = 6000

GENRES = {"folk": "🏯 និទានបុរាណ", "animal": "🐰 សត្វ",
          "adventure": "🗺️ ផ្សងព្រេង", "bedtime": "🌙 មុនគេង"}
LENGTHS = {"s": ("ខ្លី", 200), "m": ("មធ្យម", 400), "l": ("វែង", 700)}
VOICES = {"Sulafat": "កក់ក្ដៅ", "Kore": "ម៉ឺងម៉ាត់",
          "Puck": "រីករាយ", "Vindemiatrix": "ទន់ភ្លន់"}

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("story-bot")
SHARED_KEY = os.getenv("GEMINI_API_KEY")  # ជាជម្រើស
shared_client = genai.Client(api_key=SHARED_KEY) if SHARED_KEY else None
usage: dict[int, tuple[date, int]] = {}


class Story(BaseModel):
    title: str
    body: str
    moral: str
    suggestions: list[str]


class Ideas(BaseModel):
    ideas: list[str]


async def get_client(update: Update, data: dict):
    """key ផ្ទាល់ខ្លួនមិនកំណត់ចំនួន ចំណែក key រួមមានកំណត់"""
    if "client" in data:
        return data["client"]
    if not shared_client:
        await update.effective_message.reply_text("🔑 សូមដាក់ Gemini API key ជាមុន៖ /setkey")
        return None
    if not allow(update.effective_user.id):
        await update.effective_message.reply_text(
            "🙏 អស់ចំនួនប្រើថ្ងៃនេះហើយ។ ដាក់ key ផ្ទាល់ខ្លួនដោយ /setkey")
        return None
    return shared_client


def allow(user_id: int) -> bool:
    day, count = usage.get(user_id, (date.today(), 0))
    if day != date.today():
        count = 0
    if count >= DAILY_LIMIT:
        return False
    usage[user_id] = (date.today(), count + 1)
    return True


def split_text(text: str, limit: int) -> list[str]:
    chunks = []
    while len(text) > limit:
        cut = max(text.rfind(s, 0, limit) for s in ("\n", "។", ". ", " "))
        cut = cut + 1 if cut > 0 else limit
        chunks.append(text[:cut].strip())
        text = text[cut:]
    chunks.append(text.strip())
    return [c for c in chunks if c]


def main_menu() -> Kb:
    g = [Btn(label, callback_data=f"g:{key}") for key, label in GENRES.items()]
    return Kb([g[:2], g[2:], [Btn("💡 ណែនាំគំនិត", callback_data="ideas"),
                Btn("⚙️ ការកំណត់", callback_data="settings")]])


def settings_menu(data: dict) -> Kb:
    size, voice = data.get("len", "m"), data.get("voice", "Sulafat")
    mark = lambda on, label: f"✅ {label}" if on else label
    v = [Btn(mark(k == voice, n), callback_data=f"v:{k}") for k, n in VOICES.items()]
    return Kb([
        [Btn(mark(k == size, n), callback_data=f"l:{k}") for k, (n, _) in LENGTHS.items()],
        v[:2], v[2:],
        [Btn("⬅️ ត្រឡប់", callback_data="menu")],
    ])


STORY_MENU = Kb([
    [Btn("🔊 ស្តាប់", callback_data="read"), Btn("🔄 រឿងថ្មី", callback_data="again")],
    [Btn("🏠 ម៉ឺនុយ", callback_data="home")],
])


async def keep_action(chat, action):
    while True:
        await chat.send_action(action)
        await asyncio.sleep(4)


async def make_story(client, topic: str, words: int) -> Story:
    res = await client.aio.models.generate_content(
        model=TEXT_MODEL,
        contents=f"ប្រធានបទ៖ {topic}",
        config={
            "system_instruction":
                f"អ្នកជាអ្នកនិទានរឿងខ្មែរ។ តែងរឿងដើមជាភាសាខ្មែរ សមស្របសម្រាប់កុមារ "
                f"ប្រហែល {words} ពាក្យ ចែកជាកថាខណ្ឌខ្លីៗ។ កុំប្រើ Markdown។ suggestions៖ គំនិតរឿងភាគបន្ត ៣ ខ្លីៗ។",
            "response_mime_type": "application/json",
            "response_schema": Story,
        },
    )
    if res.parsed is None:
        raise RuntimeError("Gemini returned no story")
    return res.parsed


async def generate(update: Update, context: ContextTypes.DEFAULT_TYPE, topic: str):
    msg, data = update.effective_message, context.user_data
    if data.get("busy"):
        await msg.reply_text("⏳ សូមរង់ចាំ កិច្ចការមុនមិនទាន់ចប់ទេ។")
        return
    client = await get_client(update, data)
    if not client:
        return
    data["busy"], data["topic"] = True, topic
    typing = asyncio.create_task(keep_action(msg.chat, ChatAction.TYPING))
    try:
        story = await make_story(client, topic, LENGTHS[data.get("len", "m")][1])
        data["story"] = f"{story.title}\n\n{story.body}\n\nគតិអប់រំ៖ {story.moral}"
        parts = split_text(story.body, 3000)
        for i, part in enumerate(parts):
            text = html.escape(part)
            if i == 0:
                text = f"📖 <b>{html.escape(story.title)}</b>\n\n{text}"
            if i == len(parts) - 1:
                text += f"\n\n<blockquote>💡 {html.escape(story.moral)}</blockquote>"
            await msg.reply_text(text, parse_mode=ParseMode.HTML,
                                 reply_markup=STORY_MENU if i == len(parts) - 1 else None)
        await show_ideas(msg, data, story.suggestions, "➡️ <b>បន្តរឿង</b>",
                         f"ភាគបន្តនៃរឿង «{story.title}»៖ ")
    except Exception:
        log.exception("Story failed")
        await msg.reply_text("😔 បង្កើតរឿងមិនបានទេ។ សូមសាកម្ដងទៀត។")
    finally:
        typing.cancel()
        data["busy"] = False


async def show_ideas(msg, data: dict, ideas: list[str], title: str, prefix: str = ""):
    ideas = ideas[:3]
    if not ideas:
        return
    batch = data["batch"] = data.get("batch", 0) + 1
    data["ideas"] = [prefix + i for i in ideas]
    text = "\n".join(f"{n}. {html.escape(i)}" for n, i in enumerate(ideas, 1))
    buttons = [Btn(str(n + 1), callback_data=f"i:{batch}:{n}") for n in range(len(ideas))]
    await msg.reply_text(f"{title}\n\n{text}", parse_mode=ParseMode.HTML,
                         reply_markup=Kb([buttons]))


async def suggest(update: Update, context: ContextTypes.DEFAULT_TYPE, seed: str = ""):
    msg, data = update.effective_message, context.user_data
    if data.get("busy"):
        await msg.reply_text("⏳ សូមរង់ចាំបន្តិច។")
        return
    client = await get_client(update, data)
    if not client:
        return
    data["busy"] = True
    try:
        task = (f"ពង្រីកគំនិតនេះជា ៣ ជម្រើសដែលគួរឱ្យចាប់អារម្មណ៍៖ {seed}" if seed
                else "ស្នើគំនិតរឿងនិទានខ្មែរថ្មីៗ ៣ ផ្សេងគ្នា")
        res = await client.aio.models.generate_content(
            model=TEXT_MODEL,
            contents=task + "។ ជាភាសាខ្មែរ គំនិតនីមួយៗមួយល្បះ មានតួអង្គ និងបញ្ហា។",
            config={"response_mime_type": "application/json", "response_schema": Ideas})
        await show_ideas(msg, data, res.parsed.ideas, "💡 <b>ជ្រើសគំនិតមួយ</b>")
    except Exception as e:
        log.error("Ideas failed: %s", type(e).__name__)
        await msg.reply_text("😔 ណែនាំគំនិតមិនបានទេ។ សូមសាកម្ដងទៀត។")
    finally:
        data["busy"] = False


async def save_key(update: Update, context: ContextTypes.DEFAULT_TYPE, key: str):
    msg, data = update.effective_message, context.user_data
    data.pop("await_key", None)
    try:
        await msg.delete()  # លុប key ចេញពី chat ភ្លាម
        note = ""
    except Exception:
        note = "\n⚠️ សូមលុបសារដែលមាន key ដោយខ្លួនឯង។"
    if msg.chat.type != "private":
        await msg.chat.send_message("🔒 ប្រើបានតែក្នុង chat ផ្ទាល់ប៉ុណ្ណោះ។" + note)
        return
    try:
        new = genai.Client(api_key=key)
        await new.aio.models.get(model=TEXT_MODEL)
    except Exception as e:
        log.warning("Key check failed: %s", type(e).__name__)
        await msg.chat.send_message("❌ key មិនត្រឹមត្រូវ ឬពិនិត្យមិនបាន។ សាក /setkey ម្ដងទៀត។" + note)
        return
    data["client"] = new
    await msg.chat.send_message("✅ រក្សាទុក key ហើយ។ លុបវិញដោយ /delkey" + note)


async def setkey_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args:
        await save_key(update, context, context.args[0])
    elif update.effective_chat.type != "private":
        await update.message.reply_text("🔒 សូមផ្ញើក្នុង chat ផ្ទាល់ជាមួយ bot។")
    else:
        context.user_data["await_key"] = True
        await update.message.reply_text("🔑 ផ្ញើ Gemini API key របស់អ្នកមក (អូននឹងលុបសារនោះភ្លាម)។")


async def delkey_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("client", None)
    context.user_data.pop("await_key", None)
    await update.message.reply_text("🗑️ លុប key ហើយ។")


async def speak(client, text: str, voice: str) -> bytes:
    res = await client.aio.models.generate_content(
        model=TTS_MODEL,
        contents=[{"role": "user", "parts": [{"text": text}]}],
        config={"response_modalities": ["AUDIO"],
                "speech_config": {"voice_config": {
                    "prebuilt_voice_config": {"voice_name": voice}}}},
    )
    wav = res.candidates[0].content.parts[0].inline_data.data
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-loglevel", "error", "-i", "pipe:0",
        "-c:a", "libopus", "-b:a", "48k", "-f", "ogg", "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    ogg, _ = await proc.communicate(wav)
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg failed")
    return ogg


async def read_aloud(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    msg, data = update.effective_message, context.user_data
    if data.get("busy"):
        await msg.reply_text("⏳ សូមរង់ចាំ កិច្ចការមុនមិនទាន់ចប់ទេ។")
        return
    if len(text) > MAX_READ:
        await msg.reply_text(f"អត្ថបទវែងពេក (អតិបរមា {MAX_READ} តួអក្សរ)។")
        return
    client = await get_client(update, data)
    if not client:
        return
    data["busy"] = True
    action = asyncio.create_task(keep_action(msg.chat, ChatAction.RECORD_VOICE))
    try:
        for chunk in split_text(text, 1500):
            await msg.reply_voice(await speak(client, chunk, data.get("voice", "Sulafat")))
    except Exception:
        log.exception("TTS failed")
        await msg.reply_text("😔 អានមិនបានទេ។ សូមសាកម្ដងទៀត។")
    finally:
        action.cancel()
        data["busy"] = False


WELCOME = ("✨ <b>និទានខ្មែរ AI</b>\n\n"
           "ជ្រើសប្រភេទរឿង ឬសរសេរប្រធានបទផ្ទាល់ខ្លួន។\n"
           "<i>ប្រើ /read ដើម្បីឱ្យអានអត្ថបទណាមួយ។</i>")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(WELCOME, parse_mode=ParseMode.HTML,
                                    reply_markup=main_menu())


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if context.user_data.get("await_key") or text.startswith(("AIza", "AQ.")):
        await save_key(update, context, text)
        return
    context.user_data["topic"] = text[:500]
    await update.message.reply_text("ចង់ធ្វើអ្វីជាមួយគំនិតនេះ?", reply_markup=Kb([[
        Btn("✍️ តែងភ្លាម", callback_data="again"),
        Btn("✨ ពង្រីកគំនិត", callback_data="enhance")]]))


async def read_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parts = update.message.text.split(maxsplit=1)
    reply = update.message.reply_to_message
    text = parts[1] if len(parts) > 1 else (reply.text if reply else None)
    if not text:
        await update.message.reply_text("សរសេរ /read អត្ថបទ ឬ reply លើសារដោយ /read")
        return
    await read_aloud(update, context, text)


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q, data = update.callback_query, context.user_data
    await q.answer()
    kind, _, value = q.data.partition(":")
    if kind in ("settings", "l", "v"):
        if kind == "l":
            data["len"] = value
        elif kind == "v":
            data["voice"] = value
        markup = settings_menu(data)
        if markup != q.message.reply_markup:
            await q.edit_message_reply_markup(markup)
    elif kind == "menu":
        await q.edit_message_reply_markup(main_menu())
    elif kind == "home":
        await q.message.reply_text(WELCOME, parse_mode=ParseMode.HTML,
                                   reply_markup=main_menu())
    elif kind == "ideas":
        await suggest(update, context)
    elif kind == "enhance":
        await suggest(update, context, data.get("topic", ""))
    elif kind == "i":
        batch, n = value.split(":")
        if int(batch) == data.get("batch"):
            await generate(update, context, data["ideas"][int(n)])
        else:
            await q.message.reply_text("គំនិតនេះចាស់ហើយ។ សូមស្នើថ្មី។")
    elif kind == "g":
        await generate(update, context, f"រឿង{GENRES[value]}")
    elif kind == "again":
        await generate(update, context, data.get("topic", "រឿងអ្វីក៏បាន"))
    elif kind == "read":
        if "story" in data:
            await read_aloud(update, context, data["story"])
        else:
            await q.message.reply_text("រកមិនឃើញរឿង។ សូមបង្កើតថ្មី។")


async def setup(app: Application):
    await app.bot.set_my_commands([
        BotCommand("start", "ម៉ឺនុយដើម"),
        BotCommand("read", "អានអត្ថបទជាសំឡេង"),
        BotCommand("setkey", "ដាក់ Gemini API key"),
        BotCommand("delkey", "លុប API key"),
    ])


def main():
    app = (Application.builder().token(os.environ["TELEGRAM_BOT_TOKEN"])
           .concurrent_updates(True).post_init(setup).build())
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("read", read_cmd))
    app.add_handler(CommandHandler("setkey", setkey_cmd))
    app.add_handler(CommandHandler("delkey", delkey_cmd))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.run_polling()


if __name__ == "__main__":
    main()
