import os
import json
import re
import time
import requests
from datetime import datetime, timedelta, timezone
from pathlib import Path
from html import escape
from concurrent.futures import ThreadPoolExecutor

TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
TIMEZONE_OFFSET_HOURS = int(os.environ.get("TIMEZONE_OFFSET_HOURS", "3"))
MSK = timezone(timedelta(hours=TIMEZONE_OFFSET_HOURS))
HEADERS = {"User-Agent": "Mozilla/5.0"}

ALERT_FILE = Path("live_alerts_v2.json")
KEEP_DAYS = 7
WORKERS = 6

# СТРАТЕГИЯ:
# Сигнал = гол во 2-м тайме (ТОЛЬКО период 2) на 46-60 минуте включительно.
# Любая команда, любой тип гола: обычный, автогол, пенальти и т.д.
# 45+1, 45+2 и т.д. - это 1-й тайм, НЕ сигнал.
# Овертайм (периоды 3-4) и серия пенальти (период 5) - НЕ сигнал.
TRIGGER_START = 46
TRIGGER_END = 60
# Заметили гол, когда матч уже дальше этой минуты — сигнал не шлём.
LATEST_ALERT_MINUTE = 65

BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
CORE = "https://sports.core.api.espn.com/v2/sports/soccer"

LEAGUES_FALLBACK = [
    "eng.1", "eng.2", "eng.3", "eng.4", "eng.5", "eng.fa", "eng.league_cup",
    "esp.1", "esp.2", "esp.copa_del_rey",
    "ita.1", "ita.2", "ita.coppa_italia",
    "ger.1", "ger.2", "ger.3", "ger.dfb_pokal",
    "fra.1", "fra.2", "fra.coupe_de_france",
    "por.1", "ned.1", "bel.1", "tur.1", "gre.1", "sco.1", "sco.2",
    "rus.1", "ukr.1", "aut.1", "sui.1", "den.1", "nor.1", "swe.1",
    "bra.1", "arg.1", "mex.1", "usa.1", "jpn.1", "kor.1", "aus.1",
    "ksa.1", "chn.1", "ind.1", "tha.1", "vie.1", "rsa.1", "egy.1",
    "uefa.champions", "uefa.europa", "uefa.europa.conf",
    "conmebol.libertadores", "conmebol.sudamericana",
]

BLOCK_WORDS = [
    "women", "woman", "womens", "female", "ladies", "girls",
    "femenino", "feminino", "feminin", "féminin", "femenil",
    "frauen", "kvinner", "damer", "damallsvenskan",
    "u14", "u15", "u16", "u17", "u18", "u19", "u20",
    "u21", "u22", "u23", "u24", "u-14", "u-15", "u-16", "u-17",
    "u-18", "u-19", "u-20", "u-21", "u-22", "u-23",
    "under 14", "under 15", "under 16", "under 17", "under 18",
    "under 19", "under 20", "under 21", "under 23",
    "youth", "junior", "reserve", "promesas", "academy", "primavera",
]

SLUG_BLOCK_WORDS = [
    "women", "womens", "female", "wwc", "wsl", "nwsl", "wleague",
    "u14", "u15", "u16", "u17", "u18", "u19", "u20",
    "u21", "u22", "u23", "u24",
    "youth", "junior", "academy", "primavera", "reserve",
    "futsal", "esoccer", "e-soccer", "beach",
]

YOUTH_RE = re.compile(
    r"\b(?:u|under)[\s\-]?(?:1[4-9]|2[0-4])\b", re.I
)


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


def get_json_ex(url, params=None):
    for attempt in (1, 2, 3):
        try:
            r = requests.get(
                url, params=params, headers=HEADERS, timeout=20
            )
            if r.status_code == 429:
                if attempt < 3:
                    time.sleep(5)
                    continue
                return {}, "429"
            if not r.ok:
                return {}, "err"
            try:
                return r.json(), "ok"
            except Exception:
                return {}, "nodata"
        except Exception:
            if attempt < 3:
                time.sleep(3)
                continue
            return {}, "err"
    return {}, "err"


def get_json(url, params=None):
    data, _ = get_json_ex(url, params)
    return data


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


