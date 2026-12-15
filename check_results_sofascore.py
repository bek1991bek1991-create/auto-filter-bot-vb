import os
import json
import requests
from datetime import datetime, timedelta, timezone
from pathlib import Path
from html import escape


TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
SEND_STATUS = os.environ.get("SEND_STATUS", "false").lower() == "true"

TIMEZONE_OFFSET_HOURS = int(os.environ.get("TIMEZONE_OFFSET_HOURS", "3"))
MSK = timezone(timedelta(hours=TIMEZONE_OFFSET_HOURS))

BASE = "https://www.sofascore.com/api/v1"

SENT_FILE = Path("sent_sofascore.json")
RESULT_FILE = Path("results_sofascore.json")

MAX_RESULTS_PER_MESSAGE = 8

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
        "Chrome/122.0 Mobile Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    "Referer": "https://www.sofascore.com/",
}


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


def is_finished_status(status):
    status = status or {}

    typ = str(status.get("type") or "").lower().strip()
    code = str(status.get("code") or "")

    return (
        typ.startswith("finished")
        or code == "100"
    )


def get_events(day, cache):
    key = f"events|{day}"

    if key in cache:
        return cache[key]

    url = f"{BASE}/sport/football/scheduled-events/{day}"

    data = get_json(url)
    events = data.get("events", [])

    cache[key] = events

    return events


def get_event(event_id, cache):
    key = f"event|{event_id}"

    if key in cache:
        return cache[key]

    url = f"{BASE}/event/{event_id}"

    data = get_json(url)
    event = data.get("event") or data

    cache[key] = event

    return event


def find_event(events, event_id):
    for event in events:
        if str(event.get("id")) == str(event_id):
            return event
    return None


def sval(score_obj, keys):
    score_obj = score_obj or {}

    for key in keys:
        value = score_obj.get(key)

        if value is not None:
            try:
                return int(value)
            except Exception:
                pass

    return None


def final_score(event):
    home = sval(
        event.get("homeScore"),
        ["current", "display", "normalized"]
    )

    away = sval(
        event.get("awayScore"),
        ["current", "display", "normalized"]
    )

    return home, away


def first_half_score(event):
    home = sval(
        event.get("homeScore"),
        ["period1", "firstHalf", "ht"]
    )

    away = sval(
        event.get("awayScore"),
        ["period1", "firstHalf", "ht"]
    )

    return home, away


def scored_by_label(home_name, away_name, home_ht, away_ht):
    if home_ht is None or away_ht is None:
        return "нет данных Sofascore по 1-му тайму"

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
        "avg_total": avg_total,
    }


def render_stats(st):
    return (
        f"Всего кандидатов: <b>{st['total']}</b>\n"
        f"Завершено и определено: <b>{st['decided']}</b>\n\n"
        f"Гол в 1-м тайме любой команды:\n"
        f"➕ Плюс: <b>{st['plus']}</b>\n"
        f"➖ Минус: <b>{st['minus']}</b>\n"
        f"❓ Неизвестно: <b>{st['unknown']}</b>\n"
        f"Winrate: <b>{st['winrate']}%</b>\n\n"
        f"Средний тотал за матч: <b>{st['avg_total']}</b>"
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
        f"🌙 <b>КАНДИДАТЫ ЗА ВЧЕРА ({yesterday})</b>\n"
        f"{render_stats(yesterday_stats)}\n\n"
        f"━━━━━━━━━━━━━━━━━━\n\n"
        f"📊 <b>КАНДИДАТЫ ЗА СЕГОДНЯ ({today})</b>\n"
        f"{render_stats(today_stats)}\n\n"
        f"━━━━━━━━━━━━━━━━━━\n\n"
        f"📈 <b>КАНДИДАТЫ ЗА ВСЁ ВРЕМЯ</b>\n"
        f"{render_stats(total_stats)}"
    )


def build_result_lines(items):
    lines = [
        "📊 <b>НОВЫЕ РЕЗУЛЬТАТЫ ПО КАНДИДАТАМ</b>",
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
            f"Кто забил в 1-м тайме: {e(item['scored_by'])}",
            f"Гол в 1-м тайме любой команды: "
            f"<b>{item['result_1h']}</b>",
            f"Голов в матче всего: <b>{item['final_total_goals']}</b>",
            f"Источник: Sofascore",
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

    sent = load_json(SENT_FILE, {})
    results = load_json(RESULT_FILE, {})

    new_results = []
    cache = {}

    print(f"Проверяем результаты. Кандидатов в базе: {len(sent)}")

    for key, pred in sent.items():
        if not str(key).startswith("sof:"):
            continue

        existing = results.get(key)

        if existing and existing.get("result_1h") in ("WIN", "LOSE"):
            continue

        event_id = str(key).split(":", 1)[1]

        day = pred.get("date")

        if not day:
            continue

        events = get_events(day, cache)
        event = find_event(events, event_id)

        if not event:
            event = get_event(event_id, cache)

        if not event:
            continue

        status = event.get("status") or {}

        if not is_finished_status(status):
            continue

        home_name = (
            pred.get("home_name")
            or (event.get("homeTeam") or {}).get("name")
            or "Дома"
        )

        away_name = (
            pred.get("away_name")
            or (event.get("awayTeam") or {}).get("name")
            or "В гостях"
        )

        home_score, away_score = final_score(event)

        if home_score is None or away_score is None:
            continue

        home_ht, away_ht = first_half_score(event)

        # Дублирующая проверка через /event/{id}, если в списке не было period1.
        if home_ht is None or away_ht is None:
            full_event = get_event(event_id, cache)
            home_ht, away_ht = first_half_score(full_event)

        if home_ht is None or away_ht is None:
            result_1h = "UNKNOWN"
            ht_score_text = "нет данных"
            scored_by = "нет данных Sofascore по 1-му тайму"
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

        final_total = home_score + away_score
        checked_at = now_msk()

        first_saved_at = (
            existing.get("finished_at")
            if existing
            else checked_at
        )

        record = {
            "date": day,
            "event_id": event_id,
            "match": pred.get("match") or f"{home_name} - {away_name}",
            "league": pred.get("league") or "Sofascore",

            "home_name": home_name,
            "away_name": away_name,

            "final_home_goals": home_score,
            "final_away_goals": away_score,
            "final_total_goals": final_total,
            "final_score": f"{home_score}-{away_score}",

            "home_ht_goals": home_ht,
            "away_ht_goals": away_ht,
            "ht_score": ht_score_text,
            "scored_by": scored_by,

            "result_1h": result_1h,

            "home_rank": pred.get("home_rank"),
            "away_rank": pred.get("away_rank"),
            "total_teams": pred.get("total_teams"),

            "source": "Sofascore",
            "finished_at": first_saved_at,
            "checked_at": checked_at,
        }

        was_unknown = bool(
            existing and existing.get("result_1h") == "UNKNOWN"
        )

        results[key] = record

        if result_1h in ("WIN", "LOSE") and (not existing or was_unknown):
            new_results.append(record)

    save_json(RESULT_FILE, results)

    if not new_results:
        print("Новых завершённых результатов нет")

        if SEND_STATUS:
            telegram_send(
                "✅ Проверка результатов Sofascore прошла.\n\n"
                + stats_block(results)
            )

        return

    send_new_results(new_results, results)


if __name__ == "__main__":
    main()
