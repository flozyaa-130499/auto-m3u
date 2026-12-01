from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
import requests

FIXTURES_URL = (
    "https://api.cdnsport.xyz/sports/d77373e3-d7ab-4f0d-a423-aedea21c0059/fixtures"
)
LIVE_SOURCES_URL_TEMPLATE = "https://api.cdnsport.xyz/fixtures/{match_id}/live-sources"

# Zona waktu WIB (UTC+7); bisa diganti ke tanggal tetap seperti "2026-12-02" bila perlu
WIB = timezone(timedelta(hours=7))
TARGET_DATE = datetime.now(WIB).strftime("%Y-%m-%d")

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_REFERER = "https://pitch369.livenobar.cc/"

# Filter nama/slug liga tertentu (biarkan [] untuk mengambil semua liga)
ALLOWED_LEAGUES: list[str] = []

# Ambil live-sources hanya untuk pertandingan yang berstatus "live" atau has_live=True
ONLY_LIVE_SOURCES = True

# Batas halaman fixtures yang dipindai per run
MAX_PAGES = 3

# Set True jika ingin nilai User-Agent dan Referer di-URL-encode pada format URL|...
URL_ENCODE_HEADERS = False


def get_headers() -> dict:
    return {
        "Accept": "application/json",
        "x-api-key": "",
        "User-Agent": DEFAULT_USER_AGENT,
        "Referer": DEFAULT_REFERER,
    }


def is_league_allowed(league: dict) -> bool:
    if not ALLOWED_LEAGUES:
        return True
    name = (league.get("name") or "").strip().lower()
    slug = (league.get("slug") or "").strip().lower()
    for item in ALLOWED_LEAGUES:
        target = item.strip().lower()
        if target and (target in name or target in slug):
            return True
    return False


def format_stream_url(url: str, user_agent: str, referer: str) -> str:
    if URL_ENCODE_HEADERS:
        ua_val = quote(user_agent, safe="")
        ref_val = quote(referer, safe="")
    else:
        ua_val = user_agent
        ref_val = referer
    return f"{url}|User-Agent={ua_val}&Referer={ref_val}"


def fetch_fixtures_page(date_str: str, page: int = 1, per_page: int = 20) -> dict:
    params = {
        "date": date_str,
        "page": page,
        "per_page": per_page,
        "order_by": "time",
        "status": "all",
    }
    resp = requests.get(
        FIXTURES_URL, params=params, headers=get_headers(), timeout=20
    )
    resp.raise_for_status()
    return resp.json()


def fetch_live_sources(match_id: str) -> list[dict]:
    url = LIVE_SOURCES_URL_TEMPLATE.format(match_id=match_id)
    try:
        resp = requests.get(url, headers=get_headers(), timeout=15)
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("success") and isinstance(payload.get("data"), list):
            return payload["data"]
    except requests.RequestException:
        pass
    return []


def format_wib_time(match_timestamp) -> str:
    if not match_timestamp:
        return ""
    try:
        dt = datetime.fromtimestamp(int(match_timestamp), tz=WIB)
        return dt.strftime("%H:%M WIB")
    except (TypeError, ValueError):
        return ""


def build_match_title(match: dict) -> str:
    home = (match.get("home_team") or {}).get("name", "Home")
    away = (match.get("away_team") or {}).get("name", "Away")
    status = match.get("status", "")
    minute_disp = match.get("minute_display")
    h_score = match.get("home_score", 0)
    a_score = match.get("away_score", 0)
    wib_clock = format_wib_time(match.get("match_timestamp"))

    extra = []
    if status == "live":
        clock = f" {minute_disp}" if minute_disp else ""
        extra.append(f"LIVE{clock} ({h_score}-{a_score})")
    elif status == "upcoming":
        extra.append(wib_clock or match.get("match_time", "Upcoming"))

    suffix = f" [{' - '.join(extra)}]" if extra else ""
    return f"{home} vs {away}{suffix}"


def main():
    matches_to_check = []
    seen_ids = set()

    for page in range(1, MAX_PAGES + 1):
        payload = fetch_fixtures_page(TARGET_DATE, page=page, per_page=20)
        pagination = payload.get("pagination", {})
        last_page = pagination.get("last_page", page)

        for day_block in payload.get("data", []):
            for match in day_block.get("matches", []):
                match_id = match.get("id")
                if not match_id or match_id in seen_ids:
                    continue

                league = match.get("league") or {}
                if not is_league_allowed(league):
                    continue

                seen_ids.add(match_id)

                status = match.get("status", "")
                has_live = bool(match.get("has_live"))

                if ONLY_LIVE_SOURCES and status != "live" and not has_live:
                    continue

                matches_to_check.append(match)

        if page >= last_page:
            break

    sources_by_match = {}
    with ThreadPoolExecutor(max_workers=6) as executor:
        future_map = {
            executor.submit(fetch_live_sources, m["id"]): m["id"]
            for m in matches_to_check
        }
        for future in as_completed(future_map):
            mid = future_map[future]
            sources_by_match[mid] = future.result()

    lines = ["#EXTM3U"]
    for match in matches_to_check:
        mid = match["id"]
        sources = sources_by_match.get(mid, [])
        if not sources:
            continue

        base_title = build_match_title(match)
        league_name = (match.get("league") or {}).get("name", "Football")
        logo = (
            (match.get("league") or {}).get("logo")
            or (match.get("home_team") or {}).get("logo")
            or ""
        )

        for idx, src in enumerate(sources, start=1):
            raw_url = (src.get("stream_url") or "").strip()
            if not raw_url:
                continue

            src_label = src.get("name") or f"Server {idx}"
            title = f"{base_title} - {src_label}" if len(sources) > 1 else base_title
            final_url = format_stream_url(
                raw_url, DEFAULT_USER_AGENT, DEFAULT_REFERER
            )

            lines.append(
                f'#EXTINF:-1 tvg-name="{title}" tvg-logo="{logo}" '
                f'group-title="{league_name}" http-user-agent="{DEFAULT_USER_AGENT}" '
                f'http-referer="{DEFAULT_REFERER}",{title}'
            )
            lines.append(final_url)

    with open("playlist.m3u", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
