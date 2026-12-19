import requests
import urllib.parse
from datetime import datetime, timezone

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.google.com/",
}

RESULTS = []


def probe(name, url):
    print(f"\n--- {name}")
    print("URL:", url[:180])
    try:
        r = requests.get(url, headers=HEADERS, timeout=25)
        print(f"HTTP: {r.status_code} | размер ответа: {len(r.content)}")
        print("Начало ответа:",
              (r.text or "")[:200].replace("\n", " ").replace("\r", " "))
        try:
            data = r.json()
            if isinstance(data, dict):
                print("Ключи JSON:", list(data.keys())[:10])
                if isinstance(data.get("events"), list):
                    print("events:", len(data["events"]))
                if isinstance(data.get("leagues"), list):
                    total = sum(
                        len(l.get("matches") or [])
                        for l in data["leagues"] if isinstance(l, dict)
                    )
                    print("leagues:", len(data["leagues"]),
                          "| матчей в них:", total)
                if isinstance(data.get("Stages"), list):
                    print("Stages:", len(data["Stages"]))
            elif isinstance(data, list):
                print("Это список, элементов:", len(data))
        except Exception:
            print("Это не JSON")
        RESULTS.append((name, r.status_code))
        return r.status_code
    except Exception as exc:
        print("ОШИБКА ЗАПРОСА:", exc)
        RESULTS.append((name, 0))
        return 0


def main():
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    print("Дата для тестов (UTC):", today)

    sofa = "https://api.sofascore.com/api/v1/sport/football/events/live"
    quoted = urllib.parse.quote(sofa, safe="")

    # Контроль: ESPN точно работал с GitHub.
    probe("ESPN all (контроль)",
          "https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard")

    # Sofascore напрямую и через бесплатные прокси.
    probe("Sofascore напрямую", sofa)
    probe("Sofascore via allorigins",
          "https://api.allorigins.win/raw?url=" + quoted)
    probe("Sofascore via codetabs",
          "https://api.codetabs.com/v1/proxy?quest=" + quoted)
    probe("Sofascore via corsproxy",
          "https://corsproxy.io/?url=" + quoted)

    # FotMob: новый и старый адрес API.
    probe("FotMob new",
          f"https://www.fotmob.com/api/data/matches?date={today}")
    probe("FotMob old",
          f"https://www.fotmob.com/api/matches?date={today}")

    # LiveScore: CDN официального сайта.
    probe("LiveScore",
          "https://prod-cdn-public-api.livescore.com/v1/api/react/"
          f"date/soccer/{today}/5?locale=en")

    print("\n=== ИТОГ ===")
    for name, code in RESULTS:
        verdict = "ПУСКАЕТ" if code == 200 else "заблокировано/ошибка"
        print(f"{name}: HTTP {code} -> {verdict}")


if __name__ == "__main__":
    main()
