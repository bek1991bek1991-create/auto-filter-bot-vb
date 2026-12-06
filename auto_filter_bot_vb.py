import os
import re
import json
import asyncio
from datetime import date, datetime
from pathlib import Path
from html import escape as html_escape

import requests
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes
from apscheduler.schedulers.asyncio import AsyncIOScheduler


# ================== НАСТРОЙКИ ==================

TOKEN = os.environ.get("BOT_TOKEN", "")
FB_KEY = os.environ.get("FOOTBALL_API_KEY", "")

TARGET_DATE = os.environ.get("TARGET_DATE", "today")
SCAN_MINUTES = int(os.environ.get("SCAN_MINUTES", "15"))

RELEG_ZONE = int(os.environ.get("RELEG_ZONE", "5"))
MIN_DEFENDERS_OUT = int(os.environ.get("MIN_DEFENDERS_OUT", "2"))

LEAGUE_IDS = {
    int(x.strip())
    for x in os.environ.get("LEAGUE_IDS", "").split(",")
    if x.strip().isdigit()
}

BLOCK_LEAGUE_IDS = {
    int(x.strip())
    for x in os.environ.get("BLOCK_LEAGUE_IDS", "").split(",")
    if x.strip().isdigit()
}

BLOCK_WORDS = [
    w.strip().lower()
    for w in os.environ.get(
        "BLOCK_WORDS",
        "women,woman,female,u19,u20,u21,u22,u23,youth,junior,reserve,"
        "женск,женщин,молодеж,молодёж,юнош,резерв"
    ).split(",")
    if w.strip()
]

FB_BASE = "https://v3.football.api-sports.io"

STATE_FILE = Path("auto_sent.json")
CHAT_FILE = Path("auto_chat.json")


# ================== ВСПОМОГАТЕЛЬНОЕ ==================

def e(value):
    return html_escape(str(value if value is not None else ""))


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


def norm(value):
    return re.sub(
        r"[^0-9a-zA-ZА-Яа-яЁё]+",
        "",
        str(value or "").lower()
    )


def is_def_position(position):
    pos = str(position or "").lower()

    words = [
        "defender",
        "defence",
        "defense",
        "back",
        "centre-back",
        "center-back",
        "central back",
        "cb",
        "lb",
        "rb",
        "wb",
    ]

    return any(word in pos for word in words)


def player_key(player):
    if player.get("id") is not None:
        return "id:" + str(player["id"])
    return "name:" + norm(player.get("name"))


# ================== API-FOOTBALL ==================

def fb_api(path, **params):
    if not FB_KEY:
        return []

    try:
        response = requests.get(
            FB_BASE + path,
            headers={
                "x-apisports-key": FB_KEY
            },
            params=params,
            timeout=30
        )

        if response.status_code in (401, 403, 429):
            print(
                f"API-Football {path}: статус {response.status_code}. "
                "Проверьте ключ или тариф."
            )
            return []

        if response.status_code != 200:
            print(f"API-Football {path}: статус {response.status_code}")
            return []

        data = response.json()
        return data.get("response", [])

    except Exception as exc:
        print(f"API-Football error {path}: {exc}")
        return []


def get_fixtures(day):
    return fb_api(
        "/fixtures",
        date=day,
        status="NS"
    )


def get_standings(league_id, season):
    data = fb_api(
        "/standings",
        league=league_id,
        season=season
    )

    if not data:
        return {}, 0

    try:
        groups = data[0].get("standings", [])
        rows = groups[0] if groups else []

        ranks = {}

        for row in rows:
            team_id = int(row["team"]["id"])
            ranks[team_id] = int(row["rank"])

        return ranks, len(rows)

    except Exception as exc:
        print(f"Standings parse error: {exc}")
        return {}, 0


def get_injured_defenders(fixture_id, team_id, season):
    raw = fb_api("/injuries", fixture=fixture_id)
    source = "API-Football /injuries?fixture"

    if not raw:
        raw = fb_api(
            "/injuries",
            team=team_id,
            season=season
        )
        source = "API-Football /injuries?team"

    if not raw:
        return {}, source

    defenders = {}

    for item in raw:
        team = item.get("team") or {}

        if int(team.get("id") or 0) != int(team_id):
            continue

        player = item.get("player") or {}
        position = player.get("position") or ""

        if not is_def_position(position):
            continue

        reason = item.get("reason") or {}
        reason_text = (
            reason.get("detail")
            or reason.get("type")
            or ""
        )

        defenders[player_key(player)] = {
            "id": player.get("id"),
            "name": player.get("name") or "?",
            "position": position,
            "reason": reason_text,
        }

    return defenders, source


def get_squad_defenders(team_id, season):
    raw = fb_api(
        "/players",
        team=team_id,
        season=season
    )

    defenders = {}

    for item in raw:
        player = item.get("player") or {}
        position = player.get("position") or ""

        if not is_def_position(position):
            continue

        defenders[player_key(player)] = {
            "id": player.get("id"),
            "name": player.get("name") or "?",
            "position": position,
            "reason": "не попал в заявку на матч",
        }

    return defenders, "API-Football /players"


