"""The Oura connector for Claude (a tiny MCP server)."""

import hmac
import json

from fastapi import APIRouter, Body, Header, HTTPException, Response

from logger import logger
from runners.oura import get_day_detail, get_days, run_oura
from utils.oura_login import read_secret

router = APIRouter()

READ_ONLY = {"readOnlyHint": True}
DATE = {"type": "string", "description": "YYYY-MM-DD"}
MINUTES = {
    "type": "boolean",
    "description": "Adds raw minute-by-minute data, for the dashboard page. To answer "
    "questions about a day, use get_oura_day instead.",
}
TOOLS = {
    "get_oura_data": {
        "run": get_days,
        "description": "Get daily Oura Ring data: sleep (hours, stages, score, "
        "bedtime, heart rate, HRV), readiness, activity (calories, steps, "
        "score) and daytime "
        "heart rate. Give a date range for trends; with no dates, returns the latest "
        "day. Nights are dated by the morning the user woke up. Today is partial. "
        "sleep_stages has one digit per 5 minutes from bedtime: 1 deep, 2 light, "
        "3 REM, 4 awake.",
        "input": {"start_date": DATE, "end_date": DATE, "minutes": MINUTES},
        "annotations": READ_ONLY,
    },
    "get_oura_day": {
        "run": get_day_detail,
        "description": "Get one day in 5-minute steps: heart rate, activity level, "
        "estimated active calories, workouts and sleep times. Oura's day runs 4am to "
        "4am. With no date, returns the latest day.",
        "input": {"date": DATE},
        "annotations": READ_ONLY,
    },
    "sync_oura": {
        "run": run_oura,
        "description": "Fetch the newest data from Oura now and store it. Use when "
        "the user asks to sync or refresh their Oura data. It covers the last few "
        "days; give a start date only to fetch older days again.",
        "input": {"start_date": DATE},
        "annotations": {"destructiveHint": False, "idempotentHint": True},
    },
}


def call_tool(name, arguments):
    tool = TOOLS[name]
    arguments = {k: v for k, v in arguments.items() if k in tool["input"]}
    try:
        text, is_error = json.dumps(tool["run"](**arguments)), False
    except Exception as e:
        logger.error(f"Oura tool {name} failed: {type(e).__name__}: {e}")
        detail = str(e) if str(e).startswith("Dates must") else type(e).__name__
        text, is_error = f"{name} failed: {detail}", True
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


@router.post("/oura/mcp")
def oura_mcp(message: dict = Body(...), authorization: str = Header("")):
    key = read_secret().get("OURA_CONNECTOR_KEY")
    expected = f"Bearer {key}".encode()
    if not key or not hmac.compare_digest(authorization.encode(), expected):
        raise HTTPException(status_code=401, detail="Unauthorized")

    if "id" not in message:  # a notification: nothing to answer
        return Response(status_code=202)

    method, params = message.get("method"), message.get("params") or {}
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    if method == "initialize":
        reply["result"] = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "oura", "version": "0.1.0"},
        }
    elif method == "ping":
        reply["result"] = {}
    elif method == "tools/list":
        reply["result"] = {
            "tools": [
                {
                    "name": name,
                    "description": tool["description"],
                    "inputSchema": {"type": "object", "properties": tool["input"]},
                    "annotations": tool["annotations"],
                }
                for name, tool in TOOLS.items()
            ]
        }
    elif method == "tools/call" and params.get("name") in TOOLS:
        reply["result"] = call_tool(params["name"], params.get("arguments") or {})
    elif method == "tools/call":
        reply["error"] = {"code": -32602, "message": "Unknown tool"}
    else:
        reply["error"] = {"code": -32601, "message": "Method not found"}
    return reply
