import os
import json
import time
import requests
from datetime import datetime, timedelta, timezone
from pathlib import Path
from html import escape

TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
SEND_STATUS = os.environ.get("SEND_STATUS", "false").lower() == "true"
TIMEZONE_OFFSET_HOURS = int(os.environ.get("TIMEZONE_OFFSET_HOURS", "3"))
MSK = timezone(timedelta(hours=TIMEZONE_OFFSET_HOURS))

ALERT_FILE = Path("live_alerts_v2.json")
MAX_ATTEMPTS = 3
KEEP_DAYS = 7

BASES = [
    "https://api.sofascore.com/api/v1",
    "https://www.sofascore.com/api/v1",
]
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.sofascore.com/",
    "Accept-Language": "en-US,en;q=0.9",
}


def e(value):
    return escape(str(value if value is not None else ""))


def now_msk():
    return datetime.now(MSK).isoformat()


def today_msk():
    return datetime.now(MSK).date().isoformat()


def days_before_msk(n):
    return (datetime.now(MSK).date() - timedelta(days=n)).isoformat()


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                    encoding="utf-8")


def sofa_get(path):
    for base in BASES:
        for attempt in (1, 2):
            try:
                r = requests.get(base + path, headers=HEADERS, timeout=20)
                if r.status_code == 200:
                    return r.json()
                if r.status_code == 429:
                    time.sleep(5)
                    continue
                break
            except Exception:
                time.sleep(2)
    return {}


def telegram_send(text):
    if not TOKEN or not CHAT_ID:
        print("Нет BOT_TOKEN или TELEGRAM_CHAT_ID")
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            data={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": True},
            timeout=25)
        if not r.ok:
            print("Telegram error:", r.text)
            return False
        return True
    except Exception as exc:
        print("Telegram send error:", exc)
        return False


def int_or_none(value):
    try:
        return int(value)
    except Exception:
        return None


def parse_goals(incidents):
    # Период: 1 = 1-й тайм, 2 = 2-й тайм основного времени,
    # 3 = овертайм, 5 = серия пенальти.
    raw = list(incidents or [])
    if raw:
        times = [int_or_none(x.get("time")) or 0 for x in raw]
        items = raw if times[0] <= times[-1] else list(reversed(raw))
    else:
        items = raw
    goals = []
    phase = 1
    for inc in items:
        itype = inc.get("incidentType")
        if itype == "period":
            txt = str(inc.get("text") or "").strip().upper()
            if txt == "HT":
                phase = 2
            elif "PEN" in txt:
                phase = 5
            elif txt == "FT" or "ET" in txt:
                phase = 3
            continue
        if itype != "goal":
            continue
        minute = int_or_none(inc.get("time"))
        effective = phase
        if minute is not None:
            if minute <= 45:
                effective = 1
            elif 46 <= minute <= 90 and phase == 1:
                effective = 2
            elif minute > 90 and phase == 2:
                effective = 3
            if phase >= 3:
                effective = phase
        goals.append((minute, effective))
    return goals


def regular_time_score(ev):
    # Счёт именно основного времени (без овертайма).
    out = []
    for key in ("homeScore", "awayScore"):
        obj = ev.get(key) or {}
        if isinstance(obj, (int, float)):
            out.append(int(obj))
        else:
            val = obj.get("normaltime")
            if val is None:
                val = obj.get("current")
            out.append(int_or_none(val))
    return out[0], out[1]


def cleanup_old(alerts):
    cutoff = days_before_msk(KEEP_DAYS)
    for key in list(alerts.keys()):
        if str(alerts[key].get("date") or "") < cutoff:
            del alerts[key]


