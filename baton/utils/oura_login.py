"""Keep baton's Oura login working.

Oura refresh tokens work once: each renewal returns a new one that must be saved.
The first login comes from the OURA_SECRETS secret, and renewed tokens are then kept,
encrypted, in the database. Adding a new login to the secret replaces them.
"""

import base64
import datetime as dt
import hashlib
import json
import os
import time

import requests
from cryptography.fernet import Fernet
from sqlalchemy.exc import IntegrityError

from db import Session
from logger import logger
from models import OuraLogin

TOKEN_URL = "https://api.ouraring.com/oauth/token"
RENEW_BEFORE = 24 * 3600  # seconds before the access token expires


class LoginExpired(Exception):
    pass


def read_secret():
    """OURA_SECRETS holds KEY=value lines: the connector key and the Oura login."""
    lines = os.getenv("OURA_SECRETS", "").splitlines()
    return dict(line.strip().split("=", 1) for line in lines if "=" in line)


def cipher(secret):
    key = hashlib.sha256(secret["OURA_CLIENT_SECRET"].encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def seed_id(secret):
    return hashlib.sha256(secret["OURA_REFRESH_TOKEN"].encode()).hexdigest()


def load(row, secret):
    if row is None or row.seed != seed_id(secret):  # first run, or a new login
        return {
            "access": secret["OURA_TOKEN"],
            "refresh": secret["OURA_REFRESH_TOKEN"],
            "expires": int(secret["OURA_TOKEN_EXPIRES"]),
        }
    return json.loads(cipher(secret).decrypt(row.tokens.encode()))


def usable(tokens, rejected):
    fresh = tokens["expires"] - time.time() > RENEW_BEFORE
    return fresh and tokens["access"] != rejected


def stored_token(session):
    """The current access token, or None if it needs renewing."""
    tokens = load(session.get(OuraLogin, 1), read_secret())
    return tokens["access"] if usable(tokens, None) else None


def access_token(rejected=None):
    """A working access token. Pass one Oura refused to force a renewal."""
    secret = read_secret()
    with Session() as session:
        tokens = load(session.get(OuraLogin, 1), secret)
        if usable(tokens, rejected):
            return tokens["access"]
    add_row()
    with Session() as session:
        # Lock, then look again: another sync may have just renewed it
        row = session.get(OuraLogin, 1, with_for_update=True)
        tokens = load(row, secret)
        if not usable(tokens, rejected):
            box = cipher(secret)
            box.encrypt(b"")  # fail here, not after using up the refresh token
            tokens = renew(tokens["refresh"], secret)
            row.seed = seed_id(secret)
            row.tokens = box.encrypt(json.dumps(tokens).encode()).decode()
            row.updated_at = dt.datetime.now(dt.timezone.utc)
            session.commit()
            logger.info("Oura login renewed")
        return tokens["access"]


def add_row():
    """Make sure there is a row to lock."""
    with Session() as session:
        if session.get(OuraLogin, 1) is None:
            now = dt.datetime.now(dt.timezone.utc)
            session.add(OuraLogin(id=1, seed="", tokens="", updated_at=now))
            try:
                session.commit()
            except IntegrityError:
                session.rollback()  # another sync added it first


def renew(refresh_token, secret):
    response = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": secret["OURA_CLIENT_ID"],
            "client_secret": secret["OURA_CLIENT_SECRET"],
        },
        headers={"User-Agent": "Baton/1.0"},
        timeout=30,
    )
    if response.status_code in (400, 401):
        raise LoginExpired("Oura needs you to log in again. See baton/README.md.")
    response.raise_for_status()
    body = response.json()
    return {
        "access": body["access_token"],
        "refresh": body["refresh_token"],
        "expires": int(time.time()) + int(body["expires_in"]),
    }
