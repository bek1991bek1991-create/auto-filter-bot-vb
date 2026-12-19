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
    for attempt in (1, 2, 3):
        try:
            r = requests.get(
                url, params=params, headers=HEADERS, timeout=20
            )
            if r.status_code == 429:
                if attempt < 3:
                    time.sleep(5)
                    continue
                return {}
            if not r.ok:
                return {}
            return r.json()
        except Exception:
            if attempt < 3:
                time.sleep(3)
                continue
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


def clock_info(item):
    clock = item.get("clock") or {}
    parts = [
        clock.get("displayValue"), clock.get("displayText"),
        item.get("clockDisplay"), item.get("displayClock"),
    ]
    text = " ".join(str(x) for x in parts if x)
    if text:
        m = re.search(r"(\d{1,3})", text)
        if m:
            return int(m.group(1)), text
    return None, text


def event_period(item):
    period = item.get("period")
    if isinstance(period, (int, float)):
        return int(period)
    period = period or {}
    return int_or_none(period.get("number"))


def effective_period(item, minute):
    period = event_period(item)
    if period is not None:
        return period
    if minute is None:
        return None
    if minute <= 45:
        return 1
    if minute <= 90:
        return 2
    if minute <= 105:
        return 3
    if minute <= 120:
        return 4
    return None


def is_goal_event(item, text):
    if any(x in text for x in (
        "disallowed", "overturned", "ruled out", "no goal",
    )):
        return False
    if bool(item.get("scoringPlay")):
        return True
    if any(x in text for x in (
        "goal kick", "saved", "missed", "off target",
        "woodwork", "blocked", "penalty saved", "penalty missed",
    )):
        return False
    if "own goal" in text:
        return True
    if "goal" in text:
        return True
    if "penalty" in text and (
        "scored" in text or "converted" in text
    ):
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
        minute, raw = clock_info(item)
        goals.append((minute, effective_period(item, minute)))
    return goals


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


def status_from_summary(summary):
    header = summary.get("header") or {}
    comps = header.get("competitions") or []
    if not comps:
        return {}
    return (comps[0].get("status") or {}).get("type") or {}


def cleanup_old(alerts):
    cutoff = days_before_msk(KEEP_DAYS)
    for key in list(alerts.keys()):
        if str(alerts[key].get("date") or "") < cutoff:
            del alerts[key]


def resolve(alerts):
    new_results = []
    for key, a in alerts.items():
        if key.startswith("sofa:"):
            continue
        if a.get("missed"):
            continue
        if a.get("result") in ("WIN", "LOSE", "UNKNOWN", "CANCELLED"):
            continue
        league = a.get("league_code") or ""
        event_id = str(a.get("event_id") or "")
        if not league or not event_id:
            continue
        summary = get_json(
            f"{BASE}/{league}/summary", {"event": event_id}
        )
        if not summary:
            a["attempts"] = a.get("attempts", 0) + 1
            if a["attempts"] >= MAX_ATTEMPTS:
                a["result"] = "UNKNOWN"
                a["unknown_reason"] = "матч не найден в ESPN"
                a["resolved_at"] = now_msk()
            continue
        typ = status_from_summary(summary)
        state = str(typ.get("state") or "").lower()
        name = str(typ.get("name") or "").lower()
        desc = str(typ.get("description") or "").lower()
        if "cancel" in name or "postpon" in name \
                or "cancel" in desc or "postpon" in desc:
            a["result"] = "CANCELLED"
            a["resolved_at"] = now_msk()
            continue
        if not (typ.get("completed") or state == "post"):
            continue  # матч ещё идёт
        goals = collect_goals(summary)
        if not goals or any(m is None for m, p in goals):
            a["attempts"] = a.get("attempts", 0) + 1
            if a["attempts"] >= MAX_ATTEMPTS:
                a["result"] = "UNKNOWN"
                a["unknown_reason"] = "нет надёжных данных по минутам"
                a["resolved_at"] = now_msk()
            continue
        # WIN только за гол после 60-й в ОСНОВНОМ времени (период 2).
        # Овертайм (периоды 3-4) и пенальти (период 5) исключены.
        after = sorted({
            m for m, p in goals if p == 2 and m >= 61
        })
        h_score, a_score = final_score_from_summary(summary)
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
