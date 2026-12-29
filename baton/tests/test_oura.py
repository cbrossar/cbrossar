import datetime as dt
import json
import os
import sys
import threading
import time
import types
import unittest
from unittest import mock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# In-memory database in place of db.py, so tests never reach the real one
engine = create_engine(
    "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
)
fake_db = types.SimpleNamespace(engine=engine, Session=sessionmaker(bind=engine))
real_db = sys.modules.get("db")
sys.modules["db"] = fake_db
from runners import oura  # noqa: E402
from utils import oura_login  # noqa: E402
import oura_mcp  # noqa: E402

del sys.modules["db"]
if real_db:
    sys.modules["db"] = real_db

KEY = "test-key"


def call(method, key=KEY, **params):
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return oura_mcp.oura_mcp(message, f"Bearer {key}")


class TestOura(unittest.TestCase):
    def setUp(self):
        oura.tables_ready = False
        secrets = f"OURA_CONNECTOR_KEY={KEY}\n{login()}"
        env = mock.patch.dict(os.environ, {"OURA_SECRETS": secrets})
        env.start()
        self.addCleanup(env.stop)

    def test_rejects_wrong_or_unset_key(self):
        with self.assertRaises(oura_mcp.HTTPException):
            call("tools/list", key="wrong")
        with mock.patch.dict(os.environ, {"OURA_SECRETS": ""}):
            with self.assertRaises(oura_mcp.HTTPException):
                call("tools/list", key="")

    def tool(self, name, **arguments):
        return call("tools/call", name=name, arguments=arguments)["result"]

    def sync(self, steps, hr=None, **arguments):
        day = {
            "start": "2026-12-20T04:00:00-08:00",
            "met": [1.0] * 5 + [3.0] * 5,
            "levels": "13",
            "sleep": [[0, 5]],
        }
        if hr:
            day["hr"] = hr
        daily = {
            "2026-12-20": {
                "steps": steps,
                "active_calories": 50,
                "sleep_stages": "4213",
            }
        }
        fetched = (daily, {"2026-12-20": day})
        with mock.patch.object(oura.oura, "fetch", return_value=fetched) as fetch:
            self.assertFalse(self.tool("sync_oura", **arguments)["isError"])
        return fetch.call_args.args[0]

    def test_sync_and_read_back(self):
        # A table from the first version, with fewer columns, gets upgraded
        with engine.begin() as connection:
            oura.tables_ready = False
            connection.exec_driver_sql("DROP TABLE IF EXISTS oura_daily")
            connection.exec_driver_sql("DROP TABLE IF EXISTS oura_intraday")
            connection.exec_driver_sql(
                "CREATE TABLE oura_daily (date DATE PRIMARY KEY, steps INTEGER, "
                "synced_at DATETIME)"
            )
        hr = {"m": [0, 6, 7], "bpm": [50, 90, 100], "src": "sww"}
        self.assertEqual(self.sync(100, hr), oura.HISTORY_START)
        # The second sync overlaps, updates the row, and keeps stored heart rate
        self.assertEqual(self.sync(200).isoformat(), "2026-12-17")
        # A start date reaches further back, but never skips the recent days
        for asked, start in (("2026-12-10", "2026-12-10"), ("2026-12-19", "2026-12-17")):
            self.assertEqual(self.sync(200, start_date=asked).isoformat(), start)

        data = json.loads(self.tool("get_oura_data")["content"][0]["text"])
        self.assertEqual([d["steps"] for d in data["days"]], [200])
        self.assertEqual(data["days"][0]["sleep_stages"], "4213")
        self.assertNotIn("minutes", data["days"][0])
        raw = self.tool("get_oura_data", start_date="2026-12-20", minutes=True)
        minutes = json.loads(raw["content"][0]["text"])["days"][0]["minutes"]
        self.assertEqual((minutes["cls"], minutes["hr"]), ("13", hr))
        ranged = self.tool("get_oura_data", start_date="2026-12-21")
        self.assertEqual(json.loads(ranged["content"][0]["text"])["days"], [])
        detail = json.loads(self.tool("get_oura_day")["content"][0]["text"])
        self.assertEqual(
            detail["rows"],
            ["04:00,50,50,rest,0.0,", "04:05,95,100,low,50.0,yes"],
        )
        self.assertEqual(detail["asleep"], ["04:00-04:05"])

    def test_hourly_sync_skips_when_just_synced(self):
        oura.ensure_tables()
        for minutes_ago, synced in ((15, True), (5, False)):
            now = dt.datetime.now(dt.timezone.utc)
            at = now - dt.timedelta(minutes=minutes_ago)
            with oura.Session() as session:
                session.query(oura.OuraDaily).delete()
                session.add(oura.OuraDaily(date=at.date(), synced_at=at))
                session.commit()
            with mock.patch.object(oura, "run_oura", side_effect=ValueError) as run:
                oura.run_oura_hourly()  # doesn't raise, so the hourly job carries on
            self.assertEqual(run.called, synced)

    def test_fetches_in_parallel(self):
        together = threading.Barrier(5, timeout=5)  # breaks unless all 5 arrive

        def respond(endpoint, params, token):
            together.wait()
            return [{"day": "2026-12-20", "score": 80}] if "daily" in endpoint else []

        with mock.patch.object(oura.oura, "get", side_effect=respond):
            days = dt.date(2026, 12, 20), dt.date(2026, 12, 21)
            daily, _ = oura.oura.fetch(*days, "a0")
        self.assertEqual(daily["2026-12-20"]["readiness_score"], 80)

    def test_stages_come_from_the_main_sleep(self):
        night = {"type": "long_sleep", "sleep_phase_5_min": "4213"}
        nap = {"type": "sleep", "total_sleep_duration": 9, "sleep_phase_5_min": "22"}
        self.assertEqual(oura.oura.main_sleep([nap, night])["sleep_stages"], "4213")
        self.assertIsNone(oura.oura.main_sleep([{}])["sleep_stages"])

    def test_errors(self):
        bad = self.tool("get_oura_data", start_date="yesterday")
        self.assertTrue(bad["isError"])
        self.assertIn("Dates must look like", str(bad))
        with mock.patch.object(oura.oura, "fetch", side_effect=ValueError("secret")):
            result = self.tool("sync_oura")
        self.assertTrue(result["isError"])
        self.assertNotIn("secret", str(result))


