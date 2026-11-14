# Deploying the backend on Render (free)

The backend runs as one Docker container on Render's free plan, in Singapore
next to Supabase. Everything else is already hosted: Supabase (database),
Firebase (Google sign-in, push), IDEN (second sign-in), the GPU engine behind
ngrok. Files: `Dockerfile`, `start.sh`, `.dockerignore`, `render.yaml`.

**Live since 14 Nov 2026:** service `mycents-api` (`srv-dbs1v649v7es73bfld9g`),
https://mycents-api.onrender.com, workspace "KMUTT", deploying `main`. The
pinger (step 6) runs at cron-job.org.

## Why it stays free, and what that costs

- **No card on the Render account.** Without one, going over a monthly limit
  suspends the service until the 1st; nothing is ever billed.
- **750 free instance hours a month per workspace**, and one always-on
  service uses up to 744. This must be the only free service in the
  workspace, with no preview environments.
- **The free instance sleeps after 15 minutes with no inbound request** and
  takes about a minute to wake. An external pinger (step 6) keeps it awake.
- **0.1 CPU, 512 MB.** Enough for a demo-sized user base. Photo rotation for
  the hosted scanners runs off the event loop for this reason
  (`services/vision_backup.py`).
- **Render may restart a free service at any time.** Our own startup at
  0.1 CPU is about a minute (measured 14 Nov 2026 under `--cpus 0.1
  --memory 512m`: ~25 s imports, ~1 s database, ~38 s training the stage-5
  classifier; ~100 MiB resident). Add Render's own spin-up and the first
  request after a restart outlasts the app's 30 s timeout, so it may show
  an error once; a retry works.

## First deploy

1. **Push** this branch (`render.yaml` deploys `branch:`; change that line to
   deploy another one).
2. **Render account.** Sign up at render.com with GitHub. Do not add a
   payment method. Give the Render GitHub app access to `MyCents-App/server`
   (an organisation repo: an org owner may have to approve the app).
3. **Blueprint.** Dashboard -> New -> Blueprint -> pick `MyCents-App/server`.
   Render reads `render.yaml` and asks for every `sync: false` value. Copy
   them from `server/.env`:

   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | Supabase session pooler DSN, as in `.env` |
   | `ENGINE_URL` | The engine's ngrok URL |
   | `ENGINE_API_KEY` | The engine's key |
   | `OPENROUTER_API_KEY` | OpenRouter key (backup scanner) |

   Render only asks for these once, at creation. To change one later, edit
   it under the service's **Environment** tab.
4. **Firebase secret file.** Service -> Environment -> Secret Files -> Add:
   filename `firebase-service-account.json`, contents of
   `server/secrets/firebase-service-account.json`. Render mounts it at
   `/etc/secrets/firebase-service-account.json`, where
   `GOOGLE_APPLICATION_CREDENTIALS` already points.
   (If secret files are unavailable, set `FIREBASE_SERVICE_ACCOUNT_JSON` to
   the file's contents instead; `start.sh` writes it out.)
5. **Deploy and check.** Manual Deploy -> Deploy latest commit. Then:

   ```bash
   curl https://<service>.onrender.com/health          # {"ok":true}
   curl https://<service>.onrender.com/health/ready    # database + pg_trgm
   ```

   The logs should show `firebase admin initialized` and
   `db ready (search_path=public,extensions, pg_trgm ok)`.
6. **Pinger.** At cron-job.org (or UptimeRobot), add a job that GETs
   `https://<service>.onrender.com/health/ready` **every 10 minutes**. It
   keeps the instance awake and, by querying the database, keeps the
   Supabase free project from pausing after a week idle. Don't use GitHub
   Actions' scheduler for this: its runs can be late by more than 15 minutes.
7. **Build the APK against it** (the app falls back to mock data silently
   if `API_BASE_URL` is missing):

   ```bash
   flutter build apk --release \
     --dart-define=API_BASE_URL=https://mycents-api.onrender.com
   ```

   The IDEN client id is built into the app (`lib/config/app_config.dart`)
   and must match `IDEN_CLIENT_ID` here.

## Afterwards

- **Deploys are manual** (`autoDeployTrigger: "off"`): push, then Manual
  Deploy, or from a terminal with the Render CLI (`brew install render`,
  `render login`):

  ```bash
  render deploys create srv-dbs1v649v7es73bfld9g --wait --confirm
  ```

  Every deploy is a restart into a cold start, so don't deploy right before
  a demo, and open `/health/ready` a few minutes beforehand.
- **Changing a setting**: edit it under the service's **Environment** tab,
  then deploy — the running process read its settings at startup, and saving
  did not redeploy it. `server/.env` is local only; Render never reads it.
- **Logs**: the service's Logs tab, or
  `render logs --resources srv-dbs1v649v7es73bfld9g --limit 200`. Pushes log
  as `push sent` / `push skipped`. There is no shell on the free plan.
- **Local run of the same image** (see the header of `Dockerfile`).

## Learned on the first deploy (14 Nov 2026)

- **The first deploy fails, as expected**: `Firebase service account not
  found at /etc/secrets/firebase-service-account.json` until the Secret File
  (step 4) exists. The image itself built fine.
- **Editing a `value:` in `render.yaml` did not change the live service.**
  The Blueprint's later syncs wait for approval (the CLI's `render ea
  blueprints approve` needs the Blueprint id, which the CLI cannot list).
  Change the value in the dashboard as well, then deploy.
- **Supabase after "Restore"**: the pooler answered
  `tenant/user postgres.<ref> not found` for about two minutes, then
  connected. The REST API (`https://<ref>.supabase.co/rest/v1/` → 401 "No
  API key") shows the project itself is up meanwhile.
- **Startup**: ~16 s on Render. Simulated at a strict 0.1 CPU it took ~65 s,
  most of it training the stage-5 classifier at boot — the place to look if
  cold starts ever matter.
