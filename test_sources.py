import json
import re
import requests
from collections import Counter
from datetime import datetime, timezone

URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard"
HEADERS = {"User-Agent": "Mozilla/5.0"}


def league_key(ev):
    uid = str(ev.get("uid") or "")
    m = re.search(r"~l:(\d+)~", uid)
    if m:
        return "leagueId:" + m.group(1)
    comp = (ev.get("competitions") or [{}])[0]
    if comp.get("leagueId"):
        return "leagueId:" + str(comp.get("leagueId"))
    return "?"


def score_text(ev):
    comp = (ev.get("competitions") or [{}])[0]
    parts = []
    for t in comp.get("competitors") or []:
        s = t.get("score")
        if isinstance(s, dict):
            s = s.get("displayValue")
        parts.append(str(s) if s is not None else "?")
    return "-".join(parts) if parts else "?"


def probe(label, params):
    print(f"\n=== {label} | params={params}")
    try:
        r = requests.get(URL, params=params, headers=HEADERS, timeout=25)
    except Exception as exc:
        print("ОШИБКА ЗАПРОСА:", exc)
        return 0, 0
    print(f"HTTP: {r.status_code} | размер: {len(r.content)}")
    if r.status_code != 200:
        print("Начало ответа:", (r.text or "")[:200])
        return 0, 0
    try:
        data = r.json()
    except Exception:
        print("Это не JSON")
        return 0, 0
    events = data.get("events") or []
    states = Counter()
    live = []
    all_leagues = Counter()
    live_leagues = Counter()
    for ev in events:
        typ = (ev.get("status") or {}).get("type") or {}
        state = str(typ.get("state") or "?").lower()
        states[state] += 1
        lk = league_key(ev)
        all_leagues[lk] += 1
        if state == "in":
            live.append(ev)
            live_leagues[lk] += 1
    print(f"Событий: {len(events)} | по статусам: {dict(states)}")
    print(f"Разных лиг всего: {len(all_leagues)} | в живых: {len(live_leagues)}")
    print(f"ЖИВЫХ: {len(live)}")
    for ev in live[:40]:
        clock = (ev.get("status") or {}).get("displayClock") or "?"
        print(f"  LIVE {clock} | {league_key(ev)} | "
              f"{ev.get('name') or ev.get('shortName') or '?'} | {score_text(ev)}")
    if events:
        print("Ключи первого события:", list(events[0].keys()))
        print("Первое событие (кусок):",
              json.dumps(events[0], ensure_ascii=False)[:1000])
    return len(events), len(live)


def main():
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    print("Дата UTC:", today)
    results = []
    results.append(("без параметров", probe("БЕЗ ПАРАМЕТРОВ", None)))
    results.append(("limit=300", probe("LIMIT 300", {"limit": "300"})))
    results.append(("limit=1000", probe("LIMIT 1000", {"limit": "1000"})))
    results.append(("limit=1000 + дата", probe(
        "LIMIT 1000 + ДАТА", {"limit": "1000", "dates": today})))
    print("\n=== ИТОГ ===")
    for name, (total, live) in results:
        print(f"{name}: событий {total}, живых {live}")
    print("Ориентир из запуска #13 (по отдельным лигам): событий 578, живых 22")


if __name__ == "__main__":
    main()
