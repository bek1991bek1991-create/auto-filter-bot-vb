import os
import json
import re
import requests
from datetime import datetime, timedelta, timezone
from pathlib import Path
from html import escape

TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
SEND_STATUS = os.environ.get("SEND_STATUS", "false").lower() == "true"
ALL_FILE = Path("all_matches_v1.json")
RESULT_FILE = Path("results_all_v1.json")
TIMEZONE_OFFSET_HOURS = int(os.environ.get("TIMEZONE_OFFSET_HOURS", "3"))
MSK = timezone(timedelta(hours=TIMEZONE_OFFSET_HOURS))
HEADERS = {
    "User-Agent": "Mozilla/5.0"
}
MAX_RESULTS_PER_MESSAGE = 8

# Версия логики подсчёта 1-го тайма.
# Все записи без этой метки пересчитываются заново.
HT_VERSION = "v3-scoringplay"


def e(value):
    return escape(str(value if value is not None else ""))


def now_msk():
    return datetime.now(MSK).isoformat()


def today_msk():
    return datetime.now(MSK).date().isoformat()


def yesterday_msk():
    return (datetime.now(MSK).date() - timedelta(days=1)).isoformat()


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
            timeout=30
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


def is_finished(status_obj):
    status_type = status_obj.get("type") or {}
    name = str(status_type.get("name") or "").lower()
    state = str(status_type.get("state") or "").lower()
    return (
        bool(status_type.get("completed"))
        or state == "post"
        or name in ("status_full_time", "status_final")
    )


def get_scoreboard(league_code, day, cache):
    cache_key = f"scoreboard|{league_code}|{day}"
    if cache_key in cache:
        return cache[cache_key]
    ymd = str(day).replace("-", "")
    url = (
        "https://site.api.espn.com/apis/site/v2/sports/soccer/"
        f"{league_code}/scoreboard"
    )
    data = get_json(url, {"dates": ymd})
    events = data.get("events", [])
    cache[cache_key] = events
    return events


def get_summary(league_code, event_id, cache):
    cache_key = f"summary|{league_code}|{event_id}"
    if cache_key in cache:
        return cache[cache_key]
    url = (
        "https://site.api.espn.com/apis/site/v2/sports/soccer/"
        f"{league_code}/summary"
    )
    data = get_json(url, {"event": str(event_id)})
    cache[cache_key] = data
    return data


def find_event(events, event_id):
    for event in events:
        if str(event.get("id")) == str(event_id):
            return event
    return None


def get_team(competitors, side):
    for team in competitors:
        if team.get("homeAway") == side:
            return team
    return None


def first_period_score_from_team(team, final_score=None):
    lines = team.get("linescores") or []
    if not lines:
        return None
    value = None
    for line in lines:
        period = str(line.get("period") or "").strip().lower()
        if period in ("1", "1st", "first", "1 half", "1st half"):
            value = int_or_none(line.get("value"))
            if value is None:
                value = int_or_none(line.get("displayValue"))
            if value is not None:
                break
    if value is None and len(lines) >= 2:
        # Первая запись — это всегда 1-й период
        # (и при накопительном, и при раздельном формате).
        # Одна-единственная запись — это итоговый счёт,
        # ей доверять как счёту 1-го тайма нельзя.
        first = lines[0] or {}
        value = int_or_none(first.get("value"))
        if value is None:
            value = int_or_none(first.get("displayValue"))
    if value is None:
        return None
    if final_score is not None and value > final_score:
        return None
    return value


def first_half_from_scoreboard(home, away, home_final, away_final):
    home_ht = first_period_score_from_team(home, home_final)
    away_ht = first_period_score_from_team(away, away_final)
    if home_ht is None or away_ht is None:
        return None, None
    return home_ht, away_ht


def first_half_from_summary_header(
    summary, home_id, away_id, home_final, away_final
):
    header = summary.get("header") or {}
    home_id = str(home_id or "")
    away_id = str(away_id or "")
    finals = {home_id: home_final, away_id: away_final}
    for competition in header.get("competitions") or []:
        values = {}
        for team in competition.get("competitors") or []:
            team_id = str(
                (team.get("team") or {}).get("id")
                or team.get("id")
                or ""
            )
            value = first_period_score_from_team(team, finals.get(team_id))
            if team_id and value is not None:
                values[team_id] = value
        if home_id in values and away_id in values:
            return values[home_id], values[away_id]
    return None, None


