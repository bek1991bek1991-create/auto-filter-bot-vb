import os
import json
import requests
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from html import escape


TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

TARGET_DATE = os.environ.get("TARGET_DATE", "today")
RELEG_ZONE = int(os.environ.get("RELEG_ZONE", "5"))

LEAGUES = [
    x.strip()
    for x in os.environ.get(
        "LEAGUES",
        "eng.2,ita.2,esp.2,ger.2,ned.2,fra.2,por.2"
    ).split(",")
    if x.strip()
]

SEND_STATUS = os.environ.get("SEND_STATUS", "false").lower() == "true"

STATE_FILE = Path("auto_sent_v1.json")
ALL_FILE = Path("all_matches_v1.json")

# Московское время
TIMEZONE_OFFSET_HOURS = int(os.environ.get("TIMEZONE_OFFSET_HOURS", "3"))
MSK = timezone(timedelta(hours=TIMEZONE_OFFSET_HOURS))
TIMEZONE_NAME = "МСК" if TIMEZONE_OFFSET_HOURS == 3 else f"UTC+{TIMEZONE_OFFSET_HOURS}"

BLOCK_WORDS = [
    "women", "woman", "womens", "female",
    "u16", "u17", "u18", "u19", "u20", "u21", "u22", "u23",
    "youth", "junior", "reserve",
    "женск", "женщин", "молодеж", "молодёж", "юнош", "резерв"
]

HEADERS = {
    "User-Agent": "Mozilla/5.0"
}


def e(value):
    return escape(str(value if value is not None else ""))


def now_msk():
    return datetime.now(MSK).isoformat()


def format_kickoff(value):
    raw = str(value or "").strip()

    if not raw:
        return "—"

    try:
        text = raw

        if text.endswith("Z"):
            text = text[:-1] + "+00:00"

        dt = datetime.fromisoformat(text)

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        local = dt.astimezone(MSK)

        return (
            local.strftime("%d.%m.%Y %H:%M")
            + f" {TIMEZONE_NAME} (UTC+{TIMEZONE_OFFSET_HOURS})"
        )

    except Exception:
        return raw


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
    try:
        r = requests.get(
            url,
            params=params,
            headers=HEADERS,
            timeout=25
        )

        if not r.ok:
            print(f"HTTP error {r.status_code}: {url}")
            return {}

        return r.json()

    except Exception as exc:
        print(f"Request error: {exc}")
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
            timeout=20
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
        return datetime.now(MSK).date().isoformat()
    return TARGET_DATE


def league_blocked(text):
    text = str(text or "").lower()

    for word in BLOCK_WORDS:
        if word in text:
            return True

    return False


def parse_standings(data):
    candidates = []

    if isinstance(data.get("standings"), dict):
        candidates.append(data["standings"])

    if isinstance(data.get("entries"), list):
        candidates.append(data)

    for child in data.get("children") or []:
        if isinstance(child.get("standings"), dict):
            candidates.append(child["standings"])

        if isinstance(child.get("entries"), list):
            candidates.append(child)

    for block in candidates:
        entries = block.get("entries")

        if not isinstance(entries, list) or not entries:
            continue

        ranks = {}

        for index, entry in enumerate(entries, start=1):
            team = entry.get("team") or {}
            team_id = str(team.get("id") or "")

            if not team_id:
                continue

            rank = index

            for stat in entry.get("stats") or []:
                if str(stat.get("name", "")).lower() == "rank":
                    value = stat.get("value")

                    if value is None:
                        value = stat.get("displayValue")

                    try:
                        rank = int(value)
                        break
                    except Exception:
                        pass

            ranks[team_id] = rank

        if ranks:
            return ranks, len(entries)

    return {}, 0


def get_standings(league_code, season, cache):
    if league_code in cache:
        return cache[league_code]

    url = (
        f"https://site.api.espn.com/apis/v2/sports/soccer/"
        f"{league_code}/standings"
    )

    data = get_json(url, {"season": season})
    ranks, total = parse_standings(data)

    cache[league_code] = (ranks, total)

    return ranks, total


def get_fixtures(league_code, day):
    ymd = day.replace("-", "")

    url = (
        f"https://site.api.espn.com/apis/site/v2/sports/soccer/"
        f"{league_code}/scoreboard"
    )

    data = get_json(url, {"dates": ymd})
    events = data.get("events", [])

    result = []

    for event in events:
        competition = (event.get("competitions") or [{}])[0]

        status = competition.get("status") or event.get("status") or {}
        status_type = status.get("type") or {}

        state = status_type.get("state")

        if state and state != "pre":
            continue

        if status_type.get("completed"):
            continue

        competitors = competition.get("competitors") or []

        home = None
        away = None

        for team in competitors:
            if team.get("homeAway") == "home":
                home = team

            if team.get("homeAway") == "away":
                away = team

        if not home or not away:
            continue

        league_obj = event.get("league") or {}
        league_name = league_obj.get("name") or league_code

        if league_blocked(f"{league_name} {league_code}"):
            continue

        home_team = home.get("team") or {}
        away_team = away.get("team") or {}

        result.append({
            "id": str(event.get("id") or ""),
            "league_code": league_code,
            "league_name": league_name,
            "kickoff": event.get("date") or competition.get("date") or "",
            "home_id": str(home_team.get("id") or ""),
            "away_id": str(away_team.get("id") or ""),
            "home_name": (
                home_team.get("displayName")
                or home_team.get("shortDisplayName")
                or "?"
            ),
            "away_name": (
                away_team.get("displayName")
                or away_team.get("shortDisplayName")
                or "?"
            ),
        })

    return result