def login(refresh="r0", access="a0", days=30):
    expires = int(time.time() + days * 86400)
    return (
        f"OURA_CLIENT_ID=id\nOURA_CLIENT_SECRET=shh\nOURA_TOKEN={access}\n"
        f"OURA_REFRESH_TOKEN={refresh}\nOURA_TOKEN_EXPIRES={expires}\n"
    )


class TestOuraLogin(unittest.TestCase):
    def setUp(self):
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE IF EXISTS oura_login")
        oura.tables_ready = False
        oura.ensure_tables()
        self.used = []
        self.status = 200
        for patch in (
            mock.patch.object(oura_login.requests, "post", side_effect=self.renew),
            mock.patch.dict(os.environ, {"OURA_SECRETS": login()}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def renew(self, url, data, **kwargs):
        self.assertNotIn(data["refresh_token"], self.used)  # they only work once
        self.used.append(data["refresh_token"])
        n = len(self.used)
        body = {"access_token": f"a{n}", "refresh_token": f"r{n}", "expires_in": 9**7}
        return mock.Mock(status_code=self.status, json=lambda: body)

    def test_fresh_token_is_not_renewed(self):
        self.assertEqual(oura_login.access_token(), "a0")
        self.assertEqual(self.used, [])

    def test_renews_near_expiry_and_saves_encrypted(self):
        os.environ["OURA_SECRETS"] = login(days=0.5)
        self.assertEqual(oura_login.access_token(), "a1")
        self.assertEqual(oura_login.access_token(), "a1")
        self.assertEqual(oura_login.access_token(rejected="a1"), "a2")
        self.assertEqual(self.used, ["r0", "r1"])
        # Someone else already replaced the token this sync was refused with
        self.assertEqual(oura_login.access_token(rejected="a1"), "a2")
        with fake_db.Session() as session:
            # With its quotes, since encrypted text can contain r2 by chance
            self.assertNotIn('"r2"', session.get(oura_login.OuraLogin, 1).tokens)

    def test_new_login_replaces_stored_tokens(self):
        oura_login.access_token(rejected="a0")
        os.environ["OURA_SECRETS"] = login(refresh="new", access="fresh")
        self.assertEqual(oura_login.access_token(), "fresh")

    def test_expired_login_sends_alert(self):
        self.status = 400
        os.environ["OURA_SECRETS"] = login(days=0)
        with mock.patch.object(oura, "send_telegram_message") as alert:
            oura.run_oura_daily()  # doesn't raise, so the daily job carries on
        self.assertIn("log in again", alert.call_args.args[0])

    def test_refused_token_is_renewed_and_retried(self):
        def respond(url, headers, **kwargs):
            ok = headers["Authorization"] == "Bearer a1"
            response = oura.oura.requests.Response()
            response.status_code = 200 if ok else 401
            response._content = b'{"data": [{"ok": 1}]}'
            return response

        with mock.patch.object(oura.oura.requests, "get", side_effect=respond):
            self.assertEqual(oura.oura.get("sleep", {}, "a0"), [{"ok": 1}])


if __name__ == "__main__":
    unittest.main()
