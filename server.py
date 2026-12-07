"""Бот + API для Mini App в одном процессе."""
import asyncio, hashlib, hmac, json, os, sqlite3, time
from datetime import datetime, timedelta
from html import escape
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.filters import Command, CommandObject
from aiogram.types import ChatMemberUpdated, InlineKeyboardButton, InlineKeyboardMarkup, Message

TOKEN = os.environ["BOT_TOKEN"]
BOT_USERNAME = os.environ["BOT_USERNAME"]
APP_SHORT = os.environ["APP_SHORT_NAME"]
TZ = ZoneInfo(os.getenv("TZ_NAME", "Europe/Amsterdam"))
PORT = int(os.getenv("PORT", "8080"))
REMIND_MIN = 15
KINDS = {"zone", "event", "track", "task", "expense", "guest", "vendor", "meta"}

db = sqlite3.connect(os.getenv("DB_PATH", "data.db"), check_same_thread=False)
db.execute("""create table if not exists items(
    id integer primary key autoincrement, chat_id integer not null,
    kind text not null, data text not null)""")
db.execute("create index if not exists ix_chat on items(chat_id)")
db.execute("""create table if not exists members(
    chat_id integer, user_id integer, name text, username text,
    primary key(chat_id, user_id))""")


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
        await m.answer("Добавь меня в чат мероприятия и напиши там /app")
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
        return chat_id
    except Exception:
        raise web.HTTPForbidden(text="Открой панель кнопкой из чата")


# ---------- API ----------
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
    cur = db.execute("insert into items(chat_id, kind, data) values(?,?,?)",
                     (chat, kind, json.dumps(body, ensure_ascii=False)))
    db.commit()
    return web.json_response({"id": cur.lastrowid})


async def patch_item(request):
    chat = await chat_of(request)
    id_ = int(request.match_info["id"])
    row = db.execute("select data from items where id=? and chat_id=?", (id_, chat)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    data = {**json.loads(row[0]), **await request.json()}
    db.execute("update items set data=? where id=?", (json.dumps(data, ensure_ascii=False), id_))
    db.commit()
    return web.json_response({"ok": True})


async def delete_item(request):
    chat = await chat_of(request)
    db.execute("delete from items where id=? and chat_id=?", (int(request.match_info["id"]), chat))
    db.commit()
    return web.json_response({"ok": True})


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


async def index(_):
    return web.FileResponse(os.path.join(os.path.dirname(__file__), "index.html"))


async def main():
    app = web.Application()
    app.add_routes([
        web.get("/", index),
        web.get("/api/items", list_items),
        web.get("/api/members", list_members),
        web.post("/api/items", add_item),
        web.post("/api/sos", sos_api),
        web.patch("/api/items/{id}", patch_item),
        web.delete("/api/items/{id}", delete_item),
    ])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    asyncio.create_task(reminder_loop())
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
