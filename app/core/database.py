import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not configured.")

if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgresql://",
        "postgresql+psycopg://",
        1
    )

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False
)


def get_db():
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()


def test_connection():
    with engine.connect() as connection:
        result = connection.execute(text("SELECT 1"))
        return result.scalar_one()


from app.models.user import User
from app.models.kyc import KYC
from app.models.webhook_event import WebhookEvent
from app.models.wallet import Wallet
from app.models.beneficiary import Beneficiary
from app.models.split_rule import SplitRule
from app.models.ledger import LedgerAccount, LedgerTransaction, LedgerEntry

from app.models.salary_receipt import SalaryReceipt
from app.models.salary_allocation import SalaryAllocationExecution, SalaryAllocation
from app.models.salary_recovery_audit import SalaryReceiptRecoveryAudit
from app.models.beneficiary_transfer import BeneficiaryTransfer
from app.models.email_action_token import EmailActionToken
from app.models.notification_outbox import NotificationOutbox
