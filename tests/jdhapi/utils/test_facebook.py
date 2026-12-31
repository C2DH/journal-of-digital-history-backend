import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from jdhapi.utils import facebook


class TestFacebookLaunch(unittest.TestCase):
    def setUp(self):
        self.tweets_md = "\n".join(
            [
                "Post thread:",
                "1. First post text",
                "2. Second post text",
                "3. Third post text",
            ]
        ).encode("utf-8")
        self.repo_url = "https://github.com/owner/repo/pidarticle"
        self.article_link = "https://example.com/article"

    @patch("jdhapi.utils.facebook.save_social_media_campaign_in_database")
    @patch("jdhapi.utils.facebook.parse_github_repo_url", return_value=("owner", "repo"))
    @patch("jdhapi.utils.facebook.get_default_branch", return_value="main")
    @patch("jdhapi.utils.facebook.fetch_file_bytes")
    @patch("jdhapi.utils.facebook.parse_tweets_md")
    @patch("jdhapi.utils.facebook.fb_upload_photo")
    @patch("jdhapi.utils.facebook.fb_post_feed")
    def test_launch_without_schedule(
        self,
        mock_post_feed,
        mock_upload_photo,
        mock_parse_md,
        mock_fetch_bytes,
        mock_get_branch,
        mock_parse_repo,
        mock_save_db
    ):
        mock_fetch_bytes.return_value = self.tweets_md
        mock_parse_md.return_value = (["First post text", "Second post text"], [])
        mock_post_feed.return_value = "fake-post-id"
        mock_upload_photo.return_value = "fake-photo-id"

        result = facebook.launch_social_media_facebook(
            repo_url=self.repo_url,
            article_link=self.article_link,
            page_id="fake-page-id",
            access_token="fake-access-token",
        )

        self.assertEqual(result["post_id"], "fake-post-id")
        self.assertIsNone(result["scheduled_time"])
        mock_post_feed.assert_called_once()
        args, kwargs = mock_post_feed.call_args
        self.assertEqual(args[0], "fake-page-id")
        self.assertEqual(args[1], "fake-access-token")
        self.assertEqual(args[2], ["First post text"])
        self.assertEqual(args[3], self.article_link)
        self.assertIsNone(args[4])
        self.assertIsNone(args[5])

        mock_save_db.assert_called_once()
        _, kwargs = mock_save_db.call_args
        self.assertEqual(kwargs["platform"], "FACEBOOK")
        self.assertIsNotNone(kwargs["url"])
        self.assertIsNone(kwargs["scheduled_time"])
        self.assertIsNotNone(kwargs["published_time"])

    @patch("jdhapi.utils.facebook.save_social_media_campaign_in_database")
    @patch("jdhapi.utils.facebook.parse_github_repo_url", return_value=("owner", "repo"))
    @patch("jdhapi.utils.facebook.get_default_branch", return_value="main")
    @patch("jdhapi.utils.facebook.fetch_file_bytes")
    @patch("jdhapi.utils.facebook.parse_tweets_md")
    @patch("jdhapi.utils.facebook.fb_upload_photo")
    @patch("jdhapi.utils.facebook.fb_post_feed")
    def test_launch_with_schedule(
        self,
        mock_post_feed,
        mock_upload_photo,
        mock_parse_md,
        mock_fetch_bytes,
        mock_get_branch,
        mock_parse_repo,
        mock_save_db
    ):
        mock_fetch_bytes.return_value = self.tweets_md
        mock_parse_md.return_value = (["First post text", "Second post text"], [])
        mock_post_feed.return_value = "fake-post-id"
        mock_upload_photo.return_value = "fake-photo-id"

        schedule_main = datetime.now(timezone.utc) + timedelta(hours=1)

        result = facebook.launch_social_media_facebook(
            repo_url=self.repo_url,
            article_link=self.article_link,
            page_id="fake-page-id",
            access_token="fake-access-token",
            schedule_main=[f"{schedule_main}"],
        )

        self.assertEqual(result["post_id"], "fake-post-id")
        self.assertEqual(result["scheduled_time"], schedule_main)
        mock_post_feed.assert_called_once()
        args, kwargs = mock_post_feed.call_args
        self.assertEqual(args[0], "fake-page-id")
        self.assertEqual(args[1], "fake-access-token")
        self.assertEqual(args[2], ["First post text"])
        self.assertEqual(args[3], self.article_link)
        self.assertIsNone(args[4])
        self.assertEqual(args[5], schedule_main)

        mock_save_db.assert_called_once()
        _, kwargs = mock_save_db.call_args
        self.assertEqual(kwargs["platform"], "FACEBOOK")
        self.assertIsNotNone(kwargs["url"])
        self.assertIsNotNone(kwargs["scheduled_time"])
        self.assertIsNotNone(kwargs["published_time"])


