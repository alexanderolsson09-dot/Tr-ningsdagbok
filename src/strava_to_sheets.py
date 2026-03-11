"""Strava -> Google Sheets webhook service.

This service receives Strava webhook events, fetches activity details from the
Strava API, and appends each new activity to Google Sheets while preventing
duplicate rows by activity ID.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests
from flask import Flask, jsonify, request
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build


@dataclass
class Config:
    strava_client_id: str
    strava_client_secret: str
    strava_refresh_token: str
    strava_verify_token: str
    google_sheet_id: str
    google_sheet_name: str
    google_service_account_file: str
    token_store_file: str = "token_store.json"

    @staticmethod
    def from_env() -> "Config":
        required = {
            "STRAVA_CLIENT_ID": os.getenv("STRAVA_CLIENT_ID"),
            "STRAVA_CLIENT_SECRET": os.getenv("STRAVA_CLIENT_SECRET"),
            "STRAVA_REFRESH_TOKEN": os.getenv("STRAVA_REFRESH_TOKEN"),
            "STRAVA_VERIFY_TOKEN": os.getenv("STRAVA_VERIFY_TOKEN"),
            "GOOGLE_SHEET_ID": os.getenv("GOOGLE_SHEET_ID"),
            "GOOGLE_SHEET_NAME": os.getenv("GOOGLE_SHEET_NAME", "Activities"),
            "GOOGLE_SERVICE_ACCOUNT_FILE": os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE"),
        }
        missing = [k for k, v in required.items() if not v]
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")

        return Config(
            strava_client_id=required["STRAVA_CLIENT_ID"] or "",
            strava_client_secret=required["STRAVA_CLIENT_SECRET"] or "",
            strava_refresh_token=required["STRAVA_REFRESH_TOKEN"] or "",
            strava_verify_token=required["STRAVA_VERIFY_TOKEN"] or "",
            google_sheet_id=required["GOOGLE_SHEET_ID"] or "",
            google_sheet_name=required["GOOGLE_SHEET_NAME"] or "Activities",
            google_service_account_file=required["GOOGLE_SERVICE_ACCOUNT_FILE"] or "",
            token_store_file=os.getenv("TOKEN_STORE_FILE", "token_store.json"),
        )


def setup_logging() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )


class StravaClient:
    def __init__(self, config: Config):
        self.config = config
        self.log = logging.getLogger("strava")

    def _load_cached_token(self) -> Optional[Dict[str, Any]]:
        if not os.path.exists(self.config.token_store_file):
            return None
        try:
            with open(self.config.token_store_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            self.log.warning("Could not load cached token: %s", exc)
            return None

    def _save_cached_token(self, token_data: Dict[str, Any]) -> None:
        try:
            with open(self.config.token_store_file, "w", encoding="utf-8") as f:
                json.dump(token_data, f)
        except OSError as exc:
            self.log.warning("Could not save cached token: %s", exc)

    def _token_is_valid(self, token_data: Dict[str, Any]) -> bool:
        expires_at = token_data.get("expires_at")
        if not expires_at:
            return False
        return int(expires_at) > int(time.time()) + 120

    def get_access_token(self) -> str:
        cached = self._load_cached_token()
        if cached and self._token_is_valid(cached):
            return cached["access_token"]

        payload = {
            "client_id": self.config.strava_client_id,
            "client_secret": self.config.strava_client_secret,
            "grant_type": "refresh_token",
            "refresh_token": self.config.strava_refresh_token,
        }
        response = requests.post("https://www.strava.com/oauth/token", data=payload, timeout=20)
        response.raise_for_status()
        token_data = response.json()
        self._save_cached_token(token_data)
        return token_data["access_token"]

    def fetch_activity(self, activity_id: int) -> Dict[str, Any]:
        token = self.get_access_token()
        headers = {"Authorization": f"Bearer {token}"}

        for attempt in range(1, 4):
            try:
                resp = requests.get(
                    f"https://www.strava.com/api/v3/activities/{activity_id}",
                    headers=headers,
                    timeout=20,
                )
                resp.raise_for_status()
                return resp.json()
            except requests.RequestException as exc:
                self.log.warning("Activity fetch attempt %s failed: %s", attempt, exc)
                if attempt == 3:
                    raise
                time.sleep(2**attempt)

        raise RuntimeError("Unexpected error while fetching activity")


class SheetsClient:
    SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

    def __init__(self, config: Config):
        self.config = config
        self.log = logging.getLogger("sheets")
        credentials = Credentials.from_service_account_file(
            config.google_service_account_file,
            scopes=self.SCOPES,
        )
        self.service = build("sheets", "v4", credentials=credentials, cache_discovery=False)

    def ensure_header(self) -> None:
        header = [
            "Activity ID",
            "Date",
            "Activity name",
            "Sport type",
            "Distance (km)",
            "Moving time (min)",
            "Elapsed time (min)",
            "Average speed (km/h)",
            "Max speed (km/h)",
            "Elevation gain (m)",
            "Average heart rate",
            "Max heart rate",
            "Calories",
            "Description",
            "Gear / bike / shoes",
            "Imported at (UTC)",
        ]
        current = self._read_range("A1:P1")
        if not current:
            self._append_rows([header], range_name="A1:P1")

    def _read_range(self, range_name: str) -> List[List[str]]:
        result = (
            self.service.spreadsheets()
            .values()
            .get(
                spreadsheetId=self.config.google_sheet_id,
                range=f"{self.config.google_sheet_name}!{range_name}",
            )
            .execute()
        )
        return result.get("values", [])

    def _append_rows(self, rows: List[List[Any]], range_name: str = "A:P") -> None:
        body = {"values": rows}
        (
            self.service.spreadsheets()
            .values()
            .append(
                spreadsheetId=self.config.google_sheet_id,
                range=f"{self.config.google_sheet_name}!{range_name}",
                valueInputOption="RAW",
                insertDataOption="INSERT_ROWS",
                body=body,
            )
            .execute()
        )

    def has_activity(self, activity_id: int) -> bool:
        values = self._read_range("A2:A")
        return any(row and str(row[0]) == str(activity_id) for row in values)

    def append_activity(self, activity: Dict[str, Any]) -> None:
        row = build_row(activity)
        self._append_rows([row])


def meters_to_km(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    return round(value / 1000, 3)


def mps_to_kmh(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    return round(value * 3.6, 2)


def sec_to_min(value: Optional[int]) -> Optional[float]:
    if value is None:
        return None
    return round(value / 60, 2)


def build_row(activity: Dict[str, Any]) -> List[Any]:
    start_date = activity.get("start_date")
    activity_date = ""
    if start_date:
        activity_date = datetime.fromisoformat(start_date.replace("Z", "+00:00")).date().isoformat()

    gear_name = activity.get("gear", {}).get("name") or activity.get("gear_id") or ""

    return [
        activity.get("id"),
        activity_date,
        activity.get("name", ""),
        activity.get("sport_type", ""),
        meters_to_km(activity.get("distance")),
        sec_to_min(activity.get("moving_time")),
        sec_to_min(activity.get("elapsed_time")),
        mps_to_kmh(activity.get("average_speed")),
        mps_to_kmh(activity.get("max_speed")),
        activity.get("total_elevation_gain"),
        activity.get("average_heartrate"),
        activity.get("max_heartrate"),
        activity.get("calories"),
        activity.get("description", ""),
        gear_name,
        datetime.now(timezone.utc).isoformat(),
    ]


def create_app() -> Flask:
    setup_logging()
    config = Config.from_env()

    app = Flask(__name__)
    log = logging.getLogger("webhook")
    strava_client = StravaClient(config)
    sheets_client = SheetsClient(config)
    sheets_client.ensure_header()

    @app.get("/health")
    def health() -> Any:
        return jsonify({"status": "ok"})

    @app.route("/strava/webhook", methods=["GET", "POST"])
    def strava_webhook() -> Any:
        if request.method == "GET":
            mode = request.args.get("hub.mode")
            verify_token = request.args.get("hub.verify_token")
            challenge = request.args.get("hub.challenge")

            if mode == "subscribe" and verify_token == config.strava_verify_token:
                return jsonify({"hub.challenge": challenge}), 200
            return jsonify({"error": "Verification token mismatch"}), 403

        event = request.get_json(silent=True) or {}
        log.info("Received event: %s", event)

        if event.get("object_type") != "activity" or event.get("aspect_type") != "create":
            return jsonify({"status": "ignored"}), 200

        activity_id = event.get("object_id")
        if not activity_id:
            return jsonify({"status": "missing_activity_id"}), 400

        try:
            if sheets_client.has_activity(activity_id):
                log.info("Duplicate detected for activity_id=%s", activity_id)
                return jsonify({"status": "duplicate"}), 200

            activity = strava_client.fetch_activity(activity_id)
            sheets_client.append_activity(activity)
            log.info("Imported activity_id=%s", activity_id)
            return jsonify({"status": "imported"}), 200
        except requests.HTTPError as exc:
            log.exception("Strava API error while importing %s: %s", activity_id, exc)
            return jsonify({"status": "error", "source": "strava"}), 502
        except Exception as exc:  # broad for webhook stability
            log.exception("Unhandled error while importing %s: %s", activity_id, exc)
            return jsonify({"status": "error", "source": "internal"}), 500

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8080")), debug=False)
