# MyCents FastAPI server

The server verifies Firebase ID tokens, forwards receipt images to the private extraction API, categorizes the reviewed items and saves expenses in Supabase Postgres. This guide covers a Windows development instance with the existing MyCents infrastructure and GPU engine.

For the complete installation sequence, including the emulator and the final receipt check, follow the [Flutter walkthrough](https://github.com/MyCents-App/client). This guide expands steps 3–5 and describes what to check while the app runs.

## Prerequisites

- Git, PowerShell, uv and Python 3.12. The project accepts Python 3.12 or 3.13 and includes a `uv.lock` file.
- Access to the **existing demo environment**. Obtain the team's backend environment file, Firebase Admin service account and the matching local engine key through a private channel.
- Existing Supabase Postgres with the MyCents schema, reference data and `pg_trgm` available to the configured database role. Use the supplied database connection details.
- An installed [GPU engine](https://github.com/MyCents-App/engine) with Surya OCR, the trained Qwen3.5-2B joint adapter and its authenticated launcher. The reference system uses an RTX 5070.

This procedure has no database provisioning step. Do not run seed scripts, apply migrations, reset data or deploy a new service. Use a dedicated test account in an environment that permits normal application writes, including catalog learning.

## Get the code

If you already cloned both repositories in the client walkthrough, skip the clone command. When following documentation branches, use the pair of clone commands from that client README. For a standalone default-branch installation, start in a parent folder and run the following.

```powershell
git clone https://github.com/MyCents-App/server.git server
```

## Start the GPU services

In a separate PowerShell window, substitute your installation directory if needed.

```powershell
Set-Location D:\Documents\MyCentEngine
.\train\run_demo.bat
```

This launcher starts OCR on port 8001, the authenticated API on port 8000 and a public ngrok tunnel. Check that tunneling is permitted and the key is configured before launching. Keep the private windows out of any recording. FastAPI uses the local URL.

If the API logs a warm-up failure involving `inductor::_alloc_from_pool`, close the three demo windows. Apply these process-local settings in the launcher terminal and start the same batch file again. This keeps CUDA and the trained weights in use while disabling compilation for the session.

```powershell
$env:TORCH_COMPILE_DISABLE = '1'
$env:UNSLOTH_COMPILE_DISABLE = '1'
.\train\run_demo.bat
```

After warm-up, run these checks in a monitoring terminal.

```powershell
$engine = Invoke-RestMethod http://127.0.0.1:8000/ready
$engine | Select-Object model_loaded, ocr_reachable, auth_enabled, ok
$engine.checkpoint -replace '^.*[\\/]checkpoints[\\/]', ''
Invoke-RestMethod http://127.0.0.1:8001/health | Select-Object ok, device
nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total --format=csv -l 1
```

The four readiness flags must all be true. Verify the checkpoint path ends in `qwen3.5-2b-joint/checkpoint-125` and OCR reports CUDA. GPU load should rise during extraction. Keep this terminal open while testing.

## Local configuration

In a backend terminal opened at the parent folder, check that the private destinations are ignored.

```powershell
Set-Location .\server
git check-ignore .env secrets/firebase-service-account.json
```

Both paths must appear. In private, copy the existing backend configuration to `.env` in this directory and copy the matching Admin JSON to `secrets/firebase-service-account.json`. Keep the source files unchanged. The Android `google-services.json` belongs in the client.

**Preserve these supplied values.**

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string for the approved database |
| `DB_SEARCH_PATH` | Existing schema and extension resolution settings |
| `FIREBASE_PROJECT_ID` | Project shared by the Admin credential and Android client |
| Existing Supabase and IDEN configuration | Keep the team's provisioned values and client registration |

**Set the following in the private copy.** Replace the placeholder with the exact value in the engine's private `train/.env`. Use one entry per variable. Check for process environment overrides before starting the service.

```dotenv
GOOGLE_APPLICATION_CREDENTIALS=./secrets/firebase-service-account.json
ENGINE_URL=http://127.0.0.1:8000
ENGINE_API_KEY=<same private value as the engine>
ENGINE_TIMEOUT_S=300
BACKUP_ENGINE=off
BACKUP_ENGINE_DELAY_S=0
CATEGORIZE_WITH_ENGINE=1
AUTH_DEV_BYPASS=0
```

The local route handles all scans in this setup. Keep project backup credentials out of the demonstration copy. Under **Profile → Account settings → Your own Gemini key**, use a clean demo installation with no saved key. A phone-supplied key can still select a separate provider when `BACKUP_ENGINE=off`.

## Install and verify the configuration

From the server directory, install the locked dependencies in the project virtual environment.

```powershell
uv sync --locked --python 3.12
uv pip check
```

Check the credential shape, project match, engine settings and effective backup mode **off camera**. This reads local settings without connecting to the database. It prints only a pass or fail result.

```powershell
@'
import json
import sys

try:
    from app.core.config import get_settings
    from app.services.vision_backup import mode
    s = get_settings()
    account = json.loads(s.google_application_credentials.read_text(encoding="utf-8-sig"))
    passed = all([
        account.get("type") == "service_account",
        account.get("project_id") == s.firebase_project_id,
        bool(account.get("private_key") and account.get("client_email")),
        bool(s.database_url and s.firebase_project_id),
        s.engine_url == "http://127.0.0.1:8000",
        bool(s.engine_api_key.strip()),
        s.engine_timeout_s == 300,
        s.backup_engine == "off",
        s.backup_engine_delay_s == 0,
        mode() == "off",
        s.categorize_with_engine,
        not s.auth_dev_bypass,
    ])
except Exception:
    passed = False

if not passed:
    sys.exit("Check the private server configuration before continuing.")
print("Local configuration checks passed.")
'@ | .\.venv\Scripts\python.exe -
```

Compare the two engine keys privately. A successful authenticated request in the app verifies that the server can use its key. Restart FastAPI after any settings change because it caches its configuration.

## Run and check FastAPI

```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 8080
```

Wait for application startup to complete. In another PowerShell terminal, run these checks.

```powershell
$api = 'http://127.0.0.1:8080'
Invoke-RestMethod "$api/health"
$ready = Invoke-RestMethod "$api/health/ready"
$ready | Select-Object ok, auth_dev_bypass
$ready.database | Select-Object pg_trgm_resolves
```

Both endpoints should return `ok=True`. Require `auth_dev_bypass=False` and `pg_trgm_resolves=True` before proceeding. Verify that the protected route rejects anonymous access.

```powershell
try {
    Invoke-RestMethod "$api/api/v1/me" -ErrorAction Stop | Out-Null
    throw 'Unexpected anonymous access'
} catch {
    if ([int]$_.Exception.Response.StatusCode -ne 401) { throw }
    'Anonymous request rejected (401)'
}
```

Return to step 6 of the [client guide](https://github.com/MyCents-App/client) and keep the server running.

## Verify the complete request path

Use the emulator with `adb reverse tcp:8080 tcp:8080` and `flutter run --dart-define=API_BASE_URL=http://127.0.0.1:8080`. Leave IDEN defaults in place. Observe status codes and timestamps privately. Protect tokens, account identifiers, item text, connection strings and tunnel addresses.

| App action | Expected result |
|---|---|
| Continue with Google | Authenticated `GET /api/v1/me` succeeds and may create or update the account |
| Open capture | Authenticated `GET /api/v1/engine/ready` reports the local scanner ready |
| Submit one receipt | `POST /api/v1/engine/extract` succeeds and the local GPU service handles `POST /v1/extract` for the same scan |
| Looks good — Categorize | `POST /api/v1/receipts/categorize` returns 201 and stores a review draft |
| Review & Categorize | User changes can issue `PATCH /api/v1/receipts/{id}/items/{item_id}` |
| Confirm | `POST /api/v1/receipts/{id}/confirm` succeeds and the expense appears in history |
| Reopen the app | One saved purchase remains visible and the matching period totals reconcile |

The client requests learning at confirmation. Manually categorized items can insert or update shared product records. Avoid testing this flow against production. Stop the demo server with Ctrl+C when finished and close the launcher windows, including ngrok.

## Troubleshooting

| Symptom | Action |
|---|---|
| Startup rejects settings | Check `DATABASE_URL`, `FIREBASE_PROJECT_ID` and `GOOGLE_APPLICATION_CREDENTIALS`. Relative credential paths resolve from the server root. |
| Firebase initialization fails | Check the matching Admin JSON, project and private file permissions. Keep authentication enabled. |
| `/health` passes and `/health/ready` returns 503 | Check the approved connection, network and configured search path with the environment owner. Do not change the schema. |
| Authenticated request returns 401 | Check the Google sign-in session, phone configuration and project match. Check the engine key separately for an upstream authentication error. |
| Scan fails or times out | Check both GPU services, key agreement, local URLs and model warm-up. The Flutter scan timeout is 180 seconds. The backend waits up to 300 seconds. |
| Confirmation returns 409 | Resolve uncategorized items in the app. Before resubmitting an interrupted request, look for the original expense. |