def event_text(item):
    typ = item.get("type") or {}
    parts = [
        typ.get("text"),
        typ.get("displayText"),
        typ.get("description"),
        typ.get("displayName"),
        typ.get("name"),
        item.get("text"),
        item.get("description"),
    ]
    return " ".join(
        str(x) for x in parts if x
    ).lower()


def clock_minute(item):
    # Достаём минуту с часов матча: "34'", "45'+2'", "90'+4'" и т.п.
    clock = item.get("clock") or {}
    text = " ".join(
        str(x) for x in [
            clock.get("displayValue"),
            clock.get("displayText"),
        ] if x
    )
    if text:
        m = re.search(r"(\d{1,3})", text)
        if m:
            return int(m.group(1))
    raw = clock.get("value")
    if isinstance(raw, (int, float)):
        return int(raw) // 60
    return None


def event_period(item):
    # Для футбола минута на часах — самый надёжный признак тайма.
    # Гол на 45-й минуте и добавленное время 1-го тайма ("45'+2'")
    # всё ещё первый тайм.
    minute = clock_minute(item)
    if minute is not None:
        if minute <= 45:
            return 1
        if minute <= 90:
            return 2
        return 3
    period = item.get("period") or {}
    number = int_or_none(period.get("number"))
    if number in (1, 2):
        return number
    text = " ".join(
        str(x) for x in [
            period.get("displayValue"),
            period.get("text"),
        ] if x
    ).lower()
    if (
        "1st" in text
        or "first" in text
        or "перв" in text
    ):
        return 1
    return number


def event_team_id(item):
    team = item.get("team") or {}
    team_id = team.get("id") or item.get("teamId")
    if not team_id:
        athlete = item.get("athlete") or {}
        athlete_team = athlete.get("team") or {}
        team_id = athlete_team.get("id")
    if not team_id:
        participant = item.get("participant") or {}
        participant_team = participant.get("team") or {}
        team_id = participant_team.get("id")
    return str(team_id or "")


def is_goal_event(item, text):
    # Отменённые/не засчитанные голы — не голы.
    if "disallowed" in text or "overturned" in text:
        return False
    # scoringPlay — пометка ESPN «это событие — забитый гол».
    # Покрывает голы с игры, пенальти и автоголы.
    if bool(item.get("scoringPlay")):
        return True
    # Это НЕ голы, хотя в тексте есть похожие слова.
    if "goal kick" in text or "saved" in text:
        return False
    if "goal" in text:
        return True
    if "penalty" in text and (
        "scored" in text or "converted" in text
    ):
        return True
    return False


def count_goals_first_half(items, home_id, away_id):
    home = 0
    away = 0
    found_goal_event = False
    unknown_goal_event = False
    home_id = str(home_id or "")
    away_id = str(away_id or "")
    for item in items:
        text = event_text(item)
        if not is_goal_event(item, text):
            continue
        found_goal_event = True
        period = event_period(item)
        if period is None:
            unknown_goal_event = True
            continue
        if period != 1:
            continue
        team_id = event_team_id(item)
        if team_id == home_id:
            home += 1
        elif team_id == away_id:
            away += 1
        else:
            unknown_goal_event = True
    if not found_goal_event:
        return None, None
    if unknown_goal_event:
        return None, None
    return home, away


def first_half_from_details(competition, home_id, away_id):
    details = competition.get("details") or []
    return count_goals_first_half(details, home_id, away_id)


def first_half_from_summary_events(summary, home_id, away_id):
    # Источники проверяем по очереди, а не всё вместе,
    # чтобы один и тот же гол не посчитался дважды.
    for key in ("keyEvents", "details", "plays"):
        value = summary.get(key) or []
        if isinstance(value, list) and value:
            home_ht, away_ht = count_goals_first_half(
                value, home_id, away_id
            )
            if home_ht is not None:
                return home_ht, away_ht
    header = summary.get("header") or {}
    for comp in header.get("competitions") or []:
        details = comp.get("details") or []
        if details:
            home_ht, away_ht = count_goals_first_half(
                details, home_id, away_id
            )
            if home_ht is not None:
                return home_ht, away_ht
    return None, None


