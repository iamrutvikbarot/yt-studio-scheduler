import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

import get_youtube_token
import process_and_upload as pau


def _make_fake_youtube(items=None, channels_error=None):
    youtube = MagicMock()
    list_call = youtube.channels.return_value.list.return_value
    if channels_error is not None:
        list_call.execute.side_effect = channels_error
    else:
        list_call.execute.return_value = {"items": items if items is not None else []}

    insert_req = youtube.videos.return_value.insert.return_value
    insert_req.next_chunk.return_value = (None, {"id": "yt_vid_123"})
    return youtube


class ChannelGuardTests(unittest.TestCase):
    def test_verify_channel_matches_id_and_handle(self):
        yt = _make_fake_youtube(
            items=[{
                "id": "UCtarget123",
                "snippet": {"title": "Target Channel", "customUrl": "@TargetHandle"},
            }]
        )
        info_by_id = pau.verify_youtube_channel(yt, "UCtarget123")
        self.assertEqual(info_by_id["id"], "UCtarget123")
        self.assertEqual(info_by_id["title"], "Target Channel")

        info_by_handle = pau.verify_youtube_channel(yt, "@targethandle")
        self.assertEqual(info_by_handle["id"], "UCtarget123")

    def test_verify_channel_raises_on_mismatch(self):
        yt = _make_fake_youtube(
            items=[{
                "id": "UCwrong999",
                "snippet": {"title": "Other Channel", "customUrl": "@OtherHandle"},
            }]
        )
        with self.assertRaises(pau.YouTubeChannelMismatchError) as ctx:
            pau.verify_youtube_channel(yt, "UCtarget123")
        self.assertIn("UCwrong999", str(ctx.exception))
        self.assertIn("Other Channel", str(ctx.exception))

        with self.assertRaises(pau.YouTubeChannelMismatchError):
            pau.verify_youtube_channel(yt, "@targethandle")

    def test_verify_channel_raises_when_no_channel_returned(self):
        yt = _make_fake_youtube(items=[])
        with self.assertRaises(pau.YouTubeChannelMismatchError):
            pau.verify_youtube_channel(yt, "")

    def test_verify_channel_scope_error_behavior(self):
        yt = _make_fake_youtube(channels_error=RuntimeError("HttpError 403: insufficientPermissions"))

        # Without EXPECTED_YT_CHANNEL_ID, legacy youtube.upload-only tokens warn and continue
        self.assertIsNone(pau.verify_youtube_channel(yt, ""))

        # With EXPECTED_YT_CHANNEL_ID set, failure to verify must abort safely
        with self.assertRaises(pau.YouTubeChannelMismatchError):
            pau.verify_youtube_channel(yt, "UCtarget123")

    def test_upload_to_youtube_aborts_before_insert_on_mismatch(self):
        yt = _make_fake_youtube(
            items=[{
                "id": "UCother111",
                "snippet": {"title": "Personal Channel", "customUrl": "@personal"},
            }]
        )
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            tmp.write(b"0" * 2048)
            tmp.flush()
            with patch.object(pau, "YT_REFRESH_TOKEN", "yt_tok"), \
                 patch.object(pau, "YT_CLIENT_ID", "cid"), \
                 patch.object(pau, "EXPECTED_YT_CHANNEL_ID", "UCintended222"):
                with self.assertRaises(pau.YouTubeChannelMismatchError):
                    pau.upload_to_youtube(
                        video_path=tmp.name,
                        title="Test Short",
                        description="Desc",
                        tags="shorts",
                        youtube_client=yt,
                    )
        yt.videos.return_value.insert.assert_not_called()

    def test_upload_merged_video_prefers_separate_gdrive_token(self):
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            tmp.write(b"0" * 2048)
            tmp.flush()
            with patch.object(pau, "GDRIVE_REFRESH_TOKEN", "gdrive_tok"), \
                 patch.object(pau, "GDRIVE_CLIENT_ID", "gdrive_cid"), \
                 patch.object(pau, "GDRIVE_CLIENT_SECRET", "gdrive_sec"), \
                 patch.object(pau, "YT_REFRESH_TOKEN", "yt_brand_tok"), \
                 patch.object(pau, "TARGET_DRIVE_FOLDER_ID", "folder_123"), \
                 patch.object(pau, "Credentials") as mock_creds, \
                 patch.object(pau, "_upload_file_to_drive", return_value="https://drive.google.com/file/d/abc/view") as mock_up:
                url = pau.upload_merged_video(tmp.name, "1", "Test_Reel")

        self.assertEqual(url, "https://drive.google.com/file/d/abc/view")
        mock_creds.assert_called_once()
        self.assertEqual(mock_creds.call_args.kwargs["refresh_token"], "gdrive_tok")
        self.assertEqual(mock_creds.call_args.kwargs["scopes"], ["https://www.googleapis.com/auth/drive"])
        mock_up.assert_called_once()

    def test_process_sheet_aborts_before_touching_rows_on_mismatch(self):
        yt = _make_fake_youtube(
            items=[{
                "id": "UCwrong999",
                "snippet": {"title": "Wrong Channel", "customUrl": "@wrong"},
            }]
        )
        fake_sheet = MagicMock()
        fake_sheet.title = "Shorts"
        fake_sheet.get_all_values.return_value = [
            ["id", "status", "scheduled_time", "video_url", "yt_title"],
            ["1", "PENDING", "2026-11-30 18:00", "https://drive.google.com/file/d/abc/view", "My Short"],
        ]
        fake_spreadsheet = MagicMock()
        fake_spreadsheet.worksheets.return_value = [fake_sheet]
        fake_gc = MagicMock()
        fake_gc.open_by_key.return_value = fake_spreadsheet

        with patch.object(pau, "SHEET_ID", "sheet_123"), \
             patch.object(pau, "SERVICE_ACCOUNT_JSON", '{"type": "service_account"}'), \
             patch.object(pau, "YT_REFRESH_TOKEN", "yt_tok"), \
             patch.object(pau, "YT_CLIENT_ID", "cid"), \
             patch.object(pau, "EXPECTED_YT_CHANNEL_ID", "UCexpected111"), \
             patch.object(pau.gspread, "service_account_from_dict", return_value=fake_gc), \
             patch.object(pau, "get_youtube_client", return_value=yt):
            with self.assertRaises(pau.YouTubeChannelMismatchError):
                pau.process_sheet()

        fake_sheet.update_cell.assert_not_called()

    def test_token_generator_verifies_channel_and_supports_drive_mode(self):
        self.assertIn("https://www.googleapis.com/auth/youtube.upload", get_youtube_token.YT_SCOPES)
        self.assertIn("https://www.googleapis.com/auth/youtube.readonly", get_youtube_token.YT_SCOPES)

        fake_creds = MagicMock(refresh_token="new_yt_refresh_tok")
        buf = io.StringIO()
        with patch("builtins.input", side_effect=["cid_1", "sec_1"]), \
             patch.object(get_youtube_token, "run_oauth_flow", return_value=fake_creds) as mock_flow, \
             patch.object(get_youtube_token, "fetch_authorized_channel", return_value={
                 "id": "UCbrand777",
                 "title": "Brand Channel",
                 "custom_url": "@brand",
             }), \
             redirect_stdout(buf):
            get_youtube_token.generate_refresh_token(drive_only=False)

        out = buf.getvalue()
        mock_flow.assert_called_once_with("cid_1", "sec_1", get_youtube_token.YT_SCOPES)
        self.assertIn("Brand Channel", out)
        self.assertIn("EXPECTED_YT_CHANNEL_ID: UCbrand777", out)
        self.assertIn("YT_REFRESH_TOKEN: new_yt_refresh_tok", out)

        buf_drive = io.StringIO()
        fake_drive_creds = MagicMock(refresh_token="new_drive_tok")
        with patch("builtins.input", side_effect=["cid_2", "sec_2"]), \
             patch.object(get_youtube_token, "run_oauth_flow", return_value=fake_drive_creds) as mock_drive_flow, \
             redirect_stdout(buf_drive):
            get_youtube_token.generate_refresh_token(drive_only=True)

        out_drive = buf_drive.getvalue()
        mock_drive_flow.assert_called_once_with("cid_2", "sec_2", get_youtube_token.GDRIVE_SCOPES)
        self.assertIn("GDRIVE_REFRESH_TOKEN: new_drive_tok", out_drive)


if __name__ == "__main__":
    unittest.main()
