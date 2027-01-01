#!/usr/bin/env python3
"""Fetch WTT yearly event calendar JSONs via Playwright interception and rebuild data/tournaments_wtt.tsv.

Navigates to https://www.worldtabletennis.com/events_calendar, intercepts the
live `api/eventcalendar` endpoint URL and headers dynamically (so CDN hostnames
and API keys are never hardcoded), fetches the requested years, and regenerates
data/tournaments_wtt.tsv using the repository's standard filters.
"""

import argparse
import asyncio
import glob
import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import pandas as pd
from playwright.async_api import async_playwright

WTT_DIR = "data/wtt"
TSV_PATH = "data/tournaments_wtt.tsv"
CALENDAR_PAGE_URL = "https://www.worldtabletennis.com/events_calendar"
CALENDAR_STATIC_URL = "https://www.worldtabletennis.com/assets/json/{year}_eventcalendar.json"
START_YEAR = 2021

DROP_COLUMNS = [
    "PageLink",
    "FromStartDate",
    "ToStartDate",
    "FromEndDate",
    "ToEndDate",
    "ShowInCalendar",
    "Type",
    "EventCode",
    "Comments",
    "EventDateChangeId",
    "Tags",
]

OUTPUT_COLUMNS = [
    "EventName",
    "EventType",
    "EventTypeId",
    "Country",
    "City",
    "ContinentCode",
    "Subcontinent",
    "StartDateTime",
    "EndDateTime",
    "EventId",
    "Event_Tier_Name",
]

EXCLUDED_EVENT_IDS = {2608}
EXCLUDED_NAME_RE = re.compile(
    r"U11|U13|U15|U17|U19|Senior|Youth|Junior|Qualification|Parkinson|Veteran",
    re.IGNORECASE,
)


def _is_valid_calendar_payload(data: Any) -> bool:
    return (
        isinstance(data, list)
        and len(data) > 0
        and isinstance(data[0], dict)
        and isinstance(data[0].get("rows"), list)
        and len(data[0]["rows"]) > 0
    )


def _extract_year_from_post_data(post_data: Optional[str]) -> Optional[int]:
    if not post_data:
        return None
    m = re.search(r'"value"\s*:\s*(\d{4})', post_data)
    return int(m.group(1)) if m else None


def _build_post_body(year: int) -> str:
    custom_filter = json.dumps([
        {
            "name": "StartDateTime",
            "value": year,
            "custom_handling": "multimatch_year_or_filter",
            "condition": "or_start",
        },
        {
            "name": "FromStartDate",
            "value": year,
            "custom_handling": "multimatch_year_or_filter",
            "condition": "or_end",
        },
    ])
    return json.dumps({"custom_filter": custom_filter})


async def fetch_calendars_via_playwright(years: List[int]) -> Dict[int, List[Any]]:
    results: Dict[int, List[Any]] = {}
    api_info: Dict[str, Any] = {}
    captured_event = asyncio.Event()

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()

        async def on_response(resp):
            if "api/eventcalendar" not in resp.url:
                return
            try:
                req = resp.request
                data = await resp.json()
                if not api_info:
                    forward_headers = {
                        k: v
                        for k, v in req.headers.items()
                        if k.lower() in {"accept", "content-type", "secapimkey", "x-client-token"}
                    }
                    api_info["url"] = resp.url
                    api_info["headers"] = forward_headers
                yr = _extract_year_from_post_data(req.post_data)
                if yr is not None and _is_valid_calendar_payload(data):
                    results[yr] = data
                captured_event.set()
            except Exception as exc:
                print(f"Warning: failed to read intercepted eventcalendar response: {exc}")

        page.on("response", lambda r: asyncio.create_task(on_response(r)))

        print(f"Opening {CALENDAR_PAGE_URL} to intercept live calendar API...")
        await page.goto(CALENDAR_PAGE_URL, timeout=30000)

        try:
            await asyncio.wait_for(captured_event.wait(), timeout=15)
        except asyncio.TimeoutError:
            print("Warning: timed out waiting for api/eventcalendar interception")

        if api_info:
            print(f"Intercepted live calendar API: {api_info['url']}")

        for year in years:
            if year in results:
                continue

            data = None
            if api_info:
                try:
                    data = await page.evaluate(
                        """async ({url, headers, body}) => {
                            const r = await fetch(url, { method: 'POST', headers, body });
                            if (!r.ok) return null;
                            return await r.json();
                        }""",
                        {
                            "url": api_info["url"],
                            "headers": api_info["headers"],
                            "body": _build_post_body(year),
                        },
                    )
                except Exception as exc:
                    print(f"[{year}] Live API fetch failed ({exc})")
                    data = None

            if not _is_valid_calendar_payload(data):
                # Fallback to static archive JSON for older years if live API returned empty
                try:
                    data = await page.evaluate(
                        """async (url) => {
                            const r = await fetch(url);
                            if (!r.ok) return null;
                            const text = await r.text();
                            try { return JSON.parse(text); } catch { return null; }
                        }""",
                        CALENDAR_STATIC_URL.format(year=year),
                    )
                except Exception:
                    data = None

            if _is_valid_calendar_payload(data):
                results[year] = data
            else:
                print(f"[{year}] No calendar data available yet, skipping")

        await browser.close()

    return results


