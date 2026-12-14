"""Cinema swipe: like/skip 10 movie cards, then get a shareable "vibe" result."""
import asyncio
import html
import logging
import random
from collections import Counter
from urllib.parse import quote

from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup, InputMediaPhoto, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

log = logging.getLogger("movie_bot")
ROUNDS = 10
IMG = "https://image.tmdb.org/t/p/w500"

# genre id -> (Persian name, vibe title)
VIBES = {
    28: ("اکشن", "💥 شکارچی آدرنالین"), 12: ("ماجراجویی", "🧭 ماجراجوی بی‌قرار"),
    16: ("انیمیشن", "🎨 رؤیاپرداز رنگی"), 35: ("کمدی", "😂 سلطان خنده"),
    80: ("جنایی", "🕵️ کارآگاه شب"), 18: ("درام", "🎭 دل‌نازک حرفه‌ای"),
    10751: ("خانوادگی", "🏡 دورهمی‌باز"), 14: ("فانتزی", "🧙 ساکن سرزمین جادو"),
    27: ("ترسناک", "👻 نترسِ نصفه‌شب"), 9648: ("معمایی", "🧩 معمابازِ تیزبین"),
    10749: ("عاشقانه", "💘 رمانتیکِ پنهان"), 878: ("علمی‌تخیلی", "🚀 مسافر آینده"),
    53: ("هیجانی", "⚡ لبه‌ی صندلی‌نشین"),
}


def _load(tmdb, family: bool) -> list[dict]:
    items = tmdb.get_trending("movie", "week") + tmdb.get_now_playing() + tmdb.get_top_rated()
    unique = {m["id"]: m for m in items if m.get("poster_path") and not m.get("adult")}
    deck = random.sample(list(unique.values()), len(unique))
    if family:  # respect the user's family mode
        deck = tmdb.filter_family_movies(deck[:30])
    return deck[:ROUNDS]


def _card(state: dict) -> tuple[str, str, Markup]:
    i, movie = state["i"], state["deck"][state["i"]]
    overview = (movie.get("overview") or "")[:300]
    caption = (
        f"<b>{html.escape(movie.get('title') or '?')}</b>\n"
        f"⭐ {movie.get('vote_average', 0):.1f}   📅 {(movie.get('release_date') or '')[:4]}\n\n"
        f"{html.escape(overview)}\n\n"
        f"{'▰' * (i + 1)}{'▱' * (len(state['deck']) - i - 1)}"
    )
    mid = movie["id"]
    keyboard = Markup([
        [Btn("👎 رد", callback_data=f"sw:n:{mid}"), Btn("❤️ می‌بینمش", callback_data=f"sw:y:{mid}")],
        [Btn("🏁 نتیجه", callback_data="sw:end")],
    ])
    return IMG + movie["poster_path"], caption, keyboard


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query, user = update.callback_query, update.effective_user
    if query:
        await query.answer("در حال چیدن کارت‌ها…")
    db, tmdb = context.bot_data["db"], context.bot_data["tmdb"]
    db.upsert_user(user.id, user.username)
    family = bool(db.get_user_settings(user.id)["family_mode"])
    chat = update.effective_chat
    try:
        deck = await asyncio.to_thread(_load, tmdb, family)
    except Exception:
        log.exception("Swipe deck failed")
        deck = []
    if not deck:
        await chat.send_message("الان نتونستم کارت‌ها رو بیارم. یه کم بعد دوباره /swipe رو بزن.")
        return
    state = context.user_data["swipe"] = {"deck": deck, "i": 0, "liked": []}
    photo, caption, keyboard = _card(state)
    await chat.send_photo(photo, caption=caption, parse_mode=ParseMode.HTML, reply_markup=keyboard)


async def act(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    state = context.user_data.get("swipe")
    parts = query.data.split(":")
    if not state:
        await query.answer("این دور تموم شده. /swipe رو بزن.", show_alert=True)
        return
    if parts[1] != "end":
        movie = state["deck"][state["i"]]
        if str(movie["id"]) != parts[2]:  # double tap or an old card
            await query.answer()
            return
        state["i"] += 1
        if parts[1] == "y":
            context.bot_data["db"].add_watchlist(update.effective_user.id, movie["id"], movie["title"])
            state["liked"].append(movie)
    await query.answer("رفت تو واچ‌لیست 📌" if parts[1] == "y" else None)

    if parts[1] != "end" and state["i"] < len(state["deck"]):
        photo, caption, keyboard = _card(state)
        await query.edit_message_media(
            InputMediaPhoto(photo, caption=caption, parse_mode=ParseMode.HTML), reply_markup=keyboard)
        return
    context.user_data.pop("swipe", None)
    await _result(query, context, state["liked"])


async def _result(query, context, liked: list[dict]) -> None:
    again = [Btn("🔁 دور جدید", callback_data="sw:start")]
    if not liked:
        text, rows = "😅 سخت‌پسندی! هیچی چشمتو نگرفت.", [again]
    else:
        counts = Counter(g for m in liked for g in m.get("genre_ids", []) if g in VIBES)
        total = sum(counts.values())
        top = counts.most_common(3)
        vibe = VIBES[top[0][0]][1] if top else "🍿 همه‌چیزخوار سینما"
        bars = "\n".join(f"• {VIBES[g][0]}: {round(n * 100 / total)}٪" for g, n in top)
        names = "\n".join(f"🎬 {html.escape(m['title'])}" for m in liked)
        text = f"<b>وایب تو: {vibe}</b>\n\n{bars}\n\n<b>ذخیره شد توی واچ‌لیست:</b>\n{names}"
        link = f"https://t.me/{context.bot.username}"
        share = f"وایب سینمایی من: {vibe} 🍿 تو چی هستی؟"
        rows = [[Btn("📤 به رفیقت بفرست", url=f"https://t.me/share/url?url={quote(link)}&text={quote(share)}")], again]
    try:
        await query.delete_message()
    except TelegramError:
        pass
    await query.get_bot().send_message(
        query.message.chat.id, text, parse_mode=ParseMode.HTML, reply_markup=Markup(rows))


def register(application: Application) -> None:
    application.add_handler(CommandHandler("swipe", start))
    application.add_handler(CallbackQueryHandler(start, pattern=r"^sw:start$"))
    application.add_handler(CallbackQueryHandler(act, pattern=r"^sw:(y:\d+|n:\d+|end)$"))
