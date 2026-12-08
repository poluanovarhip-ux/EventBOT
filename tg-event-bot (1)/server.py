"""Бот + API для Mini App в одном процессе."""
import asyncio, hashlib, hmac, json, os, re, sqlite3, time
from io import BytesIO
from datetime import datetime, timedelta
from html import escape
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, ChatMemberUpdated, InlineKeyboardButton, InlineKeyboardMarkup, Message

TOKEN = os.environ["BOT_TOKEN"]
BOT_USERNAME = os.environ["BOT_USERNAME"]
APP_SHORT = os.environ["APP_SHORT_NAME"]
TZ = ZoneInfo(os.getenv("TZ_NAME", "Europe/Amsterdam"))
PORT = int(os.getenv("PORT", "8080"))
REMIND_MIN = 15
KINDS = {"zone", "event", "track", "task", "expense", "guest", "vendor", "meta"}

# Шаблоны мероприятий. Чтобы добавить новый, достаточно добавить запись в этот словарь.
# events: время "HH:MM" в день мероприятия; tasks: days = за сколько дней до даты (отрицательное число).
TEMPLATES = {
    "wedding": {
        "title": "Свадьба",
        "categories": ["Площадка", "Кейтеринг", "Фото и видео", "Музыка", "Декор", "Платье и костюмы", "Прочее"],
        "zones": ["Вход", "Банкетный зал", "Бар", "Гардероб", "Фотозона"],
        "events": [
            {"time": "14:00", "title": "Сбор гостей", "zone": "Вход"},
            {"time": "15:00", "title": "Церемония"},
            {"time": "16:30", "title": "Фотосессия"},
            {"time": "18:00", "title": "Банкет", "zone": "Банкетный зал"},
            {"time": "21:00", "title": "Первый танец", "zone": "Банкетный зал"},
            {"time": "23:00", "title": "Завершение", "zone": "Банкетный зал"},
        ],
        "tasks": [
            {"title": "Подтвердить площадку", "days": -60, "who": ""},
            {"title": "Выбрать кейтеринг", "days": -45, "who": ""},
            {"title": "Заказать фотографа", "days": -40, "who": ""},
            {"title": "Разослать приглашения", "days": -30, "who": ""},
            {"title": "Подтвердить меню с кейтерингом", "days": -14, "who": ""},
            {"title": "Проверить рассадку", "days": -7, "who": ""},
            {"title": "Проверить музыку и тайминг с ведущим", "days": -3, "who": ""},
            {"title": "Проверить оплату подрядчиков", "days": -1, "who": ""},
        ],
        "guests": [],
    },
    "corporate": {
        "title": "Корпоратив",
        "categories": ["Площадка", "Кейтеринг", "Звук и свет", "Ведущий", "Подарки", "Прочее"],
        "zones": ["Регистрация", "Основной зал", "Бар", "Сцена"],
        "events": [
            {"time": "18:00", "title": "Регистрация гостей"},
            {"time": "18:30", "title": "Открытие и речь"},
            {"time": "19:00", "title": "Основная программа"},
            {"time": "20:30", "title": "Фуршет"},
            {"time": "22:00", "title": "Завершение"},
        ],
        "tasks": [
            {"title": "Согласовать площадку", "days": -30, "who": ""},
            {"title": "Утвердить программу и спикеров", "days": -21, "who": ""},
            {"title": "Заказать кейтеринг", "days": -14, "who": ""},
            {"title": "Подготовить список гостей", "days": -10, "who": ""},
            {"title": "Проверить звук и свет", "days": -2, "who": ""},
            {"title": "Напечатать бейджи", "days": -1, "who": ""},
        ],
        "guests": [],
    },
    "concert": {
        "title": "Концерт",
        "categories": ["Площадка", "Звук и свет", "Артисты", "Билеты и реклама", "Охрана", "Прочее"],
        "zones": ["Вход", "Сцена", "Гримёрка", "Бар", "Выход"],
        "events": [
            {"time": "16:00", "title": "Монтаж и саундчек"},
            {"time": "18:00", "title": "Открытие дверей"},
            {"time": "19:00", "title": "Разогревающий артист"},
            {"time": "20:00", "title": "Основной концерт"},
            {"time": "22:00", "title": "Завершение"},
        ],
        "tasks": [
            {"title": "Подписать договор с площадкой", "days": -60, "who": ""},
            {"title": "Согласовать райдер", "days": -30, "who": ""},
            {"title": "Запустить продажу билетов", "days": -45, "who": ""},
            {"title": "Заказать охрану", "days": -14, "who": ""},
            {"title": "Проверить технику на площадке", "days": -1, "who": ""},
            {"title": "Проверить списки на входе", "days": -1, "who": ""},
        ],
        "guests": [],
    },
    "birthday": {
        "title": "День рождения",
        "categories": ["Площадка", "Еда и напитки", "Торт", "Развлечения", "Подарки", "Прочее"],
        "zones": ["Вход", "Гостиная", "Стол с едой", "Бар"],
        "events": [
            {"time": "17:00", "title": "Сбор гостей"},
            {"time": "18:00", "title": "Торт и поздравления"},
            {"time": "19:00", "title": "Игры и музыка"},
            {"time": "21:00", "title": "Завершение"},
        ],
        "tasks": [
            {"title": "Выбрать площадку", "days": -21, "who": ""},
            {"title": "Составить список гостей", "days": -14, "who": ""},
            {"title": "Заказать торт", "days": -7, "who": ""},
            {"title": "Купить напитки и еду", "days": -2, "who": ""},
            {"title": "Подготовить музыку", "days": -1, "who": ""},
        ],
        "guests": [],
    },
}

