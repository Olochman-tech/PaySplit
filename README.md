# PaySplit

PaySplit is a salary allocation backend API built with Python, FastAPI, PostgreSQL, and SQLAlchemy.

## Features
- User registration and authentication
- KYC integration with Bytid
- Wallet management
- Bank beneficiary management through Paystack
- Configurable salary split rules
- Salary payment initialization and webhook verification
- Allocation engine with priority-based rules
- Automated API documentation through Swagger

## Technology
- Python
- FastAPI
- PostgreSQL
- SQLAlchemy
- Alembic
- Pytest
- Paystack
- Bytid

## Local Setup
1. Clone this repository.
2. Create and activate a Python virtual environment.
3. Install dependencies with `pip install -r requirements.txt`.
4. Configure the required environment variables in a `.env` file.
5. Apply database migrations with `alembic upgrade head`.
6. Start the server with `uvicorn app.main:app --reload`.

## Environment Variables
Configure these locally or in your deployment environment:
- DATABASE_URL
- SECRET_KEY
- PAYSTACK_SECRET_KEY
- BYTID_API_KEY
- BYTID_WEBHOOK_SECRET

Never commit secret credentials.

## API Documentation
When the server is running, visit `/docs` for interactive Swagger documentation.

## Testing
Run the test suite with `pytest`.

## Project Status
Core authentication, KYC foundations, wallets, beneficiaries, split rules, allocation calculations, and salary payment webhook verification are implemented. Ledger accounting and end-to-end automatic split execution remain future work.

## Author
Abu Oloche Samuel
