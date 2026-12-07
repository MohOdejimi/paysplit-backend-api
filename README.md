# PaySplit API

PaySplit gives each user a dedicated salary account. When salary lands, the user's rules split it automatically:
a percentage into savings, a fixed amount for rent, a transfer to a family member, and the rest stays in salary.
Every kobo is tracked in a double-entry ledger, and every provider callback is verified and idempotent.

- **Demo video (Loom):** https://www.loom.com/share/b13aae6878b04e5c884d62bd7cfbf0e4
- **Live API:** https://paysplit-api-8vyu.onrender.com (free tier; the first request after idle takes ~50 s)
- **Swagger UI:** https://paysplit-api-8vyu.onrender.com/docs, spec in [`openapi.json`](openapi.json)
- **Postman:** [`docs/postman_collection.json`](docs/postman_collection.json)
- **Docs:** [tool choices](docs/tool-choices.md),
  [privacy policy](docs/privacy-policy.md)

Everything runs on provider sandboxes. No real money moves.

## Architecture

![Paysplit Architecture](assets/paysplit.png)

Layers, from the outside in:

| Layer | Folder | Responsibility |
|---|---|---|
| Routers | `app/api/routers` | HTTP, auth dependencies, request/response schemas. No business logic. |
| Services | `app/services` | Transactions, locking, state machines, audit logs, notifications. |
| Domain | `app/domain` | Pure code: `Money`, ledger line validation, split planning, salary dates, KYC limits. |
| Providers | `app/providers` | `PaymentProvider`, `VerificationProvider`, `EmailProvider` ports plus Flutterwave, Smile ID, Gmail/Mailjet/SMTP adapters and fakes for tests. |
| Data | `app/db`, `migrations` | SQLAlchemy 2 models and Alembic migrations (run on every deploy). |
| Cross-cutting | `app/core` | Settings, JWT/Argon2, rate limiting, error envelope, request-id middleware, JSON logging, OpenAPI. |

Providers are chosen by the user's country (`NG` → Flutterwave and Smile ID), so another market is a new adapter, not a rewrite.

## The user journey

1. **Register → verify email** (6-digit code, hashed, 15 min, 5 attempts) **→ login** (15 min JWT + rotating refresh token).
2. **KYC:** submit NIN and consent, then a selfie and liveness images. Smile ID's signed webhook decides the result;
   the job is re-fetched from Smile ID before the status changes. Every money endpoint requires `approved`.
3. **Salary account:** a permanent Flutterwave NGN virtual account, created with the NIN checked against KYC.
4. **Wallets and beneficiaries:** savings pots, and bank accounts whose names come from Flutterwave's lookup.
5. **Split rules:** fixed (kobo) or percentage (basis points), priority 1–10, `draft → active ⇄ paused`.
6. **Pay-in:** Flutterwave sends `charge.completed`; we verify it with Flutterwave, record it once, credit salary,
   and run the split.
7. **Split:** wallets are credited in the ledger at once; beneficiary amounts are held in a payable account and
   a transfer is created.
8. **Transfer:** sent to Flutterwave with a fixed reference, retried with backoff, settled or reversed by webhook,
   and checked by reconciliation.
9. **History:** dashboard, transactions, receipts and statements are all read from the ledger.

## Money model

- **Integer minor units.** `amount: 60000000` with `currency: "NGN"` is ₦600,000.00. There are no floats anywhere;
  Flutterwave's decimal naira is converted at the adapter boundary.
- **Double-entry ledger.** Each movement is a `journal_entry` with `postings` that sum to zero per currency.

  | Event | Debit (−) | Credit (+) |
  |---|---|---|
  | Salary received | `external_world` | user `salary` |
  | Split to a wallet | `salary` | `wallet` |
  | Split to a beneficiary (held) | `salary` | `beneficiary_payable` |
  | Transfer succeeded | `beneficiary_payable` | `external_world` |
  | Transfer failed | `beneficiary_payable` | `salary` |
  | Transfer reversed after success | `external_world` | `salary` |
  | Wallet → salary | `wallet` | `salary` |

- **Immutable.** Postings and entries are never updated or deleted (an ORM flush guard and database triggers reject it);
  corrections are new, linked reversal entries.
