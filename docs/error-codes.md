# Error codes

Every error uses one envelope:

```json
{"error": {"code": "KYC_REQUIRED", "message": "Human readable text", "details": null}}
```

`code` is stable and safe to branch on; `message` may change. `details` carries structured context (field errors, `existing_rule_id`, `available_bps`, `request_id`, ...). Every response also has an `X-Request-ID` header.

| HTTP | Code | Meaning | Raised in |
|---|---|---|---|
| 404 | `NOT_FOUND` | Unknown route. | framework |
| 405 | `METHOD_NOT_ALLOWED` | Wrong HTTP method. | framework |
| 413 | `PAYLOAD_TOO_LARGE` | Request body over MAX_REQUEST_BYTES. | framework |
| 500 | `INTERNAL_ERROR` | Unhandled error; details.request_id identifies it in the logs. | framework |
| 400 | `INVALID_CURRENT_PASSWORD` | Current password is incorrect. | services/auth_service.py |
| 400 | `INVALID_OR_EXPIRED_CODE` | The code is invalid or has expired. | services/auth_service.py |
| 400 | `PASSWORD_UNCHANGED` | New password must be different from the current one. | services/auth_service.py |
| 401 | `INVALID_CREDENTIALS` | Email or password is incorrect. | services/auth_service.py |
| 401 | `INVALID_JOB_SECRET` | Missing or wrong X-Job-Secret header. | routers/jobs.py |
| 401 | `INVALID_REFRESH_TOKEN` | Refresh token is invalid or expired. | services/auth_service.py |
| 401 | `INVALID_TOKEN` | Access token is invalid. | core/deps.py |
| 401 | `NOT_AUTHENTICATED` | Missing bearer token. | core/deps.py |
| 401 | `REFRESH_TOKEN_REUSED` | Refresh token was already used. This session has been signed out. | services/auth_service.py |
| 401 | `TOKEN_EXPIRED` | Access token has expired. | core/deps.py |
| 403 | `ACCOUNT_SUSPENDED` | This account is suspended. | core/deps.py, services/auth_service.py |
| 403 | `EMAIL_NOT_VERIFIED` | Verify your email address to continue. | core/deps.py |
| 403 | `FORBIDDEN` | Admin access required. | core/deps.py |
| 403 | `KYC_ATTEMPTS_EXCEEDED` | Too many verification attempts. Contact support. | services/kyc_service.py |
| 403 | `KYC_REQUIRED` | Verify your identity to continue. | core/deps.py |
| 403 | `SIMULATION_DISABLED` | Simulated pay-ins need a Flutterwave test key. | routers/admin.py |
| 404 | `BENEFICIARY_NOT_FOUND` | Beneficiary not found. | services/beneficiary_service.py |
| 404 | `ISSUE_NOT_FOUND` | Reconciliation issue not found. | services/reconciliation_service.py |
| 404 | `JOB_NOT_FOUND` | No job with that name. | jobs/tasks.py |
| 404 | `NOTIFICATION_NOT_FOUND` | Notification not found. | routers/notifications.py |
| 404 | `PAYIN_NOT_FOUND` | Pay-in not found. | services/admin_service.py |
| 404 | `RULE_NOT_FOUND` | This beneficiary has no split rule. | routers/beneficiaries.py, routers/wallets.py, services/rule_service.py |
| 404 | `SALARY_ACCOUNT_NOT_FOUND` | You don't have a salary account yet. | routers/salary_account.py |
| 404 | `SALARY_DAY_NOT_SET` | Set your expected salary day first. | routers/me.py |
| 404 | `SPLIT_NOT_FOUND` | Split not found. | services/split_service.py |
| 404 | `TRANSACTION_NOT_FOUND` | Transaction not found. | services/transaction_service.py |
| 404 | `TRANSFER_NOT_FOUND` | Transfer not found. | services/transfer_service.py |
| 404 | `USER_NOT_FOUND` | No user with that email. | routers/admin.py, services/admin_service.py |
| 404 | `WALLET_NOT_FOUND` | Wallet not found. | services/wallet_service.py |
| 409 | `BENEFICIARY_EXISTS` | You already saved this account. | services/beneficiary_service.py |
| 409 | `BENEFICIARY_HAS_RULE` | Delete the split rule for this beneficiary first. | services/beneficiary_service.py |
| 409 | `BENEFICIARY_TRANSFER_IN_FLIGHT` | A transfer to this beneficiary is still being processed. | services/beneficiary_service.py |
| 409 | `IDENTITY_IN_USE` | This ID is linked to another PaySplit account. Contact support. | services/kyc_service.py |
| 409 | `INVALID_RULE_STATE` | Can't {action} a {rule.status} rule. | services/rule_service.py |
| 409 | `KYC_ALREADY_APPROVED` | Your identity is already verified. | services/kyc_service.py |
| 409 | `KYC_IDENTITY_REQUIRED` | Submit your ID details before the selfie check. | services/kyc_service.py |
| 409 | `KYC_IN_REVIEW` | Your verification is being reviewed. | services/kyc_service.py |
| 409 | `LEDGER_ALREADY_REVERSED` | This entry has already been reversed. | services/ledger_service.py |
| 409 | `LEDGER_REFERENCE_CONFLICT` | This reference was already used for a different entry. | services/ledger_service.py |
| 409 | `PROFILE_INCOMPLETE` | Complete your profile before verifying your identity. | services/kyc_service.py |
| 409 | `RULE_EXISTS_FOR_DESTINATION` | This destination already has a split rule. | services/rule_service.py |
| 409 | `SALARY_ACCOUNT_REQUIRED` | This user has no active salary account. | services/salary_service.py |
| 409 | `USER_NOT_ELIGIBLE` | This user can't receive a pay-in yet. | routers/admin.py |
| 409 | `WALLET_HAS_RULE` | Delete the split rule for this wallet first. | services/wallet_service.py |
| 409 | `WALLET_NAME_TAKEN` | You already have a wallet with this name. | services/wallet_service.py |
| 409 | `WALLET_NOT_EMPTY` | Move the money out of this wallet before deleting it. | services/wallet_service.py |
| 422 | `ACCOUNT_RESOLUTION_FAILED` | We couldn't find that account. Check the bank and number. | services/beneficiary_service.py |
| 422 | `BANK_UNKNOWN` | Unknown bank code. Pick one from GET /banks. | services/beneficiary_service.py |
| 422 | `COUNTRY_UNSUPPORTED` | Salary accounts are not available for this country. | providers/payments.py, providers/verification.py |
| 422 | `ID_TYPE_UNAVAILABLE` | {data.id_type} verification is not available yet. Use NIN. | services/kyc_service.py |
| 422 | `INSUFFICIENT_FUNDS` | Not enough funds in the source account. | services/ledger_service.py |
| 422 | `INVALID_CURSOR` | The cursor is not valid. | services/transaction_service.py |
| 422 | `INVALID_DATE_RANGE` | `from` must be on or before `to`. | services/statement_service.py |
| 422 | `KYC_NAME_MISMATCH` | The name on your ID must match your PaySplit account name. Contact support to change it. | services/kyc_service.py |
| 422 | `KYC_SUBMISSION_REJECTED` | Your details were rejected by the verification provider.  | services/kyc_service.py |
| 422 | `NIN_MISMATCH` | Enter the NIN you verified your identity with. | services/salary_service.py |
| 422 | `NOTIFICATION_MANDATORY` | Security and money-safety emails can't be turned off. | routers/notifications.py |
| 422 | `NO_ACTIVE_RULES` | Activate at least one split rule first. | services/split_service.py |
| 422 | `NO_UNALLOCATED_FUNDS` | There's no unallocated salary to split. | services/split_service.py |
| 422 | `PERCENTAGE_OVER_100` | Active percentage rules would add up to more than 100%. | services/rule_service.py |
| 422 | `RULE_VALUE_INVALID` | A fixed rule needs fixed_amount and no percentage_bps. | services/rule_service.py |
| 422 | `UNKNOWN_NOTIFICATION_TYPE` | Unknown notification type. | routers/notifications.py |
| 422 | `VALIDATION_ERROR` | Request validation failed | routers/kyc.py |
| 423 | `ACCOUNT_LOCKED` | Too many failed sign-in attempts. Try again later. | services/auth_service.py |
| 429 | `RATE_LIMITED` | Too many requests. Try again later. | core/rate_limit.py |
| 502 | `SALARY_ACCOUNT_FAILED` | The bank partner couldn't create your account. | services/salary_service.py |
| 503 | `JOBS_DISABLED` | JOB_SECRET is not configured. | routers/jobs.py |
| 503 | `KYC_PROVIDER_UNAVAILABLE` | Identity verification is unavailable. Try again shortly. | services/kyc_service.py |
| 503 | `KYC_RESULT_NOT_READY` | The provider has not finished this job yet. | services/kyc_service.py |
| 503 | `PAYMENT_PROVIDER_UNAVAILABLE` | Couldn't reach the bank partner. Try again shortly. | services/beneficiary_service.py, services/salary_service.py |
