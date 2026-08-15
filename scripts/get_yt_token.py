"""One-time script to get a YouTube OAuth refresh token.

Usage:
    python scripts/get_yt_token.py path/to/client_secret_*.json

It will open a browser, ask you to sign in with the Google account that owns
the YouTube channel, and print the three values to add to your .env file.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> None:
    if len(sys.argv) != 2:
        print("Usage: python scripts/get_yt_token.py path/to/client_secret_*.json")
        sys.exit(1)

    secret_file = Path(sys.argv[1])
    if not secret_file.exists():
        print(f"File not found: {secret_file}")
        sys.exit(1)

    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        print("Install google-auth-oauthlib first:")
        print("  pip install google-auth-oauthlib")
        sys.exit(1)

    scopes = ["https://www.googleapis.com/auth/youtube.upload"]

    flow = InstalledAppFlow.from_client_secrets_file(str(secret_file), scopes=scopes)

    print("\nA browser window will open. Sign in with the Google account that")
    print("owns your YouTube channel and allow access.\n")

    creds = flow.run_local_server(port=8080, prompt="consent", access_type="offline")

    raw = json.loads(secret_file.read_text())
    installed = raw.get("installed") or raw.get("web", {})

    print("\n--- Add these to your .env ---\n")
    print(f"YT_CLIENT_ID={installed['client_id']}")
    print(f"YT_CLIENT_SECRET={installed['client_secret']}")
    print(f"YT_REFRESH_TOKEN={creds.refresh_token}")
    print("\n------------------------------")
    print("The refresh token does not expire. Keep it secret.")


if __name__ == "__main__":
    main()
