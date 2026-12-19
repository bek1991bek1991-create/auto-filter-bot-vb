import os
import json
import requests
from datetime import datetime, timedelta, timezone
from pathlib import Path
from html import escape

TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
TIMEZONE_OFFSET_HOURS = int(os.environ.get("TIMEZONE_OFFSET_HOURS", "3"))
MSK = timezone(timedelta(hours=TIMEZONE_OFFSET_HOURS))

ALERT_FILE = Path("live_alerts_v2.json")


def e(value):
    return escape(str(value if value is not None else ""))


def yesterday_msk():
    return (
        datetime.now(MSK).date() - timedelta(days=1)
    ).isoformat()


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def telegram_send(text):
    if not TOKEN or not CHAT_ID:
        print("Нет BOT_TOKEN или TELEGRAM_CHAT_ID")
        return False
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    try:
        r = requests.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True
            },
            timeout=25
        )
        if not r.ok:
            print("Telegram error:", r.text)
            return False
        return True
    except Exception as exc:
        print("Telegram send error:", exc)
        return False


def send_long(lines):
    # Телеграм ограничен 4096 символами — режем на части.
    buffer = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > 3500 and buffer:
            telegram_send("\n".join(buffer))
            buffer = []
            size = 0
        buffer.append(line)
        size += len(line) + 1
    if buffer:
        telegram_send("\n".join(buffer))


def by_league(items):
    groups = {}
    for a in items:
        lg = a.get("league") or a.get("league_code") or "?"
        g = groups.setdefault(lg, {"n": 0, "w": 0, "l": 0})
        g["n"] += 1
        if a.get("result") == "WIN":
            g["w"] += 1
        else:
            g["l"] += 1
    return sorted(groups.items(), key=lambda kv: (-kv[1]["n"], kv[0]))


def total_line(rows):
    n = len(rows)
    w = sum(1 for a in rows if a.get("result") == "WIN")
    wr = round(w / n * 100, 1) if n else 0
    return f"Всего: {n} | ➕ {w} | ➖ {n - w} | Winrate: {wr}%"


def main():
    if not TOKEN:
        raise RuntimeError("Нет BOT_TOKEN")
    if not CHAT_ID:
        raise RuntimeError("Нет TELEGRAM_CHAT_ID")
    alerts = load_json(ALERT_FILE, {})
    rows = [
        a for a in alerts.values()
        if not a.get("missed")
        and a.get("result") in ("WIN", "LOSE")
    ]
    yday = yesterday_msk()
    y_rows = [a for a in rows if a.get("date") == yday]

    lines = [f"📋 <b>СВОДКА ПО ЛИГАМ ЗА ВЧЕРА ({yday})</b>", ""]
    if y_rows:
        lines.append(total_line(y_rows))
        lines.append("")
        for lg, g in by_league(y_rows):
            wr = round(g["w"] / g["n"] * 100, 1)
            lines.append(
                f"• {e(lg)}: {g['n']} | ➕{g['w']} ➖{g['l']} | {wr}%"
            )
    else:
        lines.append("Вчера сигналов не было (или ни один не завершён).")

    lines += ["", "━━━━━━━━━━━━━━━━━━", "", "📈 <b>ЗА ВСЁ ВРЕМЯ ПО ЛИГАМ</b>", ""]
    if rows:
        lines.append(total_line(rows))
        lines.append("")
        all_groups = by_league(rows)
        for lg, g in all_groups[:25]:
            wr = round(g["w"] / g["n"] * 100, 1)
            lines.append(
                f"• {e(lg)}: {g['n']} | ➕{g['w']} ➖{g['l']} | {wr}%"
            )
        if len(all_groups) > 25:
            lines.append(f"...и ещё лиг: {len(all_groups) - 25}")
    else:
        lines.append("Данных пока нет.")

    print("Отправка ежедневной сводки")
    send_long(lines)


if __name__ == "__main__":
    main()
