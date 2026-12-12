# PaySplit cURL examples

Set `BASE_URL` to a local or authorized sandbox API URL. These examples use placeholders, not credentials. Do not place real tokens in shell history or shared logs.

```bash
export BASE_URL="http://127.0.0.1:8000"
```

## Register, verify email, and authenticate

```bash
curl -i "$BASE_URL/api/v1/auth/register" \
  -H 'Content-Type: application/json' \
  -d '{"first_name":"Ada","last_name":"Demo","email":"ada@example.test","password":"Use-a-local-test-password","confirm_password":"Use-a-local-test-password"}'

# Obtain the one-time token from the configured test inbox; do not log it.
curl -i "$BASE_URL/api/v1/auth/email-verification/confirm" \
  -H 'Content-Type: application/json' \
  -d '{"token":"<verification-token-from-test-inbox>"}'

curl -i "$BASE_URL/api/v1/auth/login" \
  -H 'Content-Type: application/json' \
  -d '{"email":"ada@example.test","password":"Use-a-local-test-password"}'
```

Use the returned access token as `$TOKEN` in your local shell without printing it. Password recovery uses `POST /api/v1/auth/password-reset/request` with `{"email":"ada@example.test"}`; confirm with the emailed token and new password at `/api/v1/auth/password-reset/confirm`.

```bash
export TOKEN='<local-test-access-token>'
```

## KYC and wallets

```bash
curl -i "$BASE_URL/api/v1/kyc/submit" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"document_type":"BVN"}'

curl -i "$BASE_URL/api/v1/wallets" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"Emergency Fund","category":"Emergency","target_kobo":5000000}'

curl -i "$BASE_URL/api/v1/wallets/<wallet-id>/balance" \
  -H "Authorization: Bearer $TOKEN"

curl -i "$BASE_URL/api/v1/wallets/<wallet-id>/transactions?limit=50&offset=0" \
  -H "Authorization: Bearer $TOKEN"

curl -L "$BASE_URL/api/v1/wallets/<wallet-id>/statement.csv?start_at=2026-01-01T00:00:00Z" \
  -H "Authorization: Bearer $TOKEN" -o wallet-statement.csv
```

KYC requires a functioning Bytid sandbox configuration. Do not spoof provider approval.

## Beneficiaries, split rules, and preview

```bash
curl -i "$BASE_URL/api/v1/beneficiaries" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"Test Landlord","category":"Rent","bank_name":"Sandbox Bank","bank_code":"001","account_number":"<sandbox-10-digit-account-number>"}'

curl -i "$BASE_URL/api/v1/split-rules" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"destination_type":"wallet","destination_id":"<wallet-uuid>","allocation_type":"percentage","value":20,"priority":1}'

curl -i "$BASE_URL/api/v1/split-rules/preview" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"salary_kobo":25000000}'

# Explicit activation; replace <rule-id> with the create response id.
curl -i -X PATCH "$BASE_URL/api/v1/split-rules/<rule-id>/status" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"status":"active"}'
```

## Salary pay-in and histories

```bash
curl -i "$BASE_URL/api/v1/salary/payments" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"amount_naira":250000}'

curl -i "$BASE_URL/api/v1/salary/receipts?limit=20&offset=0" \
  -H "Authorization: Bearer $TOKEN"

curl -i "$BASE_URL/api/v1/salary/receipts?eligible_only=true" \
  -H "Authorization: Bearer $TOKEN"

curl -i "$BASE_URL/api/v1/salary/receipts/<receipt-id>" \
  -H "Authorization: Bearer $TOKEN"

curl -i -X POST "$BASE_URL/api/v1/salary/receipts/<receipt-id>/run-now" \
  -H "Authorization: Bearer $TOKEN"

curl -i "$BASE_URL/api/v1/beneficiaries/<beneficiary-id>/transfers?limit=20" \
  -H "Authorization: Bearer $TOKEN"
```

The payment endpoint initializes a Paystack checkout. Complete payments only in sandbox. Paystack webhooks must have a valid signature and server-side transaction verification; do not synthesize success callbacks. `eligible_only=true` lists only the signed-in user's Paystack-verified receipts with no allocation execution. Run Now accepts no payment details; it processes stored verification evidence once and does not rerun an already-processed receipt.

## Admin views

Use a separately provisioned test administrator token. Admin routes return 403 for ordinary users.

```bash
export ADMIN_TOKEN='<local-test-admin-token>'
curl -i "$BASE_URL/api/v1/admin/summary" -H "Authorization: Bearer $ADMIN_TOKEN"
curl -i "$BASE_URL/api/v1/admin/users?limit=25&offset=0" -H "Authorization: Bearer $ADMIN_TOKEN"
curl -i "$BASE_URL/api/v1/admin/salary-receipts?status=pending" -H "Authorization: Bearer $ADMIN_TOKEN"
curl -i "$BASE_URL/api/v1/admin/transfers?status=uncertain" -H "Authorization: Bearer $ADMIN_TOKEN"
```

## Paystack webhook note

The application verifies the `x-paystack-signature` HMAC-SHA512 over the exact raw request body, then verifies a successful salary transaction with Paystack. Use real sandbox webhook delivery for an end-to-end demonstration. Do not publish a webhook secret or copy one into this document.
