import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jdhapi.utils import bluesky


class TestBlueskyLaunch(unittest.TestCase):
    def setUp(self):
        self.tweets_md = "\n".join(
            [
                "Post thread:",
                "1. First post text",
                "2. Second post text",
                "3. Third post text",
            ]
        ).encode("utf-8")
        self.repo_url = "https://github.com/owner/repo"
        self.article_link = "https://example.com/article/pidarticle"

    @patch("jdhapi.utils.bluesky.save_social_media_campaign_in_database")
    @patch("jdhapi.utils.bluesky.time.sleep", return_value=None)
    @patch("jdhapi.utils.bluesky.get_default_branch", return_value="main")
    @patch("jdhapi.utils.bluesky.file_exists", return_value=True)
    @patch("jdhapi.utils.bluesky.fetch_file_bytes")
    @patch("jdhapi.utils.bluesky.Client")
    def test_launch_without_schedule(
        self,
        mock_client_cls,
        mock_fetch_bytes,
        mock_file_exists,
        mock_get_branch,
        mock_sleep,
        mock_save_db,
    ):

        mock_fetch_bytes.return_value = self.tweets_md

        # Create a fake client
        client_inst = Mock()
        client_inst.me = SimpleNamespace(did="did:example")

        create_record_mock = Mock(
            side_effect=[
                SimpleNamespace(
                    uri="at://did:plc:main/app.bsky.feed.post/main", cid="cid-main"
                ),
                SimpleNamespace(
                    uri="at://did:plc:reply-1/app.bsky.feed.post/reply-1",
                    cid="cid-reply-1",
                ),
                SimpleNamespace(
                    uri="at://did:plc:reply-2/app.bsky.feed.post/reply-2",
                    cid="cid-reply-2",
                ),
            ]
        )

        repo_ns = SimpleNamespace(create_record=create_record_mock)
        atproto_ns = SimpleNamespace(repo=repo_ns)
        client_inst.com = SimpleNamespace(atproto=atproto_ns)

        client_inst.upload_blob = Mock(
            return_value=SimpleNamespace(
                blob={
                    "cid": "fake-blob-id",
                    "mimeType": "image/png",
                    "size": 12345,
                    "ref": "https://example.com/og-image.png",
                }
            )
        )

        mock_client_cls.return_value = client_inst

        article_html = (
            "<html><head>"
            '<meta property="og:title" content="Example Title" />'
            '<meta property="og:description" content="Example Description" />'
            '<meta property="og:image" content="https://example.com/og-image.png" />'
            "</head><body>...</body></html>"
        )
        mock_html_resp = Mock(
            status_code=200, text=article_html, headers={"Content-Type": "text/html"}
        )
        mock_img_resp = Mock(
            status_code=200,
            content=b"\x89PNG\r\n\x1a\n...",
            headers={"Content-Type": "image/png"},
        )

        def requests_get_side_effect(url, *args, **kwargs):
            if url.startswith("https://example.com/og-image.png"):
                return mock_img_resp
            if url.startswith("https://example.com/article"):
                return mock_html_resp

            return Mock(status_code=404, text="not found")

        with patch(
            "jdhapi.utils.bluesky.requests.get", side_effect=requests_get_side_effect
        ):
            result = bluesky.launch_social_media_bluesky(
                repo_url=self.repo_url,
                branch="",
                article_link=self.article_link,
                login="user",
                password="pass",
                schedule_main="",
            )

        self.assertIsInstance(result, dict)
        self.assertEqual(result["total_posts"], 3)
        self.assertEqual(result["scheduled_jobs"], 0)
        self.assertEqual(create_record_mock.call_count, 3)

        # Called once — only the root post (index=0) saves to DB
        mock_save_db.assert_called_once()
        _, kwargs = mock_save_db.call_args
        self.assertEqual(kwargs["platform"], "BLUESKY")
        self.assertIsNotNone(kwargs["url"])
        self.assertIsNone(kwargs["scheduled_time"])
        self.assertIsNotNone(kwargs["published_time"])

    @patch("jdhapi.utils.bluesky.save_social_media_campaign_in_database")
    @patch("jdhapi.utils.bluesky.time.sleep", return_value=None)
    @patch("jdhapi.utils.bluesky.get_default_branch", return_value="main")
    @patch("jdhapi.utils.bluesky.file_exists", return_value=True)
    @patch("jdhapi.utils.bluesky.fetch_file_bytes")
    @patch("jdhapi.utils.bluesky.Client")
    def test_launch_with_schedule(
        self,
        mock_client_cls,
        mock_fetch_bytes,
        mock_file_exists,
        mock_get_default_branch,
        mock_sleep,
        mock_save_db,
    ):
        mock_fetch_bytes.return_value = self.tweets_md

        # Mock client
        client_inst = Mock()
        client_inst.me = SimpleNamespace(did="did:example")
        # create_record may not be invoked if all times are in the future
        client_inst.com = SimpleNamespace(
            atproto=SimpleNamespace(repo=SimpleNamespace(create_record=Mock()))
        )
        client_inst.upload_blob = Mock(
            return_value=SimpleNamespace(
                blob={
                    "cid": "fake-blob-id",
                    "mimeType": "image/png",
                    "size": 12345,
                    "ref": "https://example.com/og-image.png",
                }
            )
        )

        mock_client_cls.return_value = client_inst

        # Prepare schedule
        now = datetime.now(timezone.utc)
        times = [
            (now + timedelta(minutes=20)).isoformat(),
            (now + timedelta(minutes=25)).isoformat(),
            (now + timedelta(minutes=30)).isoformat(),
        ]
        schedule_json = json.dumps(times)
        mock_scheduler = Mock()
        added_jobs = []

        def fake_add_job(func, trigger, run_date, args=None):
            job = SimpleNamespace(
                func=func, trigger=trigger, run_date=run_date, args=args
            )
            added_jobs.append(job)
            return job

        mock_scheduler.add_job.side_effect = fake_add_job
        mock_scheduler.add_listener.return_value = None

        with patch(
            "jdhapi.utils.bluesky.get_background_scheduler",
            return_value=mock_scheduler,
        ):
            # Act
            result = bluesky.launch_social_media_bluesky(
                repo_url=self.repo_url,
                branch="",
                article_link=self.article_link,
                login="user",
                password="pass",
                schedule_main=schedule_json,
            )

        self.assertIsInstance(result, dict)
        self.assertEqual(result["total_posts"], 3)
        self.assertEqual(result["scheduled_jobs"], 3)
        self.assertEqual(len(added_jobs), 3)
        for job in added_jobs:
            self.assertTrue(hasattr(job, "run_date"))
            self.assertGreater(job.run_date, now)

        # Called once — only the root post (index=0) saves to DB
        mock_save_db.assert_called_once()
        _, kwargs = mock_save_db.call_args
        self.assertEqual(kwargs["platform"], "BLUESKY")
        self.assertIsNone(kwargs["url"])
        self.assertIsNotNone(kwargs["scheduled_time"])
        self.assertIsNone(kwargs["published_time"])


