import datetime as dt
import time

from sqlalchemy import func, inspect, text
from sqlalchemy.exc import IntegrityError

from db import Session, engine
from logger import logger
from models import OuraDaily, OuraIntraday, OuraLogin
from utils import oura
from utils.oura import TIMEZONE
from utils.oura_login import access_token, stored_token
from utils.telegram import Channel, send_telegram_message

HISTORY_START = dt.date(2026, 12, 1)  # the ring's first data is 2026-12-10
REVISE_DAYS = 3  # Oura revises recent days, so fetch them again each time
HOURLY_GAP = dt.timedelta(minutes=10)  # skip it if something else just synced
LEVELS = ["not worn", "rest", "inactive", "low", "medium", "high"]

tables_ready = False


def ensure_tables():
    """Create the Oura tables, and add any columns that are new in models.py.

    Only syncs call this, and only the first one after Baton starts does anything,
    so that reading stays fast.
    """
    global tables_ready
    if tables_ready:
        return
    tables = [model.__table__ for model in (OuraDaily, OuraIntraday, OuraLogin)]
    with engine.begin() as connection:
        OuraDaily.metadata.create_all(connection, tables=tables)
        existing = {c["name"] for c in inspect(connection).get_columns("oura_daily")}
        for column in OuraDaily.__table__.columns:
            if column.name not in existing:
                kind = column.type.compile(engine.dialect)
                connection.execute(
                    text(f"ALTER TABLE oura_daily ADD COLUMN {column.name} {kind}")
                )
    tables_ready = True


def upsert(session, model, row, day, values):
    """Insert or update one day. Values that weren't fetched keep what's stored."""
    if row is None:
        row = model(date=day)
        session.add(row)
    for name, value in values.items():
        setattr(row, name, value)
    row.synced_at = dt.datetime.now(dt.timezone.utc)


def run_oura(start_date=None):
    """Sync from a few days before the last stored day to today (or everything).

    A start date fetches older days again, such as to fill in a new column.
    """
    began = time.monotonic()
    asked_from = parse_day(start_date) if start_date else None
    ensure_tables()
    today = dt.datetime.now(TIMEZONE).date()
    with Session() as session:
        latest = session.query(func.max(OuraIntraday.date)).scalar()
        token = stored_token(session)
    token = token or access_token()
    start = latest - dt.timedelta(days=REVISE_DAYS) if latest else HISTORY_START
    if asked_from:
        start = max(HISTORY_START, min(start, asked_from))

    asked = time.monotonic()
    daily, intraday = oura.fetch(start, today + dt.timedelta(days=1), token)
    answered = time.monotonic()

    with Session() as session:
        try:
            store(session, daily, intraday)
        except IntegrityError:  # an overlapping sync added the same new day first
            session.rollback()
            store(session, daily, intraday)
        newest = session.query(OuraDaily).order_by(OuraDaily.date.desc()).first()
        result = {
            "days_synced": len(daily),
            "latest": [daily_dict(newest)] if newest else [],
        }
    total, waiting = time.monotonic() - began, answered - asked
    logger.info(
        f"Oura synced {len(daily)} days from {start} in {total:.1f}s "
        f"(Oura {waiting:.1f}s, database {total - waiting:.1f}s)"
    )
    return result


def run_oura_hourly():
    """The hourly job's sync. A failure is logged but doesn't stop the job.

    If failures last, the daily job's sync sends the alert.
    """
    try:
        ensure_tables()
        with Session() as session:
            last = session.query(func.max(OuraDaily.synced_at)).scalar()
        if last and dt.datetime.now(dt.timezone.utc) - in_utc(last) < HOURLY_GAP:
            logger.info("Oura hourly sync skipped: already synced recently")
            return
        run_oura()
    except Exception as e:
        logger.error(f"Oura hourly sync error: {type(e).__name__}: {e}")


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


def store(session, daily, intraday):
    for model, rows in ((OuraDaily, daily), (OuraIntraday, intraday)):
        days = {dt.date.fromisoformat(day): values for day, values in rows.items()}
        query = session.query(model).filter(model.date.in_(days))
        stored = {row.date: row for row in query}
        for day, values in days.items():
            upsert(session, model, stored.get(day), day, values)
    session.commit()


def parse_day(value):
    try:
        return dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("Dates must look like 2026-12-24")


def get_days(start_date=None, end_date=None, minutes=False):
    """Daily rows for a date range, or the latest day if no dates are given."""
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
    synced_at = in_utc(row.synced_at).astimezone(TIMEZONE)
    out["synced_at"] = synced_at.isoformat(timespec="seconds")
    return out


def in_utc(value):
    """Some databases return times without their time zone, which is always UTC."""
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def get_day_detail(date=None):
    """One activity day (4am to 4am) in 5-minute steps."""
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
