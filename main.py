#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Vape Shop Telegram Bot v11.2 (ручной бэкап, настройка логов, фикс JobQueue)
"""

import os
import json
import sqlite3
import logging
import uuid
import time
import asyncio
import shutil
from datetime import datetime, timezone, time as dt_time
import pytz
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters, JobQueue,
)

# ===== НАСТРОЙКИ =====
# Токен (при смене в BotFather - обновляй здесь и на хостинге)
BOT_TOKEN = "9106749626:AAEPpkiUFIIWXsZ8tKRFSf5tR9MWRpaVhYw" 
MAIN_ADMIN_ID = 6827569074
REVIEW_CHANNEL_ID = -1004477314620
REVIEW_CHANNEL_LINK = "https://t.me/jshsdjhe"

# ЖЕЛЕЗНЫЙ ПУТЬ К БАЗЕ
DB_PATH = "/app/data/bot.db"

PAGE_SIZE = 10
SUB_CACHE_TTL = 300
ADMIN_CACHE_TTL = 60

CATEGORIES = ["жижки", "подики", "одноразки", "другое"]
CATEGORY_EMOJI = {"жижки": "🧪", "подики": "🔌", "одноразки": "💨", "другое": "📦"}
CATEGORY_LABELS = {"жижки": "Жижки", "подики": "Подики", "одноразки": "Одноразки", "другое": "Другое"}

SAMPLE_PRODUCTS = {
    "жижки": [
        {"name": "Лесные ягоды 60мл", "price": 350, "description": "Освежающий микс лесных ягод, 3 мг"},
        {"name": "Манго-маракуйя 60мл", "price": 400, "description": "Тропический микс манго и маракуйи, 3 мг"},
        {"name": "Мята-холодок 60мл", "price": 300, "description": "Мятная свежесть с холодком, 3 мг"},
    ],
    "подики": [
        {"name": "XROS 3", "price": 2500, "description": "Под-система с регулировкой обдува, 1000mAh"},
        {"name": "Vaporesso XROS 2", "price": 2200, "description": "Компактная под-система"},
    ],
    "одноразки": [
        {"name": "Elf Bar 1500", "price": 800, "description": "1500 затяжек, ассортимент вкусов"},
        {"name": "HQD Cuvie Plus", "price": 600, "description": "1200 затяжек, ассортимент вкусов"},
    ],
    "другое": [
        {"name": "Койлы (спираль)", "price": 150, "description": "Готовые койлы для обслуживаемых атомайзеров"},
        {"name": "Хлопок органический", "price": 100, "description": "Японский органический хлопок"},
    ],
}

WELCOME = (
    "🌬️ <b>Добро пожаловать в вейп-шоп!</b>\n\n"
    "Здесь вы можете:\n"
    "🛒 Просмотреть каталог товаров\n"
    "🔍 Найти товар по названию\n"
    "🛍 Собрать корзину и оформить заказ\n"
    "❤️ Сохранять товары в избранное\n"
    "📋 Посмотреть свои заказы\n"
    "📦 Оформить предзаказ\n"
    "📞 Обратиться в поддержку\n\n"
    "Выберите раздел в меню 👇"
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

_sub_cache = {}
_admin_cache = {}
_last_error_notify = {}

# ===== Утилиты =====
def now_iso():
    return datetime.now(timezone.utc).isoformat()

def at_name(username, user_id):
    return f"@{username}" if username else f"ID:{user_id}"

def paginate(items, page, per_page=PAGE_SIZE):
    total = len(items)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    return items[start:start + per_page], page, total_pages

def nav_row(prefix, page, total_pages):
    if total_pages <= 1:
        return None
    row = []
    if page > 0:
        row.append(InlineKeyboardButton("⬅️", callback_data=f"{prefix}:{page-1}"))
    row.append(InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        row.append(InlineKeyboardButton("➡️", callback_data=f"{prefix}:{page+1}"))
    return row

def get_setting(key, default=""):
    conn = get_db()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default

def set_setting(key, value):
    conn = get_db()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value)))
    conn.commit()
    conn.close()

async def send_log(context, topic_type, text):
    """
    topic_type: 'orders', 'support', 'errors', 'logs', 'backups'
    """
    log_group_id = get_setting("log_group_id")
    if not log_group_id or not log_group_id.startswith("-"):
        return # Логи не настроены
        
    topic_id_str = get_setting(f"topic_{topic_type}")
    topic_id = int(topic_id_str) if topic_id_str and topic_id_str.isdigit() else None
    
    try:
        await context.bot.send_message(
            chat_id=int(log_group_id),
            message_thread_id=topic_id,
            text=text,
            parse_mode="HTML"
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить лог: {e}")

# ===== База данных =====
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    try:
        if os.path.exists(DB_PATH) and os.path.getsize(DB_PATH) > 0:
            try:
                test_conn = get_db()
                test_conn.execute("SELECT 1 FROM users LIMIT 1")
                test_conn.close()
            except sqlite3.DatabaseError:
                logger.warning("База повреждена! Удаляю и создаю новую.")
                os.remove(DB_PATH)
    except Exception as e:
        logger.error(f"Ошибка при проверке базы: {e}")

    conn = get_db()
    c = conn.cursor()
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")

    c.execute("""CREATE TABLE IF NOT EXISTS products (
        id TEXT PRIMARY KEY, name TEXT, price INTEGER, description TEXT,
        category TEXT, photo_id TEXT
    )""")
    try:
        c.execute("ALTER TABLE products ADD COLUMN photo_id TEXT")
    except sqlite3.OperationalError:
        pass

    c.execute("""CREATE TABLE IF NOT EXISTS reviews (
        id TEXT PRIMARY KEY, user_id INTEGER, username TEXT,
        rating INTEGER, text TEXT, created_at TEXT, order_id TEXT
    )""")
    try:
        c.execute("ALTER TABLE reviews ADD COLUMN order_id TEXT")
    except sqlite3.OperationalError:
        pass

    c.execute("""CREATE TABLE IF NOT EXISTS cart (
        user_id INTEGER, product_id TEXT, name TEXT, price INTEGER,
        quantity INTEGER, category TEXT, PRIMARY KEY (user_id, product_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS orders (
        id TEXT PRIMARY KEY, user_id INTEGER, username TEXT, items TEXT,
        total_price INTEGER, status TEXT, created_at TEXT, customer_info TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS favorites (
        user_id INTEGER, product_id TEXT, name TEXT, price INTEGER,
        category TEXT, description TEXT, PRIMARY KEY (user_id, product_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
        first_seen TEXT, last_active TEXT
    )""")
    
    c.execute("""CREATE TABLE IF NOT EXISTS preorders (
        id TEXT PRIMARY KEY, user_id INTEGER, username TEXT,
        text TEXT, created_at TEXT
    )""")
    
    c.execute("""CREATE TABLE IF NOT EXISTS support_msgs (
        id TEXT PRIMARY KEY, user_id INTEGER, username TEXT,
        text TEXT, created_at TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS fwd_mapping (
        admin_chat_id INTEGER, admin_message_id INTEGER, user_id INTEGER,
        PRIMARY KEY (admin_chat_id, admin_message_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS state (
        user_id INTEGER PRIMARY KEY, state TEXT, data TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS admins (
        user_id INTEGER PRIMARY KEY, added_by INTEGER, added_at TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS sub_channels (
        channel_id TEXT PRIMARY KEY, channel_link TEXT, added_at TEXT
    )""")
    conn.commit()

    seeded = c.execute("SELECT value FROM settings WHERE key='seeded'").fetchone()
    if not seeded:
        for category, items in SAMPLE_PRODUCTS.items():
            for item in items:
                pid = uuid.uuid4().hex[:8]
                c.execute(
                    "INSERT INTO products (id, name, price, description, category, photo_id) VALUES (?,?,?,?,?,?)",
                    (pid, item["name"], item["price"], item["description"], category, None),
                )
        c.execute("INSERT INTO settings VALUES ('seeded','true')")
        conn.commit()
    conn.close()

# ===== Состояния =====
def get_state(user_id):
    conn = get_db()
    row = conn.execute("SELECT state, data FROM state WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    if row:
        return {"state": row["state"], "data": json.loads(row["data"]) if row["data"] else {}}
    return {"state": "idle", "data": {}}

def set_state(user_id, state, data=None):
    conn = get_db()
    conn.execute(
        "INSERT OR REPLACE INTO state (user_id, state, data) VALUES (?,?,?)",
        (user_id, state, json.dumps(data or {})),
    )
    conn.commit()
    conn.close()

def clear_state(user_id):
    set_state(user_id, "idle", {})

# ===== Товары =====
def get_products(category):
    conn = get_db()
    rows = conn.execute("SELECT * FROM products WHERE category=?", (category,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_product(category, product_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM products WHERE id=? AND category=?", (product_id, category)).fetchone()
    conn.close()
    return dict(row) if row else None

def add_product_db(name, price, description, category, photo_id=None):
    conn = get_db()
    pid = uuid.uuid4().hex[:8]
    conn.execute(
        "INSERT INTO products (id, name, price, description, category, photo_id) VALUES (?,?,?,?,?,?)",
        (pid, name, price, description, category, photo_id),
    )
    conn.commit()
    conn.close()

def delete_product_db(category, product_id):
    conn = get_db()
    conn.execute("DELETE FROM products WHERE id=? AND category=?", (product_id, category))
    conn.commit()
    conn.close()

def search_products(query):
    conn = get_db()
    q = f"%{query.lower()}%"
    rows = conn.execute(
        "SELECT * FROM products WHERE LOWER(name) LIKE ? OR LOWER(description) LIKE ?",
        (q, q),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]

# ===== Избранное =====
def get_favorites(user_id):
    conn = get_db()
    conn.execute("DELETE FROM favorites WHERE user_id=? AND product_id NOT IN (SELECT id FROM products)", (user_id,))
    rows = conn.execute("SELECT * FROM favorites WHERE user_id=?", (user_id,)).fetchall()
    conn.commit()
    conn.close()
    return [dict(r) for r in rows]

def toggle_favorite(user_id, product):
    conn = get_db()
    existing = conn.execute("SELECT * FROM favorites WHERE user_id=? AND product_id=?", (user_id, product["id"])).fetchone()
    if existing:
        conn.execute("DELETE FROM favorites WHERE user_id=? AND product_id=?", (user_id, product["id"]))
        conn.commit()
        conn.close()
        return False
    conn.execute(
        "INSERT INTO favorites VALUES (?,?,?,?,?,?)",
        (user_id, product["id"], product["name"], product["price"], product["category"], product["description"]),
    )
    conn.commit()
    conn.close()
    return True

def is_favorite(user_id, product_id):
    conn = get_db()
    row = conn.execute("SELECT 1 FROM favorites WHERE user_id=? AND product_id=?", (user_id, product_id)).fetchone()
    conn.close()
    return row is not None

def clear_favorites(user_id):
    conn = get_db()
    conn.execute("DELETE FROM favorites WHERE user_id=?", (user_id,))
    conn.commit()
    conn.close()

# ===== Корзина =====
def get_cart(user_id):
    conn = get_db()
    conn.execute("DELETE FROM cart WHERE user_id=? AND product_id NOT IN (SELECT id FROM products)", (user_id,))
    rows = conn.execute("SELECT * FROM cart WHERE user_id=?", (user_id,)).fetchall()
    conn.commit()
    conn.close()
    return [dict(r) for r in rows]

def add_to_cart(user_id, product):
    conn = get_db()
    existing = conn.execute("SELECT * FROM cart WHERE user_id=? AND product_id=?", (user_id, product["id"])).fetchone()
    if existing:
        conn.execute("UPDATE cart SET quantity=quantity+1 WHERE user_id=? AND product_id=?", (user_id, product["id"]))
    else:
        conn.execute(
            "INSERT INTO cart VALUES (?,?,?,?,?,?)",
            (user_id, product["id"], product["name"], product["price"], 1, product["category"]),
        )
    conn.commit()
    conn.close()

def remove_from_cart(user_id, product_id):
    conn = get_db()
    conn.execute("DELETE FROM cart WHERE user_id=? AND product_id=?", (user_id, product_id))
    conn.commit()
    conn.close()

def change_cart_quantity(user_id, product_id, delta):
    conn = get_db()
    item = conn.execute("SELECT * FROM cart WHERE user_id=? AND product_id=?", (user_id, product_id)).fetchone()
    if not item:
        conn.close()
        return
    new_qty = item["quantity"] + delta
    if new_qty <= 0:
        conn.execute("DELETE FROM cart WHERE user_id=? AND product_id=?", (user_id, product_id))
    else:
        conn.execute("UPDATE cart SET quantity=? WHERE user_id=? AND product_id=?", (new_qty, user_id, product_id))
    conn.commit()
    conn.close()

def clear_cart(user_id):
    conn = get_db()
    conn.execute("DELETE FROM cart WHERE user_id=?", (user_id,))
    conn.commit()
    conn.close()

# ===== Заказы =====
def get_all_orders():
    conn = get_db()
    rows = conn.execute("SELECT * FROM orders ORDER BY created_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_order(order_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

def add_order_db(order_id, user_id, username, items, total_price, customer_info):
    conn = get_db()
    conn.execute(
        "INSERT INTO orders VALUES (?,?,?,?,?,?,?,?)",
        (order_id, user_id, username, json.dumps(items), total_price, "pending", now_iso(), customer_info),
    )
    conn.commit()
    conn.close()

def update_order_status(order_id, status):
    conn = get_db()
    conn.execute("UPDATE orders SET status=? WHERE id=?", (status, order_id))
    conn.commit()
    conn.close()

def delete_order(order_id):
    conn = get_db()
    conn.execute("DELETE FROM orders WHERE id=?", (order_id,))
    conn.commit()
    conn.close()

def get_orders_by_user(user_id):
    conn = get_db()
    rows = conn.execute("SELECT * FROM orders WHERE user_id=? AND status != 'cancelled' ORDER BY created_at DESC", (user_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

# ===== Отзывы =====
def get_reviews():
    conn = get_db()
    rows = conn.execute("SELECT * FROM reviews ORDER BY created_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def add_review_db(user_id, username, rating, text, order_id=None):
    conn = get_db()
    if order_id:
        existing = conn.execute("SELECT 1 FROM reviews WHERE order_id=?", (order_id,)).fetchone()
        if existing:
            conn.close()
            return False
    rid = uuid.uuid4().hex[:8]
    conn.execute(
        "INSERT INTO reviews (id, user_id, username, rating, text, created_at, order_id) VALUES (?,?,?,?,?,?,?)",
        (rid, user_id, username, rating, text, now_iso(), order_id),
    )
    conn.commit()
    conn.close()
    return True

# ===== Пользователи =====
def store_user(user):
    conn = get_db()
    existing = conn.execute("SELECT * FROM users WHERE id=?", (user.id,)).fetchone()
    if existing:
        conn.execute("UPDATE users SET username=?, first_name=?, last_active=? WHERE id=?", (user.username, user.first_name, now_iso(), user.id))
    else:
        conn.execute("INSERT INTO users VALUES (?,?,?,?,?)", (user.id, user.username, user.first_name, now_iso(), now_iso()))
    conn.commit()
    conn.close()

def get_user(user_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

def get_all_users():
    conn = get_db()
    rows = conn.execute("SELECT * FROM users ORDER BY last_active DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]

# ===== Админы =====
def get_admins():
    conn = get_db()
    rows = conn.execute("SELECT * FROM admins").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def invalidate_admin_cache(user_id=None):
    if user_id is None:
        _admin_cache.clear()
    else:
        _admin_cache.pop(user_id, None)

def add_admin(user_id, added_by):
    conn = get_db()
    conn.execute("INSERT OR IGNORE INTO admins VALUES (?,?,?)", (user_id, added_by, now_iso()))
    conn.commit()
    conn.close()
    invalidate_admin_cache(user_id)

def remove_admin(user_id):
    conn = get_db()
    conn.execute("DELETE FROM admins WHERE user_id=?", (user_id,))
    conn.commit()
    conn.close()
    invalidate_admin_cache(user_id)

def is_admin(user_id):
    if user_id == MAIN_ADMIN_ID:
        return True
    cached = _admin_cache.get(user_id)
    if cached and (time.time() - cached[0]) < ADMIN_CACHE_TTL:
        return cached[1]
    conn = get_db()
    row = conn.execute("SELECT 1 FROM admins WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    result = row is not None
    _admin_cache[user_id] = (time.time(), result)
    return result

# ===== Каналы подписки =====
def get_sub_channels():
    conn = get_db()
    rows = conn.execute("SELECT * FROM sub_channels ORDER BY added_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def add_sub_channel(channel_id, channel_link):
    conn = get_db()
    conn.execute("INSERT OR REPLACE INTO sub_channels VALUES (?,?,?)", (channel_id, channel_link, now_iso()))
    conn.commit()
    conn.close()
    _sub_cache.clear()

def remove_sub_channel(channel_id):
    conn = get_db()
    conn.execute("DELETE FROM sub_channels WHERE channel_id=?", (channel_id,))
    conn.commit()
    conn.close()
    _sub_cache.clear()

# ===== Предзаказы =====
def add_preorder(user_id, username, text):
    conn = get_db()
    rid = uuid.uuid4().hex[:8]
    conn.execute("INSERT INTO preorders VALUES (?,?,?,?,?)", (rid, user_id, username, text, now_iso()))
    conn.commit()
    conn.close()

def get_preorders():
    conn = get_db()
    rows = conn.execute("SELECT * FROM preorders ORDER BY created_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_preorder(req_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM preorders WHERE id=?", (req_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

def delete_preorder(req_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM preorders WHERE id=?", (req_id,)).fetchone()
    conn.execute("DELETE FROM preorders WHERE id=?", (req_id,))
    conn.commit()
    conn.close()
    return dict(row) if row else None

# ===== Поддержка =====
def add_support_msg(user_id, username, text):
    conn = get_db()
    rid = uuid.uuid4().hex[:8]
    conn.execute("INSERT INTO support_msgs VALUES (?,?,?,?,?)", (rid, user_id, username, text, now_iso()))
    conn.commit()
    conn.close()

def get_support_msgs():
    conn = get_db()
    rows = conn.execute("SELECT * FROM support_msgs ORDER BY created_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_support_msg(msg_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM support_msgs WHERE id=?", (msg_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

# ===== Fwd mapping =====
def set_fwd_mapping(admin_chat_id, admin_message_id, user_id):
    conn = get_db()
    conn.execute("INSERT OR REPLACE INTO fwd_mapping VALUES (?,?,?)", (admin_chat_id, admin_message_id, user_id))
    conn.execute("""DELETE FROM fwd_mapping WHERE admin_chat_id=? AND admin_message_id NOT IN
           (SELECT admin_message_id FROM fwd_mapping WHERE admin_chat_id=?
            ORDER BY admin_message_id DESC LIMIT 500)""", (admin_chat_id, admin_chat_id))
    conn.commit()
    conn.close()

def get_fwd_mapping(admin_chat_id, admin_message_id):
    conn = get_db()
    row = conn.execute("SELECT user_id FROM fwd_mapping WHERE admin_chat_id=? AND admin_message_id=?", (admin_chat_id, admin_message_id)).fetchone()
    conn.close()
    return row["user_id"] if row else None

# ===== Проверка подписки =====
async def check_subscription(context, user_id):
    channels = get_sub_channels()
    if not channels:
        return True
    cached = _sub_cache.get(user_id)
    if cached and (time.time() - cached[0]) < SUB_CACHE_TTL:
        return cached[1]
    result = True
    for ch in channels:
        try:
            member = await context.bot.get_chat_member(chat_id=ch["channel_id"], user_id=user_id)
            if member.status not in ("member", "administrator", "creator"):
                result = False
                break
        except Exception as e:
            logger.warning(f"sub check failed for {ch['channel_id']}: {e}")
            continue
    _sub_cache[user_id] = (time.time(), result)
    return result

def subscription_kb():
    channels = get_sub_channels()
    rows = [[InlineKeyboardButton("📢 Подписаться", url=ch["channel_link"])] for ch in channels]
    rows.append([InlineKeyboardButton("✅ Проверить", callback_data="check_sub")])
    return InlineKeyboardMarkup(rows)

# ===== Хелперы для отображения =====
def cart_text(cart):
    if not cart:
        return "🛍 <b>Корзина пуста</b>"
    items_text = "\n".join(f"• {i['name']} ×{i['quantity']} = {i['price']*i['quantity']}₽" for i in cart)
    total = sum(i["price"] * i["quantity"] for i in cart)
    return f"🛍 <b>Корзина</b>\n\n{items_text}\n\n💰 <b>{total}₽</b>"

def build_order_text(order):
    items = json.loads(order["items"])
    items_text = "\n".join(f"{i+1}. {it['name']} ×{it['quantity']} = {it['price']*it['quantity']}₽" for i, it in enumerate(items))
    sl = {"pending": "⏳ Ожидает", "confirmed": "🔔 Подтверждён", "completed": "✅ Выполнен", "cancelled": "❌ Отменён"}
    return (f"🆔 <b>Заказ #{order['id']}</b>\n\n👤 {at_name(order['username'], order['user_id'])}\n"
            f"📍 {order['customer_info']}\n\n{items_text}\n\n💰 <b>{order['total_price']}₽</b>\n"
            f"📌 {sl.get(order['status'], order['status'])}")

def admin_panel_text():
    return f"🔧 <b>Админ-панель</b>\n\n👥 Клиентов: <b>{len(get_all_users())}</b>"

def product_text(product):
    return f"🛒 <b>{product['name']}</b>\n\n💰 {product['price']}₽\n📝 {product['description']}"

async def show_product(query, context, chat_id, category, product, is_fav):
    text = product_text(product)
    kb = product_kb(category, product["id"], is_fav)
    has_photo = bool(product.get("photo_id"))
    msg_is_photo = bool(query.message.photo)
    if has_photo and msg_is_photo:
        await query.edit_message_caption(caption=text, parse_mode="HTML", reply_markup=kb)
    elif has_photo and not msg_is_photo:
        try:
            await query.message.delete()
        except Exception:
            pass
        await context.bot.send_photo(chat_id, photo=product["photo_id"], caption=text, parse_mode="HTML", reply_markup=kb)
    elif not has_photo and msg_is_photo:
        try:
            await query.message.delete()
        except Exception:
            pass
        await context.bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=kb)
    else:
        await query.edit_message_text(text, parse_mode="HTML", reply_markup=kb)

async def edit_or_replace(query, context, chat_id, text, reply_markup):
    if query.message.photo:
        try:
            await query.message.delete()
        except Exception:
            pass
        await context.bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=reply_markup)
    else:
        await query.edit_message_text(text, parse_mode="HTML", reply_markup=reply_markup)

def main_menu_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛒 Каталог", callback_data="catalog"), InlineKeyboardButton("🔍 Поиск", callback_data="search")],
        [InlineKeyboardButton("🛍 Корзина", callback_data="cart"), InlineKeyboardButton("❤️ Избранное", callback_data="favorites")],
        [InlineKeyboardButton("📋 Мои заказы", callback_data="myorders")],
        [InlineKeyboardButton("📦 Предзаказ", callback_data="preorder"), InlineKeyboardButton("📞 Поддержка", callback_data="support")],
        [InlineKeyboardButton("⭐ Отзывы", url=REVIEW_CHANNEL_LINK)],
    ])

def catalog_kb():
    rows = [[InlineKeyboardButton(f"{CATEGORY_EMOJI[c]} {CATEGORY_LABELS[c]}", callback_data=f"cat:{c}")] for c in CATEGORIES]
    rows.append([InlineKeyboardButton("⬅️ В меню", callback_data="menu")])
    return InlineKeyboardMarkup(rows)

def category_kb(category, products):
    rows = [[InlineKeyboardButton(f"{p['name']} — {p['price']}₽", callback_data=f"prod:{category}:{p['id']}")] for p in products]
    rows.append([InlineKeyboardButton("⬅️ К категориям", callback_data="catalog")])
    return InlineKeyboardMarkup(rows)

def product_kb(category, product_id, is_fav):
    fav_btn = (InlineKeyboardButton("❤️ В избранном", callback_data=f"fav_toggle:{category}:{product_id}") if is_fav else InlineKeyboardButton("🤍 В избранное", callback_data=f"fav_toggle:{category}:{product_id}"))
    return InlineKeyboardMarkup([[InlineKeyboardButton("➕ В корзину", callback_data=f"add:{category}:{product_id}"), fav_btn], [InlineKeyboardButton("⬅️ Назад", callback_data=f"cat:{category}")]])

def cart_kb(cart):
    rows = []
    for item in cart:
        rows.append([InlineKeyboardButton("➖", callback_data=f"cart_dec:{item['product_id']}"), InlineKeyboardButton(f"{item['name'][:18]} ×{item['quantity']}", callback_data="noop"), InlineKeyboardButton("➕", callback_data=f"cart_inc:{item['product_id']}"), InlineKeyboardButton("🗑", callback_data=f"cart_rm:{item['product_id']}")])
    if cart:
        rows.append([InlineKeyboardButton("✅ Оформить заказ", callback_data="checkout")])
        rows.append([InlineKeyboardButton("🗑 Очистить корзину", callback_data="cart_clear")])
    rows.append([InlineKeyboardButton("⬅️ В меню", callback_data="menu")])
    return InlineKeyboardMarkup(rows)

def favorites_kb(favs):
    rows = [[InlineKeyboardButton(f"{f['name']} — {f['price']}₽", callback_data=f"prod:{f['category']}:{f['product_id']}")] for f in favs]
    if favs:
        rows.append([InlineKeyboardButton("🛒 Всё в корзину", callback_data="fav_all_cart")])
        rows.append([InlineKeyboardButton("🗑 Очистить избранное", callback_data="fav_clear")])
    rows.append([InlineKeyboardButton("⬅️ В меню", callback_data="menu")])
    return InlineKeyboardMarkup(rows)

def search_results_kb(results):
    rows = [[InlineKeyboardButton(f"{p['name']} — {p['price']}₽", callback_data=f"prod:{p['category']}:{p['id']}")] for p in results[:PAGE_SIZE]]
    rows.append([InlineKeyboardButton("⬅️ В меню", callback_data="menu")])
    return InlineKeyboardMarkup(rows)

def my_orders_kb(orders):
    se = {"completed": "✅", "confirmed": "🔔", "pending": "⏳"}
    rows = [[InlineKeyboardButton(f"{se.get(o['status'],'⏳')} #{o['id']} • {o['total_price']}₽", callback_data=f"myorder:{o['id']}")] for o in orders[:10]]
    rows.append([InlineKeyboardButton("⬅️ В меню", callback_data="menu")])
    return InlineKeyboardMarkup(rows)

def deal_confirm_kb(order_id):
    return InlineKeyboardMarkup([[InlineKeyboardButton("✅ Да, получил", callback_data=f"deal_yes:{order_id}"), InlineKeyboardButton("❌ Нет", callback_data=f"deal_no:{order_id}")]])

def rating_kb(order_id):
    rows = [[InlineKeyboardButton(f"{'⭐'*min(i,5)} {i}/10", callback_data=f"rate:{i}:{order_id}")] for i in range(1, 11)]
    rows.append([InlineKeyboardButton("⬅️ Пропустить", callback_data="rev_skip")])
    return InlineKeyboardMarkup(rows)

# ===== Клавиатуры админа =====
def admin_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Добавить товар", callback_data="admin_add"), InlineKeyboardButton("🗑 Удалить товар", callback_data="admin_del")],
        [InlineKeyboardButton("📋 Заказы", callback_data="admin_orders"), InlineKeyboardButton("📦 Предзаказы", callback_data="admin_preorder")],
        [InlineKeyboardButton("📞 Поддержка", callback_data="admin_support"), InlineKeyboardButton("👥 Клиенты", callback_data="admin_users")],
        [InlineKeyboardButton("📣 Рассылка", callback_data="admin_broadcast"), InlineKeyboardButton("🔐 Админы", callback_data="admin_admins")],
        [InlineKeyboardButton("🔔 Подписки", callback_data="admin_channels"), InlineKeyboardButton("⚙️ Настройки логов", callback_data="admin_logs")],
        [InlineKeyboardButton("🗄 Сделать бэкап сейчас", callback_data="admin_backup_now")], 
        [InlineKeyboardButton("📖 Гайд для админа", callback_data="admin_guide")],
        [InlineKeyboardButton("⬅️ В меню", callback_data="menu")],
    ])

def admin_logs_kb():
    group = get_setting("log_group_id") or "Не задана"
    t_ord = get_setting("topic_orders") or "По умолчанию"
    t_sup = get_setting("topic_support") or "По умолчанию"
    t_err = get_setting("topic_errors") or "По умолчанию"
    t_log = get_setting("topic_logs") or "По умолчанию"
    t_bak = get_setting("topic_backups") or "По умолчанию"
    
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"📁 Группа: {group}", callback_data="set_log:log_group_id")],
        [InlineKeyboardButton(f"🛒 Тема Заказы: {t_ord}", callback_data="set_log:topic_orders")],
        [InlineKeyboardButton(f"📞 Тема Поддержка: {t_sup}", callback_data="set_log:topic_support")],
        [InlineKeyboardButton(f"🚨 Тема Ошибки: {t_err}", callback_data="set_log:topic_errors")],
        [InlineKeyboardButton(f"📝 Тема Логи: {t_log}", callback_data="set_log:topic_logs")],
        [InlineKeyboardButton(f"🗄 Тема Бэкапы: {t_bak}", callback_data="set_log:topic_backups")],
        [InlineKeyboardButton("🧪 Отправить тест", callback_data="test_logs")],
        [InlineKeyboardButton("⬅️ Назад", callback_data="admin")]
    ])

def admin_add_cat_kb():
    rows = [[InlineKeyboardButton(f"{CATEGORY_EMOJI[c]} {CATEGORY_LABELS[c]}", callback_data=f"admin_addcat:{c}")] for c in CATEGORIES]
    rows.append([InlineKeyboardButton("⬅️ Назад", callback_data="admin")])
    return InlineKeyboardMarkup(rows)

def admin_del_cat_kb():
    rows = [[InlineKeyboardButton(f"{CATEGORY_EMOJI[c]} {CATEGORY_LABELS[c]}", callback_data=f"admin_delcat:{c}")] for c in CATEGORIES]
    rows.append([InlineKeyboardButton("⬅️ Назад", callback_data="admin")])
    return InlineKeyboardMarkup(rows)

def admin_del_prod_kb(category, products):
    rows = [[InlineKeyboardButton(f"🗑 {p['name']} — {p['price']}₽", callback_data=f"admin_delprod:{category}:{p['id']}")] for p in products]
    rows.append([InlineKeyboardButton("⬅️ К категориям", callback_data="admin_del")])
    return InlineKeyboardMarkup(rows)

def orders_list_kb(orders, page):
    items, page, total_pages = paginate(orders, page)
    se = {"completed": "✅", "cancelled": "❌", "confirmed": "🔔", "pending": "⏳"}
    rows = []
    for o in items:
        label = f"{se.get(o['status'],'⏳')} #{o['id']} • {o['total_price']}₽"
        rows.append([InlineKeyboardButton(label, callback_data=f"admin_order_view:{o['id']}")])
    nav = nav_row("orders_page", page, total_pages)
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("⬅️ В админку", callback_data="admin")])
    return InlineKeyboardMarkup(rows), page, total_pages

def admin_order_detail_kb(order_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Подтвердить", callback_data=f"admin_confirm:{order_id}"), InlineKeyboardButton("❌ Отменить", callback_data=f"admin_cancel:{order_id}")],
        [InlineKeyboardButton("🗑 Удалить", callback_data=f"admin_delete_order:{order_id}")],
        [InlineKeyboardButton("👤 Профиль клиента", callback_data=f"admin_user_from_order:{order_id}")],
        [InlineKeyboardButton("⬅️ К заказам", callback_data="admin_orders")],
    ])

def forwarded_kb(user_id):
    return InlineKeyboardMarkup([[InlineKeyboardButton("👤 Профиль", callback_data=f"admin_user:{user_id}"), InlineKeyboardButton("💬 Написать", callback_data=f"admin_msg:{user_id}")]])

def user_profile_kb(user_id):
    return InlineKeyboardMarkup([[InlineKeyboardButton("💬 Написать", callback_data=f"admin_msg:{user_id}")], [InlineKeyboardButton("⬅️ В админку", callback_data="admin")]])

def users_list_kb(users, page):
    items, page, total_pages = paginate(users, page)
    rows = []
    for u in items:
        name = f"@{u['username']}" if u["username"] else (u["first_name"] or f"ID:{u['id']}")
        rows.append([InlineKeyboardButton(name[:40], callback_data=f"admin_user:{u['id']}")])
    nav = nav_row("users_page", page, total_pages)
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("⬅️ В админку", callback_data="admin")])
    return InlineKeyboardMarkup(rows), page, total_pages

def admin_list_kb(admins):
    rows = []
    for a in admins:
        if a["user_id"] != MAIN_ADMIN_ID:
            rows.append([InlineKeyboardButton(f"🗑 {a['user_id']}", callback_data=f"admin_rm_admin:{a['user_id']}")])
    rows.append([InlineKeyboardButton("➕ Добавить админа", callback_data="admin_add_admin")])
    rows.append([InlineKeyboardButton("⬅️ В админку", callback_data="admin")])
    return InlineKeyboardMarkup(rows)

def sub_channels_kb(channels):
    rows = [[InlineKeyboardButton(f"🗑 {ch['channel_link']}", callback_data=f"admin_rm_channel:{ch['channel_id']}")] for ch in channels]
    rows.append([InlineKeyboardButton("➕ Добавить канал", callback_data="admin_add_channel")])
    rows.append([InlineKeyboardButton("⬅️ В админку", callback_data="admin")])
    return InlineKeyboardMarkup(rows)

def preorders_list_kb(reqs, page):
    items, page, total_pages = paginate(reqs, page)
    rows = []
    for r in items:
        label = f"📦 {at_name(r['username'], r['user_id'])} — {r['text'][:25]}"
        rows.append([InlineKeyboardButton(label[:60], callback_data=f"preorder_view:{r['id']}")])
    nav = nav_row("preorders_page", page, total_pages)
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("⬅️ В админку", callback_data="admin")])
    return InlineKeyboardMarkup(rows), page, total_pages

def preorder_detail_kb(req_id, user_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Выполнено", callback_data=f"preorder_done:{req_id}:{user_id}"), InlineKeyboardButton("❌ Отклонить", callback_data=f"preorder_no:{req_id}:{user_id}")],
        [InlineKeyboardButton("🗑 Удалить", callback_data=f"preorder_del:{req_id}")],
        [InlineKeyboardButton("👤 Профиль", callback_data=f"admin_user:{user_id}"), InlineKeyboardButton("💬 Написать", callback_data=f"admin_msg:{user_id}")],
        [InlineKeyboardButton("⬅️ К предзаказам", callback_data="admin_preorder")],
    ])

def support_list_kb(msgs, page):
    items, page, total_pages = paginate(msgs, page)
    rows = []
    for m in items:
        label = f"📞 {at_name(m['username'], m['user_id'])} — {m['text'][:25]}"
        rows.append([InlineKeyboardButton(label[:60], callback_data=f"support_view:{m['id']}")])
    nav = nav_row("support_page", page, total_pages)
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("⬅️ В админку", callback_data="admin")])
    return InlineKeyboardMarkup(rows), page, total_pages

def support_detail_kb(msg_id, user_id):
    return InlineKeyboardMarkup([[InlineKeyboardButton("👤 Профиль", callback_data=f"admin_user:{user_id}"), InlineKeyboardButton("💬 Написать", callback_data=f"admin_msg:{user_id}")], [InlineKeyboardButton("⬅️ К обращениям", callback_data="admin_support")]])

# ===== Команды =====
async def cmd_start(update, context):
    store_user(update.effective_user)
    clear_state(update.effective_user.id)
    if not await check_subscription(context, update.effective_user.id):
        await update.message.reply_text("🔒 <b>Подпишитесь на канал</b> и нажмите «Проверить».", parse_mode="HTML", reply_markup=subscription_kb())
        return
    await update.message.reply_text(WELCOME, parse_mode="HTML", reply_markup=main_menu_kb())
    await send_log(context, "logs", f"👋 Новый гость: {at_name(update.effective_user.username, update.effective_user.id)}")

async def cmd_admin(update, context):
    store_user(update.effective_user)
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("Нет доступа.")
        return
    await update.message.reply_text(admin_panel_text(), parse_mode="HTML", reply_markup=admin_kb())

async def cmd_cancel(update, context):
    st = get_state(update.effective_user.id)
    if st["state"] == "idle":
        await update.message.reply_text("Нечего отменять.", reply_markup=main_menu_kb())
        return
    clear_state(update.effective_user.id)
    await update.message.reply_text("❌ Отменено.", reply_markup=main_menu_kb())

# ===== Фото =====
async def handle_photo(update, context):
    user = update.effective_user
    store_user(user)
    admin = is_admin(user.id)
    state = get_state(user.id)
    if not admin:
        await update.message.reply_text("📷 Фото не принимаются.\n/start — меню")
        return
    if state["state"] == "admin_add_photo":
        photo = update.message.photo[-1]
        data = state["data"]
        add_product_db(data["name"], data["price"], data["description"], data["category"], photo.file_id)
        await update.message.reply_text(f"✅ {data['name']} — {data['price']}₽", reply_markup=admin_kb())
        await send_log(context, "logs", f"📦 Админ добавил товар: {data['name']} ({data['price']}₽)")
        clear_state(user.id)
        return
    await update.message.reply_text("Используйте /admin")

# ===== Текстовые сообщения =====
async def handle_message(update, context):
    user = update.effective_user
    chat_id = update.effective_chat.id
    text = update.message.text or ""
    username = user.username or user.first_name
    store_user(user)
    admin = is_admin(user.id)
    state = get_state(user.id)

    if state["state"] == "writing_review":
        data = state["data"]
        review_text = text if text != "-" else "Без текста"
        ok = add_review_db(user.id, username, data["rating"], review_text, data.get("order_id"))
        if ok:
            try:
                channel_text = f"⭐ <b>Новый отзыв</b>\n\n👤 @{username}\n⭐ {data['rating']}/10 {'⭐' * data['rating']}\n\n{review_text}"
                await context.bot.send_message(REVIEW_CHANNEL_ID, channel_text, parse_mode="HTML")
            except Exception as e:
                logger.warning(f"review channel: {e}")
            await update.message.reply_text("✅ Спасибо за отзыв!", reply_markup=main_menu_kb())
            await send_log(context, "logs", f"⭐ Клиент {at_name(username, user.id)} оставил отзыв с оценкой {data['rating']}/10")
        else:
            await update.message.reply_text("Вы уже оставляли отзыв по этому заказу.", reply_markup=main_menu_kb())
        clear_state(user.id)
        return

    if admin and update.message.reply_to_message:
        target_uid = get_fwd_mapping(chat_id, update.message.reply_to_message.message_id)
        if target_uid:
            try:
                await context.bot.send_message(target_uid, f"💬 <b>Администратор:</b>\n\n{text}", parse_mode="HTML")
                await update.message.reply_text("✅ Отправлено клиенту.")
            except Exception as e:
                await update.message.reply_text(f"⚠️ Не удалось: {e}")
            return

    if admin:
        await handle_admin_message(update, context)
        return

    if not await check_subscription(context, user.id):
        await update.message.reply_text("🔒 Подпишитесь на канал!", reply_markup=subscription_kb())
        return

    if state["state"] == "support":
        add_support_msg(user.id, username, text)
        notify_ids = {a["user_id"] for a in get_admins()}
        if MAIN_ADMIN_ID:
            notify_ids.add(MAIN_ADMIN_ID)
        for aid in notify_ids:
            try:
                msg = await context.bot.send_message(aid, f"📞 <b>Поддержка</b>\n\n{at_name(username, user.id)}: {text}", parse_mode="HTML", reply_markup=forwarded_kb(user.id))
                set_fwd_mapping(aid, msg.message_id, user.id)
            except Exception:
                pass
        await update.message.reply_text("✅ Отправлено.", reply_markup=main_menu_kb())
        await send_log(context, "support", f"📞 Вопрос от {at_name(username, user.id)}:\n{text}")
        clear_state(user.id)
        return

    if state["state"] == "preorder":
        add_preorder(user.id, username, text)
        notify_ids = {a["user_id"] for a in get_admins()}
        if MAIN_ADMIN_ID:
            notify_ids.add(MAIN_ADMIN_ID)
        for aid in notify_ids:
            try:
                msg = await context.bot.send_message(aid, f"📦 <b>Предзаказ</b>\n\n{at_name(username, user.id)}: {text}", parse_mode="HTML", reply_markup=forwarded_kb(user.id))
                set_fwd_mapping(aid, msg.message_id, user.id)
            except Exception:
                pass
        await update.message.reply_text("✅ Предзаказ принят.", reply_markup=main_menu_kb())
        await send_log(context, "logs", f"📦 Новый предзаказ от {at_name(username, user.id)}: {text}")
        clear_state(user.id)
        return

    if state["state"] == "search":
        results = search_products(text)
        if not results:
            await update.message.reply_text("🔍 Ничего не найдено.", reply_markup=main_menu_kb())
        else:
            extra = "" if len(results) <= PAGE_SIZE else f"\n\n<i>Показано {PAGE_SIZE} из {len(results)}. Уточните запрос.</i>"
            await update.message.reply_text(f"🔍 <b>Результаты</b> ({len(results)}){extra}", parse_mode="HTML", reply_markup=search_results_kb(results))
        clear_state(user.id)
        return

    if state["state"] == "checkout":
        clear_state(user.id)
        cart = get_cart(user.id)
        if not cart:
            await update.message.reply_text("Корзина пуста.", reply_markup=main_menu_kb())
            return
        total = sum(i["price"] * i["quantity"] for i in cart)
        order_id = uuid.uuid4().hex[:8]
        add_order_db(order_id, user.id, username, cart, total, text)
        items_text = "\n".join(f"{i+1}. {it['name']} ×{it['quantity']} = {it['price']*it['quantity']}₽" for i, it in enumerate(cart))
        order_text = f"🆕 <b>Заказ #{order_id}</b>\n\n👤 {at_name(username, user.id)}\n📍 {text}\n\n{items_text}\n\n💰 <b>{total}₽</b>"
        notify_ids = {a["user_id"] for a in get_admins()}
        if MAIN_ADMIN_ID:
            notify_ids.add(MAIN_ADMIN_ID)
        for aid in notify_ids:
            try:
                await context.bot.send_message(aid, order_text, parse_mode="HTML", reply_markup=admin_order_detail_kb(order_id))
            except Exception:
                pass
        await update.message.reply_text(f"✅ Заказ №{order_id} оформлен.\n\n📍 {text}\n\nАдмин свяжется с вами.", reply_markup=main_menu_kb())
        await send_log(context, "orders", f"🛍 <b>Новый заказ #{order_id}</b>\n👤 Клиент: {at_name(username, user.id)}\n📍 Место: {text}\n💰 Сумма: {total}₽")
        clear_cart(user.id)
        return

    await update.message.reply_text("Используйте меню 👇", reply_markup=main_menu_kb())

async def handle_admin_message(update, context):
    user_id = update.effective_user.id
    text = update.message.text or ""
    state = get_state(user_id)
    st = state["state"]

    if st.startswith("admin_msg_user:"):
        target_uid = int(st.split(":")[1])
        try:
            await context.bot.send_message(target_uid, f"💬 <b>Администратор:</b>\n\n{text}", parse_mode="HTML")
            await update.message.reply_text("✅ Отправлено.", reply_markup=admin_kb())
        except Exception as e:
            await update.message.reply_text(f"⚠️ Ошибка: {e}", reply_markup=admin_kb())
        clear_state(user_id)
        return

    if st == "admin_broadcast":
        users = get_all_users()
        sent = failed = 0
        for u in users:
            try:
                await context.bot.send_message(u["id"], f"📣 <b>Сообщение от магазина:</b>\n\n{text}", parse_mode="HTML")
                sent += 1
            except Exception:
                failed += 1
        await update.message.reply_text(f"📣 Готово.\n✅ {sent}  ❌ {failed}", reply_markup=admin_kb())
        await send_log(context, "logs", f"📣 Рассылка завершена. Отправлено: {sent}, Ошибок: {failed}")
        clear_state(user_id)
        return

    if st == "admin_set_log":
        key = state["data"]["key"]
        if text == "-":
            set_setting(key, "")
        else:
            if key == "log_group_id" and not text.startswith("-"):
                await update.message.reply_text("⚠️ ID группы должен начинаться с минуса (например, -1001234567890).")
                return
            if key.startswith("topic_") and not text.isdigit():
                await update.message.reply_text("⚠️ ID темы должно быть числом.")
                return
            set_setting(key, text)
            
        await update.message.reply_text("✅ Настройки логов обновлены!", reply_markup=admin_logs_kb())
        clear_state(user_id)
        return

    if st == "admin_add_name":
        set_state(user_id, "admin_add_price", {"category": state["data"]["category"], "name": text})
        await update.message.reply_text(f"Цена для «{text}» (число):")
        return

    if st == "admin_add_price":
        try:
            price = int(text)
        except ValueError:
            await update.message.reply_text("⚠️ Введите число:")
            return
        data = state["data"]
        set_state(user_id, "admin_add_desc", {"category": data["category"], "name": data["name"], "price": price})
        await update.message.reply_text("Описание:")
        return

    if st == "admin_add_desc":
        data = state["data"]
        set_state(user_id, "admin_add_photo", {"category": data["category"], "name": data["name"], "price": data["price"], "description": text})
        await update.message.reply_text("📷 Фото товара (или «-» чтобы пропустить):")
        return

    if st == "admin_add_photo":
        if text == "-":
            data = state["data"]
            add_product_db(data["name"], data["price"], data["description"], data["category"], None)
            await update.message.reply_text(f"✅ {data['name']} — {data['price']}₽", reply_markup=admin_kb())
            await send_log(context, "logs", f"📦 Админ добавил товар: {data['name']} ({data['price']}₽)")
            clear_state(user_id)
        else:
            await update.message.reply_text("📷 Отправьте фото или «-»:")
        return

    if st == "admin_add_admin_id":
        try:
            new_id = int(text)
            add_admin(new_id, user_id)
            await update.message.reply_text(f"✅ Админ {new_id} добавлен!", reply_markup=admin_kb())
        except ValueError:
            await update.message.reply_text("⚠️ Введите числовой ID:", reply_markup=admin_kb())
        clear_state(user_id)
        return

    if st == "admin_add_channel":
        parts = text.split("|")
        if len(parts) == 2:
            ch_id, ch_link = parts[0].strip(), parts[1].strip()
            add_sub_channel(ch_id, ch_link)
            await update.message.reply_text(f"✅ Канал добавлен.\nID: {ch_id}\n{ch_link}", reply_markup=admin_kb())
        else:
            await update.message.reply_text("⚠️ Формат: <code>ID|ссылка</code>\nПример: <code>-1001234567890|https://t.me/mychannel</code>", parse_mode="HTML", reply_markup=admin_kb())
        clear_state(user_id)
        return

    await update.message.reply_text("Используйте /admin", reply_markup=main_menu_kb())

# ===== Универсальная пагинация листов =====
async def show_users_page(query, context, chat_id, page):
    users = get_all_users()
    if not users:
        await edit_or_replace(query, context, chat_id, "👥 Пусто.", admin_kb())
        return
    _, page, total_pages = paginate(users, page)
    text = f"👥 <b>Клиенты</b> ({len(users)})\nСтр. {page+1}/{total_pages}"
    kb, _, _ = users_list_kb(users, page)
    await edit_or_replace(query, context, chat_id, text, kb)

async def show_orders_page(query, context, chat_id, page):
    orders = get_all_orders()
    if not orders:
        await edit_or_replace(query, context, chat_id, "📋 Заказов нет.", admin_kb())
        return
    kb, page, total_pages = orders_list_kb(orders, page)
    text = f"📋 <b>Заказы</b> ({len(orders)})\nСтр. {page+1}/{total_pages}"
    await edit_or_replace(query, context, chat_id, text, kb)

async def show_preorders_page(query, context, chat_id, page):
    reqs = get_preorders()
    if not reqs:
        await edit_or_replace(query, context, chat_id, "📦 Предзаказов нет.", admin_kb())
        return
    kb, page, total_pages = preorders_list_kb(reqs, page)
    text = f"📦 <b>Предзаказы</b> ({len(reqs)})\nСтр. {page+1}/{total_pages}"
    await edit_or_replace(query, context, chat_id, text, kb)

async def show_support_page(query, context, chat_id, page):
    msgs = get_support_msgs()
    if not msgs:
        await edit_or_replace(query, context, chat_id, "📞 Обращений нет.", admin_kb())
        return
    kb, page, total_pages = support_list_kb(msgs, page)
    text = f"📞 <b>Обращения</b> ({len(msgs)})\nСтр. {page+1}/{total_pages}"
    await edit_or_replace(query, context, chat_id, text, kb)

# ===== Callback =====
async def handle_callback(update, context):
    query = update.callback_query
    answered = False
    async def answer(text=None, alert=False):
        nonlocal answered
        if answered:
            return
        answered = True
        try:
            if text:
                await query.answer(text, show_alert=alert)
            else:
                await query.answer()
        except Exception as e:
            logger.debug(f"answer error: {e}")
    try:
        await _handle_callback_inner(update, context, query, answer)
    finally:
        await answer()

async def _handle_callback_inner(update, context, query, answer):
    chat_id = query.message.chat_id
    user_id = query.from_user.id
    message_id = query.message.message_id
    data = query.data
    username = query.from_user.username or query.from_user.first_name
    admin = is_admin(user_id)

    if data == "noop":
        return

    if data == "check_sub":
        if await check_subscription(context, user_id):
            await query.edit_message_text(WELCOME, parse_mode="HTML", reply_markup=main_menu_kb())
        else:
            await answer("❌ Вы ещё не подписались!", alert=True)
        return

    if data.startswith("deal_yes:"):
        order_id = data.split(":", 1)[1]
        order = get_order(order_id)
        if not order or order["user_id"] != user_id:
            return
        update_order_status(order_id, "completed")
        await query.edit_message_text("🎉 Спасибо за подтверждение!\n\nОцените сервис от 1 до 10:", reply_markup=rating_kb(order_id))
        await send_log(context, "logs", f"🎉 Клиент {at_name(username, user_id)} подтвердил заказ #{order_id}. Сделка закрыта.")
        return

    if data.startswith("rate:"):
        parts = data.split(":")
        rating = int(parts[1])
        order_id = parts[2]
        if not (1 <= rating <= 10):
            return
        set_state(user_id, "writing_review", {"rating": rating, "order_id": order_id})
        await context.bot.send_message(chat_id, f"Оценка: {'⭐'*min(rating,5)} {rating}/10\n\nНапишите текст отзыва (или «-»):")
        return

    if data == "rev_skip":
        clear_state(user_id)
        await query.edit_message_text("👌 Спасибо за покупку!", reply_markup=main_menu_kb())
        return

    if data.startswith("deal_no:"):
        order_id = data.split(":", 1)[1]
        order = get_order(order_id)
        if not order or order["user_id"] != user_id:
            return
        update_order_status(order_id, "cancelled")
        delete_order(order_id)
        notify_ids = {a["user_id"] for a in get_admins()}
        if MAIN_ADMIN_ID:
            notify_ids.add(MAIN_ADMIN_ID)
        for aid in notify_ids:
            try:
                await context.bot.send_message(aid, f"⚠️ Сделка #{order_id} не состоялась.")
            except Exception:
                pass
        await context.bot.send_message(chat_id, "Админ уведомлён.", reply_markup=main_menu_kb())
        await send_log(context, "logs", f"❌ Клиент {at_name(username, user_id)} отказался от заказа #{order_id}.")
        return

    if not admin:
        if not await check_subscription(context, user_id):
            await answer("🔒 Сначала подпишитесь на канал!", alert=True)
            return

    if data == "menu":
        clear_state(user_id)
        await edit_or_replace(query, context, chat_id, WELCOME, main_menu_kb())
        return
    if data == "catalog":
        await edit_or_replace(query, context, chat_id, "🛒 <b>Каталог</b>", catalog_kb())
        return
    if data == "search":
        set_state(user_id, "search", {})
        await context.bot.send_message(chat_id, "🔍 Введите название товара:")
        return
    if data == "favorites":
        favs = get_favorites(user_id)
        if not favs:
            await edit_or_replace(query, context, chat_id, "❤️ Пусто.", main_menu_kb())
            return
        await edit_or_replace(query, context, chat_id, "❤️ <b>Избранное</b>", favorites_kb(favs))
        return
    if data.startswith("fav_toggle:"):
        parts = data.split(":")
        product = get_product(parts[1], parts[2])
        if not product:
            return
        added = toggle_favorite(user_id, product)
        await answer("❤️ Добавлено" if added else "💔 Убрано")
        await show_product(query, context, chat_id, parts[1], product, is_favorite(user_id, product["id"]))
        return
    if data == "fav_all_cart":
        favs = get_favorites(user_id)
        for f in favs:
            product = get_product(f["category"], f["product_id"])
            if product:
                add_to_cart(user_id, product)
        await context.bot.send_message(chat_id, f"✅ {len(favs)} в корзине!")
        return
    if data == "fav_clear":
        clear_favorites(user_id)
        await edit_or_replace(query, context, chat_id, "❤️ Очищено.", favorites_kb([]))
        return
    if data == "myorders":
        orders = get_orders_by_user(user_id)
        if not orders:
            await edit_or_replace(query, context, chat_id, "📋 Заказов нет.", main_menu_kb())
            return
        labels = {"pending": "⏳", "confirmed": "🔔", "completed": "✅"}
        text = "📋 <b>Мои заказы</b>\n\n" + "\n".join(f"#{o['id']} — {o['total_price']}₽ — {labels.get(o['status'], o['status'])}" for o in orders[:10])
        await edit_or_replace(query, context, chat_id, text, my_orders_kb(orders))
        return
    if data.startswith("myorder:"):
        order_id = data.split(":", 1)[1]
        order = get_order(order_id)
        if not order or order["user_id"] != user_id:
            return
        labels = {"pending": "⏳ Ожидает", "confirmed": "🔔 Подтверждён", "completed": "✅ Выполнен"}
        items = json.loads(order["items"])
        items_text = "\n".join(f"• {i['name']} ×{i['quantity']} = {i['price']*i['quantity']}₽" for i in items)
        text = (f"📋 <b>#{order['id']}</b>\n\n{labels.get(order['status'], order['status'])}\n📍 {order['customer_info']}\n\n{items_text}\n\n💰 {order['total_price']}₽")
        await edit_or_replace(query, context, chat_id, text, main_menu_kb())
        return
    if data.startswith("cat:"):
        category = data.split(":", 1)[1]
        products = get_products(category)
        if not products:
            await edit_or_replace(query, context, chat_id, f"{CATEGORY_EMOJI[category]} Пусто.", catalog_kb())
            return
        await edit_or_replace(query, context, chat_id, f"{CATEGORY_EMOJI[category]} <b>{CATEGORY_LABELS[category]}</b>", category_kb(category, products))
        return
    if data.startswith("prod:"):
        parts = data.split(":")
        product = get_product(parts[1], parts[2])
        if not product:
            await edit_or_replace(query, context, chat_id, "Не найдено.", catalog_kb())
            return
        await show_product(query, context, chat_id, parts[1], product, is_favorite(user_id, product["id"]))
        return
    if data.startswith("add:"):
        parts = data.split(":")
        product = get_product(parts[1], parts[2])
        if product:
            add_to_cart(user_id, product)
            await answer(f"✅ «{product['name']}» добавлен")
        return
    if data == "cart":
        cart = get_cart(user_id)
        await edit_or_replace(query, context, chat_id, cart_text(cart), cart_kb(cart))
        return
    if data.startswith("cart_inc:") or data.startswith("cart_dec:"):
        pid = data.split(":", 1)[1]
        delta = 1 if data.startswith("cart_inc") else -1
        change_cart_quantity(user_id, pid, delta)
        cart = get_cart(user_id)
        await edit_or_replace(query, context, chat_id, cart_text(cart), cart_kb(cart))
        return
    if data.startswith("cart_rm:"):
        pid = data.split(":", 1)[1]
        remove_from_cart(user_id, pid)
        cart = get_cart(user_id)
        await edit_or_replace(query, context, chat_id, cart_text(cart), cart_kb(cart))
        return
    if data == "cart_clear":
        clear_cart(user_id)
        await edit_or_replace(query, context, chat_id, cart_text([]), cart_kb([]))
        return
    if data == "checkout":
        cart = get_cart(user_id)
        if not cart:
            await answer("Корзина пуста", alert=True)
            return
        set_state(user_id, "checkout", {})
        await context.bot.send_message(chat_id, "📝 <b>Оформление</b>\n\nНапишите <b>место</b> и <b>время</b> встречи.\nПример: м. Пушкинская, 18:00\n\n/cancel — отмена", parse_mode="HTML")
        return
    if data == "support":
        set_state(user_id, "support", {})
        await context.bot.send_message(chat_id, "📞 Опишите проблему:\n\n/cancel — отмена")
        return
    if data == "preorder":
        set_state(user_id, "preorder", {})
        await context.bot.send_message(chat_id, "📦 Что хотите видеть в наличии?\n\n/cancel — отмена")
        return

    if not admin:
        await answer()
        return

    if data == "admin":
        await edit_or_replace(query, context, chat_id, admin_panel_text(), admin_kb())
        return
    if data == "admin_backup_now":
        await answer("Создаю бэкап, подождите...")
        success = await make_backup(context, chat_id=chat_id, topic_id=None)
        if success:
            await context.bot.send_message(chat_id, "✅ Бэкап базы данных успешно создан и отправлен выше.")
            await send_log(context, "logs", f"🗄 <b>Ручной бэкап</b> сделан админом {at_name(username, user_id)}")
        else:
            await context.bot.send_message(chat_id, "❌ Ошибка при создании бэкапа. Проверьте логи.")
        return
    if data == "admin_guide":
        guide_text = (
            "📖 <b>ГАЙД ДЛЯ ПРОДАВЦА (АДМИНА)</b>\n\n"
            "Вот пошаговая инструкция, как проходят сделки:\n\n"
            "1️⃣ <b>Клиент делает заказ.</b>\n"
            "В боте он собирает корзину, нажимает «Оформить заказ» и пишет место и время встречи. Бот сразу пришлёт вам уведомление об этом.\n\n"
            "2️⃣ <b>Вы пишете клиенту.</b>\n"
            "В уведомлении о заказе есть кнопка «💬 Написать». Нажимаете её, и бот пересылает ваше сообщение клиенту. Уточняете детали (какой вкус, цвет, есть ли в наличии).\n\n"
            "3️⃣ <b>Встреча.</b>\n"
            "Вы встречаетесь, клиент отдаёт деньги, вы отдаёте товар.\n\n"
            "4️⃣ <b>Вы подтверждаете заказ.</b>\n"
            "После встречи зайдите в бота → «📋 Заказы» → выберите заказ → нажмите «✅ Подтвердить». Клиенту придёт уведомление «Получили?».\n\n"
            "5️⃣ <b>Клиент подтверждает.</b>\n"
            "Когда он нажмёт «✅ Да, получил», заказ перейдёт в статус «Выполнен», а бот попросит его оставить отзыв (можно прикрепить фото).\n\n"
            "⚠️ <b>Важно:</b> Статус «Выполнен» ставится только после того, как оба нажали «Подтвердить»."
        )
        await edit_or_replace(query, context, chat_id, guide_text, admin_kb())
        return
    if data == "admin_logs":
        await edit_or_replace(query, context, chat_id, "⚙️ <b>Настройки логов</b>\n\nНажмите на параметр, чтобы изменить его.\nДля тем укажите ID (число), если хотите писать в конкретный топик, или оставьте пустым для основного чата.", admin_logs_kb())
        return
        
    if data.startswith("set_log:"):
        key = data.split(":", 1)[1]
        set_state(user_id, "admin_set_log", {"key": key})
        await context.bot.send_message(
            chat_id, 
            f"Введите новое значение для <b>{key}</b>.\n"
            "Для группы: ID с минусом (например, <code>-1001234567890</code>).\n"
            "Для темы: номер топика (например, <code>2</code>).\n"
            "Чтобы очистить — отправьте <code>-</code>.",
            parse_mode="HTML"
        )
        return
        
    if data == "test_logs":
        await answer("Отправляю тесты...")
        await send_log(context, "logs", "🧪 Это тестовое сообщение из раздела «Логи».")
        await send_log(context, "errors", "🧪 Это тестовое сообщение из раздела «Ошибки».")
        return

    if data == "admin_add":
        await edit_or_replace(query, context, chat_id, "➕ Категория:", admin_add_cat_kb())
        return
    if data.startswith("admin_addcat:"):
        category = data.split(":", 1)[1]
        set_state(user_id, "admin_add_name", {"category": category})
        await context.bot.send_message(chat_id, f"{CATEGORY_EMOJI[category]} Название:")
        return
    if data == "admin_del":
        await edit_or_replace(query, context, chat_id, "🗑 Категория:", admin_del_cat_kb())
        return
    if data.startswith("admin_delcat:"):
        category = data.split(":", 1)[1]
        products = get_products(category)
        if not products:
            await edit_or_replace(query, context, chat_id, f"{CATEGORY_EMOJI[category]} Пусто.", admin_del_cat_kb())
            return
        await edit_or_replace(query, context, chat_id, f"🗑 <b>{CATEGORY_LABELS[category]}</b>", admin_del_prod_kb(category, products))
        return
    if data.startswith("admin_delprod:"):
        parts = data.split(":")
        category, pid = parts[1], parts[2]
        product = get_product(category, pid)
        if not product:
            return
        delete_product_db(category, pid)
        await answer(f"🗑 «{product['name']}» удалён")
        await send_log(context, "logs", f"🗑 Админ удалил товар: {product['name']}")
        products = get_products(category)
        if not products:
            await edit_or_replace(query, context, chat_id, f"{CATEGORY_EMOJI[category]} Пусто.", admin_del_cat_kb())
        else:
            await edit_or_replace(query, context, chat_id, f"🗑 <b>{CATEGORY_LABELS[category]}</b>\n\n«{product['name']}» удалён.", admin_del_prod_kb(category, products))
        return

    if data == "admin_orders":
        await show_orders_page(query, context, chat_id, 0)
        return
    if data.startswith("orders_page:"):
        await show_orders_page(query, context, chat_id, int(data.split(":", 1)[1]))
        return
    if data.startswith("admin_order_view:"):
        order_id = data.split(":", 1)[1]
        order = get_order(order_id)
        if not order:
            await answer("Заказ не найден", alert=True)
            return
        await edit_or_replace(query, context, chat_id, build_order_text(order), admin_order_detail_kb(order_id))
        return
    if data.startswith("admin_confirm:"):
        order_id = data.split(":", 1)[1]
        order = get_order(order_id)
        if not order:
            return
        if order["status"] != "pending":
            await answer("Заказ уже обработан", alert=True)
            return
        update_order_status(order_id, "confirmed")
        try:
            await context.bot.send_message(order["user_id"], f"🔔 Заказ #{order_id} подтверждён!\n\nПолучили?", reply_markup=deal_confirm_kb(order_id))
        except Exception:
            pass
        await answer("✅ Подтверждено")
        order = get_order(order_id)
        await edit_or_replace(query, context, chat_id, build_order_text(order), admin_order_detail_kb(order_id))
        return
    if data.startswith("admin_cancel:"):
        order_id = data.split(":", 1)[1]
        order = get_order(order_id)
        if not order:
            return
        update_order_status(order_id, "cancelled")
        delete_order(order_id)
        try:
            await context.bot.send_message(order["user_id"], f"❌ Заказ #{order_id} отменён.")
        except Exception:
            pass
        await answer("❌ Отменено")
        await edit_or_replace(query, context, chat_id, f"❌ Заказ #{order_id} отменён и удалён.", admin_kb())
        return
    if data.startswith("admin_delete_order:"):
        order_id = data.split(":", 1)[1]
        delete_order(order_id)
        await answer("🗑 Удалён")
        await show_orders_page(query, context, chat_id, 0)
        return
    if data.startswith("admin_user_from_order:"):
        order_id = data.split(":", 1)[1]
        order = get_order(order_id)
        if not order:
            return
        await show_user_profile(context, chat_id, message_id, order["user_id"])
        return

    if data == "admin_users":
        await show_users_page(query, context, chat_id, 0)
        return
    if data.startswith("users_page:"):
        await show_users_page(query, context, chat_id, int(data.split(":", 1)[1]))
        return
    if data.startswith("admin_user:"):
        target_uid = int(data.split(":", 1)[1])
        await show_user_profile(context, chat_id, message_id, target_uid)
        return
    if data.startswith("admin_msg:"):
        target_uid = int(data.split(":", 1)[1])
        set_state(user_id, f"admin_msg_user:{target_uid}", {})
        await context.bot.send_message(chat_id, f"💬 Сообщение клиенту ID {target_uid}:")
        return

    if data == "admin_preorder":
        await show_preorders_page(query, context, chat_id, 0)
        return
    if data.startswith("preorders_page:"):
        await show_preorders_page(query, context, chat_id, int(data.split(":", 1)[1]))
        return
    if data.startswith("preorder_view:"):
        req_id = data.split(":", 1)[1]
        req = get_preorder(req_id)
        if not req:
            await answer("Не найдено", alert=True)
            return
        text = (f"📦 <b>Предзаказ</b>\n\n👤 {at_name(req['username'], req['user_id'])}\n\n{req['text']}")
        await edit_or_replace(query, context, chat_id, text, preorder_detail_kb(req_id, req["user_id"]))
        return
    if data.startswith("preorder_done:"):
        parts = data.split(":")
        req_id, target_uid = parts[1], int(parts[2])
        req = delete_preorder(req_id)
        if req:
            try:
                await context.bot.send_message(target_uid, f"✅ Ваш предзаказ выполнен!\n\n{req['text']}")
            except Exception:
                pass
        await answer("✅ Отправлено")
        await show_preorders_page(query, context, chat_id, 0)
        return
    if data.startswith("preorder_no:"):
        parts = data.split(":")
        req_id, target_uid = parts[1], int(parts[2])
        req = delete_preorder(req_id)
        if req:
            try:
                await context.bot.send_message(target_uid, f"❌ К сожалению, товар недоступен.\n\n{req['text']}")
            except Exception:
                pass
        await answer("✅ Отправлено")
        await show_preorders_page(query, context, chat_id, 0)
        return
    if data.startswith("preorder_del:"):
        req_id = data.split(":", 1)[1]
        delete_preorder(req_id)
        await answer("🗑 Удалён")
        await show_preorders_page(query, context, chat_id, 0)
        return

    if data == "admin_support":
        await show_support_page(query, context, chat_id, 0)
        return
    if data.startswith("support_page:"):
        await show_support_page(query, context, chat_id, int(data.split(":", 1)[1]))
        return
    if data.startswith("support_view:"):
        msg_id = data.split(":", 1)[1]
        m = get_support_msg(msg_id)
        if not m:
            await answer("Не найдено", alert=True)
            return
        text = (f"📞 <b>Обращение</b>\n\n👤 {at_name(m['username'], m['user_id'])}\n\n{m['text']}")
        await edit_or_replace(query, context, chat_id, text, support_detail_kb(msg_id, m["user_id"]))
        return

    if data == "admin_broadcast":
        users = get_all_users()
        set_state(user_id, "admin_broadcast", {})
        await context.bot.send_message(chat_id, f"📣 Клиентов: {len(users)}\n\nВведите текст:")
        return

    if data == "admin_admins":
        admins = get_admins()
        await edit_or_replace(query, context, chat_id, f"🔐 <b>Админы</b>\n\n👑 Главный: {MAIN_ADMIN_ID}\n👥 Доп.: {len(admins)}", admin_list_kb(admins))
        return
    if data == "admin_add_admin":
        set_state(user_id, "admin_add_admin_id", {})
        await context.bot.send_message(chat_id, "Введите Telegram ID нового админа:")
        return
    if data.startswith("admin_rm_admin:"):
        rm_id = int(data.split(":", 1)[1])
        if rm_id == MAIN_ADMIN_ID:
            await answer("Нельзя удалить главного админа!", alert=True)
            return
        remove_admin(rm_id)
        await answer("🗑 Удалён")
        admins = get_admins()
        await edit_or_replace(query, context, chat_id, f"🔐 <b>Админы</b>\n\n👑 Главный: {MAIN_ADMIN_ID}\n👥 Доп.: {len(admins)}", admin_list_kb(admins))
        return

    if data == "admin_channels":
        channels = get_sub_channels()
        await edit_or_replace(query, context, chat_id, f"🔔 <b>Каналы подписки</b>\n\nВсего: {len(channels)}", sub_channels_kb(channels))
        return
    if data == "admin_add_channel":
        set_state(user_id, "admin_add_channel", {})
        await context.bot.send_message(chat_id, "Формат: <code>ID|ссылка</code>\nПример: <code>-1001234567890|https://t.me/mychannel</code>", parse_mode="HTML")
        return
    if data.startswith("admin_rm_channel:"):
        ch_id = data.split(":", 1)[1]
        remove_sub_channel(ch_id)
        await answer("🗑 Удалён")
        channels = get_sub_channels()
        await edit_or_replace(query, context, chat_id, f"🔔 <b>Каналы подписки</b>\n\nВсего: {len(channels)}", sub_channels_kb(channels))
        return

async def show_user_profile(context, chat_id, message_id, target_uid):
    user = get_user(target_uid)
    orders = get_orders_by_user(target_uid)
    user_reviews = [r for r in get_reviews() if r["user_id"] == target_uid]
    user_preorders = [r for r in get_preorders() if r["user_id"] == target_uid]
    name = f"@{user['username']}" if user and user["username"] else (user["first_name"] if user else "—")
    first_seen = user["first_seen"][:10] if user else "—"
    completed = [o for o in orders if o["status"] == "completed"]
    total_spent = sum(o["total_price"] for o in completed)
    text = (f"👤 <b>Профиль</b>\n\n👤 {name}\n🆔 {target_uid}\n📅 {first_seen}\n\n📦 Заказов: {len(orders)}\n✅ Выполнено: {len(completed)}\n💰 Потрачено: {total_spent}₽\n⭐ Отзывов: {len(user_reviews)}\n📦 Предзаказов: {len(user_preorders)}")
    if orders:
        text += "\n\n<b>Последние заказы:</b>\n" + "\n".join(f"#{o['id']} — {o['total_price']}₽ — {o['status']}" for o in orders[:5])
    if user_preorders:
        text += "\n\n<b>Предзаказы:</b>\n" + "\n".join(f"📝 {r['text'][:60]}" for r in user_preorders[:3])
    try:
        await context.bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, parse_mode="HTML", reply_markup=user_profile_kb(target_uid))
    except Exception:
        await context.bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=user_profile_kb(target_uid))

# ===== Фоновые задачи =====
async def make_backup(context, chat_id, topic_id=None):
    """Универсальная функция создания и отправки бэкапа"""
    temp_backup_path = f"{DB_PATH}.backup"
    try:
        # 1. Схлопываем WAL, чтобы все данные были в основном файле
        conn = get_db()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
        
        # 2. Копируем базу во временный файл
        shutil.copy2(DB_PATH, temp_backup_path)
        
        # 3. Отправляем
        filename = f"bot_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
        with open(temp_backup_path, 'rb') as f:
            await context.bot.send_document(
                chat_id=chat_id,
                message_thread_id=topic_id,
                document=f,
                filename=filename,
                caption="🗄 <b>Бэкап базы данных</b>\nБаза сохранена и готова к восстановлению.",
                parse_mode="HTML"
            )
        return True
    except Exception as e:
        logger.error(f"Ошибка бэкапа: {e}")
        return False
    finally:
        if os.path.exists(temp_backup_path):
            os.remove(temp_backup_path)

async def backup_job(context):
    """Автоматический бэкап по таймеру"""
    log_group_id = get_setting("log_group_id")
    if not log_group_id or not log_group_id.startswith("-"):
        return
    topic_id_str = get_setting("topic_backups")
    tid = int(topic_id_str) if topic_id_str and topic_id_str.isdigit() else None
    
    success = await make_backup(context, int(log_group_id), tid)
    if success:
        await send_log(context, "logs", "✅ Автобэкап успешно сохранён в топик «Бэкапы».")
    else:
        await send_log(context, "errors", f"❌ <b>Ошибка автобэкапа.</b>")

async def daily_stats_job(context):
    log_group_id = get_setting("log_group_id")
    if not log_group_id or not log_group_id.startswith("-"):
        return
    try:
        conn = get_db()
        today = datetime.now(pytz.timezone('Europe/Moscow')).strftime('%Y-%m-%d')
        
        orders_today = conn.execute("SELECT COUNT(*), SUM(total_price) FROM orders WHERE DATE(created_at) = ?", (today,)).fetchone()
        users_today = conn.execute("SELECT COUNT(*) FROM users WHERE DATE(first_seen) = ?", (today,)).fetchone()[0]
        total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        pending = conn.execute("SELECT COUNT(*) FROM orders WHERE status = 'pending'").fetchone()[0]
        completed_today = conn.execute("SELECT COUNT(*) FROM orders WHERE status = 'completed' AND DATE(created_at) = ?", (today,)).fetchone()[0]
        conn.close()

        count_orders = orders_today[0] or 0
        sum_orders = orders_today[1] or 0

        text = (
            f"📊 <b>ИТОГИ ДНЯ ({today})</b>\n\n"
            f"👥 <b>Клиенты:</b>\n"
            f"  • Новых за сегодня: <b>+{users_today}</b>\n"
            f"  • Всего в базе: <b>{total_users}</b>\n\n"
            f"🛒 <b>Заказы:</b>\n"
            f"  • Новых за сегодня: <b>{count_orders}</b> на сумму <b>{sum_orders}₽</b>\n"
            f"  • Успешно выдано: <b>{completed_today}</b>\n"
            f"  • Ждут выдачи: <b>{pending}</b>\n\n"
            f"💰 <b>Выручка за сегодня: {sum_orders}₽</b>"
        )
        
        topic_id_str = get_setting("topic_logs")
        tid = int(topic_id_str) if topic_id_str and topic_id_str.isdigit() else None
        await context.bot.send_message(chat_id=int(log_group_id), message_thread_id=tid, text=text, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Ошибка статистики: {e}")

# ===== Error handler =====
async def error_handler(update, context):
    logger.error("Exception:", exc_info=context.error)
    err_type = type(context.error).__name__
    now = time.time()
    if MAIN_ADMIN_ID and (now - _last_error_notify.get(err_type, 0)) > 60:
        _last_error_notify[err_type] = now
        await send_log(context, "errors", f"🚨 <b>Ошибка в боте!</b>\nТип: <code>{err_type}</code>\nТекст: <code>{str(context.error)[:500]}</code>")
        try:
            await context.bot.send_message(MAIN_ADMIN_ID, f"⚠️ Ошибка: {err_type}\n{str(context.error)[:200]}")
        except Exception:
            pass

# ===== Запуск =====
def main():
    init_db()
    
    job_queue = JobQueue()
    app = Application.builder().token(BOT_TOKEN).job_queue(job_queue).build()
    
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_error_handler(error_handler)
    
    # Таймеры
    job_queue.run_repeating(backup_job, interval=43200, first=10) # Бэкап каждые 12 часов
    job_queue.run_daily(daily_stats_job, time=dt_time(hour=21, minute=0, tzinfo=pytz.timezone('Europe/Moscow'))) # Статистика в 21:00 МСК
    
    logger.info("Бот запускается...")
    app.run_polling()

if __name__ == "__main__":
    main()