def slug_blocked(slug):
    s = str(slug or "").lower()
    if re.search(r"(^|\.)w(\.|$)", s):
        return True
    if YOUTH_RE.search(s):
        return True
    return any(w in s for w in SLUG_BLOCK_WORDS)


def league_blocked(name):
    text = str(name or "")
    low = text.lower()
    if YOUTH_RE.search(text):
        return True
    return any(w in low for w in BLOCK_WORDS)


def team_blocked(name):
    text = str(name or "").strip()
    low = text.lower()
    if league_blocked(text):
        return True
    if "(w)" in low or "[w]" in low:
        return True
    if low.endswith(" w") or low.endswith(" women"):
        return True
    # Команды-дубли: Alaves B, Levante II и т.п.
    if re.search(r"\s(?:b|ii|iii)$", low):
        return True
    return False


def get_all_leagues():
    slugs = set()
    page = 0
    while page < 10:
        data = get_json(
            f"{CORE}/leagues",
            {"limit": "1000", "page": str(page)}
        )
        items = data.get("items") or []
        if not items:
            break
        for item in items:
            ref = item if isinstance(item, str) else (item.get("$ref") or "")
            if "/leagues/" in ref:
                slug = ref.split("/leagues/")[1].split("?")[0]
                if slug:
                    slugs.add(slug)
        page_count = int_or_none(data.get("pageCount")) or 1
        page += 1
        if page >= page_count:
            break
    slugs = {s for s in slugs if not slug_blocked(s)}
    slugs.update(LEAGUES_FALLBACK)
    return sorted(slugs)


def event_text(item):
    typ = item.get("type") or {}
    parts = [
        typ.get("text"), typ.get("displayText"),
        typ.get("description"), typ.get("displayName"),
        typ.get("name"), item.get("text"), item.get("description"),
    ]
    return " ".join(str(x) for x in parts if x).lower()


def clock_info(item):
    # "45'+2'" -> (45, "45'+2'"): берём число ДО плюса.
    # Поэтому добавленное время 1-го тайма не становится 47-й минутой.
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
    # Если ESPN указал период - верим только ему, строго.
    # Если периода нет - выводим из минуты (45+X уже превращён в 45 выше).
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
    # Считаем ВСЕ голы: обычные, автоголы, пенальти и т.д.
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
    # Список троек (минута, период, как ESPN написал время).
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
        goals.append((minute, effective_period(item, minute), raw))
    return goals


def is_trigger_goal(minute, period):
    # ГЛАВНОЕ ПРАВИЛО: только период 2 и минута 46-60 включительно.
    if period != 2:
        return False
    if minute is None:
        return False
    return TRIGGER_START <= minute <= TRIGGER_END


def current_match_minute(ev, summary):
    candidates = [
        (ev.get("status") or {}).get("displayClock"),
        ((summary.get("header") or {}).get("competitions") or [{}])[0]
        .get("status", {}).get("displayClock"),
    ]
    for clock_text in candidates:
        if clock_text:
            m = re.search(r"(\d{1,3})", str(clock_text))
            if m:
                return int(m.group(1))
    return None


def score_from_summary(summary):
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


def teams_from_event(ev):
    comps = (ev.get("competitions") or [{}])[0].get("competitors") or []
    home_name = away_name = None
    for t in comps:
        name = (t.get("team") or {}).get("displayName") or "?"
        if t.get("homeAway") == "home":
            home_name = name
        else:
            away_name = name
    return home_name or "?", away_name or "?"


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


def fetch_scoreboard(league):
    # БЕЗ даты: ESPN отдаёт то, что идёт прямо сейчас.
    data, status = get_json_ex(f"{BASE}/{league}/scoreboard")
    return league, data, status


def fetch_summary(item):
    league, lg_name, ev, event_id = item
    summary = get_json(f"{BASE}/{league}/summary", {"event": event_id})
    return item, summary


