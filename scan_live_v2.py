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

# Окно стратегии: гол во 2-м тайме с 46-й по 60-ю минуту включительно.
TRIGGER_START = 46
TRIGGER_END = 60
# Заметили гол, когда матч уже дальше этой минуты — сигнал не шлём.
LATEST_ALERT_MINUTE = 65

BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
CORE = "https://sports.core.api.espn.com/v2/sports/soccer"

# Страховочный список на случай, если ESPN не отдаст полный перечень.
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

# Женские и молодёжные лиги отсеиваются по названию лиги...
BLOCK_WORDS = [
    "women", "woman", "womens", "female",
    "feminino", "femenino", "féminin", "feminin",
    "frauen", "kvinner", "kvinnelig", "damer",
    "damallsvenskan",
    "u14", "u15", "u16", "u17", "u18", "u19", "u20",
    "u21", "u22", "u23", "u24",
    "youth", "junior", "reserve", "promesas",
]
# ...и по коду лиги.
SLUG_BLOCK_WORDS = [
    "women", "wwc", "wsl", "wleague",
    "futsal", "esoccer", "e-soccer", "beach",
]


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
    # Возвращает (данные, статус). Статус: ok / nodata / 429 / err.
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
    return any(w in s for w in SLUG_BLOCK_WORDS)


def league_blocked(name):
    name = str(name or "").lower()
    return any(w in name for w in BLOCK_WORDS)


def get_all_leagues():
    # ESPN сам отдаёт полный перечень лиг — забираем его целиком.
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


def clock_minute(item):
    # "45'+2'" -> 45, "90'+4'" -> 90: берём число ДО плюса.
    # Добавленное время 1-го тайма остаётся 1-м таймом,
    # добавленное время 2-го тайма остаётся основным временем.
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
    # Список пар (базовая минута, период).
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


def is_second_half_trigger(minute, period):
    # ТОЛЬКО основной 2-й тайм (период 2) в окне 46-60 включительно.
    # Период 1 — первый тайм (включая 45+X).
    # Периоды 3, 4 — овертайм: исключён.
    # Период 5 — серия пенальти: исключена.
    if period not in (None, 2):
        return False
    if minute is None:
        return False
    return TRIGGER_START <= minute <= TRIGGER_END


def current_match_minute(ev, summary):
    for clock_text in [
        (ev.get("status") or {}).get("displayClock"),
        ((summary.get("header") or {}).get("competitions") or [{}])[0]
        .get("status", {}).get("displayClock"),
    ]:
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
        f"Гол в окне 46–60: <b>{trigger}</b>\n\n"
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
    # БЕЗ параметра даты: ESPN отдаёт текущий список матчей,
    # включая все, что идут прямо сейчас, независимо от часовых поясов.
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

    # Этап 1: текущие списки матчей всех лиг — параллельно, вежливо.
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

    # Этап 2: собираем живые матчи + диагностике по статусам.
    live = []
    states = {}
    total_events = 0
    live_by_league = {}
    for league, data in results:
        if not data:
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
            live_by_league[league] = live_by_league.get(league, 0) + 1
            key = f"{league}:{event_id}"
            if key in alerts:
                continue
            live.append((league, lg_name or league, ev, event_id))

    print(
        f"Событий всего: {total_events} | "
        f"по статусам: {states}"
    )
    if live_by_league:
        pretty = ", ".join(
            f"{lg}: {n}" for lg, n in sorted(live_by_league.items())
        )
        print(f"Живые матчи по лигам: {pretty}")
    print(f"Живых всего: {len(live_by_league) and sum(live_by_league.values())}, "
          f"новых среди них: {len(live)}")

    # Этап 3: summaries живых матчей — параллельно, решение последовательно.
    sent = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for item, summary in pool.map(fetch_summary, live):
            league, lg_name, ev, event_id = item
            if not summary:
                continue
            goals = collect_goals(summary)
            trigger = sorted({
                m for m, p in goals
                if is_second_half_trigger(m, p)
            })
            if not trigger:
                continue
            key = f"{league}:{event_id}"
            home_name, away_name = teams_from_event(ev)
            match = f"{home_name} - {away_name}"
            cur = current_match_minute(ev, summary)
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
