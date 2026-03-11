# Strava → Google Sheets Automation (Webhook-Based)

This project imports every new Strava activity into Google Sheets automatically.

## 1) Approach comparison (short)

### Option A: Python + Strava API + Google Sheets API
- **Pros**: Full control, robust error handling, custom duplicate logic, easy to extend.
- **Cons**: You manage deployment and credentials.
- **Best when**: You want production-grade behavior and maintainability.

### Option B: Google Apps Script
- **Pros**: Easy Google Sheets integration, simple deployment.
- **Cons**: Strava webhook handling and OAuth refresh are less clean; harder to scale/retry.
- **Best when**: You want a lightweight prototype.

### Option C: Zapier / Make
- **Pros**: Fastest setup, little code.
- **Cons**: Ongoing cost, less control, platform lock-in, duplicate logic can be brittle.
- **Best when**: You prefer no-code and accept recurring fees.

## 2) Recommended approach

**Use Python with Strava webhooks + Google Sheets API** (implemented here).

Why webhook over polling?
- **Webhook** sends events near real-time and avoids repeated API polling.
- **Polling** is simpler initially but wastes API calls and can miss edge timing without careful state tracking.

## 3) Google Sheet structure

Create a sheet tab named `Activities` (or set `GOOGLE_SHEET_NAME`):

1. Activity ID
2. Date
3. Activity name
4. Sport type
5. Distance (km)
6. Moving time (min)
7. Elapsed time (min)
8. Average speed (km/h)
9. Max speed (km/h)
10. Elevation gain (m)
11. Average heart rate
12. Max heart rate
13. Calories
14. Description
15. Gear / bike / shoes
16. Imported at (UTC)

The service auto-creates this header if row 1 is empty.

## 4) Credentials and permissions required

## Strava
1. Create a Strava API app at https://www.strava.com/settings/api.
2. Collect:
   - `Client ID`
   - `Client Secret`
3. Generate an athlete `refresh_token` with scope:
   - `activity:read_all`
4. Set a strong `STRAVA_VERIFY_TOKEN` (custom secret string).

## Google
1. In Google Cloud, enable **Google Sheets API**.
2. Create a **Service Account** and download JSON key file.
3. Share your target Google Sheet with the service account email as **Editor**.
4. Store key as `service-account.json` (or use secret manager in production).

## 5) Setup (step-by-step)

1. Clone repository and install dependencies:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

2. Create environment file:

```bash
cp .env.example .env
```

3. Fill `.env` values.

4. Run locally:

```bash
export $(grep -v '^#' .env | xargs)
python -m src.strava_to_sheets
```

5. Expose local webhook URL for testing (example: ngrok):

```bash
ngrok http 8080
```

6. Create Strava webhook subscription:

```bash
curl -X POST "https://www.strava.com/api/v3/push_subscriptions" \
  -F client_id="$STRAVA_CLIENT_ID" \
  -F client_secret="$STRAVA_CLIENT_SECRET" \
  -F callback_url="https://<PUBLIC_URL>/strava/webhook" \
  -F verify_token="$STRAVA_VERIFY_TOKEN"
```

7. Upload a new Strava activity and verify a new row appears in Sheets.

## 6) Deploy (Cloud Run recommended)

1. Build and deploy:

```bash
gcloud builds submit --tag gcr.io/<PROJECT_ID>/strava-sheets
gcloud run deploy strava-sheets \
  --image gcr.io/<PROJECT_ID>/strava-sheets \
  --platform managed \
  --region <REGION> \
  --allow-unauthenticated \
  --set-env-vars STRAVA_CLIENT_ID=...,STRAVA_CLIENT_SECRET=...,STRAVA_REFRESH_TOKEN=...,STRAVA_VERIFY_TOKEN=...,GOOGLE_SHEET_ID=...,GOOGLE_SHEET_NAME=Activities,GOOGLE_SERVICE_ACCOUNT_FILE=/secrets/service-account.json
```

2. Mount service-account JSON as a secret file (recommended), then set `GOOGLE_SERVICE_ACCOUNT_FILE` path.

3. Update Strava subscription callback URL to your Cloud Run URL.

## 7) How duplicate prevention works

- On each `activity.create` event, service reads column `A` (`Activity ID`) and checks if ID already exists.
- If found, event is acknowledged with status `duplicate` and no new row is added.

## 8) Error handling and logging

- Retries Strava activity fetch up to 3 attempts with backoff.
- Returns `502` for Strava-side API failures.
- Returns `500` for internal/unexpected errors.
- Logs all events and import outcomes.

## 9) Testing checklist

1. `GET /health` returns `{"status":"ok"}`.
2. Strava webhook verification (`GET /strava/webhook?...`) returns challenge.
3. Send a sample create event and confirm row append.
4. Re-send same event and verify duplicate suppression.

Sample event test:

```bash
curl -X POST http://localhost:8080/strava/webhook \
  -H "Content-Type: application/json" \
  -d '{"object_type":"activity","aspect_type":"create","object_id":123456789}'
```

## 10) Troubleshooting

- **403 verification mismatch**: `STRAVA_VERIFY_TOKEN` does not match subscription value.
- **No rows added**: ensure sheet is shared with service account email.
- **401 from Strava**: invalid or revoked refresh token; regenerate token.
- **Missing calories/HR/gear**: some activities or privacy settings do not expose all fields.
- **Timeouts**: increase network timeout or verify outbound connectivity.

## 11) Files in this project

- `src/strava_to_sheets.py`: Main webhook service and import logic.
- `requirements.txt`: Python dependencies.
- `.env.example`: Required env variable template.
- `Dockerfile`: Container deployment.