def scored_by_label(home_name, away_name, home_ht, away_ht):
    if home_ht is None or away_ht is None:
        return "нет надёжных данных ESPN по 1-му тайму"
    if home_ht > 0 and away_ht > 0:
        return "обе команды"
    if home_ht > 0:
        return f"хозяева: {home_name}"
    if away_ht > 0:
        return f"гости: {away_name}"
    return "никто, был 0:0"


def result_emoji(result):
    if result == "WIN":
        return "✅"
    if result == "LOSE":
        return "❌"
    return "❓"


def calc_stats(rows):
    decided = [
        r for r in rows
        if r.get("result_1h") in ("WIN", "LOSE")
    ]
    plus = sum(
        1 for r in decided
        if r.get("result_1h") == "WIN"
    )
    minus = sum(
        1 for r in decided
        if r.get("result_1h") == "LOSE"
    )
    unknown = sum(
        1 for r in rows
        if r.get("result_1h") == "UNKNOWN"
    )
    winrate = 0
    if decided:
        winrate = round(plus / len(decided) * 100, 1)
    passed = [
        r for r in rows
        if r.get("passed_filter")
    ]
    passed_decided = [
        r for r in passed
        if r.get("result_1h") in ("WIN", "LOSE")
    ]
    passed_plus = sum(
        1 for r in passed_decided
        if r.get("result_1h") == "WIN"
    )
    passed_minus = sum(
        1 for r in passed_decided
        if r.get("result_1h") == "LOSE"
    )
    passed_winrate = 0
    if passed_decided:
        passed_winrate = round(
            passed_plus / len(passed_decided) * 100,
            1
        )
    total_goals = []
    for r in rows:
        h = r.get("final_home_goals")
        a = r.get("final_away_goals")
        if h is not None and a is not None:
            total_goals.append(h + a)
    avg_total = 0
    if total_goals:
        avg_total = round(sum(total_goals) / len(total_goals), 2)
    return {
        "total": len(rows),
        "decided": len(decided),
        "plus": plus,
        "minus": minus,
        "unknown": unknown,
        "winrate": winrate,
        "passed": len(passed),
        "passed_plus": passed_plus,
        "passed_minus": passed_minus,
        "passed_winrate": passed_winrate,
        "avg_total": avg_total,
    }


def render_stats(st):
    return (
        f"Всего проверено матчей: {st['total']}\n"
        f"Завершено и определено: {st['decided']}\n"
        f"Прошло фильтр / кандидатов: {st['passed']}\n\n"
        f"Гол в 1-м тайме любой команды:\n"
        f"➕ Плюс: {st['plus']}\n"
        f"➖ Минус: {st['minus']}\n"
        f"❓ Неизвестно: {st['unknown']}\n"
        f"Winrate: {st['winrate']}%\n\n"
        f"Среди матчей, прошедших фильтр:\n"
        f"➕ Плюс: {st['passed_plus']}\n"
        f"➖ Минус: {st['passed_minus']}\n"
        f"Winrate: {st['passed_winrate']}%\n"
        f"Средний тотал за матч: {st['avg_total']}"
    )


def stats_block(results):
    all_rows = list(results.values())
    today = today_msk()
    yesterday = yesterday_msk()
    today_rows = [
        r for r in all_rows
        if r.get("date") == today
    ]
    yesterday_rows = [
        r for r in all_rows
        if r.get("date") == yesterday
    ]
    yesterday_stats = calc_stats(yesterday_rows)
    today_stats = calc_stats(today_rows)
    total_stats = calc_stats(all_rows)
    return (
        f"🌙 <b>СТАТИСТИКА ПО МАТЧАМ ВЧЕРА ({yesterday})</b>\n"
        f"{render_stats(yesterday_stats)}\n\n"
        f"━━━━━━━━━━━━━━━━━━\n\n"
        f"📊 <b>СТАТИСТИКА ПО МАТЧАМ СЕГОДНЯ ({today})</b>\n"
        f"{render_stats(today_stats)}\n\n"
        f"━━━━━━━━━━━━━━━━━━\n\n"
        f"📈 <b>СТАТИСТИКА ЗА ВСЁ ВРЕМЯ</b>\n"
        f"{render_stats(total_stats)}"
    )