# Какую зону получает задача из шаблона (по названию задачи). Зона должна быть в списке зон мероприятия.
TASK_ZONE = {
    "Подтвердить площадку": "Банкетный зал", "Выбрать кейтеринг": "Банкетный зал", "Заказать фотографа": "Фотозона",
    "Разослать приглашения": "Вход", "Подтвердить меню с кейтерингом": "Банкетный зал", "Проверить рассадку": "Банкетный зал",
    "Проверить музыку и тайминг с ведущим": "Банкетный зал",
    "Согласовать площадку": "Основной зал", "Утвердить программу и спикеров": "Сцена", "Заказать кейтеринг": "Бар",
    "Подготовить список гостей": "Регистрация", "Проверить звук и свет": "Сцена", "Напечатать бейджи": "Регистрация",
    "Согласовать райдер": "Гримёрка", "Запустить продажу билетов": "Вход", "Заказать охрану": "Вход",
    "Проверить технику на площадке": "Сцена", "Проверить списки на входе": "Вход",
    "Составить список гостей": "Вход", "Заказать торт": "Стол с едой", "Купить напитки и еду": "Стол с едой",
    "Подготовить музыку": "Гостиная",
}

db = sqlite3.connect(os.getenv("DB_PATH", "data.db"), check_same_thread=False)
db.execute("""create table if not exists items(
    id integer primary key autoincrement, chat_id integer not null,
    kind text not null, data text not null)""")
db.execute("create index if not exists ix_chat on items(chat_id)")
db.execute("""create table if not exists members(
    chat_id integer, user_id integer, name text, username text,
    primary key(chat_id, user_id))""")
db.execute("create table if not exists sent_marks(chat_id integer, key text, primary key(chat_id, key))")
db.execute("create table if not exists dm_users(user_id integer primary key)")  # кому бот может писать в личку


def can_dm(uid) -> bool:
    return db.execute("select 1 from dm_users where user_id=?", (int(uid),)).fetchone() is not None


def allow_dm(uid):
    db.execute("insert or ignore into dm_users(user_id) values(?)", (int(uid),))
    db.commit()


def was_sent(chat_id, key):
    return db.execute("select 1 from sent_marks where chat_id=? and key=?", (chat_id, key)).fetchone() is not None


def mark_sent(chat_id, key):
    db.execute("insert or ignore into sent_marks(chat_id, key) values(?,?)", (chat_id, key))
    db.commit()


def remember(chat_id, uid, name, username=""):
    db.execute("""insert into members values(?,?,?,?) on conflict(chat_id,user_id)
        do update set name=excluded.name, username=excluded.username""",
               (chat_id, uid, name or str(uid), username or ""))
    db.commit()


def full_name(u):
    return " ".join(filter(None, [u.first_name, u.last_name]))

bot = Bot(TOKEN)
dp = Dispatcher()


# ---------- бот ----------
async def collect_members(handler, event: Message, data):
    """Запоминаем всех, кого бот видит в группе."""
    if event.chat.type != "private":
        users = [event.from_user, *(event.new_chat_members or [])]
        for u in users:
            if u and not u.is_bot:
                remember(event.chat.id, u.id, full_name(u), u.username)
        if event.left_chat_member:
            db.execute("delete from members where chat_id=? and user_id=?",
                       (event.chat.id, event.left_chat_member.id))
            db.commit()
    return await handler(event, data)


dp.message.outer_middleware(collect_members)


@dp.chat_member()
async def on_member(ev: ChatMemberUpdated):
    u = ev.new_chat_member.user
    if u.is_bot:
        return
    if ev.new_chat_member.status in ("left", "kicked"):
        db.execute("delete from members where chat_id=? and user_id=?", (ev.chat.id, u.id))
        db.commit()
    else:
        remember(ev.chat.id, u.id, full_name(u), u.username)


@dp.message(Command("start", "app"))
async def open_panel(m: Message):
    if m.chat.type == "private":
        if m.from_user:
            allow_dm(m.from_user.id)
        await m.answer("Добавь меня в чат мероприятия и напиши там /app. Теперь я смогу присылать тебе назначенные задачи")
        return
    url = f"https://t.me/{BOT_USERNAME}/{APP_SHORT}?startapp={m.chat.id}"
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Открыть панель", url=url)]])
    await m.answer("Панель мероприятия: расписание, зоны, музыка, задачи", reply_markup=kb)


SOS_PAUSE = 60
SOS_DEFAULT = "Нужна помощь"
sos_last: dict[tuple, float] = {}  # (chat_id, user_id) -> time.monotonic() последнего SOS


class SosLimited(Exception):
    def __init__(self, wait):
        self.wait = wait


def zones_of(chat_id):
    rows = db.execute("select data from items where chat_id=? and kind='zone'", (chat_id,)).fetchall()
    return [json.loads(r[0]) for r in rows]


def mention(uid, name):
    return f'<a href="tg://user?id={int(uid)}">{escape(name)}</a>'


async def send_sos(chat_id: int, sender_id: int, sender_name: str, zone_title: str, text: str) -> None:
    key = (chat_id, sender_id)
    wait = SOS_PAUSE - (time.monotonic() - sos_last.get(key, -SOS_PAUSE))
    if wait > 0:
        raise SosLimited(int(wait) + 1)
    sos_last[key] = time.monotonic()
    zone = next((z for z in zones_of(chat_id) if z.get("title", "").lower() == zone_title.lower()), {})
    title = zone.get("title") or zone_title
    if zone.get("who_id"):
        line = "Ответственный: " + mention(zone["who_id"], zone.get("who") or "ответственный")
    elif zone.get("who"):
        line = "Ответственный: " + escape(zone["who"])
    else:
        admins = []
        try:
            for a in await bot.get_chat_administrators(chat_id):
                if not a.user.is_bot:
                    admins.append(mention(a.user.id, full_name(a.user)))
        except Exception as e:
            print("sos admins error:", e)
        line = "Ответственного нет, зову админов: " + ", ".join(admins) if admins else "Ответственного нет"
    await bot.send_message(
        chat_id, f"🆘 SOS · {escape(title)}\n{escape(text)}\nОт: {escape(sender_name)}\n{line}",
        parse_mode="HTML")


