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
TIMEZONE_OFFSET_HOURS = int(os.environ.get("TIMEZONE_OFFSET_HOURS", "3"))
MSK = timezone(timedelta(hours=TIMEZONE_OFFSET_HOURS))

ALERT_FILE = Path("live_alerts_v2.json")
KEEP_DAYS = 7

# СТРАТЕГИЯ:
# Сигнал = гол во 2-м тайме (ТОЛЬКО период 2) на 46-60 минуте включительно.
# Любая команда, любой тип гола: обычный, автогол, пенальти и т.д.
# 45+1, 45+2 и т.д. - это 1-й тайм, НЕ сигнал.
# Овертайм и серия пенальти - НЕ сигнал.
TRIGGER_START = 46
TRIGGER_END = 60
LATEST_ALERT_MINUTE = 65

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

BLOCK_WORDS = [
    "women", "woman", "womens", "female", "ladies", "girls",
    "femenino", "feminino", "femenina", "frauen", "damen",
    "damallsvenskan", "youth", "junior", "academy", "primavera",
    "reserve", "promesas", "futsal", "beach", "esoccer", "e-soccer",
]
YOUTH_RE = re.compile(r"\bU\s?-?(1[4-9]|2[0-4])\b", re.I)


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
                print(f"Sofascore ответ {r.status_code}: {path}")
                if r.status_code == 429:
                    time.sleep(5)
                    continue
                break
            except Exception as exc:
                print("Sofascore ошибка:", exc)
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


def text_blocked(text):
    txt = str(text or "")
    if YOUTH_RE.search(txt):
        return True
    low = txt.lower()
    return any(w in low for w in BLOCK_WORDS)


def team_blocked(name):
    txt = str(name or "").strip()
    if text_blocked(txt):
        return True
    low = txt.lower()
    if "(w)" in low or "[w]" in low:
        return True
    if low.endswith(" w") or low.endswith(" women"):
        return True
    if re.search(r"\s(B|II|III)$", txt):
        return True
    return False


def parse_goals(incidents):
    # Список пар (минута, период). Период: 1 = 1-й тайм,
    # 2 = 2-й тайм основного времени, 3 = овертайм, 5 = пенальти.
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


