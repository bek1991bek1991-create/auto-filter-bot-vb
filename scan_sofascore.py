import os
import json
import time
import requests
from datetime import datetime, timedelta, timezone
from pathlib import Path
from html import escape

TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
TARGET_DATE = os.environ.get("TARGET_DATE", "today")
RELEG_ZONE = int(os.environ.get("RELEG_ZONE", "5"))
TIMEZONE_OFFSET_HOURS = int(os.environ.get("TIMEZONE_OFFSET_HOURS", "3"))
SEND_STATUS = os.environ.get("SEND_STATUS", "false").lower() == "true"

MSK = timezone(timedelta(hours=TIMEZONE_OFFSET_HOURS))

STATE_FILE = Path("sent_sofascore.json")

BASES = [
    "https://api.sofascore.com/api/v1",
    "https://www.sofascore.com/api/v1",
    "https://api.sofascore.app/api/v1",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.sofascore.com",
    "Referer": "https://www.sofascore.com/",
}

BLOCK_WORDS = [
    "women", "woman", "womens", "female",
    "u16", "u17", "u18", "u19", "u20", "u21", "u22", "u23",
    "youth", "junior", "reserve", "u-21", "u-19",
    "женск", "женщин", "молодеж", "молодёж", "юнош", "резерв"
]


def e(value):
    return escape(str(value if value is not None else ""))


def now_msk():
    return datetime.now(MSK).isoformat()


def today_msk():
    return datetime.now(MSK).date().isoformat()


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


def get_json(path, params=None):
    for base in BASES:
        url = base + path
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=30)
            if r.status_code == 403:
                print(f"403 на {base} — пробую следующее зеркало")
                continue
            if not r.ok:
                print(f"HTTP error {r.status_code}: {url}")
                return {}
            return r.json()
        except Exception as exc:
            print(f"Ошибка запроса ({url}): {exc}")
            continue
    print("Все зеркала Sofascore вернули отказ — доступ с этого сервера закрыт")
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


def target_day():
    if TARGET_DATE == "today":
        return today_msk()
    return TARGET_DATE


def is_finished_status(status):
    status = status or {}
    typ = str(status.get("type") or "").lower().strip()
    code = str(status.get("code") or "")
    return (
        typ.startswith("finished")
        or code == "100"
    )


def is_scheduled_event(event):
    status = event.get("status") or {}
    typ = str(status.get("type") or "").lower().strip()
    code = str(status.get("code") or "")
    if is_finished_status(status):
        return False
    bad = {
        "inprogress", "live", "halftime", "break",
        "postponed", "cancelled", "suspended", "interrupted"
    }
    if typ in bad:
        return False
    return code in ("", "0") or typ in {
        "scheduled", "notstarted", ""
    }


def blocked_event(event):
    tournament = event.get("tournament") or {}
    unique = tournament.get("uniqueTournament") or {}
    category = unique.get("category") or {}
    text = " ".join(
        str(x or "") for x in [
            unique.get("name"),
            tournament.get("name"),
            category.get("name"),
            unique.get("slug"),
        ]
    ).lower()
    for word in BLOCK_WORDS:
        if word in text:
            return True
    return False


def tournament_ids(event):
    tournament = event.get("tournament") or {}
    unique = tournament.get("uniqueTournament") or {}
    tournament_id = unique.get("id") or tournament.get("id")
    season = event.get("season") or {}
    season_id = season.get("id")
    if not season_id:
        season_id = (tournament.get("season") or {}).get("id")
    return tournament_id, season_id


def collect_ranks(node, ranks):
    if isinstance(node, dict):
        team = node.get("team")
        rank = node.get("rank")
        if isinstance(team, dict) and rank is not None:
            team_id = str(team.get("id") or "")
            if team_id:
                try:
                    ranks[team_id] = int(rank)
                except Exception:
                    pass
        for value in node.values():
            collect_ranks(value, ranks)
    elif isinstance(node, list):
        for value in node:
            collect_ranks(value, ranks)


def get_standings(tournament_id, season_id, cache):
    if not tournament_id or not season_id:
        return {}, 0
    key = f"{tournament_id}:{season_id}"
    if key in cache:
        return cache[key]
    data = get_json(
        f"/unique-tournament/{tournament_id}"
        f"/season/{season_id}/standings/total"
    )
    ranks = {}
    collect_ranks(data, ranks)
    cache[key] = (ranks, len(ranks))
    # Небольшая пауза, чтобы Sofascore не ругался на частые запросы.
    time.sleep(0.05)
    return cache[key]


