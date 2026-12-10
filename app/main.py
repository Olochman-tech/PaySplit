from fastapi import FastAPI

from app.api.auth import router as auth_router
from app.api.kyc import router as kyc_router
from app.api.bytid_webhook import router as bytid_webhook_router
from app.api.wallets import router as wallets_router
from app.api.beneficiaries import router as beneficiaries_router
from app.api.split_rules import router as split_rules_router
from app.api.salary import router as salary_router
from app.api.paystack_webhook import router as paystack_webhook_router
from app.api.admin import router as admin_router


app = FastAPI(
    title="PaySplit API",
    description="A fintech salary splitting platform.",
    version="1.0.0"
)


app.include_router(auth_router)
app.include_router(kyc_router)
app.include_router(bytid_webhook_router)
app.include_router(wallets_router)
app.include_router(beneficiaries_router)
app.include_router(split_rules_router)
app.include_router(salary_router)
app.include_router(paystack_webhook_router)
app.include_router(admin_router)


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
