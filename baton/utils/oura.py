"""Read daily and minute-by-minute data from the Oura API."""

import datetime as dt
import time
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import requests

from logger import logger
from utils.oura_login import access_token

API = "https://api.ouraring.com/v2/usercollection"
ENDPOINTS = ("daily_sleep", "daily_readiness", "daily_activity", "sleep")
TIMEZONE = ZoneInfo("America/Los_Angeles")  # Cloud Run runs in UTC
SOURCE_CODES = {"workout": "w", "sleep": "s", "rest": "r"}  # anything else: "a", awake


def get(endpoint, params, token):
    """Return every page of an endpoint, retrying rate limits and brief failures."""
    rows, failures, params = [], 0, dict(params)
    renewed = False
    while True:
        headers = {"Authorization": f"Bearer {token}", "User-Agent": "Baton/1.0"}
        try:
            response = requests.get(
                f"{API}/{endpoint}", params=params, headers=headers, timeout=30
            )
            response.raise_for_status()
        except requests.RequestException as e:
            status = e.response.status_code if e.response is not None else None
            if status == 401 and not renewed:
                token, renewed = access_token(rejected=token), True
                continue
            failures += 1
            if failures > 3 or (status and status != 429 and status < 500):
                raise
            logger.info(f"Oura {endpoint}: {status or type(e).__name__}, retrying")
            time.sleep(2**failures)
            continue
        body = response.json()
        rows += body.get("data", [])
        if not body.get("next_token"):
            return rows
        params["next_token"] = body["next_token"]