def current_minute(ev):
    t = ev.get("time") or {}
    cpst = t.get("currentPeriodStartTimestamp")
    if cpst:
        initial = int((t.get("initial") or 0) // 60)
        elapsed = int(
            (datetime.now(timezone.utc).timestamp() - cpst) // 60
        )
        if elapsed >= 0:
            return initial + elapsed + 1
    return None


def is_second_half(ev, cur):
    status = ev.get("status") or {}
    desc = str(status.get("description") or "").lower()
    if "halftime" in desc or "half time" in desc or "extra" in desc:
        return False
    if "2nd" in desc or "second" in desc:
        return True
    if int_or_none(status.get("code")) == 7:
        return True
    return cur is not None and 46 <= cur <= 90


def score_current(ev, key):
    obj = ev.get(key) or {}
    if isinstance(obj, (int, float)):
        return int(obj)
    return int_or_none(obj.get("current"))


def build_signal(a):
    trigger = ", ".join(f"{m}'" for m in a["trigger_minutes"])
    return (
        f"🔥 <b>СИГНАЛ: ГОЛ ВО 2-М ТАЙМЕ (46–60)</b>\n\n"
        f"⚽ <b>{e(a['match'])}</b>\n"
        f"Лига: {e(a['league'])}\n"
        f"Счёт сейчас: {e(a['score_at_alert'])}\n"
        f"Гол во 2-м тайме: <b>{trigger}</b>\n\n"
        f"✅ Условие выполнено.\n"
        f"Ставка: <b>ещё один гол до конца основного времени</b>\n\n"
        f"⚠️ Это сигнал, а не гарантия. Ставки — риск."
    )


def cleanup_old(alerts):
    cutoff = days_before_msk(KEEP_DAYS)
    for key in list(alerts.keys()):
        if str(alerts[key].get("date") or "") < cutoff:
            del alerts[key]


def scan():
    alerts = load_json(ALERT_FILE, {})
    cleanup_old(alerts)

    data = sofa_get("/sport/football/events/live")
    events = data.get("events") or []
    print(f"Sofascore живых матчей всего: {len(events)}")

    candidates = []
    kept = 0
    for ev in events:
        status = ev.get("status") or {}
        if str(status.get("type") or "").lower() != "inprogress":
            continue
        tournament = ev.get("tournament") or {}
        unique = tournament.get("uniqueTournament") or {}
        lg_name = unique.get("name") or tournament.get("name") or ""
        category = tournament.get("category") or {}
        country = category.get("name") or ""
        home = (ev.get("homeTeam") or {}).get("name") or "?"
        away = (ev.get("awayTeam") or {}).get("name") or "?"
        if text_blocked(lg_name) or team_blocked(home) \
                or team_blocked(away):
            continue
        kept += 1
        cur = current_minute(ev)
        if not is_second_half(ev, cur):
            continue
        if cur is not None and not (40 <= cur <= 70):
            continue
        event_id = str(ev.get("id") or "")
        if not event_id or f"sofa:{event_id}" in alerts:
            continue
        league = f"{lg_name} ({country})" if country else lg_name
        candidates.append((ev, event_id, league, home, away, cur))

    print(f"После фильтра (взрослые мужские): {kept}")
    print(f"Во 2-м тайме, на проверку голов: {len(candidates)}")

    sent = 0
    for ev, event_id, league, home, away, cur in candidates:
        match = f"{home} - {away}"
        inc_data = sofa_get(f"/event/{event_id}/incidents")
        goals = parse_goals(inc_data.get("incidents") or [])
        trigger = sorted({
            m for m, p in goals
            if p == 2 and m is not None
            and TRIGGER_START <= m <= TRIGGER_END
        })
        goals_text = ", ".join(
            f"{m}'(период {p})" if m is not None else f"?(период {p})"
            for m, p in goals
        ) or "голов нет"
        print(
            f"Проверка: {league} | {match} | "
            f"текущая: {cur if cur is not None else '?'}' | "
            f"голы: {goals_text} | триггер 46-60/2-й тайм: "
            f"{trigger or 'нет'}"
        )
        if not trigger:
            continue
        key = f"sofa:{event_id}"
        start_ts = ev.get("startTimestamp")
        day = (datetime.fromtimestamp(start_ts, MSK).date().isoformat()
               if start_ts else today_msk())
        if cur is not None and cur > LATEST_ALERT_MINUTE:
            alerts[key] = {
                "date": day, "league": league, "event_id": event_id,
                "match": match, "trigger_minutes": trigger,
                "missed": True,
                "missed_reason": "обнаружено слишком поздно",
                "seen_at": now_msk(),
            }
            continue
        h = score_current(ev, "homeScore")
        a = score_current(ev, "awayScore")
        record = {
            "date": day, "league": league, "event_id": event_id,
            "match": match, "home_name": home, "away_name": away,
            "trigger_minutes": trigger,
            "score_at_alert": (
                f"{h}-{a}" if h is not None and a is not None else "—"
            ),
            "current_minute": cur,
            "alerted_at": now_msk(),
        }
        if telegram_send(build_signal(record)):
            alerts[key] = record
            sent += 1
        time.sleep(0.3)

    save_json(ALERT_FILE, alerts)
    return sent


def main():
    if not TOKEN:
        raise RuntimeError("Нет BOT_TOKEN")
    if not CHAT_ID:
        raise RuntimeError("Нет TELEGRAM_CHAT_ID")
    print("Сканер живых матчей (Sofascore) запущен")
    print(f"Новых сигналов отправлено: {scan()}")


if __name__ == "__main__":
    main()