class TestFacebookVideo(unittest.TestCase):
    video_url = "https://vimeo.com/123456"
    article_link = "https://example.com/article"
    expected_text = "Hello\nLook for the article link in the comment section."

    @patch("jdhapi.utils.facebook.requests.post")
    def test_fb_post_video(self, mock_post):
        mock_post.return_value = Mock(status_code=200, text="ok")
        mock_post.return_value.json.return_value = {"id": "video-id"}

        video_id = facebook.fb_post_video("page", "token", "desc", "https://dl/a.mp4", 123)

        self.assertEqual(video_id, "video-id")
        args, kwargs = mock_post.call_args
        self.assertTrue(args[0].endswith("/page/videos"))
        self.assertEqual(kwargs["data"]["file_url"], "https://dl/a.mp4")
        self.assertEqual(kwargs["data"]["published"], "false")
        self.assertEqual(kwargs["data"]["scheduled_publish_time"], 123)

    @patch("jdhapi.utils.facebook.requests.post")
    def test_fb_post_video_error(self, mock_post):
        mock_post.return_value = Mock(status_code=400, text="error")
        with self.assertRaises(ValueError):
            facebook.fb_post_video("page", "token", "desc", "https://dl/a.mp4")

    @patch("jdhapi.utils.facebook.settings")
    @patch("jdhapi.utils.facebook.fetch_vimeo_video")
    def test_get_vimeo_download_link(self, mock_fetch, mock_settings):
        mock_settings.VIMEO_TOKEN = "token"
        mock_fetch.return_value = {
            "download": [
                {"link": "https://dl/sd.mp4", "size": 1000, "height": 360},
                {"link": "https://dl/hd.mp4", "size": 5000, "height": 720},
            ]
        }
        self.assertEqual(
            facebook.get_vimeo_download_link(self.video_url), "https://dl/hd.mp4"
        )

    @patch("jdhapi.utils.facebook.settings")
    @patch("jdhapi.utils.facebook.fetch_vimeo_video")
    def test_get_vimeo_download_link_errors(self, mock_fetch, mock_settings):
        mock_settings.VIMEO_TOKEN = ""
        with self.assertRaises(ValueError):
            facebook.get_vimeo_download_link(self.video_url)

        mock_settings.VIMEO_TOKEN = "token"
        mock_fetch.return_value = {"download": []}
        with self.assertRaises(ValueError):
            facebook.get_vimeo_download_link(self.video_url)

    @patch("jdhapi.utils.facebook.fb_post_comment")
    @patch("jdhapi.utils.facebook.fb_post_feed")
    @patch("jdhapi.utils.facebook.fb_post_video", return_value="video-id")
    @patch(
        "jdhapi.utils.facebook.get_vimeo_download_link",
        return_value="https://dl/hd.mp4",
    )
    def test_fb_post_with_video_native(
        self, mock_link, mock_video, mock_feed, mock_comment
    ):
        result = facebook.fb_post_with_video(
            "page", "token", "Hello", self.article_link, self.video_url
        )
        self.assertEqual(result, ("video-id", None))
        args, _ = mock_video.call_args
        self.assertEqual(args[2], self.expected_text)
        self.assertEqual(args[3], "https://dl/hd.mp4")
        mock_feed.assert_not_called()
        mock_comment.assert_called_once_with(
            "video-id",
            "token",
            f"Read the full article on JDH website here : {self.article_link}",
        )

    @patch("jdhapi.utils.facebook.fb_post_comment")
    @patch("jdhapi.utils.facebook.fb_post_feed", return_value="feed-id")
    @patch("jdhapi.utils.facebook.get_vimeo_download_link", side_effect=ValueError("x"))
    def test_fb_post_with_video_falls_back_to_link(
        self, mock_link, mock_feed, mock_comment
    ):
        result = facebook.fb_post_with_video(
            "page", "token", "Hello", self.article_link, self.video_url
        )
        self.assertEqual(result, ("feed-id", None))
        args, _ = mock_feed.call_args
        self.assertEqual(args[2], self.expected_text)
        self.assertEqual(args[3], self.video_url)
        self.assertEqual(mock_comment.call_args[0][0], "feed-id")

    @patch("jdhapi.utils.facebook.fb_post_comment", side_effect=ValueError("x"))
    @patch("jdhapi.utils.facebook.fb_post_video", return_value="video-id")
    @patch("jdhapi.utils.facebook.get_vimeo_download_link", return_value="https://dl/a.mp4")
    def test_fb_post_with_video_comment_failure_is_reported(self, *_mocks):
        result = facebook.fb_post_with_video(
            "page", "token", "Hello", self.article_link, self.video_url
        )
        self.assertEqual(result, ("video-id", "x"))

    @patch("jdhapi.utils.facebook.requests.post")
    def test_fb_post_comment(self, mock_post):
        mock_post.return_value = Mock(status_code=200, text="ok")
        mock_post.return_value.json.return_value = {"id": "comment-id"}
        self.assertEqual(facebook.fb_post_comment("post", "token", "hi"), "comment-id")
        args, kwargs = mock_post.call_args
        self.assertTrue(args[0].endswith("/post/comments"))
        self.assertEqual(kwargs["data"], {"message": "hi"})

    @patch("jdhapi.utils.facebook.requests.post")
    def test_fb_post_comment_error(self, mock_post):
        mock_post.return_value = Mock(status_code=400, text="error")
        with self.assertRaises(ValueError):
            facebook.fb_post_comment("post", "token", "hi")

    def _launch_with_video(self, comment_error):
        with patch("jdhapi.utils.facebook.parse_github_repo_url", return_value=("owner", "repo")), \
            patch("jdhapi.utils.facebook.get_default_branch", return_value="main"), \
            patch("jdhapi.utils.facebook.fetch_file_bytes", return_value=b"md"), \
            patch("jdhapi.utils.facebook.parse_tweets_md", return_value=(["First", "Second"], [])), \
            patch("jdhapi.utils.facebook.save_social_media_campaign_in_database") as mock_save, \
            patch(
                "jdhapi.utils.facebook.fb_post_with_video",
                return_value=("video-id", comment_error),
            ) as mock_post:
            try:
                result = facebook.launch_social_media_facebook(
                    repo_url="https://github.com/owner/repo/pid",
                    article_link=self.article_link,
                    page_id="page",
                    access_token="token",
                    video_url=self.video_url,
                )
            except facebook.FacebookCommentError as e:
                return e, mock_post, mock_save
            return result, mock_post, mock_save

    def test_launch_with_video(self):
        result, mock_post, mock_save = self._launch_with_video(None)
        self.assertEqual(result["post_id"], "video-id")
        mock_post.assert_called_once_with(
            "page", "token", "First", self.article_link, self.video_url, None
        )
        mock_save.assert_called_once()

    def test_launch_with_video_raises_when_comment_fails(self):
        error, _, mock_save = self._launch_with_video("comment error")
        self.assertIsInstance(error, facebook.FacebookCommentError)
        self.assertEqual(error.post_id, "video-id")
        self.assertEqual(str(error), "comment error")
        # the published post is still recorded
        mock_save.assert_called_once()