def parse_time(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def minutes(delta):
    return int(delta.total_seconds() // 60)


def hours(seconds):
    return round(seconds / 3600, 2) if seconds else None


def midnight(day):
    return dt.datetime.combine(day, dt.time(), TIMEZONE)


def chunks(start, end, days):
    while start < end:
        stop = min(start + dt.timedelta(days=days), end)
        yield start, stop
        start = stop


def main_sleep(periods):
    """The night's long sleep, or the longest period if there isn't one."""
    long = [p for p in periods if p.get("type") == "long_sleep"] or periods
    p = max(long, key=lambda p: p.get("total_sleep_duration") or 0)
    return {
        "sleep_hours": hours(p.get("total_sleep_duration")),
        "time_in_bed_hours": hours(p.get("time_in_bed")),
        "deep_hours": hours(p.get("deep_sleep_duration")),
        "rem_hours": hours(p.get("rem_sleep_duration")),
        "light_hours": hours(p.get("light_sleep_duration")),
        "efficiency": p.get("efficiency"),
        "avg_sleep_hr": p.get("average_heart_rate") or None,
        "lowest_sleep_hr": p.get("lowest_heart_rate"),
        "avg_hrv": p.get("average_hrv"),
        "sleep_stages": p.get("sleep_phase_5_min"),
        "bedtime": p.get("bedtime_start"),
        "wake_time": p.get("bedtime_end"),
    }


def fetch(start, end, token):
    """Return (daily, intraday) for days in [start, end), each keyed by ISO date.

    Nights are dated by the morning you woke up. Oura's activity day, which the
    intraday data uses, runs 4am to 4am.
    """
    daily, intraday, periods = {}, {}, {}
    # Ask for everything at once: each request takes Oura a while to answer
    with ThreadPoolExecutor(max_workers=5) as pool:
        heart_rate = pool.submit(fetch_heart_rate, start, end, token)
        pages = []
        for s, e in chunks(start, end, 90):
            params = {"start_date": s.isoformat(), "end_date": e.isoformat()}
            pages.append({x: pool.submit(get, x, params, token) for x in ENDPOINTS})
        pages = [{x: job.result() for x, job in page.items()} for page in pages]
        samples = heart_rate.result()

    for page in pages:
        for r in page["daily_sleep"]:
            daily.setdefault(r["day"], {})["sleep_score"] = r.get("score")
        for r in page["daily_readiness"]:
            daily.setdefault(r["day"], {}).update(
                readiness_score=r.get("score"),
                temp_deviation=r.get("temperature_deviation"),
            )
        for r in page["daily_activity"]:
            daily.setdefault(r["day"], {}).update(
                active_calories=r.get("active_calories"),
                total_calories=r.get("total_calories"),
                target_calories=r.get("target_calories"),
                activity_score=r.get("score"),
                steps=r.get("steps"),
            )
            met, levels = r.get("met") or {}, r.get("class_5_min") or ""
            items = met.get("items") or []
            if items and met.get("timestamp"):
                if len(levels) < 288:  # Oura pads the rest of today with resting MET
                    items = items[: len(levels) * 5]
                intraday[r["day"]] = {
                    "start": met["timestamp"],
                    "met": [round(v, 1) for v in items],
                    "levels": levels,
                }
        for r in page["sleep"]:
            periods.setdefault(r["day"], {})[r["id"]] = r

    for day, by_id in periods.items():
        daily.setdefault(day, {}).update(main_sleep(list(by_id.values())))
    if not daily:
        return {}, {}

    add_daytime_heart_rate(daily, samples or [])
    all_periods = [p for by_id in periods.values() for p in by_id.values()]
    for day in intraday.values():
        add_sleep_and_heart_rate(day, all_periods, samples)
    first, last = start.isoformat(), end.isoformat()
    return tuple(
        {d: x for d, x in rows.items() if first <= d < last}
        for rows in (daily, intraday)
    )


def add_daytime_heart_rate(daily, samples):
    awake = {}
    for ts, bpm, source in samples:
        if source == "awake":
            awake.setdefault(ts.date().isoformat(), []).append(bpm)
    for day, bpms in awake.items():
        if day in daily:
            daily[day].update(
                day_hr_avg=round(sum(bpms) / len(bpms), 1),
                day_hr_min=min(bpms),
                day_hr_max=max(bpms),
                hr_samples=len(bpms),
            )


def fetch_heart_rate(start, end, token):
    """Return [(local time, bpm, source)], or None if Oura can't provide it."""
    samples = []
    # Run to 4am after the last day, so its activity day is complete
    stop = midnight(end) + dt.timedelta(hours=4)
    for s, e in chunks(start, end, 7):
        params = {
            "start_datetime": midnight(s).isoformat(),
            "end_datetime": (stop if e == end else midnight(e)).isoformat(),
        }
        try:
            rows = get("heartrate", params, token)
        except requests.RequestException as e:
            # Optional: keep everything else, and any heart rate already stored
            logger.error(f"Oura heart rate skipped: {type(e).__name__}")
            return None
        samples += [
            (
                parse_time(r["timestamp"]).astimezone(TIMEZONE),
                r["bpm"],
                r.get("source") or "awake",
            )
            for r in rows
        ]
    return samples


def add_sleep_and_heart_rate(day, periods, samples):
    """Add sleep spans and per-minute heart rate, in minutes from the day's start."""
    start = parse_time(day["start"])
    end = start + dt.timedelta(days=1)
    spans, by_minute = set(), {}
    for ts, bpm, source in samples or []:
        if start <= ts < end:
            by_minute.setdefault(minutes(ts - start), []).append((bpm, source))
    for p in periods:
        if p.get("bedtime_start") and p.get("bedtime_end"):
            a, b = parse_time(p["bedtime_start"]), parse_time(p["bedtime_end"])
            if a < end and b > start:
                spans.add((max(0, minutes(a - start)), min(1440, minutes(b - start))))
    day["sleep"] = [list(span) for span in sorted(spans)]
    if samples is None:
        return

    # The heartrate endpoint has little during sleep: fill gaps from sleep periods
    for p in periods:
        hr = p.get("heart_rate") or {}
        if not hr.get("items") or not hr.get("timestamp"):
            continue
        first = parse_time(hr["timestamp"])
        step = dt.timedelta(seconds=hr.get("interval") or 300)
        for i, bpm in enumerate(hr["items"]):
            ts = first + i * step
            if bpm and start <= ts < end:
                by_minute.setdefault(minutes(ts - start), [(bpm, "sleep")])
    ordered = sorted(by_minute.items())
    day["hr"] = {
        "m": [m for m, _ in ordered],
        "bpm": [round(sum(b for b, _ in v) / len(v)) for _, v in ordered],
        "src": "".join(source_code(v) for _, v in ordered),
    }


def source_code(values):
    codes = {SOURCE_CODES.get(source, "a") for _, source in values}
    return next((c for c in "wsr" if c in codes), "a")