def build_result_lines(items):
    lines = [
        "📊 <b>НОВЫЕ ЗАФИКСИРОВАННЫЕ РЕЗУЛЬТАТЫ</b>",
        ""
    ]
    for item in items:
        emoji = result_emoji(item["result_1h"])
        lines += [
            f"{emoji} <b>{e(item['match'])}</b>",
            f"Лига: {e(item['league'])}",
            f"Итоговый счёт: "
            f"<b>{e(item['home_name'])} {e(item['final_score'])} "
            f"{e(item['away_name'])}</b>",
            f"Счёт 1-го тайма: <b>{e(item['ht_score'])}</b>",
            f"Источник 1-го тайма: {e(item.get('ht_source', '—'))}",
            f"Кто забил в 1-м тайме: {e(item['scored_by'])}",
            f"Гол в 1-м тайме любой команды: "
            f"<b>{item['result_1h']}</b>",
            f"Прошёл фильтр: "
            f"<b>{'да' if item['passed_filter'] else 'нет'}</b>",
            f"Голов в матче всего: <b>{item['final_total_goals']}</b>",
            ""
        ]
    return lines


def send_new_results(new_results, results):
    total = len(new_results)
    for start in range(0, total, MAX_RESULTS_PER_MESSAGE):
        chunk = new_results[
            start:start + MAX_RESULTS_PER_MESSAGE
        ]
        lines = build_result_lines(chunk)
        is_last = (
            start + MAX_RESULTS_PER_MESSAGE >= total
        )
        if is_last:
            lines.append(stats_block(results))
        telegram_send("\n".join(lines))