@dp.message(Command("sos"))
async def sos_cmd(m: Message, command: CommandObject):
    if m.chat.type == "private":
        await m.answer("SOS работает только в чате мероприятия")
        return
    if not m.from_user:
        return
    args = (command.args or "").strip()
    titles = [z["title"] for z in zones_of(m.chat.id) if z.get("title")]
    hit = [t for t in titles if args.lower() == t.lower() or args.lower().startswith(t.lower() + " ")]
    if not hit:
        hint = "Зоны: " + ", ".join(titles) if titles else "Зон пока нет"
        await m.answer(escape("Укажи зону из списка: /sos <зона> <текст>") + "\n" + escape(hint), parse_mode="HTML")
        return
    zone = max(hit, key=len)
    text = args[len(zone):].strip()[:200] or SOS_DEFAULT
    try:
        await send_sos(m.chat.id, m.from_user.id, full_name(m.from_user), zone, text)
    except SosLimited as e:
        await m.answer(f"Подожди {e.wait} сек, SOS уже отправлен")


@dp.message(Command("mytasks"))
async def mytasks_cmd(m: Message):
    if m.chat.type == "private":
        await m.answer("Команда работает в чате мероприятия")
        return
    if not m.from_user:
        return
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    mine = []
    for (raw,) in db.execute("select data from items where kind='task' and chat_id=?", (m.chat.id,)).fetchall():
        d = json.loads(raw)
        if d.get("done") or str(d.get("who_id")) != str(m.from_user.id):
            continue
        mine.append(d)
    if not mine:
        await m.answer("Открытых задач на тебе нет")
        return
    mine.sort(key=lambda d: (not d.get("due"), str(d.get("due") or "")))
    lines = []
    for d in mine:
        line = escape(d.get("title", ""))
        due = str(d.get("due") or "")
        if due:
            try:
                due_txt = datetime.strptime(due, "%Y-%m-%d").strftime("%d.%m")
            except ValueError:
                due_txt = due
            line += " — срок " + escape(due_txt)
            if due < today:
                line += " (просрочено)"
        lines.append(line)
    await m.answer("\n".join(lines), parse_mode="HTML")


@dp.message(Command("rsvp"))
async def rsvp_cmd(m: Message):
    if m.chat.type == "private":
        await m.answer("Команда работает в чате мероприятия")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Приду", callback_data="rsvp:yes:1"),
        InlineKeyboardButton(text="Приду с +1", callback_data="rsvp:yes:2"),
        InlineKeyboardButton(text="Не приду", callback_data="rsvp:no:1"),
    ]])
    await m.answer(escape("Придёшь на мероприятие?"), parse_mode="HTML", reply_markup=kb)


@dp.callback_query(F.data.startswith("rsvp:"))
async def rsvp_cb(cb: CallbackQuery):
    parts = (cb.data or "").split(":")
    if len(parts) != 3 or parts[1] not in ("yes", "no") or parts[2] not in ("1", "2"):
        await cb.answer("Не удалось записать ответ")
        return
    user = cb.from_user
    if not cb.message or not user or user.is_bot:
        await cb.answer("Не удалось записать ответ")
        return
    status, count = parts[1], int(parts[2])
    chat, uid, name = cb.message.chat.id, user.id, full_name(user) or str(user.id)
    remember(chat, uid, name, user.username or "")
    found = None
    for id_, raw in db.execute("select id, data from items where chat_id=? and kind='guest'", (chat,)).fetchall():
        d = json.loads(raw)
        if str(d.get("user_id")) == str(uid):
            found = (id_, d)
            break
    if found:
        data = {**found[1], "title": name, "count": count, "status": status}
        db.execute("update items set data=? where id=?", (json.dumps(data, ensure_ascii=False), found[0]))
    else:
        data = {"title": name, "count": count, "status": status, "user_id": uid, "source": "rsvp"}
        db.execute("insert into items(chat_id, kind, data) values(?,?,?)",
                   (chat, "guest", json.dumps(data, ensure_ascii=False)))
    db.commit()
    await cb.answer("Записали")


# ---------- задачи: уведомление исполнителю ----------
task_notice: dict[tuple, float] = {}   # (task_id, who_id) -> время последнего уведомления
pending_q: dict[tuple, tuple] = {}     # (chat_id, user_id) -> (task_id, время), ждём текст вопроса
PRIO = {"low": "низкий", "medium": "средний", "high": "высокий"}


def task_status(d):
    return d.get("status") or ("done" if d.get("done") else "new")


def date_ru(s):
    try:
        return datetime.strptime(str(s), "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return str(s)


def event_name(chat):
    for (raw,) in db.execute("select data from items where chat_id=? and kind='meta'", (chat,)).fetchall():
        return json.loads(raw).get("name") or "Мероприятие"
    return "Мероприятие"


def task_kb(status):
    row = []
    if status == "new":
        row.append(InlineKeyboardButton(text="Принять", callback_data="tk:acc:%d"))
    row.append(InlineKeyboardButton(text="Задать вопрос", callback_data="tk:ask:%d"))
    row.append(InlineKeyboardButton(text="Выполнено", callback_data="tk:done:%d"))
    return row


def kb_for(tid, status):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=b.text, callback_data=b.callback_data % tid) for b in task_kb(status)]])