def in_relegation_zone(rank, total):
    if not rank or not total:
        return False

    return rank >= total - RELEG_ZONE + 1


def save_all_match(
    all_matches,
    match,
    day,
    passed,
    reason,
    home_rank=None,
    away_rank=None,
    total_teams=None
):
    key = f"{match['league_code']}:{match['id']}"

    old = all_matches.get(key, {})

    record = {
        "date": day,
        "league_code": match["league_code"],
        "league_name": match["league_name"],
        "event_id": match["id"],
        "match": f"{match['home_name']} - {match['away_name']}",
        "home_name": match["home_name"],
        "away_name": match["away_name"],
        "home_id": match["home_id"],
        "away_id": match["away_id"],
        "kickoff": match["kickoff"],
        "passed_filter": bool(passed),
        "filter_reason": reason,
        "home_rank": home_rank,
        "away_rank": away_rank,
        "total_teams": total_teams,
        "first_seen_at": old.get("first_seen_at") or now_msk(),
        "last_seen_at": now_msk(),
    }

    all_matches[key] = record


def build_candidate_message(match, home_rank, total):
    kickoff_text = format_kickoff(match["kickoff"])

    return (
        f"🔥 <b>ПРЕДКАНДИДАТ</b>\n"
        f"<b>{e(match['home_name'])} — {e(match['away_name'])}</b>\n"
        f"Лига: {e(match['league_name'])}\n"
        f"Старт: {e(kickoff_text)}\n\n"

        f"✅ 1. Аутсайдер играет дома: "
        f"<b>{e(match['home_name'])}</b>\n"

        f"✅ 2. Аутсайдер в зоне вылета/рядом: "
        f"<b>#{home_rank} из {total}</b>\n"

        f"⚠️ 3. Травмы/дисквалификации фаворита: "
        f"<b>не проверяются в простой версии</b>\n"

        f"⚠️ 4. Состав на матч: "
        f"<b>не проверяется в простой версии</b>\n"

        f"✅ 5. Женские и молодёжные лиги отсеяны\n\n"

        f"<i>Это предотбор, не гарантия результата. "
        f"Ставки — риск.</i>"
    )


def scan():
    day = target_day()
    season = int(day[:4])

    sent = load_json(STATE_FILE, {})
    all_matches = load_json(ALL_FILE, {})
    messages = []
    standings_cache = {}

    for league_code in LEAGUES:
        fixtures = get_fixtures(league_code, day)

        print(f"{league_code}: матчей на {day} — {len(fixtures)}")

        for match in fixtures:
            match_id = match["id"]

            if not match_id:
                continue

            state_key = f"{league_code}:{match_id}"

            ranks, total = get_standings(
                league_code,
                season,
                standings_cache
            )

            if not ranks or not total:
                save_all_match(
                    all_matches,
                    match,
                    day,
                    False,
                    "нет таблицы лиги"
                )
                continue

            home_rank = ranks.get(match["home_id"])
            away_rank = ranks.get(match["away_id"])

            if not home_rank or not away_rank:
                save_all_match(
                    all_matches,
                    match,
                    day,
                    False,
                    "нет места команды в таблице",
                    home_rank,
                    away_rank,
                    total
                )
                continue

            underdog_is_home = home_rank > away_rank

            if not underdog_is_home:
                save_all_match(
                    all_matches,
                    match,
                    day,
                    False,
                    "аутсайдер не дома",
                    home_rank,
                    away_rank,
                    total
                )
                continue

            if not in_relegation_zone(home_rank, total):
                save_all_match(
                    all_matches,
                    match,
                    day,
                    False,
                    "аутсайдер не в зоне вылета/рядом",
                    home_rank,
                    away_rank,
                    total
                )
                continue

            save_all_match(
                all_matches,
                match,
                day,
                True,
                "прошёл фильтр: аутсайдер дома + зона вылета",
                home_rank,
                away_rank,
                total
            )

            if state_key in sent:
                continue

            messages.append(
                build_candidate_message(match, home_rank, total)
            )

            sent[state_key] = {
                "date": day,
                "match": f"{match['home_name']} - {match['away_name']}",
                "league": match["league_name"],
                "sent_at": now_msk()
            }

    save_json(STATE_FILE, sent)
    save_json(ALL_FILE, all_matches)

    return messages


def main():
    if not TOKEN:
        raise RuntimeError("Нет BOT_TOKEN")

    if not CHAT_ID:
        raise RuntimeError("Нет TELEGRAM_CHAT_ID")

    print(f"Запуск сканера. Дата: {target_day()}")

    messages = scan()

    if not messages:
        print("Кандидатов нет")

        if SEND_STATUS:
            telegram_send("✅ Проверка прошла. Кандидатов нет.")

        return

    for msg in messages:
        telegram_send(msg)


if __name__ == "__main__":
    main()
