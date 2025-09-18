import os
import time
import requests
from dotenv import load_dotenv
import telebot
from telebot import types, apihelper
from db.db1_class import Database

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN not set in .env")

apihelper.REQUEST_KWARGS = {
    'connect_timeout': 30,
    'read_timeout': 30,
}

db = Database()
db.connect()

bot = telebot.TeleBot(BOT_TOKEN)


# ================= УТИЛИТЫ =================
def format_card(card: str) -> str:
    ranks = {
        '6': '6', '7': '7', '8': '8', '9': '9',
        'T': '10', 'J': 'В', 'Q': 'Д', 'K': 'К', 'A': 'Т'
    }
    suits = {'C': '♣', 'D': '♦', 'H': '♥', 'S': '♠'}
    return ranks.get(card[:-1], card[:-1]) + suits.get(card[-1], card[-1])


def get_game_or_warn(message):
    tg = message.from_user.id
    gid = db.get_active_game(tg)
    if not gid:
        bot.reply_to(message, "⚠️ У тебя нет активной игры. Создай /newgame или присоединись /join <id>")
        return None
    return gid


def is_host(game_id: int, telegram_id: int) -> bool:
    user = db.get_user(telegram_id)
    players = db.get_players_in_game(game_id)
    host = next((p for p in players if p['is_host']), None)
    return host and host['user_internal_id'] == user['id']


def broadcast_game(game_id: int, text: str):
    players = db.get_players_in_game(game_id)
    for p in players:
        bot.send_message(p['telegram_id'], text)


def dobor_cards(game_id: int):
    players = db.get_players_in_game(game_id)
    for p in players:
        if not p:
            continue
        hand_size = len(db.get_hand(game_id, p['telegram_id']))
        if hand_size < 6:
            db.draw_card(game_id, p['user_internal_id'], 6 - hand_size)


# ================= КОМАНДЫ =================
@bot.message_handler(commands=['start'])
def cmd_start(message):
    tg = message.from_user.id
    username = message.from_user.username or message.from_user.first_name or "Игрок"
    db.get_user(tg) or db.add_user(tg, username)
    bot.reply_to(message, "Привет! /newgame — создать игру, /join <id> — присоединиться. Игра в дурака.")


@bot.message_handler(commands=['newgame'])
def cmd_newgame(message):
    tg = message.from_user.id
    username = message.from_user.username or message.from_user.first_name or "Игрок"
    db.get_user(tg) or db.add_user(tg, username)
    try:
        gid = db.create_game(tg)
        bot.reply_to(message, f"✅ Игра создана. ID: {gid}. Другим: /join {gid}")
    except ValueError as e:
        bot.reply_to(message, f"❌ Ошибка: {str(e)}")


@bot.message_handler(commands=['join'])
def cmd_join(message):
    parts = message.text.split()
    if len(parts) < 2 or not parts[1].isdigit():
        bot.reply_to(message, "⚠️ Используй /join <id>")
        return

    gid = int(parts[1])
    tg = message.from_user.id
    username = message.from_user.username or message.from_user.first_name or "Игрок"
    db.get_user(tg) or db.add_user(tg, username)

    try:
        db.join_game(gid, tg)
        bot.reply_to(message, f"✅ Присоединился к игре {gid}")
        broadcast_game(gid, f"📢 {username} присоединился к игре {gid}")
    except ValueError as e:
        bot.reply_to(message, f"❌ Ошибка: {str(e)}")


# ================= ЗАПУСК =================
if __name__ == "__main__":
    while True:
        try:
            print("Бот запущен (с retry)")
            bot.infinity_polling(
                timeout=30,
                long_polling_timeout=10,
                skip_pending=True
            )
        except (requests.exceptions.RequestException, Exception) as e:
            print(f"Ошибка: {e}. Перезапуск через 10 сек...")
            time.sleep(10)
