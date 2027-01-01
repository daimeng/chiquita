import asyncio
import pandas as pd
from playwright.async_api import async_playwright, Playwright, Page, TimeoutError
import os
import shutil
from datetime import datetime, timezone
import json
import random
import re
from typing import Any, Optional
import logging

# Configure logger to write to download_log.txt without affecting stdout logging
logger = logging.getLogger('download_logger')
logger.setLevel(logging.INFO)
logger.propagate = False  # Prevent messages from propagating to the root logger/stdout

file_handler = logging.FileHandler('download_log.txt', mode='w', encoding='utf-8')
formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
file_handler.setFormatter(formatter)
logger.addHandler(file_handler)


def count_entries(dest_dir: str) -> int:
    if not os.path.exists(dest_dir):
        return 0
    return len([
        f for f in os.listdir(dest_dir)
        if f.endswith('.json') and f != 'metadata.json'
    ])


def cleanup_folder(dest_dir: str):
    if not os.path.exists(dest_dir):
        return
    logger.info(f"Cleaning up folder: {dest_dir}")
    for filename in os.listdir(dest_dir):
        if filename == 'metadata.json':
            continue
        file_path = os.path.join(dest_dir, filename)
        try:
            if os.path.isfile(file_path) or os.path.islink(file_path):
                os.unlink(file_path)
            elif os.path.isdir(file_path):
                shutil.rmtree(file_path)
        except Exception as e:
            logger.error(f"Error deleting {file_path}: {e}")


def save_metadata(
    dest_dir: str,
    row: Any,
    completed: bool,
    retry_count: int,
    start_time: Optional[datetime],
    end_time: Optional[datetime],
    entries_downloaded: int,
    exception: Optional[Exception]
):
    os.makedirs(dest_dir, exist_ok=True)
    metadata_file = os.path.join(dest_dir, 'metadata.json')
    duration_seconds = (end_time - start_time).total_seconds() if (start_time and end_time) else None

    metadata = {
        "event_id": int(row.EventId),
        "event_name": str(row.EventName),
        "completed": completed,
        "retry_count": retry_count,
        "start_time": start_time.isoformat() if start_time else None,
        "end_time": end_time.isoformat() if end_time else None,
        "duration_seconds": round(duration_seconds, 2) if duration_seconds is not None else None,
        "entries_downloaded": entries_downloaded,
        "exception": str(exception) if exception is not None else None,
        "last_updated": datetime.now().isoformat()
    }
    with open(metadata_file, 'w', encoding='utf-8') as f:
        json.dump(metadata, f, ensure_ascii=False, indent=2)
    logger.info(f"Event {row.EventId}: Saved metadata.json (completed={completed}, retries={retry_count}, entries={entries_downloaded})")


