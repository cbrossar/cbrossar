from datetime import datetime
from fastapi import APIRouter, HTTPException
from runners.health import run_health_check
from runners.oura import run_oura_daily, run_oura_hourly
from runners.player_gameweeks import run_player_gameweeks
from runners.last_5 import run_last_5_points
from runners.players import run_update_players
from runners.reddit_spurs import run_reddit_spurs
from runners.teams import run_teams
from runners.fixtures import run_fixtures
from runners.spotify import run_spotify
from runners.backup_db import run_backup_db
from runners.edge_scan import run_edge_scan
from utils.telegram import send_telegram_message, Channel
from logger import logger

router = APIRouter()


@router.get("/")
async def health_check():
    try:
        success = run_health_check()
        if not success:
            raise HTTPException(status_code=500, detail="Health check failed")
        return {"status": "healthy"}
    except Exception as e:
        logger.error(f"Health check error: {str(e)}")
        send_telegram_message(
            f"🚨 <b>Baton: Health check failed</b>\n\n{str(e)}", Channel.BATON
        )
        raise HTTPException(status_code=500, detail=str(e))


# Plain "def" runs each job in its own thread, so a long one doesn't block the others
@router.post("/players")
def players():
    try:
        success = run_update_players()
        if not success:
            raise HTTPException(status_code=500, detail="Players update failed")
    except Exception as e:
        logger.error(f"Players error: {str(e)}")
        send_telegram_message(
            f"🚨 <b>Baton: Players update failed</b>\n\n{str(e)}", Channel.BATON
        )
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/player-gameweeks")
def player_gameweeks():
    try:
        success = run_player_gameweeks()
        if not success:
            raise HTTPException(
                status_code=500, detail="Player gameweeks update failed"
            )
        success = run_last_5_points()
        if not success:
            raise HTTPException(status_code=500, detail="Last 5 points update failed")
        return {"status": "success"}
    except Exception as e:
        logger.error(f"Player gameweeks error: {str(e)}")
        send_telegram_message(
            f"🚨 <b>Baton: Player gameweeks update failed</b>\n\n{str(e)}",
            Channel.BATON,
        )
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/reddit-spurs")
def reddit_spurs():
    try:
        success = run_reddit_spurs()
        if not success:
            raise HTTPException(status_code=500, detail="Reddit Spurs update failed")
        return {"status": "success"}
    except Exception as e:
        logger.error(f"Reddit Spurs error: {str(e)}")
        send_telegram_message(
            f"🚨 <b>Baton: Reddit Spurs update failed</b>\n\n{str(e)}", Channel.BATON
        )
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/spotify")
def spotify():
    try:
        success = run_spotify()
        if not success:
            raise HTTPException(status_code=500, detail="Spotify update failed")
        return {"status": "success"}
    except Exception as e:
        logger.error(f"Spotify error: {str(e)}")
        send_telegram_message(
            f"🚨 <b>Baton: Spotify update failed</b>\n\n{str(e)}", Channel.BATON
        )
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/edge-scan")
def edge_scan():
    try:
        return run_edge_scan()
    except Exception as e:
        logger.error(f"Edge scan error: {str(e)}")
        send_telegram_message(
            f"🚨 <b>Baton: Edge scan failed</b>\n\n{str(e)}", Channel.BATON
        )
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/beat-hourly")
def beat_hourly():
    run_oura_hourly()
    try:
        success = run_reddit_spurs()
        if not success:
            raise HTTPException(status_code=500, detail="Reddit Spurs update failed")
        return {"status": "success"}
    except Exception as e:
        logger.error(f"Beat hourly error: {str(e)}")
        send_telegram_message(
            f"🚨 <b>Baton: Beat hourly update failed</b>\n\n{str(e)}", Channel.BATON
        )
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/beat-daily")
def beat_daily():
    run_oura_daily()
    try:
        success = run_teams()
        if not success:
            raise HTTPException(status_code=500, detail="Teams update failed")
        success = run_update_players()
        if not success:
            raise HTTPException(status_code=500, detail="Players update failed")
        success = run_fixtures()
        if not success:
            raise HTTPException(status_code=500, detail="Fixtures update failed")
        success = run_spotify()
        if not success:
            raise HTTPException(status_code=500, detail="Spotify update failed")

        # Only run db backup on Sunday
        is_sunday = datetime.now().weekday() == 6
        if is_sunday:
            success = run_backup_db()
            if not success:
                raise HTTPException(status_code=500, detail="Backup db update failed")

        return {"status": "success"}

    except Exception as e:
        logger.error(f"Beat daily error: {str(e)}")
        send_telegram_message(
            f"🚨 <b>Baton: Beat daily update failed</b>\n\n{str(e)}", Channel.BATON
        )
        raise HTTPException(status_code=500, detail=str(e))

