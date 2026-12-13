import json
import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from icalendar import Calendar, Event

TZ = ZoneInfo("America/Toronto")
BASE_URL = "https://calendar.brantford.ca/waynegretzkysportscentre/List"
FILTER_PARAM = "Swim+Schedules=Length+Swim"
LOCATION = "Wayne Gretzky Sports Centre, 254 North Park St, Brantford, ON"
OUTPUT_FILE = "wgsc_lane_swim.ics"
WEEKS_AHEAD = 2
WEEKDAY_CUTOFF = time(17, 30)  # 5:30 PM

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-CA,en-US;q=0.9,en;q=0.8",
    "Referer": "https://calendar.brantford.ca/waynegretzkysportscentre/",
}


def fetch_html(start_date: datetime) -> str:
    date_str = start_date.strftime("%m%%2F%d%%2F%Y")
    url = f"{BASE_URL}?{FILTER_PARAM}&StartDate={date_str}"
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.text


def parse_events(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    events = []

    # Strategy 1: Extract structured JSON-LD Event blocks
    for script in soup.find_all("script", type="application/ld+json"):
        if not script.string:
            continue
        try:
            data = json.loads(script.string)
        except json.JSONDecodeError:
            continue

        items = data if isinstance(data, list) else [data]
        for item in items:
            if item.get("@type") == "Event" and item.get("startDate") and item.get("endDate"):
                start_dt = datetime.fromisoformat(item["startDate"]).astimezone(TZ)
                end_dt = datetime.fromisoformat(item["endDate"]).astimezone(TZ)
                events.append(
                    {
                        "title": item.get("name", "WGSC Length Swim").strip(),
                        "start": start_dt,
                        "end": end_dt,
                        "description": item.get("description", "WGSC Length Swim").strip(),
                    }
                )

    if events:
        return events

    # Strategy 2: Fallback text parser for date headers + time ranges
    lines = [line.strip() for line in soup.get_text("\n").splitlines() if line.strip()]
    date_re = re.compile(
        r"^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+"
        r"([A-Za-z]+\s+\d{1,2},?\s+\d{4})$",
        re.IGNORECASE,
    )
    time_re = re.compile(
        r"(\d{1,2}:\d{2}\s*(?:AM|PM|a\.m\.|p\.m\.))\s*[-–to]+\s*"
        r"(\d{1,2}:\d{2}\s*(?:AM|PM|a\.m\.|p\.m\.))",
        re.IGNORECASE,
    )

    current_date = None
    for idx, line in enumerate(lines):
        d_match = date_re.match(line)
        if d_match:
            clean_date = d_match.group(1).replace(",", "")
            current_date = datetime.strptime(clean_date, "%B %d %Y").date()
            continue

        t_match = time_re.search(line)
        if t_match and current_date:
            start_t = _parse_time_str(t_match.group(1))
            end_t = _parse_time_str(t_match.group(2))
            start_dt = datetime.combine(current_date, start_t, tzinfo=TZ)
            end_dt = datetime.combine(current_date, end_t, tzinfo=TZ)

            title = "WGSC Length Swim"
            for offset in (1, -1):
                if 0 <= idx + offset < len(lines) and "swim" in lines[idx + offset].lower():
                    title = lines[idx + offset]
                    break

            events.append(
                {
                    "title": title,
                    "start": start_dt,
                    "end": end_dt,
                    "description": "Synced from calendar.brantford.ca",
                }
            )

    return events


def _parse_time_str(raw: str) -> time:
    normalized = re.sub(r"\s+", " ", raw.replace(".", "").upper()).strip()
    return datetime.strptime(normalized, "%I:%M %p").time()


def should_include(event: dict, now: datetime, window_end: datetime) -> bool:
    start_dt: datetime = event["start"]
    end_dt: datetime = event["end"]

    if end_dt <= now or start_dt >= window_end:
        return False

    # 5 = Saturday, 6 = Sunday -> include full weekend schedule
    if start_dt.weekday() in (5, 6):
        return True

    # Monday-Friday -> include if swim runs past 5:30 PM
    return end_dt.time() > WEEKDAY_CUTOFF


def build_ics(events: list[dict]) -> bytes:
    cal = Calendar()
    cal.add("prodid", "-//WGSC Lane Swim Filter//brantford.ca//EN")
    cal.add("version", "2.0")
    cal.add("x-wr-calname", "WGSC Lane Swim")
    cal.add("x-wr-timezone", "America/Toronto")

    for ev in events:
        ical_event = Event()
        ical_event.add("summary", ev["title"])
        ical_event.add("dtstart", ev["start"])
        ical_event.add("dtend", ev["end"])
        ical_event.add("location", LOCATION)
        ical_event.add("description", ev["description"])
        ical_event.add(
            "uid",
            f"wgsc-{ev['start'].strftime('%Y%m%dT%H%M')}-{ev['end'].strftime('%H%M')}@brantford.ca",
        )
        cal.add_component(ical_event)

    return cal.to_ical()


def main():
    now = datetime.now(TZ)
    window_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    window_end = window_start + timedelta(weeks=WEEKS_AHEAD)

    raw_events = []
    for week in range(WEEKS_AHEAD):
        query_date = window_start + timedelta(weeks=week)
        html = fetch_html(query_date)
        raw_events.extend(parse_events(html))

    # Deduplicate overlapping weekly queries
    deduped = {}
    for ev in raw_events:
        key = (ev["title"], ev["start"], ev["end"])
        deduped[key] = ev

    filtered = sorted(
        (ev for ev in deduped.values() if should_include(ev, now, window_end)),
        key=lambda e: e["start"],
    )

    with open(OUTPUT_FILE, "wb") as f:
        f.write(build_ics(filtered))

    print(f"Wrote {len(filtered)} filtered lane swim events to {OUTPUT_FILE}.")


if __name__ == "__main__":
    main()
