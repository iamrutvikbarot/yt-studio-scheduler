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

    def test_sanitize_youtube_tags_enforces_budget_and_cleans_invalid_chars(self):
        tags = pau.sanitize_youtube_tags("#meesho #kurti #shorts #meesho")
        self.assertEqual(tags, ["meesho", "kurti", "shorts"])

        emoji_tags = pau.sanitize_youtube_tags("meesho kurti 😱, <script>haul</script>, saree ✨, meesho kurti")
        self.assertEqual(emoji_tags, ["meesho kurti", "script haul script", "saree"])

        # Long list must stay within YouTube's 500-char total budget (including quotes for spaces + commas)
        many_tags = ", ".join(f"meesho ethnic wear {idx}" for idx in range(40))
        trimmed = pau.sanitize_youtube_tags(many_tags)
        self.assertGreater(len(trimmed), 10)
        yt_budget_len = sum(len(t) + (2 if " " in t else 0) for t in trimmed) + max(0, len(trimmed) - 1)
        self.assertLessEqual(yt_budget_len, 450)

    def test_upload_to_youtube_retries_without_tags_on_invalid_tags_error(self):
        yt = _make_fake_youtube(
            items=[{
                "id": "UCtarget123",
                "snippet": {"title": "Mayu Barot", "customUrl": "@stylewalimayu"},
            }]
        )
        insert_req = yt.videos.return_value.insert.return_value
        insert_req.next_chunk.side_effect = [
            RuntimeError("HttpError 400 reason: 'invalidTags' The request metadata specifies invalid video keywords."),
            (None, {"id": "yt_recovered_999"}),
        ]

        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            tmp.write(b"0" * 2048)
            tmp.flush()
            with patch.object(pau, "YT_REFRESH_TOKEN", "yt_tok"), \
                 patch.object(pau, "YT_CLIENT_ID", "cid"), \
                 patch.object(pau, "EXPECTED_YT_CHANNEL_ID", "UCtarget123"):
                vid = pau.upload_to_youtube(
                    video_path=tmp.name,
                    title="Test <Short>",
                    description="Desc",
                    tags="fashion, kurti",
                    youtube_client=yt,
                )

        self.assertEqual(vid, "yt_recovered_999")
        self.assertEqual(yt.videos.return_value.insert.call_count, 2)
        second_body = yt.videos.return_value.insert.call_args_list[1].kwargs["body"]
        self.assertNotIn("tags", second_body["snippet"])

    def test_process_sheet_recovers_scheduled_row_missing_yt_link_and_marks_failed_on_yt_error(self):
        yt = _make_fake_youtube(
            items=[{
                "id": "UCtarget123",
                "snippet": {"title": "Mayu Barot", "customUrl": "@stylewalimayu"},
            }]
        )
        fake_sheet = MagicMock()
        fake_sheet.title = "Shorts & Reels Auto Scheduler"
        fake_sheet.get_all_values.return_value = [
            ["id", "status", "scheduled_time", "video_url", "music_url", "yt_title", "yt_link", "ig_id", "fb_id", "log"],
            [
                "7",
                "SCHEDULED",
                "2099-12-01 18:45",
                "https://drive.google.com/file/d/vid1/view",
                "https://drive.google.com/file/d/aud1/view",
                "My Short",
                "",
                "https://drive.google.com/file/d/merged1/view",
                "https://www.facebook.com/reel/123",
                "",
            ],
        ]
        fake_spreadsheet = MagicMock()
        fake_spreadsheet.worksheets.return_value = [fake_sheet]
        fake_gc = MagicMock()
        fake_gc.open_by_key.return_value = fake_spreadsheet

        def _fake_download(url, out_path, sa_info=None):
            with open(out_path, "wb") as f:
                f.write(b"0" * 2048)
            return out_path

        with patch.object(pau, "SHEET_ID", "sheet_123"), \
             patch.object(pau, "SERVICE_ACCOUNT_JSON", '{"type": "service_account"}'), \
             patch.object(pau, "YT_REFRESH_TOKEN", "yt_tok"), \
             patch.object(pau, "YT_CLIENT_ID", "cid"), \
             patch.object(pau, "EXPECTED_YT_CHANNEL_ID", "UCtarget123"), \
             patch.object(pau.gspread, "service_account_from_dict", return_value=fake_gc), \
             patch.object(pau, "get_youtube_client", return_value=yt), \
             patch.object(pau, "download_media", side_effect=_fake_download), \
             patch.object(pau, "merge_audio_and_video", side_effect=lambda v, a, out, vol: v), \
             patch.object(pau, "is_link_live", return_value=True), \
             patch.object(pau, "upload_to_youtube", side_effect=RuntimeError("quotaExceeded")):
            pau.process_sheet()

        # Verify Row #2 was processed and marked FAILED (not SCHEDULED) when YT upload errored
        status_updates = [call.args for call in fake_sheet.update_cell.call_args_list if call.args[1] == 2]
        self.assertEqual(status_updates, [(2, 2, "PROCESSING"), (2, 2, "FAILED")])


if __name__ == "__main__":
    unittest.main()