if __name__ == "__main__":
    unittest.main()


class TestBlueskyVideo(unittest.TestCase):
    video_url = "https://vimeo.com/123456"
    article_link = "https://example.com/article/pid"
    tiny_link = "jdh.org/pid"

    def _vimeo_get(self, url, *args, **kwargs):
        if url == bluesky.VIMEO_OEMBED_URL:
            return Mock(
                status_code=200,
                json=lambda: {
                    "title": "Video title",
                    "description": "Video desc",
                    "thumbnail_url": "https://i.vimeocdn.com/thumb.jpg",
                },
            )
        if url == "https://i.vimeocdn.com/thumb.jpg":
            return Mock(
                status_code=200, content=b"jpg", headers={"Content-Type": "image/jpeg"}
            )
        return Mock(status_code=404)

    def test_fetch_vimeo_metadata(self):
        with patch("jdhapi.utils.bluesky.requests.get", side_effect=self._vimeo_get):
            title, desc, thumb = bluesky.fetch_vimeo_metadata(self.video_url)
        self.assertEqual(
            (title, desc, thumb),
            ("Video title", "Video desc", "https://i.vimeocdn.com/thumb.jpg"),
        )

    def test_fetch_vimeo_metadata_error(self):
        with patch(
            "jdhapi.utils.bluesky.requests.get", return_value=Mock(status_code=404)
        ):
            with self.assertRaises(ValueError):
                bluesky.fetch_vimeo_metadata(self.video_url)

    def test_build_external_embed_uses_video(self):
        client = Mock()
        client.upload_blob.return_value = SimpleNamespace(blob=None)
        with patch("jdhapi.utils.bluesky.requests.get", side_effect=self._vimeo_get):
            embed = bluesky.build_external_embed(
                client, self.article_link, self.video_url
            )
        self.assertEqual(embed.external.uri, self.video_url)
        self.assertEqual(embed.external.title, "Video title")
        client.upload_blob.assert_called_once_with(b"jpg")

    def test_add_link_to_text_facet_offsets(self):
        record = {"text": "Héllo"}
        bluesky.add_link_to_text(record, self.article_link)
        facet = record["facets"][0]["index"]
        encoded = record["text"].encode("utf-8")
        self.assertEqual(
            encoded[facet["byteStart"] : facet["byteEnd"]].decode(), self.tiny_link
        )

    @patch("jdhapi.utils.bluesky.save_social_media_campaign_in_database")
    @patch("jdhapi.utils.bluesky.time.sleep", return_value=None)
    def test_post_item_with_video(self, mock_sleep, mock_save_db):
        client = Mock()
        client.me = SimpleNamespace(did="did:example")
        client.upload_blob.return_value = SimpleNamespace(blob=None)
        client.com.atproto.repo.create_record.return_value = SimpleNamespace(
            uri="at://did:plc:main/app.bsky.feed.post/main", cid="cid"
        )
        with patch("jdhapi.utils.bluesky.requests.get", side_effect=self._vimeo_get):
            bluesky.post_item(
                "pid",
                client,
                "Hello",
                self.article_link,
                index=0,
                video_url=self.video_url,
            )
        record = client.com.atproto.repo.create_record.call_args[0][0]["record"]
        self.assertEqual(record["embed"].external.uri, self.video_url)
        self.assertTrue(record["text"].endswith(self.tiny_link))
        self.assertEqual(len(record["facets"]), 1)