def update_year_files(years: List[int]) -> int:
    os.makedirs(WTT_DIR, exist_ok=True)
    calendars = asyncio.run(fetch_calendars_via_playwright(years))
    updated = 0
    for year in years:
        data = calendars.get(year)
        if data is None:
            continue
        dest = os.path.join(WTT_DIR, f"tournaments{year}.json")
        formatted = json.dumps(data, ensure_ascii=False, indent=4) + "\n"
        existing = None
        if os.path.exists(dest):
            with open(dest, "r", encoding="utf-8") as f:
                existing = f.read()
        if existing == formatted:
            print(f"[{year}] Unchanged ({len(data[0]['rows'])} raw events)")
        else:
            with open(dest, "w", encoding="utf-8") as f:
                f.write(formatted)
            print(f"[{year}] Updated {dest} ({len(data[0]['rows'])} raw events)")
            updated += 1
    return updated


def rebuild_tsv() -> None:
    existing_ids = set()
    if os.path.exists(TSV_PATH):
        try:
            existing_ids = set(pd.read_csv(TSV_PATH, sep="\t")["EventId"].tolist())
        except Exception:
            pass

    tours = []
    for path in sorted(glob.glob(os.path.join(WTT_DIR, "tournaments*.json"))):
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list) and data and isinstance(data[0], dict) and "rows" in data[0]:
            tours.extend(data[0]["rows"])

    filtered = [
        tour
        for tour in tours
        if (
            (
                (tour.get("EventType") or "").startswith("WTT")
                and tour.get("EventType") != "WTTC Finals Regional Qualifications"
            )
            or (tour.get("EventType") or "").startswith("ITTF")
            or tour.get("EventTypeId") == 95  # 2024+ "Singles World Cup"
            or tour.get("EventType") == "Olympic Games"
            or tour.get("EventType") == "World Championships"
        )
        and "Youth" not in (tour.get("EventType") or "")
        and "Exhibition" not in (tour.get("EventType") or "")
    ]

    tf = pd.DataFrame(filtered)
    tf.drop_duplicates(subset=["EventId"], keep="last", inplace=True)
    tf.drop(columns=[c for c in DROP_COLUMNS if c in tf.columns], inplace=True)
    tf = tf[~tf["EventId"].isin(EXCLUDED_EVENT_IDS)]
    tf = tf[~tf["EventName"].fillna("").str.contains(EXCLUDED_NAME_RE)]

    for col in OUTPUT_COLUMNS:
        if col not in tf.columns:
            tf[col] = None
    tf = tf[OUTPUT_COLUMNS]

    tf.to_csv(TSV_PATH, sep="\t", index=False)

    new_ids = set(tf["EventId"].tolist())
    added = sorted(new_ids - existing_ids)
    removed = sorted(existing_ids - new_ids)
    print(f"Wrote {len(tf)} tournaments to {TSV_PATH} (+{len(added)} added, -{len(removed)} removed)")
    if added:
        print(f"  Added EventIds: {added}")
    if removed:
        print(f"  Removed EventIds: {removed}")


def main() -> None:
    current_year = datetime.now(timezone.utc).year
    parser = argparse.ArgumentParser(
        description="Fetch WTT yearly calendar JSONs via Playwright and rebuild data/tournaments_wtt.tsv."
    )
    parser.add_argument(
        "--years",
        type=int,
        nargs="+",
        help="Specific years to fetch (default: previous, current, and next year).",
    )
    parser.add_argument(
        "--all",
        dest="fetch_all",
        action="store_true",
        help=f"Fetch all years from {START_YEAR} through {current_year + 1}.",
    )
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="Skip downloading JSONs and only rebuild data/tournaments_wtt.tsv from local files.",
    )
    args = parser.parse_args()

    if not args.no_fetch:
        if args.years:
            years = args.years
        elif args.fetch_all:
            years = list(range(START_YEAR, current_year + 2))
        else:
            years = [current_year - 1, current_year, current_year + 1]
        update_year_files(years)

    rebuild_tsv()


if __name__ == "__main__":
    main()
