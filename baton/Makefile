python = .venv/bin/python

install:
	uv sync --active

run:
	$(python) app.py

health:
	$(python) -c "from runners.health import run_health_check; run_health_check()"

players:
	$(python) -c "from runners.players import run_update_players; run_update_players()"

player-gameweeks:
	$(python) -c "from runners.player_gameweeks import run_player_gameweeks; run_player_gameweeks()"

last-5:
	$(python) -c "from runners.last_5 import run_last_5_points; run_last_5_points()"

reddit-spurs:
	$(python) -c "from runners.reddit_spurs import run_reddit_spurs; run_reddit_spurs()"

teams:
	$(python) -c "from runners.teams import run_teams; run_teams()"

fixtures:
	$(python) -c "from runners.fixtures import run_fixtures; run_fixtures()"

edge-scan:
	$(python) -c "from runners.edge_scan import run_edge_scan; print(run_edge_scan())"

update-db-models:
	$(python) -m sqlacodegen ${DATABASE_URL} --outfile models.py

build:
	gcloud builds submit --tag gcr.io/quixotic-geode-234622/baton

deploy:
	gcloud run deploy baton \
		--image gcr.io/quixotic-geode-234622/baton \
		--platform managed \
		--region us-central1 \
		--allow-unauthenticated \
		--timeout 2000 \
		--memory 512Mi \
		--cpu 1 \
		--min-instances 0 \
		--max-instances 10 \
		--set-secrets=DATABASE_URL=baton-db-url:latest \
		--set-secrets=TELEGRAM_BOT_TOKEN=telegram-baton-bot-token:latest \
		--set-secrets=REDDIT_CLIENT_SECRET=reddit-client-secret:latest \
		--set-secrets=SPOTIFY_SECRETS=spotify-secrets:latest \
		--set-secrets=ODDS_API_KEY=odds-api-key:latest \
		--set-secrets=OURA_SECRETS=oura-secrets:latest

build-and-deploy:
	$(MAKE) build
	$(MAKE) deploy


# Shows what old deploys left behind. "make cleanup-delete" deletes it.
cleanup:
	./scripts/cleanup.sh

cleanup-delete:
	./scripts/cleanup.sh --yes

lint:
	$(python) -m flake8 .

format:
	$(python) -m black .

format-check:
	$(python) -m black . --check

lint-and-format: format lint

db-backup:
	./scripts/backup-db.sh

manager:
	$(python) -c "from runners.manager import run_manager; run_manager()"

spotify:
	$(python) -c "from runners.spotify import run_spotify; run_spotify()"

restore-tables:
	$(python) -c "from runners.restore_tables import run_restore_tables; run_restore_tables()"