def main():
    if not TOKEN:
        raise RuntimeError("Нет BOT_TOKEN")
    if not CHAT_ID:
        raise RuntimeError("Нет TELEGRAM_CHAT_ID")
    all_matches = load_json(ALL_FILE, {})
    results = load_json(RESULT_FILE, {})
    new_results = []
    cache = {}
    print(
        f"Проверяем результаты. "
        f"Матчей в базе: {len(all_matches)}"
    )
    for key, match in all_matches.items():
        if not key or ":" not in key:
            continue
        existing = results.get(key)
        # Пропускаем только матчи, посчитанные текущей версией логики.
        # Старые (без метки ht_version) пересчитываются заново.
        if (
            existing
            and existing.get("result_1h") in ("WIN", "LOSE")
            and existing.get("ht_version") == HT_VERSION
        ):
            continue
        league_code, event_id = key.split(":", 1)
        day = match.get("date")
        if not day:
            continue
        events = get_scoreboard(
            league_code,
            day,
            cache
        )
        event = find_event(events, event_id)
        if not event:
            continue
        competition = (event.get("competitions") or [{}])[0]
        status = competition.get("status") or event.get("status") or {}
        if not is_finished(status):
            continue
        competitors = competition.get("competitors") or []
        home = get_team(competitors, "home")
        away = get_team(competitors, "away")
        if not home or not away:
            continue
        home_team = home.get("team") or {}
        away_team = away.get("team") or {}
        home_id = home_team.get("id")
        away_id = away_team.get("id")
        home_name = (
            home_team.get("displayName")
            or home_team.get("shortDisplayName")
            or "Дома"
        )
        away_name = (
            away_team.get("displayName")
            or away_team.get("shortDisplayName")
            or "В гостях"
        )
        home_score = int_or_none(home.get("score"))
        away_score = int_or_none(away.get("score"))
        if home_score is None or away_score is None:
            continue
        summary = get_summary(
            league_code,
            event_id,
            cache
        )
        home_ht = None
        away_ht = None
        ht_source = "нет данных ESPN по 1-му тайму"

        # 1. Счёт по таймам из summary (шапка)
        home_ht, away_ht = first_half_from_summary_header(
            summary,
            home_id,
            away_id,
            home_score,
            away_score
        )
        if home_ht is not None and away_ht is not None:
            ht_source = "ESPN summary: счёт 1-го тайма"

        # 2. Scoreboard linescores
        if home_ht is None or away_ht is None:
            home_ht, away_ht = first_half_from_scoreboard(
                home,
                away,
                home_score,
                away_score
            )
            if home_ht is not None and away_ht is not None:
                ht_source = "ESPN scoreboard: linescores"

        # 3. События матча в scoreboard
        if home_ht is None or away_ht is None:
            home_ht, away_ht = first_half_from_details(
                competition,
                home_id,
                away_id
            )
            if home_ht is not None and away_ht is not None:
                ht_source = "ESPN scoreboard: события"

        # 4. События матча в summary
        if home_ht is None or away_ht is None:
            home_ht, away_ht = first_half_from_summary_events(
                summary,
                home_id,
                away_id
            )
            if home_ht is not None and away_ht is not None:
                ht_source = "ESPN summary: события"

        # Контроль правдоподобности: голов в 1-м тайме
        # не может быть больше, чем голов в матче.
        if home_ht is not None and away_ht is not None:
            if (
                home_ht > home_score
                or away_ht > away_score
                or (home_ht + away_ht) > (home_score + away_score)
            ):
                print(
                    f"Отброшены неправдоподобные данные 1Т: "
                    f"{home_ht}-{away_ht} при итоге "
                    f"{home_score}-{away_score}"
                )
                home_ht = None
                away_ht = None

        if home_ht is None or away_ht is None:
            result_1h = "UNKNOWN"
            ht_score_text = "нет данных"
            scored_by = "нет надёжных данных ESPN по 1-му тайму"
            print(
                f"1Т неизвестен: {home_name} - {away_name} "
                f"({league_code})"
            )
        else:
            ht_total = home_ht + away_ht
            result_1h = "WIN" if ht_total >= 1 else "LOSE"
            ht_score_text = f"{home_ht}-{away_ht}"
            scored_by = scored_by_label(
                home_name,
                away_name,
                home_ht,
                away_ht
            )
            print(
                f"1Т {home_ht}-{away_ht} [{ht_source}] "
                f"{home_name} - {away_name}, "
                f"итог {home_score}-{away_score}"
            )

        final_total = home_score + away_score
        checked_at = now_msk()
        first_saved_at = (
            existing.get("finished_at")
            if existing
            else checked_at
        )
        record = {
            "date": day,
            "league_code": league_code,
            "league": match.get("league_name") or league_code,
            "event_id": str(event_id),
            "match": match.get("match") or f"{home_name} - {away_name}",
            "home_name": home_name,
            "away_name": away_name,
            "final_home_goals": home_score,
            "final_away_goals": away_score,
            "final_total_goals": final_total,
            "final_score": f"{home_score}-{away_score}",
            "home_ht_goals": home_ht,
            "away_ht_goals": away_ht,
            "ht_score": ht_score_text,
            "ht_source": ht_source,
            "scored_by": scored_by,
            "result_1h": result_1h,
            "ht_version": HT_VERSION,
            "passed_filter": bool(match.get("passed_filter")),
            "filter_reason": match.get("filter_reason") or "",
            "finished_at": first_saved_at,
            "checked_at": checked_at,
        }
        prev_result = (
            existing.get("result_1h") if existing else None
        )
        results[key] = record
        # Сообщаем, если результат определился впервые
        # или ИЗМЕНИЛСЯ после пересчёта.
        if result_1h in ("WIN", "LOSE") and prev_result != result_1h:
            new_results.append(record)
    save_json(RESULT_FILE, results)
    if not new_results:
        print("Новых завершённых результатов нет")
        if SEND_STATUS:
            telegram_send(
                "✅ Проверка результатов прошла.\n\n"
                + stats_block(results)
            )
        return
    send_new_results(new_results, results)


if __name__ == "__main__":
    main()
