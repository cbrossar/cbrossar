import datetime as dt

from sqlalchemy import func, inspect, text
from sqlalchemy.exc import IntegrityError

from db import Session, engine
from logger import logger
from models import OuraDaily, OuraIntraday
from utils import oura
from utils.oura import TIMEZONE
from utils.telegram import Channel, send_telegram_message

HISTORY_START = dt.date(2026, 12, 1)  # the ring's first data is 2026-12-10
REVISE_DAYS = 3  # Oura revises recent days, so fetch them again each time
LEVELS = ["not worn", "rest", "inactive", "low", "medium", "high"]


def ensure_tables():
    """Create the Oura tables, and add any columns that are new in models.py."""
    for model in (OuraDaily, OuraIntraday):
        model.__table__.create(engine, checkfirst=True)
    existing = {c["name"] for c in inspect(engine).get_columns("oura_daily")}
    with engine.begin() as connection:
        for column in OuraDaily.__table__.columns:
            if column.name not in existing:
                kind = column.type.compile(engine.dialect)
                connection.execute(
                    text(f"ALTER TABLE oura_daily ADD COLUMN {column.name} {kind}")
                )


def upsert(session, model, day, values):
    """Insert or update one day. Values that weren't fetched keep what's stored."""
    row = session.get(model, day)
    if row is None:
        row = model(date=day)
        session.add(row)
    for name, value in values.items():
        setattr(row, name, value)
    row.synced_at = dt.datetime.now(dt.timezone.utc)


def run_oura():
    """Sync from a few days before the last stored day to today (or everything)."""
    ensure_tables()
    today = dt.datetime.now(TIMEZONE).date()
    with Session() as session:
        latest = session.query(func.max(OuraIntraday.date)).scalar()
    start = latest - dt.timedelta(days=REVISE_DAYS) if latest else HISTORY_START
    daily, intraday = oura.fetch(start, today + dt.timedelta(days=1))
    try:
        store(daily, intraday)
    except IntegrityError:  # an overlapping sync added the same new day first
        store(daily, intraday)
    logger.info(f"Oura synced {len(daily)} days from {start}")
    return {"days_synced": len(daily), "latest": get_days()["days"][-1:]}


def run_oura_daily():
    """The daily job's sync. A failure sends an alert but doesn't stop the job."""
    try:
        run_oura()
    except Exception as e:
        logger.error(f"Oura sync error: {type(e).__name__}: {e}")
        send_telegram_message(
            f"🚨 <b>Baton: Oura sync failed</b>\n\n{type(e).__name__}: {e}",
            Channel.BATON,
        )


def store(daily, intraday):
    with Session() as session:
        for model, rows in ((OuraDaily, daily), (OuraIntraday, intraday)):
            for day, values in rows.items():
                upsert(session, model, dt.date.fromisoformat(day), values)
        session.commit()


def parse_day(value):
    try:
        return dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("Dates must look like 2026-12-24")


def get_days(start_date=None, end_date=None, minutes=False):
    """Daily rows for a date range, or the latest day if no dates are given."""
    ensure_tables()
    with Session() as session:
        query = session.query(OuraDaily).order_by(OuraDaily.date)
        if start_date:
            query = query.filter(OuraDaily.date >= parse_day(start_date))
        if end_date:
            query = query.filter(OuraDaily.date <= parse_day(end_date))
        if start_date or end_date:
            rows = query.all()
        else:
            rows = query.order_by(None).order_by(OuraDaily.date.desc()).limit(1).all()
        first, last = session.query(
            func.min(OuraDaily.date), func.max(OuraDaily.date)
        ).one()
        days = [daily_dict(row) for row in rows]
        if minutes:
            for day, row in zip(days, rows):
                day["minutes"] = raw_minutes(session.get(OuraIntraday, row.date))
        return {
            "stored_from": first and first.isoformat(),
            "stored_to": last and last.isoformat(),
            "days": days,
        }


def raw_minutes(row):
    """One day in the format the dashboard's Day view reads."""
    return row and {
        "start": row.start,
        "met": row.met,
        "cls": row.levels,
        "hr": row.hr,
        "sleep": row.sleep or [],
    }


def daily_dict(row):
    out = {c.name: getattr(row, c.name) for c in OuraDaily.__table__.columns}
    out["date"] = row.date.isoformat()
    synced_at = row.synced_at
    if synced_at.tzinfo is None:
        synced_at = synced_at.replace(tzinfo=dt.timezone.utc)
    out["synced_at"] = synced_at.astimezone(TIMEZONE).isoformat(timespec="seconds")
    return out


def get_day_detail(date=None):
    """One activity day (4am to 4am) in 5-minute steps."""
    ensure_tables()
    with Session() as session:
        day = parse_day(date) if date else None
        if day is None:
            day = session.query(func.max(OuraIntraday.date)).scalar()
        row = session.get(OuraIntraday, day) if day else None
        if row is None:
            return {"date": date, "message": "No minute-by-minute data for this day"}
        daily = session.get(OuraDaily, day)
        return day_detail(row, daily.active_calories if daily else None)


def day_detail(row, active_calories):
    start = oura.parse_time(row.start)

    def clock(minute):
        return (start + dt.timedelta(minutes=minute)).strftime("%H:%M")

    # Share out Oura's daily total by how far each minute is above resting MET
    effort = [max(0, m - 1) for m in row.met]
    scale = (active_calories or 0) / (sum(effort) or 1)
    beats = {}
    hr = row.hr or {"m": [], "bpm": [], "src": ""}
    for minute, bpm, source in zip(hr["m"], hr["bpm"], hr["src"]):
        beats.setdefault(minute // 5, []).append((bpm, source))
    lines = []
    for i in range(max(len(row.levels), max(beats, default=-1) + 1)):
        values = beats.get(i, [])
        bpms = [bpm for bpm, _ in values]
        lines.append(
            ",".join(
                str(v)
                for v in (
                    clock(i * 5),
                    round(sum(bpms) / len(bpms)) if bpms else "",
                    max(bpms) if bpms else "",
                    LEVELS[int(row.levels[i])] if i < len(row.levels) else "",
                    round(sum(effort[i * 5 : i * 5 + 5]) * scale, 1),
                    "yes" if any(source == "w" for _, source in values) else "",
                )
            )
        )
    return {
        "date": row.date.isoformat(),
        "starts": row.start,
        "active_calories": active_calories,
        "asleep": [f"{clock(a)}-{clock(b)}" for a, b in row.sleep or []],
        "columns": "time,avg_hr,max_hr,activity,est_active_calories,in_workout",
        "rows": lines,
    }