def get_lineup(fixture_id, team_id):
    raw = fb_api(
        "/lineups",
        fixture=fixture_id
    )

    if not raw:
        return None, None

    for item in raw:
        team = item.get("team") or {}

        if int(team.get("id") or 0) != int(team_id):
            continue

        player_ids = set()
        player_names = set()

        for section in ("startXI", "substitutes"):
            for row in item.get(section) or []:
                player = row.get("player") or {}

                if player.get("id") is not None:
                    try:
                        player_ids.add(int(player["id"]))
                    except Exception:
                        pass

                if player.get("name"):
                    player_names.add(norm(player["name"]))

        return player_ids, player_names

    return None, None


def count_missing_defenders(fixture_id, team_id, season):
    lineup_ids, lineup_names = get_lineup(fixture_id, team_id)

    if lineup_ids is None:
        return None, 0, [], "API-Football /lineups пока недоступен"

    injured_defenders, injured_source = get_injured_defenders(
        fixture_id,
        team_id,
        season
    )

    squad_defenders, squad_source = get_squad_defenders(
        team_id,
        season
    )

    if injured_defenders:
        candidates = injured_defenders
        base_source = injured_source
    elif squad_defenders:
        candidates = squad_defenders
        base_source = squad_source
    else:
        return None, 0, [], "нет данных по защитникам"

    missing = []

    for player in candidates.values():
        in_lineup = False

        player_id = player.get("id")

        if player_id is not None:
            try:
                in_lineup = int(player_id) in lineup_ids
            except Exception:
                in_lineup = False

        if norm(player.get("name")) in lineup_names:
            in_lineup = True

        if not in_lineup:
            missing.append(player)

    sources = [base_source, "API-Football /lineups"]
    source = " + ".join(dict.fromkeys(sources))

    return True, len(missing), missing, source


# ================== ФИЛЬТРЫ ==================

def is_blocked_league(league):
    league_id = int(league.get("id") or 0)

    if league_id in BLOCK_LEAGUE_IDS:
        return f"ID {league_id} в чёрном списке"

    text = (
        f"{league.get('name', '')} "
        f"{league.get('country', '')}"
    ).lower()

    for word in BLOCK_WORDS:
        if word in text:
            return f"запрещённое слово: {word}"

    return None


def in_relegation_zone(rank, total):
    if not rank or not total:
        return False

    return rank >= total - RELEG_ZONE + 1


def underdog_by_standings(home_id, away_id, ranks):
    home_rank = ranks.get(int(home_id))
    away_rank = ranks.get(int(away_id))

    if not home_rank or not away_rank:
        return None

    if home_rank == away_rank:
        return None

    # Худшее место в таблице = аутсайдер
    return home_rank > away_rank


# ================== СКРИНЕР ==================

def scan(empty_message=True):
    day = TARGET_DATE

    if day == "today":
        day = date.today().isoformat()

    fixtures = get_fixtures(day)

    if not fixtures:
        if empty_message:
            return [f"🔍 На {day} матчей не найдено."]
        return []

    if LEAGUE_IDS:
        fixtures = [
            f for f in fixtures
            if int((f.get("league") or {}).get("id") or 0) in LEAGUE_IDS
        ]

    sent = load_json(STATE_FILE, {})
    messages = []
    standings_cache = {}

    for fixture in fixtures:
        fixture_data = fixture.get("fixture") or {}
        fixture_id = fixture_data.get("id")

        if not fixture_id:
            continue

        state_key = str(fixture_id)

        if state_key in sent:
            continue

        league = fixture.get("league") or {}
        league_id = int(league.get("id") or 0)

        blocked = is_blocked_league(league)

        if blocked:
            continue

        teams = fixture.get("teams") or {}
        home = teams.get("home") or {}
        away = teams.get("away") or {}

        home_id = int(home.get("id") or 0)
        away_id = int(away.get("id") or 0)

        if not home_id or not away_id:
            continue

        season = league.get("season") or int(day[:4])

        if league_id not in standings_cache:
            standings_cache[league_id] = get_standings(
                league_id,
                season
            )

        ranks, total_teams = standings_cache[league_id]

        if not ranks or not total_teams:
            continue

        under_home = underdog_by_standings(
            home_id,
            away_id,
            ranks
        )

        # ПУНКТ 1: аутсайдер должен играть дома
        if under_home is not True:
            continue

        underdog = home
        favourite = away
        underdog_id = home_id
        favourite_id = away_id

        underdog_rank = ranks.get(int(underdog_id))

        # ПУНКТ 2: аутсайдер в зоне вылета или рядом
        if not in_relegation_zone(underdog_rank, total_teams):
            continue

        # ПУНКТ 3 и 4: у фаворита 2+ защитника не играют
        has_data, missing_count, missing_players, source = count_missing_defenders(
            fixture_id,
            favourite_id,
            season
        )

        if not has_data:
            continue

        if missing_count < MIN_DEFENDERS_OUT:
            continue

        kickoff = fixture_data.get("date", "")

        missing_lines = []

        for player in missing_players:
            name = player.get("name") or "?"
            reason = player.get("reason") or ""
            position = player.get("position") or ""

            if reason:
                missing_lines.append(
                    f"• {name} — {position} — {reason}"
                )
            else:
                missing_lines.append(
                    f"• {name} — {position}"
                )

        text = (
            f"🔥 <b>АВТО-КАНДИДАТ</b>\n"
            f"<b>{e(home.get('name'))} — {e(away.get('name'))}</b>\n"
            f"Лига: {e(league.get('name'))}, {e(league.get('country'))}\n"
            f"Старт: {e(kickoff)}\n\n"

            f"✅ 1. Аутсайдер играет дома: "
            f"<b>{e(underdog.get('name'))}</b>\n"

            f"✅ 2. Аутсайдер в зоне вылета/рядом: "
            f"<b>#{underdog_rank} из {total_teams}</b>\n"

            f"✅ 3. У фаворита не играют "
            f"<b>{missing_count}</b> защитника: "
            f"<b>{e(favourite.get('name'))}</b>\n"

            f"✅ 4. Проверка источника: {e(source)}\n"
            f"✅ 5. Молодёжные и женские лиги отсеяны\n\n"

            f"<b>Защитники фаворита, которых нет в составе:</b>\n"
            f"{e(chr(10).join(missing_lines)) if missing_lines else '—'}\n\n"

            f"<i>Инструмент отбора, не гарантия результата. Ставки — риск.</i>"
        )

        messages.append(text)

        sent[state_key] = {
            "date": day,
            "match": f"{home.get('name')} - {away.get('name')}",
            "sent_at": datetime.now().isoformat()
        }

    save_json(STATE_FILE, sent)

    if not messages and empty_message:
        return [f"🔍 Проверка завершена. Кандидатов на {day} нет."]

    return messages