async def notify_task(chat, tid, d) -> bool:
    uid = int(d["who_id"])
    if time.monotonic() - task_notice.get((tid, uid), -1e9) < 300:
        return False
    task_notice[(tid, uid)] = time.monotonic()
    zone = ""
    if d.get("zone_id") not in ("", None):
        row = db.execute("select data from items where id=? and chat_id=? and kind='zone'",
                         (int(d["zone_id"]), chat)).fetchone()
        zone = json.loads(row[0]).get("title", "") if row else ""
    lines = [f"📌 {escape(event_name(chat))}", "Тебе назначена задача", ""]
    if zone: lines.append(f"Зона: {escape(zone)}")
    lines.append(f"Задача: {escape(d['title'])}")
    if d.get("due"): lines.append(f"Дедлайн: {escape(date_ru(d['due']))}")
    if d.get("notes"): lines.append(f"Комментарий: {escape(d['notes'])}")
    text, kb = "\n".join(lines), kb_for(tid, "new")
    if can_dm(uid):
        try:
            await bot.send_message(uid, text, parse_mode="HTML", reply_markup=kb)
            return True
        except Exception as e:
            print("task dm error:", e)
    try:  # человек не запускал бота или заблокировал его: пишем в чат с упоминанием
        await bot.send_message(chat, mention(uid, d.get("who") or "исполнитель") + "\n" + text,
                               parse_mode="HTML", reply_markup=kb)
        return True
    except Exception as e:
        print("task chat notify error:", e)
        return False


@dp.callback_query(F.data.startswith("tk:"))
async def task_cb(cb: CallbackQuery):
    try:
        _, act, tid = (cb.data or "").split(":")
        tid = int(tid)
    except ValueError:
        await cb.answer("Не удалось обработать")
        return
    row = db.execute("select chat_id, data from items where id=? and kind='task'", (tid,)).fetchone()
    if not row or not cb.message:
        await cb.answer("Задача удалена", show_alert=True)
        return
    d = json.loads(row[1])
    if str(d.get("who_id")) != str(cb.from_user.id):
        await cb.answer("Эта задача назначена не тебе", show_alert=True)
        return
    st = task_status(d)
    if act == "ask":
        pending_q[(cb.message.chat.id, cb.from_user.id)] = (tid, time.monotonic())
        await cb.message.answer("Напиши вопрос по задаче одним сообщением, я передам его организатору")
        await cb.answer()
        return
    if act == "acc" and st == "new":
        d["status"], label = "accepted", "принято"
    elif act == "done" and st != "done":
        d["status"], d["done"], label = "done", True, "выполнено"
    else:
        await cb.answer("Статус уже обновлён")
        return
    db.execute("update items set data=? where id=?", (json.dumps(d, ensure_ascii=False), tid))
    db.commit()
    base = (getattr(cb.message, "html_text", "") or "").split("\n\nСтатус:")[0]
    try:
        await cb.message.edit_text(base + f"\n\nСтатус: {label}", parse_mode="HTML",
                                   reply_markup=None if d["status"] == "done" else kb_for(tid, "accepted"))
    except Exception as e:
        print("task edit error:", e)
    await cb.answer("Записали")


@dp.message(F.text, lambda m: bool(m.from_user) and (m.chat.id, m.from_user.id) in pending_q
            and not (m.text or "").startswith("/"))
async def task_question(m: Message):
    tid, ts = pending_q.pop((m.chat.id, m.from_user.id))
    if time.monotonic() - ts > 600:
        return
    row = db.execute("select chat_id, data from items where id=? and kind='task'", (tid,)).fetchone()
    if not row:
        return
    chat, d = row[0], json.loads(row[1])
    who = []
    if d.get("created_by"):
        r = db.execute("select name from members where chat_id=? and user_id=?", (chat, d["created_by"])).fetchone()
        who.append(mention(d["created_by"], r[0] if r else "организатор"))
    else:
        try:
            who = [mention(a.user.id, full_name(a.user)) for a in await bot.get_chat_administrators(chat) if not a.user.is_bot]
        except Exception as e:
            print("question admins error:", e)
    text = (f"Вопрос по задаче «{escape(d.get('title', ''))}» от {mention(m.from_user.id, full_name(m.from_user))}:\n"
            f"{escape(m.text[:500])}\n{', '.join(who)}")
    await bot.send_message(chat, text, parse_mode="HTML")
    await m.answer("Вопрос отправлен")


