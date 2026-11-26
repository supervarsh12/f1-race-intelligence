from fastapi import FastAPI

app = FastAPI(title="F1 Race Intelligence")

@app.get("/")
def home():
    return {"message": "F1 Race Intelligence API is running"}

@app.get("/health")
def health():
    return {"status": "ok"}