# ================== TELEGRAM ==================

def save_chat(chat_id):
    save_json(CHAT_FILE, {
        "chat_id": chat_id
    })


def load_chat():
    data = load_json(CHAT_FILE, {})
    return data.get("chat_id")


async def send_html(application, chat_id, text):
    await application.bot.send_message(
        chat_id=int(chat_id),
        text=text,
        parse_mode="HTML",
        disable_web_page_preview=True
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    save_chat(update.effective_chat.id)

    await update.message.reply_text(
        "🤖 Автоматический отбор включён.\n\n"
        "Я буду сам проверять матчи и присылать кандидатов.\n\n"
        "Команды:\n"
        "/check — проверить сейчас\n"
        "/status — показать настройки\n"
        "/resetsent — сбросить отправленные сигналы\n\n"
        f"Интервал: каждые {SCAN_MINUTES} минут."
    )


async def check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    save_chat(update.effective_chat.id)

    await update.message.reply_text(
        "🔍 Сканирую матчи…"
    )

    messages = await asyncio.to_thread(scan, True)

    for msg in messages:
        await send_html(
            context.application,
            update.effective_chat.id,
            msg
        )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "⚙️ Настройки авто-скринера\n\n"
        f"Дата: {TARGET_DATE}\n"
        f"Интервал: {SCAN_MINUTES} мин\n"
        f"Минимум защитников не играют: {MIN_DEFENDERS_OUT}\n"
        f"Зона вылета: нижние {RELEG_ZONE} команд\n"
        f"Лиги: {sorted(LEAGUE_IDS) if LEAGUE_IDS else 'все, кроме молодёжи и женских'}\n"
        f"API-Football: {'подключён' if FB_KEY else 'НЕ подключён'}\n"
    )

    await update.message.reply_text(text)


async def resetsent(update: Update, context: ContextTypes.DEFAULT_TYPE):
    save_json(STATE_FILE, {})
    await update.message.reply_text(
        "✅ Список отправленных сигналов очищен."
    )


async def scheduled_job(application):
    chat_id = load_chat()

    if not chat_id:
        return

    try:
        messages = await asyncio.to_thread(scan, False)
    except Exception as exc:
        messages = [
            f"⚠️ Ошибка авто-скринера: {e(exc)}"
        ]

    for msg in messages:
        try:
            await send_html(
                application,
                chat_id,
                msg
            )
        except Exception as exc:
            print(f"Send error: {exc}")


def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN")

    if not FB_KEY:
        print(
            "⚠️ FOOTBALL_API_KEY не задан. "
            "Автоотбор не будет работать."
        )

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("check", check))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("resetsent", resetsent))

    scheduler = AsyncIOScheduler()

    scheduler.add_job(
        scheduled_job,
        "interval",
        minutes=SCAN_MINUTES,
        args=[app],
        id="auto_scan"
    )

    scheduler.start()

    app.run_polling()


if __name__ == "__main__":
    main()
