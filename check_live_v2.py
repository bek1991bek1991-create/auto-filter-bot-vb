import os
import json
import re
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
HEADERS = {"User-Agent": "Mozilla/5.0"}

ALERT_FILE = Path("live_alerts_v2.json")
MAX_ATTEMPTS = 3
KEEP_DAYS = 7

BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"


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
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def get_json(url, params=None):
    for attempt in (1, 2):
        try:
            r = requests.get(
                url, params=params, headers=HEADERS, timeout=15
            )
            if r.status_code == 429:
                time.sleep(3)
                continue
            if not r.ok:
                return {}
            return r.json()
        except Exception:
            return {}
    return {}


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


def int_or_none(value):
    try:
        return int(value)
    except Exception:
        return None


def event_text(item):
    typ = item.get("type") or {}
    parts = [
        typ.get("text"), typ.get("displayText"),
        typ.get("description"), typ.get("displayName"),
        typ.get("name"), item.get("text"), item.get("description"),
    ]
    return " ".join(str(x) for x in parts if x).lower()


def clock_minute(item):
    # "90'+4'" -> 90: число до плюса, добавленное время 2-го тайма
    # остаётся основным временем.
    clock = item.get("clock") or {}
    text = " ".join(
        str(x) for x in [
            clock.get("displayValue"), clock.get("displayText"),
        ] if x
    )
    if text:
        m = re.search(r"(\d{1,3})", text)
        if m:
            return int(m.group(1))
    return None


def event_period(item):
    period = item.get("period") or {}
    return int_or_none(period.get("number"))


def is_goal_event(item, text):
    if "disallowed" in text or "overturned" in text:
        return False
    if bool(item.get("scoringPlay")):
        return True
    if "goal kick" in text or "saved" in text:
        return False
    if "goal" in text:
        return True
    if "penalty" in text and ("scored" in text or "converted" in text):
        return True
    return False


def collect_goals(summary):
    items = []
    for key in ("keyEvents", "plays"):
        value = summary.get(key) or []
        if isinstance(value, list) and value:
            items = value
            break
    if not items:
        header = summary.get("header") or {}
        for comp in header.get("competitions") or []:
            details = comp.get("details") or []
            if details:
                items = details
                break
    goals = []
    for item in items:
        text = event_text(item)
        if not is_goal_event(item, text):
            continue
        goals.append((clock_minute(item), event_period(item)))
    return goals


def is_goal_after_60(minute, period):
    # Гол после 60-й в ОСНОВНОМ времени матча:
    # только период 2 (включая его добавленное время 90+X).
    # Период 1 — первый тайм: нет.
    # Периоды 3, 4 — овертайм: ИСКЛЮЧЕНЫ.
    # Период 5 — серия пенальти: ИСКЛЮЧЕНА.
    if period not in (None, 2):
        return False
    if minute is None:
        return False
    return minute >= 61


def find_event(events, event_id):
    for event in events:
        if str(event.get("id")) == str(event_id):
            return event
    return None


def final_score_from_summary(summary):
    header = summary.get("header") or {}
    for comp in header.get("competitions") or []:
        h_score = a_score = None
        for team in comp.get("competitors") or []:
            val = int_or_none(team.get("score"))
            if team.get("homeAway") == "home":
                h_score = val
            elif team.get("homeAway") == "away":
                a_score = val
        if h_score is not None and a_score is not None:
            return h_score, a_score
    return None, None


def cleanup_old(alerts):
    cutoff = days_before_msk(KEEP_DAYS)
    for key in list(alerts.keys()):
        if str(alerts[key].get("date") or "") < cutoff:
            del alerts[key]


def resolve(alerts):
    new_results = []
    for key, a in alerts.items():
        if a.get("missed"):
            continue
        if a.get("result") in ("WIN", "LOSE", "UNKNOWN", "CANCELLED"):
            continue
        league = a.get("league_code") or ""
        day = a.get("date") or ""
        event_id = str(a.get("event_id") or "")
        if not league or not day or not event_id:
            continue
        ymd = day.replace("-", "")
        data = get_json(f"{BASE}/{league}/scoreboard", {"dates": ymd})
        ev = find_event(data.get("events", []), event_id)
        if ev is None:
            a["attempts"] = a.get("attempts", 0) + 1
            if a["attempts"] >= MAX_ATTEMPTS:
                a["result"] = "UNKNOWN"
                a["unknown_reason"] = "матч не найден в ESPN"
                a["resolved_at"] = now_msk()
            continue
        typ = (ev.get("status") or {}).get("type") or {}
        state = str(typ.get("state") or "").lower()
        name = str(typ.get("name") or "").lower()
        if "cancel" in name or "postpon" in name:
            a["result"] = "CANCELLED"
            a["resolved_at"] = now_msk()
            continue
        if state in ("pre", "in"):
            continue
        if not (typ.get("completed") or state == "post"):
            a["result"] = "CANCELLED"
            a["resolved_at"] = now_msk()
            continue
        summary = get_json(f"{BASE}/{league}/summary", {"event": event_id})
        goals = collect_goals(summary) if summary else []
        if not goals or any(m is None for m, p in goals):
            a["attempts"] = a.get("attempts", 0) + 1
            if a["attempts"] >= MAX_ATTEMPTS:
                a["result"] = "UNKNOWN"
                a["unknown_reason"] = "нет надёжных данных по минутам"
                a["resolved_at"] = now_msk()
            continue
        after = sorted({
            m for m, p in goals if is_goal_after_60(m, p)
        })
        h_score, a_score = final_score_from_summary(summary)
        if h_score is None or a_score is None:
            comps = (
                (ev.get("competitions") or [{}])[0].get("competitors") or []
            )
            for t in comps:
                val = int_or_none(t.get("score"))
                if t.get("homeAway") == "home":
                    h_score = val
                elif t.get("homeAway") == "away":
                    a_score = val
        a["all_goal_minutes"] = sorted(
            m for m, p in goals if m is not None
        )
        a["goals_after_60"] = after
        a["final_score"] = (
            f"{h_score}-{a_score}"
            if h_score is not None and a_score is not None
            else "—"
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
            f"Итоговый счёт: <b>{e(a.get('final_score', '—'))}</b>",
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
            telegram_send(
                "✅ Проверка сигналов прошла.\n\n" + stats_block(alerts)
            )
        return
    telegram_send(result_message(new_results) + "\n" + stats_block(alerts))


if __name__ == "__main__":
    main()
