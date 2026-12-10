"""
بوت لعبة المافيا لتلجرام
========================
يدعم من 5 إلى 20+ لاعب بمجموعة واحدة.
الأدوار: مافيا (قابل للتعديل)، طبيب، محقق، قرويين.

طريقة التشغيل محلياً:
    export BOT_TOKEN="التوكن_من_BotFather"
    python bot.py

على سيرفر مجاني (Railway مثلاً) حط BOT_TOKEN كمتغير بيئة (Environment Variable).
"""

import os
import random
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from dataclasses import dataclass, field
from enum import Enum, auto

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)
from telegram.error import Forbidden, BadRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
log = logging.getLogger(__name__)

NIGHT_SECONDS = 45
DAY_VOTE_SECONDS = 60
MIN_PLAYERS = 5


class Phase(Enum):
    LOBBY = auto()
    NIGHT = auto()
    DAY_VOTE = auto()
    ENDED = auto()


class Role(Enum):
    MAFIA = "مافيا 🔪"
    DOCTOR = "طبيب 💉"
    DETECTIVE = "محقق 🕵️"
    VILLAGER = "قروي 👤"


@dataclass
class Player:
    user_id: int
    name: str
    role: Role = None
    alive: bool = True


@dataclass
class Game:
    chat_id: int
    creator_id: int
    phase: Phase = Phase.LOBBY
    players: dict = field(default_factory=dict)  # user_id -> Player
    mafia_count_setting: int = None
    night_number: int = 0

    mafia_votes: dict = field(default_factory=dict)      # mafia_user_id -> target_id
    doctor_target: int = None
    detective_target: int = None
    day_votes: dict = field(default_factory=dict)        # voter_id -> target_id

    def alive_players(self):
        return [p for p in self.players.values() if p.alive]

    def alive_mafia(self):
        return [p for p in self.alive_players() if p.role == Role.MAFIA]

    def alive_town(self):
        return [p for p in self.alive_players() if p.role != Role.MAFIA]


GAMES: dict[int, Game] = {}


def mention(player: Player) -> str:
    return f'<a href="tg://user?id={player.user_id}">{player.name}</a>'


# ---------------------------------------------------------------- اللوبي

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type == "private":
        await update.message.reply_text(
            "أهلاً! هذا بوت لعبة المافيا. ضيفني لمجموعتك وسوّي /newgame هناك.\n"
            "لازم تضغط /start هنا بالخاص قبل ما تنضم للعبة، عشان أكدر أرسلك دورك سراً."
        )
    else:
        await update.message.reply_text("ضيف اللاعبين وخلي كل واحد يسوي /start للبوت بالخاص، وبعدين استخدم /newgame.")