def in_relegation_zone(rank, total):
    if not rank or not total:
        return False
    return rank >= total - RELEG_ZONE + 1


def format_start(ts):
    if not ts:
        return "—"
    try:
        dt = datetime.fromtimestamp(int(ts), MSK)
        return (
            dt.strftime("%d.%m.%Y %H:%M")
            + f" МСК (UTC+{TIMEZONE_OFFSET_HOURS})"
        )
    except Exception:
        return str(ts)


def get_events(day):
    data = get_json(f"/sport/football/scheduled-events/{day}")
    return data.get("events", [])


def build_message(event, home_name, away_name, league, home_rank, away_rank, total):
    start = format_start(event.get("startTimestamp"))
    return (
        f"🔥 <b>ПРЕДКАНДИДАТ</b>\n"
        f"<b>{e(home_name)} — {e(away_name)}</b>\n"
        f"Лига: {e(league)}\n"
        f"Старт: {e(start)}\n\n"
        f"✅ 1. Аутсайдер играет дома: "
        f"<b>{e(home_name)}</b>\n"
        f"✅ 2. Аутсайдер в зоне вылета/рядом: "
        f"<b>#{home_rank} из {total}</b>\n"
        f"Место гостя в таблице: <b>#{away_rank}</b>\n\n"
        f"⚠️ Травмы/составы пока не проверяются.\n"
        f"✅ Женские и молодёжные лиги отсеяны.\n\n"
        f"<i>Источник: Sofascore. Это отбор кандидатов, не гарантия.</i>"
    )


def scan():
    day = target_day()
    sent = load_json(STATE_FILE, {})
    messages = []
    standings_cache = {}
    events = get_events(day)
    print(f"Sofascore: матчей на {day} — {len(events)}")
    for event in events:
        if not is_scheduled_event(event):
            continue
        if blocked_event(event):
            continue
        event_id = str(event.get("id") or "")
        if not event_id:
            continue
        home = event.get("homeTeam") or {}
        away = event.get("awayTeam") or {}
        home_id = str(home.get("id") or "")
        away_id = str(away.get("id") or "")
        home_name = (
            home.get("name")
            or home.get("shortName")
            or home.get("nameCode")
            or "?"
        )
        away_name = (
            away.get("name")
            or away.get("shortName")
            or away.get("nameCode")
            or "?"
        )
        if not home_id or not away_id:
            continue
        tournament_id, season_id = tournament_ids(event)
        ranks, total = get_standings(
            tournament_id,
            season_id,
            standings_cache
        )
        if not ranks or not total:
            continue
        home_rank = ranks.get(home_id)
        away_rank = ranks.get(away_id)
        if not home_rank or not away_rank:
            continue
        # Аутсайдер = команда ниже в таблице.
        # Нужно, чтобы аутсайдер был дома.
        if home_rank <= away_rank:
            continue
        if not in_relegation_zone(home_rank, total):
            continue
        key = f"sof:{event_id}"
        if key in sent:
            continue
        tournament = event.get("tournament") or {}
        unique = tournament.get("uniqueTournament") or {}
        league = (
            unique.get("name")
            or tournament.get("name")
            or str(tournament_id)
        )
        messages.append(
            build_message(
                event,
                home_name,
                away_name,
                league,
                home_rank,
                away_rank,
                total
            )
        )
        sent[key] = {
            "date": day,
            "event_id": event_id,
            "match": f"{home_name} - {away_name}",
            "league": league,
            "home_name": home_name,
            "away_name": away_name,
            "home_rank": home_rank,
            "away_rank": away_rank,
            "total_teams": total,
            "start_timestamp": event.get("startTimestamp"),
            "sent_at": now_msk()
        }
    save_json(STATE_FILE, sent)
    return messages


def main():
    if not TOKEN:
        raise RuntimeError("Нет BOT_TOKEN")
    if not CHAT_ID:
        raise RuntimeError("Нет TELEGRAM_CHAT_ID")
    print(f"Запуск Sofascore-сканера. Дата: {target_day()}")
    messages = scan()
    if not messages:
        print("Кандидатов нет")
        if SEND_STATUS:
            telegram_send("✅ Проверка Sofascore прошла. Кандидатов нет.")
        return
    for msg in messages:
        telegram_send(msg)


if __name__ == "__main__":
    main()