def load_metadata(dest_dir: str) -> Optional[dict]:
    metadata_file = os.path.join(dest_dir, 'metadata.json')
    if os.path.exists(metadata_file):
        try:
            with open(metadata_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Failed to read {metadata_file}: {e}")
    return None


async def get_matches(page: Page, row: Any):
    evt: int = row.EventId
    ittfworld: bool = row.EventTypeId == 95 or 'ITTF World' in str(row.EventName)
    err = None
    official_result_done = asyncio.Event()
    intercept_tasks = set()

    def save_match(match, source_type: str) -> bool:
        match_event_id = match.get('eventId')
        if str(match_event_id) != str(evt):
            logger.info(
                f"Event {evt}: Skipping match {match.get('documentCode')} from {source_type} "
                f"(mismatched eventId={match_event_id})"
            )
            return False
        if match.get('resultStatus') == 'LIVE':
            logger.info(
                f"Event {evt}: Skipping LIVE match {match.get('documentCode')} from {source_type}"
            )
            return False
        dest_dir = os.path.join('data/wtt_matches', str(match_event_id))
        os.makedirs(dest_dir, exist_ok=True)
        dest_file = os.path.join(dest_dir, f"{match['documentCode']}.json")
        with open(dest_file, 'w', encoding='utf-8') as f:
            json.dump(match, f, ensure_ascii=False, indent=2)
        logger.info(f"Event {evt}: Saved match details (from {source_type}) to {dest_file}")
        return True

    async def intercept(resp):
        nonlocal err
        if 'GetMatchCardDetails' in resp.url or re.search(r'TTE.*\.json', resp.url):
            try:
                data = await resp.json()
                source_type = 'GetMatchCardDetails' if 'GetMatchCardDetails' in resp.url else 'TTE match JSON'
                if isinstance(data, list):
                    for match in data:
                        save_match(match, source_type)
                elif isinstance(data, dict):
                    save_match(data, source_type)
            except Exception as e:
                err = e
                logger.error(f"Event {evt}: Error saving match details from {resp.url}: {e}", exc_info=True)

        elif 'officialresult.json' in resp.url:
            try:
                data = await resp.json()
                if isinstance(data, list):
                    saved_count = sum(1 for match in data if save_match(match, 'officialresult.json'))
                    if saved_count > 0 or len(data) == 0:
                        logger.info(f"Event {evt}: officialresult.json processed ({saved_count} matches saved)")
                        official_result_done.set()
            except Exception as e:
                logger.error(f"Event {evt}: Error saving match details from officialresult.json: {e}", exc_info=True)

    def on_response(resp):
        task = asyncio.create_task(intercept(resp))
        intercept_tasks.add(task)
        task.add_done_callback(intercept_tasks.discard)

    page.on('response', on_response)

    url = (
        f'https://worldcupresults.ittf.com/eventInfo?selectedTab=Results&innerselectedTab=Completed&eventId={evt}'
        if ittfworld
        else f'https://worldtabletennis.com/eventInfo?selectedTab=Matches&eventId={evt}'
    )
    logger.info(f"Event {evt}: Navigating to {url}")
    await page.goto(url)

    if not official_result_done.is_set():
        official_task = asyncio.create_task(official_result_done.wait())
        btn_selector = asyncio.create_task(page.wait_for_selector('[class="generic_btn"]', timeout=10000))
        empty_selector = asyncio.create_task(page.wait_for_selector('.fa.fa-info-circle', timeout=10000))
        first_done, pending = await asyncio.wait(
            [official_task, btn_selector, empty_selector],
            return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        if official_task not in first_done and not official_result_done.is_set():
            first = first_done.pop()
            load_btn = await first
            text = await page.evaluate('(element) => element.textContent', load_btn)

            if text.lower() != 'load more':
                print(f'Empty Event! {evt}')
                logger.info(f"Event {evt}: Empty Event (load button text: '{text}')")
                return

            retry = 2
            while not official_result_done.is_set():
                cookies = await page.query_selector('.cc_b_ok')
                if cookies and await cookies.is_visible():
                    logger.info(f"Event {evt}: Cookie banner visible, clicking accept")
                    await cookies.click()

                load_btn = await page.query_selector('[class="generic_btn"]:has-text("load more")')

                if not load_btn:
                    retry -= 1
                    logger.info(f"Event {evt}: 'load more' button not found. Retries remaining: {retry}")
                    if retry < 0:
                        logger.info(f"Event {evt}: Stopped looking for 'load more' button")
                        break
                else:
                    retry = 2
                    logger.info(f"Event {evt}: Clicking 'load more' button")
                    await load_btn.click()
                await asyncio.sleep(1)

    if intercept_tasks:
        await asyncio.gather(*list(intercept_tasks), return_exceptions=True)

    if err:
        print(err)
        logger.error(f"Event {evt}: Finished with error: {err}")
        raise err
    else:
        logger.info(f"Event {evt}: Finished successfully")


def get_retry_chance(retry_count: int, min_chance: float = 0.05) -> float:
    """Calculates the probability of retrying a download based on the number of retries,
    decaying exponentially (0.5 ** retry_count) down to a minimum chance of min_chance."""
    return max(min_chance, 0.5 ** retry_count)


async def process_event(browser, row: Any, max_retries: int = 3):
    evt = row.EventId
    dest_dir = os.path.join('data/wtt_matches', str(evt))
    metadata = load_metadata(dest_dir)

    if metadata and metadata.get('completed', False):
        logger.info(f"Event {evt} already completed (metadata.json completed=True), skipping")
        return

    if not metadata and os.path.exists(dest_dir) and count_entries(dest_dir) > 0:
        entries = count_entries(dest_dir)
        save_metadata(
            dest_dir, row, completed=True, retry_count=0,
            start_time=None, end_time=None, entries_downloaded=entries,
            exception=None
        )
        logger.info(f"Event {evt} already processed ({entries} entries), created metadata.json, skipping")
        return

    initial_retry_count = metadata.get('retry_count', 0) if metadata else 0

    if initial_retry_count > 0:
        retry_chance = get_retry_chance(initial_retry_count)
        if random.random() >= retry_chance:
            logger.info(
                f"Event {evt}: Skipped retrying download based on retry_count={initial_retry_count} "
                f"(retry_chance={retry_chance:.4f})"
            )
            print(f"Skipping retry for Event {evt} (retry_count={initial_retry_count}, chance={retry_chance:.4f})")
            return

    current_retry_count = initial_retry_count + 1

    for attempt in range(max_retries + 1):
        if attempt > 0:
            logger.info(f"Event {evt}: Retrying scraping (attempt {attempt}/{max_retries})")
            await asyncio.sleep(2)

        start_time = datetime.now()
        os.makedirs(dest_dir, exist_ok=True)
        page = await browser.new_page()

        try:
            logger.info(f"Event {evt}: Starting scraping attempt (retry_count={current_retry_count})")
            await get_matches(page, row)
            end_time = datetime.now()
            entries = count_entries(dest_dir)
            save_metadata(
                dest_dir, row, completed=True, retry_count=current_retry_count,
                start_time=start_time, end_time=end_time, entries_downloaded=entries,
                exception=None
            )
            print(f"Successfully processed Event {evt} ({entries} matches downloaded)")
            break
        except Exception as e:
            end_time = datetime.now()
            logger.error(f"Event {evt}: Exception caught while scraping: {e}", exc_info=True)
            print(f"Exception during scraping Event {evt}: {e}. Cleaning up folder.")
            cleanup_folder(dest_dir)
            save_metadata(
                dest_dir, row, completed=False, retry_count=current_retry_count,
                start_time=start_time, end_time=end_time, entries_downloaded=0,
                exception=e
            )
        finally:
            try:
                await page.close()
            except Exception:
                pass


END_TIME_BUFFER = pd.Timedelta(hours=24)


async def main():
    logger.info("Script started: download-wtt-matches")
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()

        tf = pd.read_csv('data/tournaments_wtt.tsv', sep='\t', parse_dates=['StartDateTime', 'EndDateTime'])
        logger.info(f"Loaded {len(tf)} tournament records from TSV")
        for row in tf.itertuples():
            end_time = row.EndDateTime
            if end_time.time() == datetime.min.time():
                end_time = end_time + pd.Timedelta(days=1)

            if end_time + END_TIME_BUFFER >= now_utc:
                logger.info(
                    f"Event {row.EventId} ({row.EventName}) has not ended past buffer "
                    f"(EndDateTime: {row.EndDateTime}, cutoff: {end_time + END_TIME_BUFFER} UTC), skipping download"
                )
                continue

            print(f'Processing Event {row.EventId}')
            await process_event(browser, row)

        await browser.close()
    logger.info("Script completed: download-wtt-matches")


if __name__ == "__main__":
    asyncio.run(main())