async def new_game(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type == "private":
        await update.message.reply_text("هذا الأمر لازم يكون داخل كروب.")
        return

    existing = GAMES.get(chat.id)
    if existing and existing.phase != Phase.ENDED and existing.phase != Phase.LOBBY:
        await update.message.reply_text("فيه لعبة شغالة هسه بهالكروب. استخدم /endgame لو تريد توقفها.")
        return

    game = Game(chat_id=chat.id, creator_id=update.effective_user.id)
    GAMES[chat.id] = game
    await update.message.reply_text(
        "🎭 لعبة مافيا جديدة بدت!\n\n"
        "اكتب /join عشان تنضم.\n"
        "صاحب اللعبة يكدر يحدد عدد المافيا بـ /setmafia <عدد> قبل البدء.\n"
        "لما يخلص الكل بالانضمام، اكتب /startgame."
    )


async def join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    user = update.effective_user
    game = GAMES.get(chat.id)
    if not game or game.phase != Phase.LOBBY:
        await update.message.reply_text("ماكو لعبة بانتظار لاعبين هسه. سوّي /newgame أول.")
        return

    if user.id in game.players:
        await update.message.reply_text(f"{user.first_name} أنت منضم أصلاً.")
        return

    # تأكد إن اللاعب فتح الخاص مع البوت (عشان نكدر نرسله دوره)
    try:
        await context.bot.send_message(user.id, "تم تسجيلك باللعبة ✅ انتظر الدور يوصلك هنا وقت ما تبدي اللعبة.")
    except Forbidden:
        await update.message.reply_text(
            f"{user.first_name} لازم تفتح محادثة خاصة مع البوت أول (اضغط على اسمي وسوّي /start)، "
            "وبعدين جرب /join مرة ثانية."
        )
        return

    game.players[user.id] = Player(user_id=user.id, name=user.first_name)
    await update.message.reply_text(f"✅ {user.first_name} انضم. العدد الحالي: {len(game.players)}")


async def players_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    game = GAMES.get(update.effective_chat.id)
    if not game or not game.players:
        await update.message.reply_text("ماكو لاعبين لسه.")
        return
    names = "\n".join(f"- {p.name}" for p in game.players.values())
    await update.message.reply_text(f"👥 اللاعبين ({len(game.players)}):\n{names}")


async def set_mafia(update: Update, context: ContextTypes.DEFAULT_TYPE):
    game = GAMES.get(update.effective_chat.id)
    if not game or game.phase != Phase.LOBBY:
        await update.message.reply_text("ماكو لعبة بمرحلة الانتظار هسه.")
        return
    if update.effective_user.id != game.creator_id:
        await update.message.reply_text("بس صاحب اللعبة يكدر يحدد عدد المافيا.")
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("استخدمها هيچ: /setmafia 3")
        return
    n = int(context.args[0])
    if n < 1 or n > 6:
        await update.message.reply_text("عدد المافيا لازم يكون بين 1 و 6.")
        return
    game.mafia_count_setting = n
    await update.message.reply_text(f"✅ تم تحديد عدد المافيا: {n}")


async def end_game(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    game = GAMES.get(chat.id)
    if not game:
        await update.message.reply_text("ماكو لعبة أصلاً.")
        return
    if update.effective_user.id != game.creator_id:
        await update.message.reply_text("بس صاحب اللعبة يكدر يوقفها.")
        return
    GAMES.pop(chat.id, None)
    await update.message.reply_text("🛑 تم إنهاء اللعبة.")


# ------------------------------------------------------------ بدء اللعبة

def assign_roles(game: Game):
    player_list = list(game.players.values())
    random.shuffle(player_list)

    total = len(player_list)
    mafia_n = game.mafia_count_setting
    if not mafia_n:
        mafia_n = max(2, round(total / 5))
    mafia_n = min(mafia_n, total - 2)  # خلي أقل شيئين (طبيب + محقق) مو مافيا

    idx = 0
    for i in range(mafia_n):
        player_list[idx].role = Role.MAFIA
        idx += 1
    player_list[idx].role = Role.DOCTOR
    idx += 1
    player_list[idx].role = Role.DETECTIVE
    idx += 1
    for p in player_list[idx:]:
        p.role = Role.VILLAGER


async def start_game(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    game = GAMES.get(chat.id)
    if not game or game.phase != Phase.LOBBY:
        await update.message.reply_text("ماكو لعبة بانتظار بدء هسه.")
        return
    if update.effective_user.id != game.creator_id:
        await update.message.reply_text("بس صاحب اللعبة يكدر يبدأها.")
        return
    if len(game.players) < MIN_PLAYERS:
        await update.message.reply_text(f"تحتاج أقل شي {MIN_PLAYERS} لاعبين. العدد الحالي: {len(game.players)}")
        return

    assign_roles(game)

    mafia_names = [p.name for p in game.players.values() if p.role == Role.MAFIA]

    failed = []
    for p in game.players.values():
        text = f"دورك الليلة: <b>{p.role.value}</b>\n\n"
        if p.role == Role.MAFIA:
            others = ", ".join(n for n in mafia_names if n != p.name) or "وحدك"
            text += f"زملاؤك بالمافيا: {others}\nهدفك تقتلون القرويين بالليل بدون ما ينكشفون عليكم."
        elif p.role == Role.DOCTOR:
            text += "تكدر تحمي شخص وحد كل ليلة من القتل (تكدر تحمي نفسك)."
        elif p.role == Role.DETECTIVE:
            text += "تكدر تفحص شخص وحد كل ليلة عشان تعرف هل هو مافيا لو لا."
        else:
            text += "ماعندك قدرة خاصة، بس صوتك بالنهار يفرق!"

        try:
            await context.bot.send_message(p.user_id, text, parse_mode=ParseMode.HTML)
        except (Forbidden, BadRequest):
            failed.append(p.name)

    if failed:
        await update.message.reply_text(
            "⚠️ ماكدرت أرسل الدور لـ: " + ", ".join(failed) + "\nتأكد هذولا فتحوا خاص مع البوت."
        )

    await update.message.reply_text(
        f"🎬 اللعبة بدت! عدد اللاعبين: {len(game.players)} | عدد المافيا: {len(mafia_names)}\n"
        "راح أرسل لكل واحد عنده دور خاص رسالة بالخاص يسوي فيها إجراءه."
    )

    game.night_number = 0
    await start_night(game, context)


# --------------------------------------------------------------- الليل

async def start_night(game: Game, context: ContextTypes.DEFAULT_TYPE):
    game.phase = Phase.NIGHT
    game.night_number += 1
    game.mafia_votes.clear()
    game.doctor_target = None
    game.detective_target = None

    await context.bot.send_message(
        game.chat_id,
        f"🌙 الليلة رقم {game.night_number} بدت. النقاش متوقف... "
        f"أصحاب الأدوار الخاصة يسوون إجراءهم بالخاص (عندهم {NIGHT_SECONDS} ثانية)."
    )

    alive = game.alive_players()

    for p in alive:
        if p.role == Role.MAFIA:
            targets = [t for t in alive if t.role != Role.MAFIA]
            if targets:
                kb = [[InlineKeyboardButton(t.name, callback_data=f"mvote:{game.chat_id}:{t.user_id}")] for t in targets]
                await safe_send(context, p.user_id, "🔪 اختار الضحية الليلة:", InlineKeyboardMarkup(kb))
        elif p.role == Role.DOCTOR:
            kb = [[InlineKeyboardButton(t.name, callback_data=f"dsave:{game.chat_id}:{t.user_id}")] for t in alive]
            await safe_send(context, p.user_id, "💉 اختار شخص تحميه الليلة:", InlineKeyboardMarkup(kb))
        elif p.role == Role.DETECTIVE:
            others = [t for t in alive if t.user_id != p.user_id]
            kb = [[InlineKeyboardButton(t.name, callback_data=f"dcheck:{game.chat_id}:{t.user_id}")] for t in others]
            await safe_send(context, p.user_id, "🕵️ اختار شخص تفحصه الليلة:", InlineKeyboardMarkup(kb))

    context.job_queue.run_once(
        lambda ctx: resolve_night_job(ctx, game.chat_id), NIGHT_SECONDS, name=f"night-{game.chat_id}"
    )


async def safe_send(context, user_id, text, markup=None):
    try:
        await context.bot.send_message(user_id, text, reply_markup=markup)
    except (Forbidden, BadRequest):
        pass


async def resolve_night_job(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.NIGHT:
        return
    await resolve_night(game, context)


async def mafia_vote_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    _, chat_id, target_id = q.data.split(":")
    chat_id, target_id = int(chat_id), int(target_id)
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.NIGHT:
        await q.answer("ماكو ليلة شغالة هسه.")
        return
    user = game.players.get(q.from_user.id)
    if not user or user.role != Role.MAFIA or not user.alive:
        await q.answer("هذا مو إلك.")
        return
    game.mafia_votes[user.user_id] = target_id
    target_name = game.players[target_id].name
    await q.answer(f"صوّتت لقتل {target_name}")
    await q.edit_message_text(f"🔪 صوّتك: {target_name}")


async def doctor_save_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    _, chat_id, target_id = q.data.split(":")
    chat_id, target_id = int(chat_id), int(target_id)
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.NIGHT:
        await q.answer("ماكو ليلة شغالة هسه.")
        return
    user = game.players.get(q.from_user.id)
    if not user or user.role != Role.DOCTOR or not user.alive:
        await q.answer("هذا مو إلك.")
        return
    game.doctor_target = target_id
    target_name = game.players[target_id].name
    await q.answer(f"راح تحمي {target_name}")
    await q.edit_message_text(f"💉 اخترت تحمي: {target_name}")


async def detective_check_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    _, chat_id, target_id = q.data.split(":")
    chat_id, target_id = int(chat_id), int(target_id)
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.NIGHT:
        await q.answer("ماكو ليلة شغالة هسه.")
        return
    user = game.players.get(q.from_user.id)
    if not user or user.role != Role.DETECTIVE or not user.alive:
        await q.answer("هذا مو إلك.")
        return
    target = game.players[target_id]
    is_mafia = target.role == Role.MAFIA
    await q.answer()
    result = "مافيا 🔪" if is_mafia else "مو مافيا ✅"
    await q.edit_message_text(f"🕵️ نتيجة الفحص على {target.name}: {result}")


async def resolve_night(game: Game, context: ContextTypes.DEFAULT_TYPE):
    # حدد الضحية حسب أكثر صوت بين المافيا
    kill_id = None
    if game.mafia_votes:
        tally = {}
        for v in game.mafia_votes.values():
            tally[v] = tally.get(v, 0) + 1
        max_votes = max(tally.values())
        top = [uid for uid, c in tally.items() if c == max_votes]
        kill_id = random.choice(top)

    saved = kill_id is not None and kill_id == game.doctor_target

    if kill_id and not saved:
        victim = game.players[kill_id]
        victim.alive = False
        msg = f"☀️ طلع الصبح... للأسف {mention(victim)} توفي الليلة. كان دوره: {victim.role.value}"
    elif kill_id and saved:
        msg = "☀️ طلع الصبح... حاولت المافيا تقتل حد بس الطبيب نجاه! ماكو ضحايا الليلة 🎉"
    else:
        msg = "☀️ طلع الصبح... ماصار قتل الليلة."

    await context.bot.send_message(game.chat_id, msg, parse_mode=ParseMode.HTML)

    if await check_win(game, context):
        return

    await start_day_vote(game, context)


# -------------------------------------------------------------- النهار

async def start_day_vote(game: Game, context: ContextTypes.DEFAULT_TYPE):
    game.phase = Phase.DAY_VOTE
    game.day_votes.clear()
    alive = game.alive_players()

    kb = [[InlineKeyboardButton(p.name, callback_data=f"dvote:{game.chat_id}:{p.user_id}")] for p in alive]
    await context.bot.send_message(
        game.chat_id,
        f"🗳 وكت التصويت! عندكم {DAY_VOTE_SECONDS} ثانية تحددون منو يطلع من اللعبة.\n"
        "ناقشوا، وبعدين اضغطوا على اسم الشخص اللي تشكون فيه.",
        reply_markup=InlineKeyboardMarkup(kb),
    )

    context.job_queue.run_once(
        lambda ctx: resolve_day_job(ctx, game.chat_id), DAY_VOTE_SECONDS, name=f"day-{game.chat_id}"
    )


async def resolve_day_job(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.DAY_VOTE:
        return
    await resolve_day_vote(game, context)


async def day_vote_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    _, chat_id, target_id = q.data.split(":")
    chat_id, target_id = int(chat_id), int(target_id)
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.DAY_VOTE:
        await q.answer("ماكو تصويت شغال هسه.")
        return
    voter = game.players.get(q.from_user.id)
    if not voter or not voter.alive:
        await q.answer("بس اللاعبين الأحياء يصوتون.")
        return
    game.day_votes[voter.user_id] = target_id
    await q.answer(f"صوّتك راح لـ {game.players[target_id].name}")


async def resolve_day_vote(game: Game, context: ContextTypes.DEFAULT_TYPE):
    if not game.day_votes:
        await context.bot.send_message(game.chat_id, "ماحد صوّت، ماكو طرد اليوم.")
    else:
        tally = {}
        for v in game.day_votes.values():
            tally[v] = tally.get(v, 0) + 1
        max_votes = max(tally.values())
        top = [uid for uid, c in tally.items() if c == max_votes]
        if len(top) > 1:
            await context.bot.send_message(game.chat_id, "تعادل بالأصوات، ماكو طرد اليوم.")
        else:
            victim = game.players[top[0]]
            victim.alive = False
            await context.bot.send_message(
                game.chat_id,
                f"👋 المجموعة قررت تطرد {mention(victim)}. كان دوره: <b>{victim.role.value}</b>",
                parse_mode=ParseMode.HTML,
            )

    if await check_win(game, context):
        return

    await start_night(game, context)


# -------------------------------------------------------------- الفوز

async def check_win(game: Game, context: ContextTypes.DEFAULT_TYPE) -> bool:
    mafia_alive = len(game.alive_mafia())
    town_alive = len(game.alive_town())

    if mafia_alive == 0:
        game.phase = Phase.ENDED
        await announce_end(game, context, "🎉 القرويين فازوا! تم القضاء على كل المافيا.")
        return True
    if mafia_alive >= town_alive:
        game.phase = Phase.ENDED
        await announce_end(game, context, "🔪 المافيا فازت! صاروا أكثر أو يساوون باقي اللاعبين.")
        return True
    return False


async def announce_end(game: Game, context: ContextTypes.DEFAULT_TYPE, headline: str):
    lines = [headline, "", "الأدوار كانت:"]
    for p in game.players.values():
        status = "✅ حي" if p.alive else "💀 ميت"
        lines.append(f"- {p.name}: {p.role.value} ({status})")
    await context.bot.send_message(game.chat_id, "\n".join(lines))
    GAMES.pop(game.chat_id, None)


# ------------------------------------------------------- أوامر عربية نصية

# كل كلمة أو جملة عربية ممكن يكتبها اللاعب تتحول لنفس وظيفة الأمر الإنكليزي
ARABIC_COMMANDS = {
    "لعبة جديدة": new_game,
    "لعبه جديده": new_game,
    "جديدة": new_game,
    "دخول": join,
    "انضمام": join,
    "اريد ادخل": join,
    "اللاعبين": players_list,
    "اعرض اللاعبين": players_list,
    "ابدا": start_game,
    "ابدأ": start_game,
    "ابدأ اللعبة": start_game,
    "ابدا اللعبه": start_game,
    "انهاء": end_game,
    "إنهاء": end_game,
    "انهاء اللعبة": end_game,
    "إنهاء اللعبة": end_game,
    "ايقاف": end_game,
}


async def arabic_text_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return
    text = update.message.text.strip()

    # يدعم "مافيا 3" لتحديد عدد المافيا بالعربي
    if text.startswith("مافيا"):
        parts = text.split()
        context.args = parts[1:] if len(parts) > 1 else []
        await set_mafia(update, context)
        return

    handler = ARABIC_COMMANDS.get(text)
    if handler:
        await handler(update, context)


# --------------------------------------------- خادم صغير (مطلوب من Render)

class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Mafia bot is running")

    def log_message(self, format, *args):
        pass  # يسكت لوگات الهيلث تشيك


def start_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), _HealthHandler)
    server.serve_forever()


# --------------------------------------------------------------- تشغيل

def main():
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("حط متغير البيئة BOT_TOKEN بالتوكن اللي أعطاك ياه BotFather")

    app = Application.builder().token(token).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("newgame", new_game))
    app.add_handler(CommandHandler("join", join))
    app.add_handler(CommandHandler("players", players_list))
    app.add_handler(CommandHandler("setmafia", set_mafia))
    app.add_handler(CommandHandler("startgame", start_game))
    app.add_handler(CommandHandler("endgame", end_game))

    app.add_handler(CallbackQueryHandler(mafia_vote_cb, pattern=r"^mvote:"))
    app.add_handler(CallbackQueryHandler(doctor_save_cb, pattern=r".user_id]
            kb = [[InlineKeyboardButton(t.name, callback_data=f"dcheck:{game.chat_id}:{t.user_id}")] for t in others]
            await safe_send(context, p.user_id, "🕵️ اختار شخص تفحصه الليلة:", InlineKeyboardMarkup(kb))

    context.job_queue.run_once(
        lambda ctx: resolve_night_job(ctx, game.chat_id), NIGHT_SECONDS, name=f"night-{game.chat_id}"
    )


async def safe_send(context, user_id, text, markup=None):
    try:
        await context.bot.send_message(user_id, text, reply_markup=markup)
    except (Forbidden, BadRequest):
        pass


async def resolve_night_job(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.NIGHT:
        return
    await resolve_night(game, context)


async def mafia_vote_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    _, chat_id, target_id = q.data.split(":")
    chat_id, target_id = int(chat_id), int(target_id)
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.NIGHT:
        await q.answer("ماكو ليلة شغالة هسه.")
        return
    user = game.players.get(q.from_user.id)
    if not user or user.role != Role.MAFIA or not user.alive:
        await q.answer("هذا مو إلك.")
        return
    game.mafia_votes[user.user_id] = target_id
    target_name = game.players[target_id].name
    await q.answer(f"صوّتت لقتل {target_name}")
    await q.edit_message_text(f"🔪 صوّتك: {target_name}")


async def doctor_save_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    _, chat_id, target_id = q.data.split(":")
    chat_id, target_id = int(chat_id), int(target_id)
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.NIGHT:
        await q.answer("ماكو ليلة شغالة هسه.")
        return
    user = game.players.get(q.from_user.id)
    if not user or user.role != Role.DOCTOR or not user.alive:
        await q.answer("هذا مو إلك.")
        return
    game.doctor_target = target_id
    target_name = game.players[target_id].name
    await q.answer(f"راح تحمي {target_name}")
    await q.edit_message_text(f"💉 اخترت تحمي: {target_name}")


async def detective_check_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    _, chat_id, target_id = q.data.split(":")
    chat_id, target_id = int(chat_id), int(target_id)
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.NIGHT:
        await q.answer("ماكو ليلة شغالة هسه.")
        return
    user = game.players.get(q.from_user.id)
    if not user or user.role != Role.DETECTIVE or not user.alive:
        await q.answer("هذا مو إلك.")
        return
    target = game.players[target_id]
    is_mafia = target.role == Role.MAFIA
    await q.answer()
    result = "مافيا 🔪" if is_mafia else "مو مافيا ✅"
    await q.edit_message_text(f"🕵️ نتيجة الفحص على {target.name}: {result}")


async def resolve_night(game: Game, context: ContextTypes.DEFAULT_TYPE):
    # حدد الضحية حسب أكثر صوت بين المافيا
    kill_id = None
    if game.mafia_votes:
        tally = {}
        for v in game.mafia_votes.values():
            tally[v] = tally.get(v, 0) + 1
        max_votes = max(tally.values())
        top = [uid for uid, c in tally.items() if c == max_votes]
        kill_id = random.choice(top)

    saved = kill_id is not None and kill_id == game.doctor_target

    if kill_id and not saved:
        victim = game.players[kill_id]
        victim.alive = False
        msg = f"☀️ طلع الصبح... للأسف {mention(victim)} توفي الليلة. كان دوره: {victim.role.value}"
    elif kill_id and saved:
        msg = "☀️ طلع الصبح... حاولت المافيا تقتل حد بس الطبيب نجاه! ماكو ضحايا الليلة 🎉"
    else:
        msg = "☀️ طلع الصبح... ماصار قتل الليلة."

    await context.bot.send_message(game.chat_id, msg, parse_mode=ParseMode.HTML)

    if await check_win(game, context):
        return

    await start_day_vote(game, context)


# -------------------------------------------------------------- النهار

async def start_day_vote(game: Game, context: ContextTypes.DEFAULT_TYPE):
    game.phase = Phase.DAY_VOTE
    game.day_votes.clear()
    alive = game.alive_players()

    kb = [[InlineKeyboardButton(p.name, callback_data=f"dvote:{game.chat_id}:{p.user_id}")] for p in alive]
    await context.bot.send_message(
        game.chat_id,
        f"🗳 وكت التصويت! عندكم {DAY_VOTE_SECONDS} ثانية تحددون منو يطلع من اللعبة.\n"
        "ناقشوا، وبعدين اضغطوا على اسم الشخص اللي تشكون فيه.",
        reply_markup=InlineKeyboardMarkup(kb),
    )

    context.job_queue.run_once(
        lambda ctx: resolve_day_job(ctx, game.chat_id), DAY_VOTE_SECONDS, name=f"day-{game.chat_id}"
    )


async def resolve_day_job(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.DAY_VOTE:
        return
    await resolve_day_vote(game, context)


async def day_vote_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    _, chat_id, target_id = q.data.split(":")
    chat_id, target_id = int(chat_id), int(target_id)
    game = GAMES.get(chat_id)
    if not game or game.phase != Phase.DAY_VOTE:
        await q.answer("ماكو تصويت شغال هسه.")
        return
    voter = game.players.get(q.from_user.id)
    if not voter or not voter.alive:
        await q.answer("بس اللاعبين الأحياء يصوتون.")
        return
    game.day_votes[voter.user_id] = target_id
    await q.answer(f"صوّتك راح لـ {game.players[target_id].name}")


async def resolve_day_vote(game: Game, context: ContextTypes.DEFAULT_TYPE):
    if not game.day_votes:
        await context.bot.send_message(game.chat_id, "ماحد صوّت، ماكو طرد اليوم.")
    else:
        tally = {}
        for v in game.day_votes.values():
            tally[v] = tally.get(v, 0) + 1
        max_votes = max(tally.values())
        top = [uid for uid, c in tally.items() if c == max_votes]
        if len(top) > 1:
            await context.bot.send_message(game.chat_id, "تعادل بالأصوات، ماكو طرد اليوم.")
        else:
            victim = game.players[top[0]]
            victim.alive = False
            await context.bot.send_message(
                game.chat_id,
                f"👋 المجموعة قررت تطرد {mention(victim)}. كان دوره: <b>{victim.role.value}</b>",
                parse_mode=ParseMode.HTML,
            )

    if await check_win(game, context):
        return

    await start_night(game, context)


# -------------------------------------------------------------- الفوز

async def check_win(game: Game, context: ContextTypes.DEFAULT_TYPE) -> bool:
    mafia_alive = len(game.alive_mafia())
    town_alive = len(game.alive_town())

    if mafia_alive == 0:
        game.phase = Phase.ENDED
        await announce_end(game, context, "🎉 القرويين فازوا! تم القضاء على كل المافيا.")
        return True
    if mafia_alive >= town_alive:
        game.phase = Phase.ENDED
        await announce_end(game, context, "🔪 المافيا فازت! صاروا أكثر أو يساوون باقي اللاعبين.")
        return True
    return False


async def announce_end(game: Game, context: ContextTypes.DEFAULT_TYPE, headline: str):
    lines = [headline, "", "الأدوار كانت:"]
    for p in game.players.values():
        status = "✅ حي" if p.alive else "💀 ميت"
        lines.append(f"- {p.name}: {p.role.value} ({status})")
    await context.bot.send_message(game.chat_id, "\n".join(lines))
    GAMES.pop(game.chat_id, None)


# ------------------------------------------------------- أوامر عربية نصية

# كل كلمة أو جملة عربية ممكن يكتبها اللاعب تتحول لنفس وظيفة الأمر الإنكليزي
ARABIC_COMMANDS = {
    "لعبة جديدة": new_game,
    "لعبه جديده": new_game,
    "جديدة": new_game,
    "دخول": join,
    "انضمام": join,
    "اريد ادخل": join,
    "اللاعبين": players_list,
    "اعرض اللاعبين": players_list,
    "ابدا": start_game,
    "ابدأ": start_game,
    "ابدأ اللعبة": start_game,
    "ابدا اللعبه": start_game,
    "انهاء": end_game,
    "إنهاء": end_game,
    "انهاء اللعبة": end_game,
    "إنهاء اللعبة": end_game,
    "ايقاف": end_game,
}


async def arabic_text_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return
    text = update.message.text.strip()

    # يدعم "مافيا 3" لتحديد عدد المافيا بالعربي
    if text.startswith("مافيا"):
        parts = text.split()
        context.args = parts[1:] if len(parts) > 1 else []
        await set_mafia(update, context)
        return

    handler = ARABIC_COMMANDS.get(text)
    if handler:
        await handler(update, context)


# --------------------------------------------------------------- تشغيل

def main():
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("حط متغير البيئة BOT_TOKEN بالتوكن اللي أعطاك ياه BotFather")

    app = Application.builder().token(token).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("newgame", new_game))
    app.add_handler(CommandHandler("join", join))
    app.add_handler(CommandHandler("players", players_list))
    app.add_handler(CommandHandler("setmafia", set_mafia))
    app.add_handler(CommandHandler("startgame", start_game))
    app.add_handler(CommandHandler("endgame", end_game))

    app.add_handler(CallbackQueryHandler(mafia_vote_cb, pattern=r"^mvote:"))
    app.add_handler(CallbackQueryHandler(doctor_save_cb, pattern=r"^dsave:"))
    app.add_handler(CallbackQueryHandler(detective_check_cb, pattern=r"^dcheck:"))
    app.add_handler(CallbackQueryHandler(day_vote_cb, pattern=r"^dvote:"))

    # أوامر عربية نصية (بدون سلاش) — تلجرام ما يسمح بأوامر سلاش بحروف عربية
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, arabic_text_router))

    log.info("Bot started polling...")
    app.run_polling()


if __name__ == "__main__":
    main()
