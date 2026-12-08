
from fastapi import FastAPI

from app.api.auth import router as auth_router
from app.api.kyc import router as kyc_router


app = FastAPI(
    title="PaySplit API",
    description="A fintech salary splitting platform.",
    version="1.0.0"
)


app.include_router(auth_router)
app.include_router(kyc_router)


@app.get("/")
def home():
    return {
        "message": "Welcome to PaySplit API",
        "status": "running"
    }


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": "PaySplit"
    }

