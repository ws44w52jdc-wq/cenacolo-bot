"""Следит за свободным временем на «Тайную вечерю» (бесплатное воскресенье).
Только смотрит и шлёт уведомление в Telegram. Ничего не покупает, капчу не обходит.
"""
import os, re, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
from playwright.sync_api import sync_playwright

URL = os.environ["CHECK_URL"]
DAY = os.environ.get("CHECK_DAY", "6")
LATEST = os.environ.get("LATEST", "16:30")
STOP_AT = datetime.fromisoformat(os.environ.get("STOP_AT", "2026-12-06T16:00:00+01:00"))
INTERVAL = int(os.environ.get("INTERVAL_SEC", "180"))
RUN_FOR = int(os.environ.get("RUN_FOR_MIN", "330")) * 60
MANUAL = os.environ.get("EVENT") == "workflow_dispatch"
TOKEN = os.environ["TG_TOKEN"]
ROME = ZoneInfo("Europe/Rome")

BLOCK_WORDS = ["captcha", "queue-it", "sei in coda", "you are in line", "waiting room",
               "access denied", "are you a robot", "verify you are human"]
CLOSED_WORDS = ["temporarily unavailable", "temporaneamente non disponibile"]

SLOTS_JS = r"""() => {
  const out = [];
  for (const el of document.querySelectorAll('td,a,span,div,button,li,s,del,strike')) {
    const t = (el.innerText || '').trim();
    if (!/^\d{1,2}[.:]\d{2}$/.test(t)) continue;
    if ([...el.children].some(c => (c.innerText || '').trim() === t)) continue;
    let struck = false, off = false, n = el;
    for (let i = 0; n && n !== document.body && i < 4; i++, n = n.parentElement) {
      if (getComputedStyle(n).textDecorationLine.includes('line-through')) struck = true;
      if (/esaur|sold|disab|non.?disp|unavail|full/i.test(n.className || '')) off = true;
    }
    out.push({t: t.replace(':', '.'), free: !struck && !off});
  }
  return out;
}"""


def tg_chat_id():
    if os.environ.get("TG_CHAT"):
        return os.environ["TG_CHAT"]
    r = requests.get(f"https://api.telegram.org/bot{TOKEN}/getUpdates", timeout=30).json()
    for u in reversed(r.get("result", [])):
        msg = u.get("message") or u.get("my_chat_member") or {}
        chat = msg.get("chat")
        if chat:
            return chat["id"]
    print("Не знаю, куда писать: отправьте боту в Telegram любое сообщение и запустите снова.")
    sys.exit(1)


CHAT = None


def tg(text, photo=None):
    base = f"https://api.telegram.org/bot{TOKEN}"
    if photo and os.path.exists(photo):
        with open(photo, "rb") as f:
            requests.post(f"{base}/sendPhoto", data={"chat_id": CHAT, "caption": text[:1000]},
                          files={"photo": f}, timeout=60)
    else:
        requests.post(f"{base}/sendMessage", data={"chat_id": CHAT, "text": text}, timeout=30)


def mins(t):
    h, m = re.split(r"[.:]", t)
    return int(h) * 60 + int(m)


def check(page):
    page.goto(URL, wait_until="networkidle", timeout=60000)
    page.wait_for_timeout(3000)
    text = page.inner_text("body").lower()
    if any(w in text for w in BLOCK_WORDS):
        return "blocked", []
    if any(w in text for w in CLOSED_WORDS):
        return "closed", []
    slots = page.evaluate(SLOTS_JS)
    if not slots:
        try:
            page.locator("a, td").filter(has_text=re.compile(rf"^\s*{DAY}\s*$")).first.click(timeout=5000)
            page.wait_for_timeout(3000)
            slots = page.evaluate(SLOTS_JS)
        except Exception:
            pass
    if not slots:
        return "noslots", []
    uniq = {s["t"]: s["free"] for s in slots}
    return "ok", [{"t": t, "free": f} for t, f in sorted(uniq.items(), key=lambda x: mins(x[0]))]


def main():
    global CHAT
    if datetime.now(ROME) >= STOP_AT:
        print("Время вышло, проверка больше не нужна.")
        return
    CHAT = tg_chat_id()
    started = time.time()
    notified, last_state, first = set(), None, True
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(locale="it-IT", viewport={"width": 1280, "height": 1800})
        while time.time() - started < RUN_FOR and datetime.now(ROME) < STOP_AT:
            try:
                state, slots = check(page)
            except Exception as e:
                state, slots = "error", []
                print("Ошибка:", e)
            free = [s["t"] for s in slots if s["free"]]
            wanted = [t for t in free if mins(t) <= mins(LATEST)]
            now = datetime.now(ROME).strftime("%H:%M")
            print(f"{now} состояние={state} слотов={len(slots)} свободно={free}")

            if state == "ok" and len(slots) >= 5 and len(free) == len(slots):
                state = "unsure"

            if first and MANUAL:
                page.screenshot(path="page.png", full_page=True)
                tg(f"✅ Бот запущен ({now}). Состояние: {state}. Слотов на странице: {len(slots)}, "
                   f"свободно: {', '.join(free) or 'нет'}. Слежу за временем до {LATEST}.", "page.png")
            elif state != last_state and state in ("blocked", "closed", "unsure", "noslots"):
                page.screenshot(path="page.png", full_page=True)
                msg = {"blocked": "⚠️ Сайт показывает капчу/очередь — проверьте вручную.",
                       "closed": "ℹ️ Продажа на странице сейчас закрыта. Продолжаю следить.",
                       "unsure": "⚠️ Не могу различить свободные и занятые слоты — гляньте скриншот.",
                       "noslots": "ℹ️ На странице не нашёл расписания. Продолжаю следить."}[state]
                tg(msg, "page.png")

            new = [t for t in wanted if t not in notified] if state == "ok" else []
            if new:
                page.screenshot(path="page.png", full_page=True)
                tg(f"🎉 Тайная вечеря 6.12: свободно {', '.join(new)}! Покупайте сами, быстро: {URL}", "page.png")
                notified.update(new)

            last_state, first = state, False
            time.sleep(INTERVAL)
        browser.close()


if __name__ == "__main__":
    main()
