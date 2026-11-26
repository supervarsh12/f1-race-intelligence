from fastapi import FastAPI

from app.routers.races import router as races_router

app = FastAPI(title="F1 Race Intelligence")
app.include_router(races_router)

@app.get("/")
def home():
    return {"message": "F1 Race Intelligence API is running"}

@app.get("/health")
def health():
    return {"status": "ok", "service": "f1-race-intelligence-api"}