- **Balances** are cached on `ledger_accounts.balance`, updated in the same transaction with a guarded
  `UPDATE … WHERE balance + delta >= 0`, so user accounts can never go negative. `GET /admin/ledger/integrity`
  recomputes every balance from postings and checks every entry sums to zero.
- **Rounding.** A percentage rule takes `salary × bps // 10000`, the floor to the kobo, of the **original** salary.
  The total can therefore never exceed the salary, and leftover kobo stay in salary.
- **No partial fulfilment.** Rules run by priority, then creation time. A rule that doesn't fit what's left is
  skipped (`insufficient_funds`) and the next rule is tried. Active percentages are capped at 100% in total.

## Idempotency and concurrency

| Risk | Protection |
|---|---|
| Webhook delivered twice | `webhook_events` unique on provider event id; `incoming_payments` unique on provider reference. |
| Same pay-in split twice | Unique `split_executions.incoming_payment_id`; the run locks the user's salary ledger row (`SELECT … FOR UPDATE`). |
| Two splits in one cycle | Unique automatic split per user per pay cycle (`YYYY-MM` in the user's timezone). |
| Client retries run-now / move-to-salary | Run-now: `Idempotency-Key` header, unique per user on `split_executions`. Move-to-salary: the key is part of the ledger entry reference. The same key returns the first result; the same key with a different amount returns 409. |
| Transfer retried after a timeout | Same `ps_<uuid>` reference on every attempt, and a status lookup before resending. Flutterwave rejects duplicate references. |
| Out-of-order transfer webhooks | Terminal states never move backwards; each event is re-verified with `GET /transfers/{id}`. |
| Cron fires twice | `job_runs` unique on (job, period, subject). |
| Duplicate notification | `notifications.dedupe_key` unique, written in the same transaction as the event. |

Ledger entries also have unique references, so posting the same entry twice returns the original.

## Running locally

Requires Python 3.12+ (Render runs 3.14) and PostgreSQL (or SQLite for tests).

```bash
python -m venv .venv
. .venv/bin/activate            # Windows Git Bash: source .venv/Scripts/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env            # fill in DATABASE_URL and JWT_SECRET at least
alembic upgrade head
python scripts/create_admin.py admin@example.com Ada Admin
uvicorn app.main:app --reload
```

Without `EMAIL_FROM` emails are printed to the console; without provider keys, Flutterwave and Smile ID calls fail with a clear error.

### Environment variables

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | `postgresql+psycopg://…` (Supabase pooler on Render). |
| `JWT_SECRET` | Token signing. Required in production. |
| `PII_SECRET` | Encryption and hashing of ID numbers. Falls back to `JWT_SECRET` when empty; set its own value in production. |
| `ENVIRONMENT` | `production` enables HSTS and refuses to start without `JWT_SECRET`. |
| `FLW_SECRET_KEY`, `FLW_PUBLIC_KEY`, `FLW_WEBHOOK_HASH` | Flutterwave. `FLWSECK_TEST-…` keys enable test-only endpoints. |
| `FLW_TEST_TRANSFER_OUTCOME` | `success` or `failed` for new sandbox transfers. |
| `SMILE_ID_PARTNER_ID`, `SMILE_ID_API_KEY`, `SMILE_ID_CALLBACK_URL`, `SMILE_ID_ENVIRONMENT` | Smile ID. |
| `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN`, `EMAIL_FROM` | Gmail API email (`scripts/gmail_oauth.py` gets the token). Mailjet and SMTP are alternatives. |
| `JOB_SECRET` | Shared secret for `/internal/jobs/*`. Jobs are off while empty. |
| `SENTRY_DSN` | Error monitoring (PII not sent). |
| `CORS_ORIGINS` | Comma-separated browser origins. Empty disables CORS. |
| `MAX_REQUEST_BYTES`, `LOG_LEVEL`, `JSON_LOGS` | Body limit (8 MB), logging. |

### Tests

```bash
pytest                                   # ~250 tests on SQLite, 1-2 min; Postgres-only tests are skipped
TEST_POSTGRES_URL=postgresql+psycopg://postgres:pg@localhost:5432/paysplit pytest   # also runs locking and trigger tests
python scripts/export_api_docs.py        # regenerate openapi.json and the Postman collection
```

Unit tests cover the split engine (including Hypothesis property tests), money, salary dates and provider parsing.
Integration tests cover auth, KYC gates, IDOR on every resource, webhook replays, split and transfer state machines,
ledger invariants, notifications, admin, scheduled jobs and hardening. Postgres tests run concurrent pay-ins and
cron calls in threads and prove nothing runs twice.

## Sandbox values

| What | Value |
|---|---|
| Smile ID approved identity | First name `Amina Fatou`, last name `Clearwater`, any 11-digit NIN, consent `true` |
| Smile ID other outcomes | `Thandiwe Nomsa Fewflags` (needs review), `Fatima Bello Ghostwell` (rejected), `Ngozi Ifeoma Downsworth` (provider error) |
| Liveness images | Any JPEGs work for `/kyc/liveness/upload` (a selfie plus 1-6 liveness images, each under 2 MB), e.g. a phone photo. The sandbox does not compare faces; the result comes from the test identity above. `python scripts/kyc_sample_images.py` writes ready-made ones to `kyc-samples/`. |
| Beneficiary bank account | Access Bank `044`, account `0690000032` (Flutterwave test account) |
| Transfer outcome | `FLW_TEST_TRANSFER_OUTCOME`, or `POST /admin/transfers/{id}/simulate` with `success`, `failed` or `reversed` |

### Simulating a salary pay-in

Flutterwave has no way to fund a test virtual account, so an admin can inject one:

```bash
curl -X POST "$BASE/admin/payins" -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" -d '{"user_id": "<uuid>", "amount": 60000000}'
```

It only works for users who can really receive one (verified email, approved KYC, active salary account; `GET /admin/users`
shows why not), and only with test keys. It builds a `charge.completed` event and sends it through the same webhook
pipeline as a real pay-in (dedupe, ledger, split, transfers, notifications); only Flutterwave's verify call is skipped.
The response contains the resulting split.

## Scheduled jobs

Render's free tier sleeps, so an in-process scheduler would stop with it. A GitHub Actions workflow
(`.github/workflows/scheduled-jobs.yml`) calls `POST /internal/jobs/{name}` every 5 minutes with `X-Job-Secret`:

| Job | Period | Does |
|---|---|---|
| `process_pending_splits` | 5 min | Splits confirmed pay-ins that missed their split. |
| `dispatch_transfers` | 1 min | Sends pending transfers and due retries. |
| `reconcile` | 15 min | Compares transfers and pay-ins with Flutterwave; fixes missed webhooks, flags mismatches. |
| `send_notifications` | 1 min | Emails pending notifications, retrying failures. |
| `upcoming_split_reminders` | 1 h | Emails users the day before their salary date. |
| `monthly_summary` | 1 h | Emails last month's totals once per user. |

## Security

- Argon2id passwords, 15-minute JWTs, rotating refresh tokens with reuse detection, lockout after 5 failed logins,
  rate limits on auth, KYC and exports.
- Every user resource is scoped by owner; another user's id returns 404. A test calls every route without a token.
- NIN/BVN numbers are encrypted (Fernet) and hashed for lookups; only the last 4 digits are ever shown.
  Account numbers are masked in responses and emails.
- Webhooks: Flutterwave `verif-hash` (constant-time compare) and Smile ID HMAC signatures, then re-verification
  with the provider's API.
- Security headers, an 8 MB body limit, a CORS allowlist, JSON logs with request ids and PII redaction,
  one error envelope with documented codes, and Sentry without PII.
- Audit log for logins, sessions, password changes, KYC, rule changes, money movements and admin actions.

## Known limitations

- Pay-ins are simulated (above). Flutterwave's sandbox account-name lookup returns 503, so with test keys a failed
  lookup is saved as "Sandbox Account 0032" (last 4 digits) with `name_verified: false`.
- The sandbox transfer balance is ₦0, so test transfers can stay `NEW` at Flutterwave; use the simulate endpoint.
- Only Nigeria (NGN, NIN through Smile ID) is wired up. BVN needs Smile ID's OTP flow, not built yet.
- GitHub's scheduled workflows can run late, and a free Render instance is slow on its first request after idle.
- Email comes from a Gmail address and may land in spam; production would use a domain with SPF/DKIM.
- No MFA, no frontend. Statements and receipts are generated on request, not stored.
