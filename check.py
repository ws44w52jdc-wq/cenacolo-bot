"""Проверка свободных мест на «Тайную вечерю» (Cenacolo Vinciano) на нужную дату.

Только смотрит и присылает уведомление в Telegram. Ничего не покупает.
Если сайт показывает капчу или очередь — сообщает об этом и не пытается её обойти.
"""
import json
import os
import re
import sys
from datetime import datetime, timezone, timedelta

import requests
from playwright.sync_api import sync_playwright

URL = os.environ.get("CHECK_URL", "https://cenacolovinciano.vivaticket.it/")
DATE_ISO = os.environ.get("CHECK_DATE", "2026-12-06")          # дата визита
STOP_AT = os.environ.get("STOP_AT", "2026-12-06T11:00:00+01:00")  # после этого бот молчит
DEBUG = os.environ.get("DEBUG", "false").lower() == "true"     # ручной запуск: прислать скриншот
TOKEN = os.environ["TG_TOKEN"]

d = datetime.fromisoformat(DATE_ISO)
DATE_PATTERNS = [
    DATE_ISO,                                   # 2026-12-06
    d.strftime("%d/%m/%Y"),                     # 06/12/2026
    d.strftime("%d-%m-%Y"),                     # 06-12-2026
    d.strftime("%Y%m%d"),                       # 20261206
]
BLOCK_WORDS = ["captcha", "queue-it", "sei in coda", "you are in line", "waiting room",
               "access denied", "cf-chl", "are you a robot", "verify you are human"]
AVAIL_KEYS = re.compile(r"(avail|dispon|free|posti|seats|remaining|capacity|qty|quant)", re.I)


def tg_chat_id():
    """Берём TG_CHAT, а если его нет — последний чат, который написал боту /start."""
    chat = os.environ.get("TG_CHAT")
    if chat:
        return chat
    r = requests.get(f"https://api.telegram.org/bot{TOKEN}/getUpdates", timeout=20).json()
    for upd in reversed(r.get("result", [])):
        msg = upd.get("message") or upd.get("my_chat_member") or {}
        chat = (msg.get("chat") or {}).get("id")
        if chat:
            return str(chat)
    sys.exit("Нет chat id: откройте своего бота в Telegram и нажмите Start, затем запустите снова.")


def tg_send(text, photo=None):
    chat = tg_chat_id()
    if photo:
        with open(photo, "rb") as f:
            requests.post(f"https://api.telegram.org/bot{TOKEN}/sendPhoto",
                          data={"chat_id": chat, "caption": text[:1000]},
                          files={"photo": f}, timeout=30)
    else:
        requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                      data={"chat_id": chat, "text": text[:4000],
                            "disable_web_page_preview": "true"}, timeout=30)


def walk(obj, path=""):
    """Обходит JSON и отдаёт (путь, словарь) для каждого словаря."""
    if isinstance(obj, dict):
        yield path, obj
        for k, v in obj.items():
            yield from walk(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from walk(v, f"{path}[{i}]")


def available_in_json(payloads):
    """Ищет в ответах сайта записи на нужную дату с положительным числом мест."""
    hits, seen_date = [], False
    for url, data in payloads:
        for path, node in walk(data):
            blob = json.dumps(node, ensure_ascii=False)
            if not any(p in blob for p in DATE_PATTERNS):
                continue
            seen_date = True
            for k, v in node.items():
                if AVAIL_KEYS.search(k) and isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                    hits.append(f"{k}={v}")
                if AVAIL_KEYS.search(k) and v is True:
                    hits.append(f"{k}=true")
    return hits, seen_date


def main():
    now = datetime.now(timezone.utc)
    if now > datetime.fromisoformat(STOP_AT):
        print("Дата прошла — бот больше не проверяет.")
        return

    payloads = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(locale="it-IT", viewport={"width": 1280, "height": 1600})

        def on_response(resp):
            try:
                if "json" in (resp.headers.get("content-type") or ""):
                    payloads.append((resp.url, resp.json()))
            except Exception:
                pass

        page.on("response", on_response)
        page.goto(URL, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(5000)
        text = page.inner_text("body").lower()
        page.screenshot(path="page.png", full_page=True)
        browser.close()

    blocked = [w for w in BLOCK_WORDS if w in text]
    hits, seen_date = available_in_json(payloads)
    date_in_text = any(p.lower() in text for p in DATE_PATTERNS) or "6 dicembre" in text

    summary = (f"Страница: {len(text)} символов текста, {len(payloads)} JSON-ответов. "
               f"Дата {DATE_ISO} в данных: {'да' if seen_date else 'нет'}, в тексте: {'да' if date_in_text else 'нет'}.")
    print(summary)

    if blocked:
        tg_send(f"⚠️ Сайт показывает защиту ({', '.join(blocked)}). Бот её не обходит — проверьте вручную: {URL}",
                photo="page.png")
        return
    if hits:
        tg_send(f"🎉 Похоже, есть места на {DATE_ISO}! ({', '.join(hits[:5])})\n"
                f"Скорее бронируйте: {URL}", photo="page.png")
        return
    if DEBUG:
        tg_send("🔎 Тестовый запуск. Вот что видит бот.\n" + summary +
                "\nЕсли на скриншоте календарь — всё работает.", photo="page.png")


if __name__ == "__main__":
    main()