async def reminder_loop():
    while True:
        await asyncio.sleep(30)
        try:
            now = datetime.now(TZ).replace(tzinfo=None)
            for id_, chat, raw in db.execute("select id, chat_id, data from items where kind='event'").fetchall():
                d = json.loads(raw)
                if d.get("notified") or not d.get("start"):
                    continue
                left = datetime.fromisoformat(d["start"]) - now
                if timedelta(minutes=-10) < left <= timedelta(minutes=REMIND_MIN):
                    mins = max(int(left.total_seconds() // 60), 0)
                    text = f"⏰ Через {mins} мин: {escape(d['title'])}"
                    if d.get("zone"): text += f"\nЗона: {escape(d['zone'])}"
                    if d.get("who"):
                        who = escape(d["who"])
                        if d.get("who_id"):
                            who = f'<a href="tg://user?id={int(d["who_id"])}">{who}</a>'
                        text += f"\nОтветственный: {who}"
                    await bot.send_message(chat, text, parse_mode="HTML")
                    d["notified"] = True
                    db.execute("update items set data=? where id=?", (json.dumps(d, ensure_ascii=False), id_))
                    db.commit()
        except Exception as e:
            print("reminder error:", e)


def _digest_who(d):
    name = escape(d.get("who") or "Без ответственного")
    if d.get("who_id"):
        return f'<a href="tg://user?id={int(d["who_id"])}">{name}</a>'
    return name


def _digest_text(chat, today):
    events, due_today, overdue = [], [], {}
    for (raw,) in db.execute("select data from items where chat_id=? and kind in ('event','task')", (chat,)).fetchall():
        d = json.loads(raw)
        if "start" in d:
            if str(d.get("start", ""))[:10] == today:
                events.append(d)
        elif "due" in d:
            due = d.get("due") or ""
            if d.get("done") or not due:
                continue
            if due == today:
                due_today.append(d)
            elif due < today:
                overdue.setdefault((d.get("who_id") or "", d.get("who") or ""), []).append(d)
    parts = []
    if events:
        events.sort(key=lambda e: e["start"])
        lines = []
        for e in events:
            line = f"{escape(e['start'][11:16])} — {escape(e.get('title', ''))}"
            if e.get("zone"):
                line += f" ({escape(e['zone'])})"
            lines.append(line)
        parts.append("<b>События сегодня</b>\n" + "\n".join(lines))
    if due_today:
        lines = []
        for t in due_today:
            line = escape(t.get("title", ""))
            if t.get("who") or t.get("who_id"):
                line += " — " + _digest_who(t)
            lines.append(line)
        parts.append("<b>Задачи на сегодня</b>\n" + "\n".join(lines))
    if overdue:
        blocks = []
        for tasks in overdue.values():
            titles = "\n".join(f"• {escape(t.get('title', ''))} (срок {escape(t['due'])})" for t in tasks)
            blocks.append(_digest_who(tasks[0]) + "\n" + titles)
        parts.append("<b>Просроченные задачи</b>\n" + "\n\n".join(blocks))
    if not parts:
        return "На сегодня событий и задач нет"
    return "Сводка на сегодня\n\n" + "\n\n".join(parts)


def _pre_event_text(chat, days_left):
    open_tasks = no_owner = unanswered = 0
    for kind, raw in db.execute("select kind, data from items where chat_id=? and kind in ('task','zone','guest')", (chat,)).fetchall():
        d = json.loads(raw)
        if kind == "task":
            if not d.get("done"):
                open_tasks += 1
        elif kind == "zone":
            if not d.get("who") and not d.get("who_id"):
                no_owner += 1
        elif d.get("status", "wait") == "wait":
            try:
                unanswered += int(d.get("count", 1))
            except (TypeError, ValueError):
                unanswered += 1
    return (f"До мероприятия осталось {days_left} дн.\n"
            f"Незакрытых задач: {open_tasks}\n"
            f"Зон без ответственного: {no_owner}\n"
            f"Гостей без ответа: {unanswered}")


def digest_time_of(meta):
    try:
        return datetime.strptime(meta.get("digest_time") or "09:00", "%H:%M").time()
    except (TypeError, ValueError, AttributeError):
        return datetime.strptime("09:00", "%H:%M").time()


def _overdue_by_assignee(chat, today):
    result = {}
    for (raw,) in db.execute("select data from items where chat_id=? and kind='task'", (chat,)).fetchall():
        d = json.loads(raw)
        due = str(d.get("due") or "")
        if d.get("done") or not due or due >= today or not d.get("who_id"):
            continue
        who_id = int(d["who_id"])
        entry = result.setdefault(who_id, (d.get("who") or "Ответственный", []))
        entry[1].append(d)
    return result


def _overdue_text(who_id, who_name, tasks):
    mention = f'<a href="tg://user?id={int(who_id)}">{escape(who_name)}</a>'
    lines = []
    for t in sorted(tasks, key=lambda x: str(x.get("due") or "")):
        lines.append(f"• {escape(t.get('title', ''))} (срок {escape(str(t.get('due')))})")
    return mention + ", у тебя просроченные задачи:\n" + "\n".join(lines)


async def digest_loop():
    while True:
        await asyncio.sleep(60)
        try:
            metas = {}
            for chat, raw in db.execute("select chat_id, data from items where kind='meta' order by id").fetchall():
                metas.setdefault(chat, raw)
        except Exception as e:
            print("digest error:", e)
            continue
        for chat, raw in metas.items():
            try:
                meta = json.loads(raw)
                event_date = datetime.strptime(meta.get("date") or "", "%Y-%m-%d").date()
                now = datetime.now(TZ).replace(tzinfo=None)
                today = now.strftime("%Y-%m-%d")
                dt = digest_time_of(meta)
                if now.time() < dt:
                    continue
                if not was_sent(chat, "digest:" + today):
                    await bot.send_message(chat, _digest_text(chat, today), parse_mode="HTML")
                    mark_sent(chat, "digest:" + today)
                for who_id, (who_name, tasks) in _overdue_by_assignee(chat, today).items():
                    okey = f"overdue:{who_id}:{today}"
                    if was_sent(chat, okey):
                        continue
                    await bot.send_message(chat, _overdue_text(who_id, who_name, tasks), parse_mode="HTML")
                    mark_sent(chat, okey)
                days_left = (event_date - now.date()).days
                key = f"pre:{days_left}:{meta['date']}"
                if days_left in (7, 3, 1) and not was_sent(chat, key):
                    await bot.send_message(chat, _pre_event_text(chat, days_left), parse_mode="HTML")
                    mark_sent(chat, key)
            except Exception as e:
                print("digest error:", chat, e)


# ---------- авторизация через initData ----------
def parse_init_data(raw: str):
    pairs = dict(parse_qsl(raw, keep_blank_values=True))
    got = pairs.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    calc = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, got) or time.time() - int(pairs.get("auth_date", 0)) > 86400:
        return None
    return pairs


async def chat_of(request) -> int:
    """Чат берём из start_param и проверяем, что юзер реально в этом чате."""
    try:
        p = parse_init_data(request.headers.get("X-Init-Data", ""))
        chat_id = int(p["start_param"])
        user = json.loads(p["user"])
        user_id = user["id"]
        member = await bot.get_chat_member(chat_id, user_id)
        if member.status in ("left", "kicked"):
            raise ValueError
        remember(chat_id, user_id, " ".join(filter(None, [user.get("first_name"), user.get("last_name")])),
                 user.get("username", ""))
        if user.get("allows_write_to_pm"):
            allow_dm(user_id)
        request["uid"] = user_id
        return chat_id
    except Exception:
        raise web.HTTPForbidden(text="Открой панель кнопкой из чата")


admin_cache: dict[tuple, tuple] = {}
avatar_cache: dict[int, tuple] = {}


async def is_admin(chat, uid) -> bool:
    hit = admin_cache.get((chat, uid))
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    try:
        ok = (await bot.get_chat_member(chat, uid)).status in ("creator", "administrator")
    except Exception:
        ok = False
    admin_cache[(chat, uid)] = (time.monotonic(), ok)
    return ok


def forbid(text="Недостаточно прав. Это могут делать админы чата"):
    return web.HTTPForbidden(text=text)


async def can_edit(chat, uid, kind, d, patch) -> bool:
    if await is_admin(chat, uid):
        return True
    if kind == "meta":
        return False
    if d.get("created_by") == uid:
        return True
    if kind == "task" and str(d.get("who_id")) == str(uid) and set(patch) <= {"status", "done"}:
        return True
    return kind == "guest" and str(d.get("user_id")) == str(uid)


def norm(kind, data, patch):
    """Держим в согласии старые и новые поля: done/status у задач, paid/status у расходов."""
    if kind == "task":
        if "status" in patch:
            data["done"] = patch["status"] == "done"
        elif "done" in patch:
            old = task_status({**data, "done": False}) if "status" in data else "new"
            data["status"] = "done" if patch["done"] else ("new" if old == "done" else old)
    elif kind == "expense":
        if "status" in patch:
            data["paid"] = patch["status"] == "paid"
        elif "paid" in patch:
            data["status"] = "paid" if patch["paid"] else "planned"
    return data


# ---------- API ----------
async def me_api(request):
    chat = await chat_of(request)
    return web.json_response({"id": request["uid"], "admin": await is_admin(chat, request["uid"])})


async def avatar_api(request):
    chat = await chat_of(request)
    try:
        uid = int(request.match_info["uid"])
    except ValueError:
        raise web.HTTPBadRequest()
    if not db.execute("select 1 from members where chat_id=? and user_id=?", (chat, uid)).fetchone():
        raise web.HTTPNotFound()
    hit = avatar_cache.get(uid)
    if not hit or time.time() - hit[0] > 86400:
        data = None
        try:
            ph = await bot.get_user_profile_photos(uid, limit=1)
            if ph.total_count and ph.photos:
                buf = BytesIO()
                await bot.download(ph.photos[0][0].file_id, destination=buf)
                data = buf.getvalue()
        except Exception as e:
            print("avatar error:", e)
        if len(avatar_cache) > 500:
            avatar_cache.clear()
        avatar_cache[uid] = hit = (time.time(), data)
    if not hit[1]:
        raise web.HTTPNotFound()
    return web.Response(body=hit[1], content_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


def clean_task(chat, body, base=None):
    d = dict(base or {})
    title = str(body.get("title") or "").strip()[:120]
    if not title:
        raise web.HTTPBadRequest(text="Заполни название задачи")
    d["title"] = title
    d["notes"] = str(body.get("notes") or "").strip()[:1000]
    d["block"] = str(body.get("block") or "").strip()[:60]
    due = str(body.get("due") or "")
    d["due"] = due if re.fullmatch(r"\d{4}-\d{2}-\d{2}", due) else ""
    d["priority"] = body.get("priority") if body.get("priority") in PRIO else "medium"
    try:
        zid = int(body.get("zone_id"))
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="Выбери зону")
    if not db.execute("select 1 from items where id=? and chat_id=? and kind='zone'", (zid, chat)).fetchone():
        raise web.HTTPBadRequest(text="Зона не найдена")
    d["zone_id"] = zid
    who = body.get("who_id")
    if who in ("", None, 0):
        d["who_id"], d["who"] = "", ""
    else:
        try:
            who = int(who)
        except (TypeError, ValueError):
            raise web.HTTPBadRequest()
        r = db.execute("select name from members where chat_id=? and user_id=?", (chat, who)).fetchone()
        if not r:
            raise web.HTTPBadRequest(text="Этого человека нет в чате")
        d["who_id"], d["who"] = who, r[0]
    return d


async def task_create(request):
    chat = await chat_of(request)
    try:
        body = await request.json()
    except Exception:
        raise web.HTTPBadRequest()
    d = clean_task(chat, body)
    d.update(done=False, status="new", created_by=request["uid"])
    if d["who_id"]:
        d["assigned_at"] = datetime.now(TZ).strftime("%Y-%m-%dT%H:%M")
    cur = db.execute("insert into items(chat_id, kind, data) values(?,?,?)",
                     (chat, "task", json.dumps(d, ensure_ascii=False)))
    db.commit()
    sent = bool(body.get("notify") and d["who_id"] and await notify_task(chat, cur.lastrowid, d))
    return web.json_response({"id": cur.lastrowid, "notified": sent})


async def task_update(request):
    chat = await chat_of(request)
    tid = int(request.match_info["id"])
    row = db.execute("select data from items where id=? and chat_id=? and kind='task'", (tid, chat)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    old = json.loads(row[0])
    if not await can_edit(chat, request["uid"], "task", old, {"title"}):
        raise forbid()
    try:
        body = await request.json()
    except Exception:
        raise web.HTTPBadRequest()
    d = clean_task(chat, body, old)
    changed = str(old.get("who_id") or "") != str(d["who_id"] or "")
    if changed and d["who_id"]:
        d["assigned_at"] = datetime.now(TZ).strftime("%Y-%m-%dT%H:%M")
        if task_status(d) != "done":
            d["status"] = "new"
    db.execute("update items set data=? where id=?", (json.dumps(d, ensure_ascii=False), tid))
    db.commit()
    sent = bool(changed and body.get("notify") and d["who_id"] and await notify_task(chat, tid, d))
    return web.json_response({"ok": True, "notified": sent})

async def list_items(request):
    chat = await chat_of(request)
    rows = db.execute("select id, kind, data from items where chat_id=?", (chat,)).fetchall()
    return web.json_response([{"id": i, "kind": k, **json.loads(d)} for i, k, d in rows])


async def list_members(request):
    chat = await chat_of(request)
    try:  # админов Telegram отдаёт всегда
        for a in await bot.get_chat_administrators(chat):
            if not a.user.is_bot:
                remember(chat, a.user.id, full_name(a.user), a.user.username)
    except Exception as e:
        print("admins error:", e)
    rows = db.execute("select user_id, name, username from members where chat_id=? order by name", (chat,)).fetchall()
    return web.json_response([{"id": i, "name": n, "username": u} for i, n, u in rows])


async def add_item(request):
    chat = await chat_of(request)
    body = await request.json()
    kind = body.pop("kind", None)
    if kind not in KINDS or len(json.dumps(body)) > 2000:
        raise web.HTTPBadRequest()
    uid = request["uid"]
    if kind == "meta" and not await is_admin(chat, uid):
        raise forbid()
    body = norm(kind, {**{k: v for k, v in body.items() if k != "created_by"}, "created_by": uid}, body)
    cur = db.execute("insert into items(chat_id, kind, data) values(?,?,?)",
                     (chat, kind, json.dumps(body, ensure_ascii=False)))
    db.commit()
    return web.json_response({"id": cur.lastrowid})


async def patch_item(request):
    chat = await chat_of(request)
    id_ = int(request.match_info["id"])
    row = db.execute("select kind, data from items where id=? and chat_id=?", (id_, chat)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    kind, old = row[0], json.loads(row[1])
    patch = {k: v for k, v in (await request.json()).items() if k != "created_by"}
    if not await can_edit(chat, request["uid"], kind, old, patch):
        raise forbid()
    data = norm(kind, {**old, **patch}, patch)
    db.execute("update items set data=? where id=?", (json.dumps(data, ensure_ascii=False), id_))
    db.commit()
    return web.json_response({"ok": True})


async def delete_item(request):
    chat = await chat_of(request)
    id_ = int(request.match_info["id"])
    row = db.execute("select kind, data from items where id=? and chat_id=?", (id_, chat)).fetchone()
    if row and not await can_edit(chat, request["uid"], row[0], json.loads(row[1]), {"title"}):
        raise forbid()
    db.execute("delete from items where id=? and chat_id=?", (id_, chat))
    db.commit()
    return web.json_response({"ok": True})


async def import_guests(request):
    chat = await chat_of(request)
    try:
        text = (await request.json()).get("text")
    except Exception:
        raise web.HTTPBadRequest()
    if not isinstance(text, str) or len(text) > 4000:
        raise web.HTTPBadRequest()
    existing = set()
    for (raw,) in db.execute("select data from items where chat_id=? and kind='guest'", (chat,)).fetchall():
        existing.add(str(json.loads(raw).get("title", "")).strip().lower())
    added = skipped = 0
    names = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if names >= 200:
            break
        names += 1
        count = 1
        mt = re.match(r"^(.*?)\s*\+\s*(\d+)$", line)
        if mt and 1 <= int(mt.group(2)) <= 10:
            line, count = mt.group(1), int(mt.group(2)) + 1  # "+1" значит гость и ещё один человек
        name = line.strip()[:100].strip()
        if not name:
            continue
        if name.lower() in existing:
            skipped += 1
            continue
        existing.add(name.lower())
        db.execute("insert into items(chat_id, kind, data) values(?,?,?)",
                   (chat, "guest", json.dumps({"title": name, "count": count, "status": "wait", "source": "import"},
                                              ensure_ascii=False)))
        added += 1
    db.commit()
    return web.json_response({"ok": True, "added": added, "skipped": skipped})


async def sos_api(request):
    chat = await chat_of(request)
    try:
        body = await request.json()
        zone = str(body.get("zone", "")).strip()
        text = str(body.get("text") or "").strip()[:200] or SOS_DEFAULT
        user = json.loads(parse_init_data(request.headers.get("X-Init-Data", ""))["user"])
    except Exception:
        raise web.HTTPBadRequest()
    if not any(z.get("title", "").lower() == zone.lower() for z in zones_of(chat)):
        raise web.HTTPBadRequest()
    name = " ".join(filter(None, [user.get("first_name"), user.get("last_name")])) or str(user["id"])
    try:
        await send_sos(chat, user["id"], name, zone, text)
    except SosLimited as e:
        return web.json_response({"error": "limited", "wait": e.wait}, status=429)
    return web.json_response({"ok": True})


async def apply_template(request):
    chat = await chat_of(request)
    uid = request["uid"]
    if not await is_admin(chat, uid):
        raise forbid()
    try:
        name = (await request.json()).get("name")
    except Exception:
        raise web.HTTPBadRequest()
    tpl = TEMPLATES.get(name) if isinstance(name, str) else None
    if not tpl:
        raise web.HTTPBadRequest()
    rows = db.execute("select id, kind, data from items where chat_id=? order by id", (chat,)).fetchall()
    have = [(i, k, json.loads(d)) for i, k, d in rows]
    zone_ids = {d.get("title", "").lower(): i for i, k, d in have if k == "zone"}
    zones = set(zone_ids)
    events = {(d.get("title"), d.get("start")) for _, k, d in have if k == "event"}
    tasks = {d.get("title", "").lower() for _, k, d in have if k == "task"}
    meta = next(((i, d) for i, k, d in have if k == "meta"), None)
    base = None
    try:
        base = datetime.strptime((meta[1].get("date") if meta else "") or "", "%Y-%m-%d")
    except (ValueError, TypeError):
        pass

    def add(kind, data):
        cur = db.execute("insert into items(chat_id, kind, data) values(?,?,?)",
                         (chat, kind, json.dumps({**data, "created_by": uid}, ensure_ascii=False)))
        return cur.lastrowid

    created = {"zone": 0, "task": 0, "event": 0}
    skipped = skipped_events = 0
    for title in tpl["zones"]:
        if title.lower() in zones:
            skipped += 1
            continue
        zones.add(title.lower())
        zone_ids[title.lower()] = add("zone", {"title": title, "who": "", "who_id": "", "contact": ""})
        created["zone"] += 1
    for t in tpl["tasks"]:
        if t["title"].lower() in tasks:
            skipped += 1
            continue
        tasks.add(t["title"].lower())
        data = {"title": t["title"], "who": t.get("who", ""), "done": False, "status": "new", "priority": "medium",
                "zone_id": zone_ids.get(TASK_ZONE.get(t["title"], "").lower(), "")}
        if base:
            data["due"] = (base + timedelta(days=t["days"])).strftime("%Y-%m-%d")
        add("task", data)
        created["task"] += 1
    for e in tpl["events"]:
        if not base:
            skipped_events += 1
            continue
        start = base.strftime("%Y-%m-%d") + "T" + e["time"]
        if (e["title"], start) in events:
            skipped += 1
            continue
        events.add((e["title"], start))
        add("event", {"start": start, "title": e["title"], "zone": e.get("zone", ""),
                      "who": "", "who_id": "", "notified": False})
        created["event"] += 1
    old = meta[1].get("categories") if meta else None
    cats = [c for c in old if isinstance(c, str)] if isinstance(old, list) else []
    merged = cats + [c for c in tpl["categories"] if c not in cats]
    if meta:
        db.execute("update items set data=? where id=?",
                   (json.dumps({**meta[1], "categories": merged}, ensure_ascii=False), meta[0]))
    else:
        add("meta", {"name": "", "date": "", "budget": "", "categories": merged})
    db.commit()
    res = {"ok": True, "created": created, "skipped": skipped}
    if skipped_events:
        res["skipped_events"] = skipped_events
        res["note"] = "Укажи дату мероприятия, тогда добавится программа"
    return web.json_response(res)


async def shift_api(request):
    chat = await chat_of(request)
    try:
        body = await request.json()
        minutes, mode, item_id = body.get("minutes"), body.get("mode"), body.get("item_id")
    except Exception:
        raise web.HTTPBadRequest()
    if type(minutes) is not int or minutes == 0 or not -180 <= minutes <= 180:
        raise web.HTTPBadRequest()
    if mode not in ("all", "one"):
        raise web.HTTPBadRequest()
    if item_id is not None and type(item_id) is not int:
        raise web.HTTPBadRequest()
    if mode == "one" and item_id is None:
        raise web.HTTPBadRequest()
    rows = db.execute("select id, data from items where chat_id=? and kind='event'", (chat,)).fetchall()
    events = sorted(((i, json.loads(d)) for i, d in rows), key=lambda r: str(r[1].get("start", "")))
    if item_id is not None and not any(i == item_id for i, _ in events):
        raise web.HTTPNotFound()
    if mode == "one":
        targets = [r for r in events if r[0] == item_id]
    elif item_id is not None:
        pos = next(n for n, r in enumerate(events) if r[0] == item_id)
        targets = events[pos:]
    else:
        now = datetime.now(TZ).strftime("%Y-%m-%dT%H:%M")
        targets = [r for r in events if str(r[1].get("start", "")) >= now]
    delta = timedelta(minutes=minutes)
    changed = []
    for i, data in targets:
        try:
            new = (datetime.fromisoformat(data["start"]) + delta).strftime("%Y-%m-%dT%H:%M")
        except (KeyError, ValueError, TypeError):
            continue
        data["start"] = new
        data["notified"] = False
        db.execute("update items set data=? where id=?", (json.dumps(data, ensure_ascii=False), i))
        changed.append(data)
    db.commit()
    if changed:
        lines = [f"{escape(d['start'][11:16])} — {escape(str(d.get('title', '')))}" for d in changed]
        text = f"Программа сдвинута на {minutes} мин:\n" + "\n".join(lines)
        try:
            await bot.send_message(chat, text, parse_mode="HTML")
        except Exception as e:
            print("shift message error:", e)
    return web.json_response({"ok": True, "changed": len(changed)})


async def index(_):
    return web.FileResponse(os.path.join(os.path.dirname(__file__), "index.html"))


async def main():
    app = web.Application()
    app.add_routes([
        web.get("/", index),
        web.get("/api/items", list_items),
        web.get("/api/members", list_members),
        web.get("/api/me", me_api),
        web.get("/api/avatar/{uid}", avatar_api),
        web.post("/api/task", task_create),
        web.patch("/api/task/{id}", task_update),
        web.post("/api/items", add_item),
        web.post("/api/sos", sos_api),
        web.post("/api/template", apply_template),
        web.post("/api/shift", shift_api),
        web.post("/api/guests/import", import_guests),
        web.patch("/api/items/{id}", patch_item),
        web.delete("/api/items/{id}", delete_item),
    ])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    asyncio.create_task(reminder_loop())
    asyncio.create_task(digest_loop())
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
