"""Telegram Bot API helper for notifications."""

import os
import requests

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID", "")

API_BASE  = f"https://api.telegram.org/bot{BOT_TOKEN}"

MAX_LEN = 4096  # Telegram message length limit


def _split_message(text):
    """Split text into chunks <= MAX_LEN, breaking at newline boundaries."""
    if len(text) <= MAX_LEN:
        return [text]

    chunks = []
    while text:
        if len(text) <= MAX_LEN:
            chunks.append(text)
            break
        cut = text.rfind("\n", 0, MAX_LEN)
        if cut <= 0:
            cut = MAX_LEN
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return chunks


def send_message(text, chat_id=None):
    """Send a message via Telegram. Auto-splits if >4096 chars."""
    cid = chat_id or CHAT_ID
    if not cid:
        print("send_message: TELEGRAM_CHAT_ID not set")
        return

    for chunk in _split_message(text):
        resp = requests.post(
            f"{API_BASE}/sendMessage",
            json={
                "chat_id": cid,
                "text": chunk,
                "parse_mode": "Markdown",
            },
            timeout=10,
        )
        if not resp.ok:
            print(f"Telegram sendMessage error: {resp.status_code} {resp.text}")


def print_chat_id():
    """Utility: send the bot a message in Telegram, then run this to discover your chat ID."""
    print("Waiting for a message to discover your chat ID...")
    print("Open Telegram, find your bot, and send it any message.\n")
    while True:
        params = {"timeout": 30, "allowed_updates": ["message"]}
        try:
            resp = requests.get(f"{API_BASE}/getUpdates", params=params, timeout=35)
            data = resp.json()
        except Exception as e:
            print(f"Error: {e}")
            continue
        for update in data.get("result", []):
            msg = update.get("message", {})
            chat_id = msg.get("chat", {}).get("id")
            if chat_id:
                print(f"  Chat ID: {chat_id}")
                print(f"\nAdd this to your .env:\n  TELEGRAM_CHAT_ID={chat_id}\n")
                return chat_id


if __name__ == "__main__":
    if BOT_TOKEN:
        print_chat_id()
    else:
        print("Set TELEGRAM_BOT_TOKEN in .env first, then run this script.")
