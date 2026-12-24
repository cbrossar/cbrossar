import os
from dotenv import load_dotenv
import uvicorn
import db
from fastapi import FastAPI
from routes import router
from oura_mcp import router as oura_router

load_dotenv()

app = FastAPI()
app.include_router(router)
app.include_router(oura_router)


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8080))
    uvicorn.run("app:app", host="0.0.0.0", port=port, reload=False)
