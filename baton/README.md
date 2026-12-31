# Setup

```bash
# Install uv (if not already installed)
curl -LsSf https://astral.sh/uv/install.sh | sh
source $HOME/.local/bin/env

# Install dependencies and activate virtual environment
uv sync
source .venv/bin/activate

# Run the app
make run
```

# Spotify Refresh Token

Run in browser to get code.
```
https://accounts.spotify.com/authorize?client_id=baac07f1249a49cca7a9d39a92bf25e9&response_type=code&redirect_uri=http%3A%2F%2F127.0.0.1%3A8888%2Fcallback&scope=user-follow-read%20playlist-modify-public%20playlist-modify-private
```

Replace CODE and CLIENT_SECRET below.
Run in shell to get refresh token.
```
curl -X POST "https://accounts.spotify.com/api/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=authorization_code&code=CODE&redirect_uri=http%3A%2F%2F127.0.0.1%3A8888%2Fcallback&client_id=baac07f1249a49cca7a9d39a92bf25e9&client_secret=CLIENT_SECRET"
```

The client secret and refresh token go in the `spotify-secrets` secret as
`SPOTIFY_CLIENT_SECRET=` and `SPOTIFY_REFRESH_TOKEN=` lines.

# Oura

Syncs Oura Ring data in `/beat-hourly`, and serves it to Claude as a custom connector at
`/oura/mcp`. The Oura dashboard also syncs through the connector when it's opened with
old data. `/beat-daily` syncs too, and sends a Telegram alert if that fails. A failed
hourly sync is only logged, so a lasting problem alerts once a day.

Each sync logs how long it took, split into Oura and the database.

The `oura-secrets` secret holds `KEY=value` lines: `OURA_CONNECTOR_KEY` (the connector
sends it as `Authorization: Bearer <key>`), the Oura app's client ID and secret, and the
first login. Baton renews the login by itself after that.

If Telegram says to log in again, run these. The login script keeps the other lines.
```
(umask 077; gcloud secrets versions access latest --secret=oura-secrets > ~/.oura-cloud.env)
python3 ~/Github/oura-dashboard/oura_auth.py ~/.oura-cloud.env
gcloud secrets versions add oura-secrets --data-file=$HOME/.oura-cloud.env
rm ~/.oura-cloud.env
make deploy
```
Then disable the old version, since each active version counts toward the bill.

# Clean up after deploying

`make cleanup` shows what old deploys left behind (Cloud Run revisions, container images
and uploaded source files), and `make cleanup-delete` deletes it. Both keep the live
version and the one before it, to roll back to.
