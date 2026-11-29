"""
One-Time YouTube & Google Drive Refresh Token Generator
Run this script locally on your PC once to authorize your intended YouTube channel
(and optionally your personal Google Drive account) for GitHub Secrets.
"""

import argparse
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

YT_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
GDRIVE_SCOPES = [
    "https://www.googleapis.com/auth/drive",
]


def fetch_authorized_channel(creds):
    """Returns metadata dict for the single YouTube channel bound to creds, or None."""
    youtube = build("youtube", "v3", credentials=creds)
    resp = youtube.channels().list(part="id,snippet", mine=True).execute()
    items = resp.get("items") or []
    if not items:
        return None
    ch = items[0]
    snippet = ch.get("snippet") or {}
    return {
        "id": ch.get("id", ""),
        "title": snippet.get("title", "Unknown"),
        "custom_url": snippet.get("customUrl", ""),
    }


def run_oauth_flow(client_id, client_secret, scopes):
    """Runs desktop OAuth consent flow and returns offline credentials."""
    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }
    flow = InstalledAppFlow.from_client_config(client_config, scopes)
    return flow.run_local_server(port=0, prompt="consent", access_type="offline")


def generate_refresh_token(drive_only=False):
    mode_label = "Google Drive OAuth Token Generator" if drive_only else "YouTube OAuth Refresh Token Generator"
    print("=======================================================")
    print(f"   {mode_label} (One-Time)")
    print("=======================================================\n")

    client_id = input("Enter your Google OAuth Client ID: ").strip()
    client_secret = input("Enter your Google OAuth Client Secret: ").strip()

    if drive_only:
        print("\n🌐 A browser tab will open. Sign in with the Google Account that owns your Google Drive folder and click 'Allow'...\n")
        creds = run_oauth_flow(client_id, client_secret, GDRIVE_SCOPES)
        print("\n=======================================================")
        print("✅ SUCCESS! Here are your Google Drive credentials for GitHub Secrets:")
        print("=======================================================")
        print(f"GDRIVE_CLIENT_ID:     {client_id}")
        print(f"GDRIVE_CLIENT_SECRET: {client_secret}")
        print(f"GDRIVE_REFRESH_TOKEN: {creds.refresh_token}")
        print("=======================================================\n")
        print("👉 Add 'GDRIVE_REFRESH_TOKEN' to GitHub Repository Secrets (separate from YT_REFRESH_TOKEN).")
        return

    print("\n⚠️ IMPORTANT: If your Google account manages multiple YouTube channels")
    print("   (Personal + Brand Accounts), pick the EXACT target YouTube channel")
    print("   on Google's channel/account selection screen.\n")
    print("🌐 Opening browser for YouTube authorization...\n")

    creds = run_oauth_flow(client_id, client_secret, YT_SCOPES)

    channel = None
    try:
        channel = fetch_authorized_channel(creds)
    except Exception as exc:
        print(f"⚠️ Could not verify channel details automatically: {exc}")

    print("\n=======================================================")
    print("✅ SUCCESS! Here are your credentials for GitHub Secrets:")
    print("=======================================================")
    if channel:
        handle = f" ({channel['custom_url']})" if channel.get("custom_url") else ""
        print(f"📺 AUTHORIZED CHANNEL:     {channel['title']}{handle}")
        print(f"🆔 EXPECTED_YT_CHANNEL_ID: {channel['id']}")
        print("-------------------------------------------------------")
    else:
        print("⚠️ No YouTube channel was returned for this token. Confirm you picked a YouTube channel, not an empty Google account.")
        print("-------------------------------------------------------")
    print(f"YT_CLIENT_ID:     {client_id}")
    print(f"YT_CLIENT_SECRET: {client_secret}")
    print(f"YT_REFRESH_TOKEN: {creds.refresh_token}")
    print("=======================================================\n")
    print("👉 Verify the 📺 AUTHORIZED CHANNEL above matches the channel you want.")
    print("👉 Add 'YT_REFRESH_TOKEN' to GitHub Secrets, and add 'EXPECTED_YT_CHANNEL_ID' to GitHub Variables/Secrets so the action aborts if the wrong channel is ever authorized.")
    print("💡 To also authorize Google Drive separately without switching channels, run: python get_youtube_token.py --drive")


if __name__ == "__main__":
    arg_parser = argparse.ArgumentParser(description="Generate YouTube or Google Drive OAuth refresh tokens.")
    arg_parser.add_argument(
        "--drive",
        action="store_true",
        help="Generate a separate GDRIVE_REFRESH_TOKEN for Google Drive uploads.",
    )
    args = arg_parser.parse_args()
    generate_refresh_token(drive_only=args.drive)