def resolve(alerts):
    new_results = []
    for key, a in alerts.items():
        if not key.startswith("sofa:"):
            continue
        if a.get("missed"):
            continue
        if a.get("result") in ("WIN", "LOSE", "UNKNOWN", "CANCELLED"):
            continue
        event_id = str(a.get("event_id") or "")
        if not event_id:
            continue
        data = sofa_get(f"/event/{event_id}")
        ev = data.get("event") or {}
        if not ev:
            a["attempts"] = a.get("attempts", 0) + 1
            if a["attempts"] >= MAX_ATTEMPTS:
                a["result"] = "UNKNOWN"
                a["unknown_reason"] = "матч не найден"
                a["resolved_at"] = now_msk()
            continue
        status = ev.get("status") or {}
        stype = str(status.get("type") or "").lower()
        sdesc = str(status.get("description") or "").lower()
        if stype in ("canceled", "cancelled", "postponed") \
                or "cancel" in sdesc or "postpon" in sdesc:
            a["result"] = "CANCELLED"
            a["resolved_at"] = now_msk()
            continue
        if stype != "finished":
            continue
        inc_data = sofa_get(f"/event/{event_id}/incidents")
        incidents = inc_data.get("incidents") or []
        goals = parse_goals(incidents)
        if not incidents or any(m is None for m, p in goals):
            a["attempts"] = a.get("attempts", 0) + 1
            if a["attempts"] >= MAX_ATTEMPTS:
                a["result"] = "UNKNOWN"
                a["unknown_reason"] = "нет надёжных данных по минутам"
                a["resolved_at"] = now_msk()
            continue
        # WIN только за гол после 60-й в ОСНОВНОМ времени (период 2).
        # Овертайм (период 3) и пенальти (период 5) исключены.
        after = sorted({
            m for m, p in goals if p == 2 and 61 <= m <= 90
        })
        h_score, a_score = regular_time_score(ev)
        a["all_goal_minutes"] = sorted(
            m for m, p in goals if m is not None
        )
        a["goals_after_60"] = after
        a["final_score"] = (
            f"{h_score}-{a_score}"
            if h_score is not None and a_score is not None else "—"
        )
        a["result"] = "WIN" if after else "LOSE"
        a["resolved_at"] = now_msk()
        new_results.append(a)
        print(f"{a['match']}: {a['result']}, голы после 60: {after or 'нет'}")
    return new_results


def result_message(items):
    lines = ["📊 <b>РЕЗУЛЬТАТЫ СИГНАЛОВ</b>", ""]
    for a in items:
        if a["result"] == "WIN":
            emoji, word = "✅", "WIN — ещё гол был"
        elif a["result"] == "LOSE":
            emoji, word = "❌", "LOSE — после 60-й гола не было"
        else:
            emoji, word = "❓", "UNKNOWN — нет данных"
        trigger = ", ".join(f"{m}'" for m in a.get("trigger_minutes", []))
        after = ", ".join(
            f"{m}'" for m in a.get("goals_after_60", [])
        ) or "нет"
        lines += [
            f"{emoji} <b>{e(a['match'])}</b> ({e(a['league'])})",
            f"Гол в окне 46–60: {e(trigger)}",
            f"Итоговый счёт (осн. время): <b>{e(a.get('final_score', '—'))}</b>",
            f"Голы после 60-й (осн. время): {e(after)}",
            f"<b>{word}</b>",
            ""
        ]
    return "\n".join(lines)


def calc(rows):
    win = sum(1 for r in rows if r.get("result") == "WIN")
    lose = sum(1 for r in rows if r.get("result") == "LOSE")
    total = len(rows)
    winrate = round(win / total * 100, 1) if total else 0
    return {"total": total, "win": win, "lose": lose, "winrate": winrate}


def stats_block(alerts):
    rows = [a for a in alerts.values() if not a.get("missed")]
    decided = [a for a in rows if a.get("result") in ("WIN", "LOSE")]
    unknown = sum(1 for a in rows if a.get("result") == "UNKNOWN")
    today = [a for a in decided if a.get("date") == today_msk()]
    t = calc(today)
    al = calc(decided)
    return (
        f"📈 <b>СТАТИСТИКА СИГНАЛОВ</b>\n"
        f"(гол во 2-м тайме на 46–60 → ещё гол до конца осн. времени)\n\n"
        f"Сегодня ({today_msk()}):\n"
        f"Сигналов: {t['total']} | ➕ {t['win']} | ➖ {t['lose']} | "
        f"Winrate: {t['winrate']}%\n\n"
        f"За всё время:\n"
        f"Сигналов: {al['total']} | ➕ {al['win']} | ➖ {al['lose']} | "
        f"Winrate: {al['winrate']}%\n"
        f"❓ Неизвестно: {unknown}"
    )


def main():
    if not TOKEN:
        raise RuntimeError("Нет BOT_TOKEN")
    if not CHAT_ID:
        raise RuntimeError("Нет TELEGRAM_CHAT_ID")
    alerts = load_json(ALERT_FILE, {})
    cleanup_old(alerts)
    print(f"Сигналов в базе: {len(alerts)}")
    new_results = resolve(alerts)
    save_json(ALERT_FILE, alerts)
    if not new_results:
        print("Новых результатов нет")
        if SEND_STATUS:
            telegram_send("✅ Проверка сигналов прошла.\n\n"
                          + stats_block(alerts))
        return
    telegram_send(result_message(new_results) + "\n" + stats_block(alerts))


if __name__ == "__main__":
    main()