class TestBlueskyNativeVideo(unittest.TestCase):
    video_url = "https://vimeo.com/123456"
    downloads = [
        {"link": "https://dl/sd.mp4", "type": "video/mp4", "size": 1000, "height": 360},
        {"link": "https://dl/hd.mp4", "type": "video/mp4", "size": 5000, "height": 720},
        {
            "link": "https://dl/big.mp4",
            "type": "video/mp4",
            "size": 10**9,
            "height": 1080,
        },
        {
            "link": "https://dl/a.m3u8",
            "type": "application/x-mpegURL",
            "size": 10,
            "height": 1080,
        },
    ]

    def test_parse_vimeo_id(self):
        self.assertEqual(bluesky.parse_vimeo_id("https://vimeo.com/123456"), "123456")
        self.assertEqual(
            bluesky.parse_vimeo_id("https://vimeo.com/123456/abcdef?x=1"), "123456"
        )
        self.assertEqual(
            bluesky.parse_vimeo_id("https://vimeo.com/channels/staff/123456"), "123456"
        )
        with self.assertRaises(ValueError):
            bluesky.parse_vimeo_id("https://example.com/video")

    def test_pick_download_link_best_fitting_mp4(self):
        self.assertEqual(
            bluesky.pick_download_link(self.downloads, 100000), "https://dl/hd.mp4"
        )
        self.assertIsNone(bluesky.pick_download_link(self.downloads, 10))
        self.assertIsNone(bluesky.pick_download_link(None, 100000))

    @patch("jdhapi.utils.bluesky.settings")
    @patch("jdhapi.utils.bluesky.download_video", return_value=b"mp4")
    @patch("jdhapi.utils.bluesky.fetch_vimeo_video")
    def test_build_video_embed(self, mock_fetch, mock_download, mock_settings):
        mock_settings.VIMEO_TOKEN = "token"
        mock_fetch.return_value = {
            "name": "Video title",
            "duration": 20,
            "width": 1920,
            "height": 1080,
            "download": self.downloads,
        }
        client = Mock()
        blob = {
            "$type": "blob",
            "ref": {
                "$link": "bafkreihdwdcefgh4dqkjv67uzcmw7ojee6xedzdetojuzjevtenxquvyku"
            },
            "mimeType": "video/mp4",
            "size": 3,
        }
        client.upload_blob.return_value = SimpleNamespace(blob=blob)

        embed = bluesky.build_video_embed(client, self.video_url)

        mock_download.assert_called_once_with(
            "https://dl/hd.mp4", bluesky.BLUESKY_VIDEO_MAX_BYTES
        )
        client.upload_blob.assert_called_once_with(b"mp4")
        self.assertEqual(embed.alt, "Video title")
        self.assertEqual(embed.aspect_ratio.width, 1920)

    @patch("jdhapi.utils.bluesky.settings")
    @patch("jdhapi.utils.bluesky.fetch_vimeo_video")
    def test_build_video_embed_errors(self, mock_fetch, mock_settings):
        mock_settings.VIMEO_TOKEN = ""
        with self.assertRaises(ValueError):
            bluesky.build_video_embed(Mock(), self.video_url)

        mock_settings.VIMEO_TOKEN = "token"
        mock_fetch.return_value = {"duration": 600, "download": self.downloads}
        with self.assertRaises(ValueError):
            bluesky.build_video_embed(Mock(), self.video_url)

        mock_fetch.return_value = {"duration": 10, "download": None}
        with self.assertRaises(ValueError):
            bluesky.build_video_embed(Mock(), self.video_url)

    @patch("jdhapi.utils.bluesky.build_external_embed", return_value="card")
    @patch("jdhapi.utils.bluesky.build_video_embed", side_effect=ValueError("x"))
    def test_build_main_embed_falls_back_to_card(self, mock_video, mock_card):
        embed = bluesky.build_main_embed(Mock(), "https://a", self.video_url)
        self.assertEqual(embed, "card")
        mock_card.assert_called_once()

    @patch("jdhapi.utils.bluesky.build_video_embed", return_value="video")
    def test_build_main_embed_prefers_video(self, mock_video):
        self.assertEqual(
            bluesky.build_main_embed(Mock(), "https://a", self.video_url), "video"
        )
