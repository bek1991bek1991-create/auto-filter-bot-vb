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
WORKERS = 8

# Окно стратегии: гол во 2-м тайме с 46-й по 60-ю минуту включительно.
TRIGGER_START = 46
TRIGGER_END = 60
# Заметили гол, когда матч уже дальше этой минуты — сигнал не шлём.
LATEST_ALERT_MINUTE = 65

BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"

# Мужские взрослые лиги и кубки (ESPN).
# Если какой-то код не существует, ESPN вернёт пусто — не поломка.
LEAGUES = [
    # Англия
    "eng.1", "eng.2", "eng.3", "eng.4", "eng.5",
    "eng.fa", "eng.league_cup",
    # Шотландия, Ирландия, Уэльс, Сев. Ирландия
    "sco.1", "sco.2", "sco.3", "sco.4", "sco.cup", "sco.league_cup",
    "irl.1", "wal.1", "nir.1",
    # Испания
    "esp.1", "esp.2", "esp.copa_del_rey", "esp.super_cup",
    # Италия
    "ita.1", "ita.2", "ita.coppa_italia", "ita.super_cup",
    # Германия
    "ger.1", "ger.2", "ger.3", "ger.dfb_pokal", "ger.super_cup",
    # Франция
    "fra.1", "fra.2", "fra.coupe_de_france",
    # Португалия, Нидерланды, Бельгия
    "por.1", "por.2", "por.taca_de_portugal",
    "ned.1", "ned.2", "ned.knvb_beker",
    "bel.1", "bel.2", "bel.cup",
    # Австрия, Швейцария
    "aut.1", "aut.2", "aut.cup",
    "sui.1", "sui.2", "sui.cup",
    # Турция, Греция, Кипр, Израиль
    "tur.1", "tur.2", "tur.cup",
    "gre.1", "gre.2", "gre.cup",
    "cyp.1", "isr.1",
    # Восточная Европа
    "rus.1", "rus.2", "rus.cup",
    "ukr.1", "ukr.cup",
    "cze.1", "cze.cup", "pol.1", "pol.2",
    "hun.1", "hun.cup", "rou.1", "bul.1",
    "svk.1", "svn.1", "srb.1", "hrv.1", "hrv.2",
    "bih.1", "mkd.1", "alb.1", "mne.1",
    # Прибалтика и СНГ
    "est.1", "lva.1", "ltu.1", "blr.1",
    "geo.1", "arm.1", "aze.1", "kaz.1",
    # Скандинавия
    "nor.1", "nor.2", "nor.cup",
    "swe.1", "swe.2", "swe.cup",
    "den.1", "den.2", "den.cup",
    "isl.1", "fin.1", "fin.2",
    # Южная Америка
    "bra.1", "bra.2", "bra.copa_do_brasil",
    "arg.1", "arg.2",
    "chi.1", "col.1", "per.1", "uru.1",
    "ecu.1", "par.1", "ven.1", "bol.1",
    # Северная и Центральная Америка
    "mex.1", "mex.2", "usa.1", "usa.usl.1", "can.1",
    "crc.1", "gua.1", "hon.1", "slv.1", "pan.1", "jam.1",
    # Азия
    "jpn.1", "jpn.2", "kor.1", "kor.2",
    "chn.1", "chn.2", "aus.1",
    "ksa.1", "ksa.2", "uae.1", "qat.1", "irn.1", "irq.1",
    "ind.1", "ind.2", "tha.1", "vie.1", "sgp.1", "mys.1",
    "idn.1", "uzb.1",
    # Африка
    "rsa.1", "egy.1", "mar.1", "tun.1", "alg.1",
    "nga.1", "gha.1", "ken.1",
    # Еврокубки и международные турниры
    "uefa.champions", "uefa.europa", "uefa.europa.conf",
    "conmebol.libertadores", "conmebol.sudamericana",
    "concacaf.champions", "afc.champions", "fifa.cwc",
]

# Женские и молодёжные лиги отсеиваются по названию.
BLOCK_WORDS = [
    "women", "woman", "womens", "female",
    "feminino", "femenino", "féminin", "feminin",
    "frauen", "kvinner", "kvinnelig", "damer",
    "damallsvenskan",
    "u15", "u16", "u17", "u18", "u19", "u20", "u21", "u22", "u23", "u24",
    "youth", "junior", "reserve", "promesas",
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


def get_json(url, params=None):
    for attempt in (1, 2):
        try:
            r = requests.get(
                url, params=params, headers=HEADERS, timeout=15
            )
            if r.status_code == 429:
                print("429, жду 3 секунды и пробую снова")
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


def league_blocked(name):
    name = str(name or "").lower()
    return any(w in name for w in BLOCK_WORDS)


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
    # добавленное время 2-го тайма остаётся 2-м таймом.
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
    # Периоды 3, 4 — овертайм: исключены.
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


def fetch_scoreboard(args):
    league, day = args
    ymd = day.replace("-", "")
    data = get_json(f"{BASE}/{league}/scoreboard", {"dates": ymd})
    return league, day, data


def fetch_summary(item):
    league, day, lg_name, ev, event_id = item
    summary = get_json(f"{BASE}/{league}/summary", {"event": event_id})
    return item, summary


def scan():
    alerts = load_json(ALERT_FILE, {})
    cleanup_old(alerts)
    days = (today_msk(), days_before_msk(1))

    # Этап 1: все лиги за сегодня и вчера — параллельно.
    tasks = [(lg, d) for lg in LEAGUES for d in days]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results = list(pool.map(fetch_scoreboard, tasks))

    # Этап 2: собираем живые матчи, которые ещё не в базе.
    live = []
    for league, day, data in results:
        if not data:
            continue
        lg_list = data.get("leagues") or []
        lg_name = lg_list[0].get("name") or "" if lg_list else ""
        if league_blocked(lg_name):
            continue
        for ev in data.get("events", []):
            typ = (ev.get("status") or {}).get("type") or {}
            if str(typ.get("state") or "").lower() != "in":
                continue
            event_id = str(ev.get("id") or "")
            if not event_id:
                continue
            key = f"{league}:{event_id}"
            if key in alerts:
                continue
            live.append((league, day, lg_name or league, ev, event_id))

    # Этап 3: summaries живых матчей — параллельно, решение последовательно.
    sent = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for item, summary in pool.map(fetch_summary, live):
            league, day, lg_name, ev, event_id = item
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
                    "date": day,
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
                "date": day,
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