def scan():
    alerts = load_json(ALERT_FILE, {})
    cleanup_old(alerts)

    leagues = get_all_leagues()
    print(f"Лиг в списке: {len(leagues)}")

    results = []
    stats = {"ok": 0, "nodata": 0, "429": 0, "err": 0}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for league, data, status in pool.map(fetch_scoreboard, leagues):
            stats[status] = stats.get(status, 0) + 1
            results.append((league, data))

    print(
        f"Запросов лиг: {len(leagues)} | ок: {stats['ok']} | "
        f"нет данных: {stats['nodata']} | "
        f"429 (отказ): {stats['429']} | др. ошибки: {stats['err']}"
    )

    live = []
    states = {}
    total_events = 0
    live_by_league = {}
    for league, data in results:
        if not data:
            continue
        if slug_blocked(league):
            continue
        lg_list = data.get("leagues") or []
        lg_name = lg_list[0].get("name") or "" if lg_list else ""
        if league_blocked(lg_name):
            continue
        for ev in data.get("events", []):
            total_events += 1
            typ = (ev.get("status") or {}).get("type") or {}
            state = str(typ.get("state") or "?").lower() or "?"
            states[state] = states.get(state, 0) + 1
            if state != "in":
                continue
            event_id = str(ev.get("id") or "")
            if not event_id:
                continue
            home_name, away_name = teams_from_event(ev)
            if team_blocked(home_name) or team_blocked(away_name):
                continue
            live_by_league[league] = live_by_league.get(league, 0) + 1
            key = f"{league}:{event_id}"
            if key in alerts:
                continue
            live.append((league, lg_name or league, ev, event_id))

    print(f"Событий всего: {total_events} | по статусам: {states}")
    if live_by_league:
        pretty = ", ".join(
            f"{lg}: {n}" for lg, n in sorted(live_by_league.items())
        )
        print(f"Живые матчи по лигам: {pretty}")
    print(
        f"Живых всего: {sum(live_by_league.values())}, "
        f"новых среди них: {len(live)}"
    )

    sent = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for item, summary in pool.map(fetch_summary, live):
            league, lg_name, ev, event_id = item
            home_name, away_name = teams_from_event(ev)
            match = f"{home_name} - {away_name}"
            if not summary:
                print(f"Проверка: {lg_name} | {match} | нет данных ESPN")
                continue
            goals = collect_goals(summary)
            trigger = sorted({
                m for m, p, raw in goals
                if is_trigger_goal(m, p)
            })
            cur = current_match_minute(ev, summary)
            goals_text = ", ".join(
                f"{m}'(период {p})" if m is not None else f"?(период {p})"
                for m, p, raw in goals
            ) or "голов нет"
            print(
                f"Проверка: {lg_name} | {match} | "
                f"текущая: {cur if cur is not None else '?'}' | "
                f"голы: {goals_text} | триггер 46-60/2-й тайм: "
                f"{trigger or 'нет'}"
            )
            if not trigger:
                continue
            key = f"{league}:{event_id}"
            if cur is not None and cur > LATEST_ALERT_MINUTE:
                alerts[key] = {
                    "date": today_msk(),
                    "league_code": league,
                    "league": lg_name,
                    "event_id": event_id,
                    "match": match,
                    "trigger_minutes": trigger,
                    "missed": True,
                    "missed_reason": "обнаружено слишком поздно",
                    "seen_at": now_msk(),
                }
                continue
            h_score, a_score = score_from_summary(summary)
            record = {
                "date": today_msk(),
                "league_code": league,
                "league": lg_name,
                "event_id": event_id,
                "match": match,
                "home_name": home_name,
                "away_name": away_name,
                "trigger_minutes": trigger,
                "score_at_alert": (
                    f"{h_score}-{a_score}"
                    if h_score is not None and a_score is not None
                    else "—"
                ),
                "current_minute": cur,
                "alerted_at": now_msk(),
            }
            if telegram_send(build_signal(record)):
                alerts[key] = record
                sent += 1

    save_json(ALERT_FILE, alerts)
    return sent


def main():
    if not TOKEN:
        raise RuntimeError("Нет BOT_TOKEN")
    if not CHAT_ID:
        raise RuntimeError("Нет TELEGRAM_CHAT_ID")
    print("Сканер живых матчей V2 запущен")
    sent = scan()
    print(f"Новых сигналов отправлено: {sent}")


if __name__ == "__main__":
    main()
