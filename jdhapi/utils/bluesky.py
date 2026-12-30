import logging
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED
from atproto import Client, models
from bs4 import BeautifulSoup
from django.conf import settings

from jdhapi.models import Article, SocialMedia

from .github_repository import (
    fetch_file_bytes,
    file_exists,
    get_default_branch,
    parse_github_repo_url,
    parse_times,
    parse_tweets_md,
)
from .scheduler import get_background_scheduler, make_listener

logger = logging.getLogger(__name__)

# Shared state for parent URI and CID
state = {}

BETWEEN_POST_DELAY = 5  # 5 seconds

BROWSER_UA = (
    "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Bluesky Cardyb/1.1; "
    "+mailto:support@bsky.app) Chrome/W.X.Y.Z Safari/537.36"
)

BLUESKY_JDH_ACCOUNT = settings.BLUESKY_JDH_ACCOUNT

VIMEO_OEMBED_URL = "https://vimeo.com/api/oembed.json"
VIMEO_THUMBNAIL_WIDTH = 1280
VIMEO_API_URL = "https://api.vimeo.com/videos"
VIMEO_API_ACCEPT = "application/vnd.vimeo.*+json;version=3.4"
VIMEO_ID_REGEX = re.compile(r"vimeo\.com/(?:.*?/)?(\d+)")
VIDEO_DOWNLOAD_TIMEOUT = 120  # seconds

# Bluesky video limits
BLUESKY_VIDEO_MAX_BYTES = 100 * 1000 * 1000
BLUESKY_VIDEO_MAX_SECONDS = 180

# JDH short link
SHORT_LINK_LABEL = "Read the full article here : "
SHORT_LINK_DOMAIN = "jdh.org"


def get_article_pid(link: str) -> str:
    """Last path segment of the article url, e.g. .../en/article/<pid> -> <pid>"""
    return urlparse(link).path.rstrip("/").rsplit("/", 1)[-1]


def build_short_link_text(link: str) -> str:
    """Text shown in the post: 'Read the full article here : jdh.org/<pid>'"""
    return f"{SHORT_LINK_DOMAIN}/{get_article_pid(link)}"


def add_link_to_text(record: dict, link: str) -> None:
    """Append a clickable short link (facet) at the end of the post text"""
    display = build_short_link_text(link)
    prefix = f"{record['text']}\n{SHORT_LINK_LABEL}" if record["text"] else ""
    start = len(prefix.encode("utf-8"))
    record["text"] = prefix + display
    record["facets"] = [
        {
            "index": {"byteStart": start, "byteEnd": start + len(display.encode("utf-8"))},
            "features": [{"$type": "app.bsky.richtext.facet#link", "uri": link}],
        }
    ]


def fetch_link_metadata(url: str):
    """Fetch metadata from an url with OG tags"""
    headers = {"User-Agent": BROWSER_UA}
    r = requests.get(url, headers=headers, timeout=10)
    if r.status_code != 200:
        raise ValueError(f"Failed to fetch URL/Article not published: {r.status_code}")

    soup = BeautifulSoup(r.text, "html.parser")
    title_tag = soup.find("meta", property="og:title") or soup.find("title")
    desc_tag = soup.find("meta", property="og:description") or soup.find(
        "meta", attrs={"name": "description"}
    )
    img_tag = soup.find("meta", property="og:image")
    title = (
        title_tag["content"]
        if title_tag and title_tag.has_attr("content")
        else (title_tag.text.strip() if title_tag else "")
    )
    description = (
        desc_tag["content"] if desc_tag and desc_tag.has_attr("content") else ""
    )
    image_url = img_tag["content"] if img_tag and img_tag.has_attr("content") else None
    return title, description, image_url


def fetch_vimeo_metadata(url: str) -> tuple[str, str, str | None]:
    """Fetch title, description and thumbnail url of a Vimeo video (oEmbed)"""
    res = requests.get(
        VIMEO_OEMBED_URL,
        params={"url": url, "width": VIMEO_THUMBNAIL_WIDTH},
        headers={"User-Agent": BROWSER_UA},
        timeout=10,
    )
    if res.status_code != 200:
        raise ValueError(f"Failed to fetch Vimeo video {url}: {res.status_code}")

    data = res.json()
    return (
        data.get("title", ""),
        data.get("description", ""),
        data.get("thumbnail_url"),
    )


def parse_vimeo_id(url: str) -> str:
    """Extract the video id from a Vimeo url"""
    match = VIMEO_ID_REGEX.search(url)
    if not match:
        raise ValueError(f"Not a valid Vimeo video url: {url}")
    return match.group(1)


def fetch_vimeo_video(url: str) -> dict:
    """Fetch video details (with download links when the token allows it)"""
    r = requests.get(
        f"{VIMEO_API_URL}/{parse_vimeo_id(url)}",
        params={"fields": "name,duration,width,height,download"},
        headers={
            "Authorization": f"Bearer {settings.VIMEO_TOKEN}",
            "Accept": VIMEO_API_ACCEPT,
        },
        timeout=10,
    )
    if r.status_code != 200:
        raise ValueError(f"Vimeo API error for {url}: {r.status_code}")
    return r.json()


def pick_download_link(downloads: list | None, max_bytes: int) -> str | None:
    """Pick the best mp4 rendition that fits in max_bytes"""
    candidates = [
        d
        for d in downloads or []
        if d.get("link")
        and d.get("type", "video/mp4") == "video/mp4"
        and 0 < (d.get("size") or 0) <= max_bytes
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda d: d.get("height") or 0)["link"]


def download_video(url: str, max_bytes: int) -> bytes:
    """Download a video in memory, refusing anything bigger than max_bytes"""
    with requests.get(url, stream=True, timeout=VIDEO_DOWNLOAD_TIMEOUT) as res:
        if res.status_code != 200:
            raise ValueError(f"Failed to download video: {res.status_code}")
        content = bytearray()
        for chunk in res.iter_content(chunk_size=1024 * 1024):
            content.extend(chunk)
            if len(content) > max_bytes:
                raise ValueError("Video is too big for Bluesky")
    return bytes(content)


def build_video_embed(client, video_url: str):
    """Upload the Vimeo video to Bluesky and build a video embed"""
    if not settings.VIMEO_TOKEN:
        raise ValueError("VIMEO_TOKEN is not configured")

    video = fetch_vimeo_video(video_url)
    if (video.get("duration") or 0) > BLUESKY_VIDEO_MAX_SECONDS:
        raise ValueError("Video is longer than the Bluesky limit")

    download_link = pick_download_link(
        video.get("download"), BLUESKY_VIDEO_MAX_BYTES
    )
    if not download_link:
        raise ValueError(
            "No downloadable mp4 for this video (check the token 'video_files' "
            "scope, the video download privacy and the size limit)"
        )

    video_bytes = download_video(download_link, BLUESKY_VIDEO_MAX_BYTES)
    blob = client.upload_blob(video_bytes).blob
    ratio = None
    if video.get("width") and video.get("height"):
        ratio = models.AppBskyEmbedDefs.AspectRatio(
            width=video["width"], height=video["height"]
        )
    return models.AppBskyEmbedVideo.Main(
        video=blob, alt=video.get("name") or "", aspect_ratio=ratio
    )


def build_main_embed(client, link: str, video_url: str | None = None):
    """Native video if possible, else a link card (Vimeo video, else article)"""
    if video_url:
        try:
            return build_video_embed(client, video_url)
        except Exception:
            logger.exception(
                "Native video upload failed, falling back to a link card"
            )
    return build_external_embed(client, link, video_url)


def build_external_embed(client, link: str, video_url: str | None = None):
    """Build a link card: the Vimeo video if given, else the article link"""
    if video_url:
        title, desc, img_url = fetch_vimeo_metadata(video_url)
        card_uri = video_url
    else:
        title, desc, img_url = fetch_link_metadata(link)
        card_uri = link

    thumb_ref = None
    if img_url:
        thumb_ref = client.upload_blob(fetch_image(img_url)).blob
    ext = models.AppBskyEmbedExternal.External(
        uri=card_uri, title=title, description=desc, thumb=thumb_ref
    )
    return models.AppBskyEmbedExternal.Main(external=ext)


def fetch_image(url: str) -> bytes:
    """Fetch image"""
    headers = {"User-Agent": BROWSER_UA}
    r = requests.get(url, headers=headers, timeout=10)
    if r.status_code != 200 or "image" not in r.headers.get("Content-Type", ""):
        raise ValueError(f"Failed to fetch image from {url}")
    return r.content


def get_bluesky_post_key(uri: str) -> str:
    """Take the key of a Bluesky post"""
    did, collection, rkey = uri[len("at://"):].split("/")[:3]
    return rkey


def post_item(
    pid,
    client,
    text,
    link=None,
    image_bytes=None,
    alt=None,
    index=0,
    video_url=None,
):
    """Post an item, main or thread reply"""
    now = datetime.now(timezone.utc)
    logger.info(f"Posting item index {index}")

    record = {"$type": "app.bsky.feed.post", "text": text, "createdAt": now.isoformat()}
    # Main post: index 0
    if index == 0:
        if link or video_url:
            record["embed"] = build_main_embed(client, link, video_url)
            if video_url and link:
                add_link_to_text(record, link)
        elif image_bytes:
            img_ref = client.upload_blob(image_bytes).blob
            img_mod = models.AppBskyEmbedImages.Image(alt=alt or "", image=img_ref)
            record["embed"] = models.AppBskyEmbedImages.Main(images=[img_mod])
        resp = client.com.atproto.repo.create_record(
            {
                "repo": client.me.did,
                "collection": "app.bsky.feed.post",
                "record": record,
            }
        )
        state["parent_uri"] = resp.uri
        state["parent_cid"] = resp.cid

        logger.info(f"Main post URI: {resp.uri}")

        rkey = get_bluesky_post_key(resp.uri)
        url_main_post = f"https://bsky.app/profile/{BLUESKY_JDH_ACCOUNT}/post/{rkey}"
        save_social_media_campaign_in_database(
            pid,
            platform="BLUESKY",
            url=url_main_post,
            scheduled_time=None,
            published_time=now.isoformat(),
        )

        time.sleep(BETWEEN_POST_DELAY)
        return resp

    # Replies: index > 0
    parent_uri = state.get("parent_uri")
    parent_cid = state.get("parent_cid")
    if parent_uri and parent_cid:
        record["reply"] = {
            "root": {"uri": parent_uri, "cid": parent_cid},
            "parent": {"uri": parent_uri, "cid": parent_cid},
        }
        resp = client.com.atproto.repo.create_record(
            {
                "repo": client.me.did,
                "collection": "app.bsky.feed.post",
                "record": record,
            }
        )
        logger.info(f"Reply {index} URI: {resp.uri}")
        time.sleep(BETWEEN_POST_DELAY)
        return resp

    # Fallback simple post
    resp = client.post(text)

    logger.info(f"Simple post URI: {resp.uri}")

    rkey = get_bluesky_post_key(resp.uri)
    url_main_post = f"https://bsky.app/profile/{BLUESKY_JDH_ACCOUNT}/post/{rkey}"
    save_social_media_campaign_in_database(
        pid, platform='BLUESKY', url=url_main_post, scheduled_time=None, published_time=now.isoformat()
    )

    time.sleep(BETWEEN_POST_DELAY)

    return resp


def post_item_scheduled(
    pid,
    login,
    password,
    text,
    link=None,
    image_bytes=None,
    alt=None,
    index=0,
    video_url=None,
):
    logger.info("Scheduled job — logging into Bluesky for index=%s", index)
    client = Client()
    try:
        client.login(login, password)
    except Exception:
        logger.exception("Scheduled job - login failed for index=%s", index)
        raise
    return post_item(pid, client, text, link, image_bytes, alt, index, video_url)


def save_social_media_campaign_in_database(
    pid: str,
    platform: str,
    url: str,
    scheduled_time: str,
    published_time: str,
):
    article_selected = Article.objects.get(abstract__pid=pid)

    if platform == 'FACEBOOK':
        SocialMedia.objects.create(
            article=article_selected,
            platform=platform,
            url=url,
            scheduled_time=scheduled_time,
            published_time=published_time,
        )
        return

    if scheduled_time:
        SocialMedia.objects.create(
            article=article_selected,
            platform=platform,
            url=None,
            scheduled_time=scheduled_time,
            published_time=None,
        )
        return

    if published_time:
        if url:
            SocialMedia.objects.filter(
                article=article_selected, platform=platform
            ).update(url=url, published_time=published_time)
        else:
            raise Exception(f"No response given from {platform} API")


def launch_social_media_bluesky(
    repo_url: str = "",
    branch: str = "",
    article_link: str = "",
    login: str = "",
    password: str = "",
    schedule_main: str = "",
    video_url: str = "",
):

    if not repo_url or not article_link or not login or not password:
        raise Exception("repo_url, article_link, login and password are required")

    owner, pid = parse_github_repo_url(repo_url)
    branch = get_default_branch(owner, pid) or branch

    if not file_exists(owner, pid, branch, "tweets.md"):
        raise Exception("tweets.md not found in repository.")

    content = fetch_file_bytes(owner, pid, branch, "tweets.md").decode("utf-8")
    thread_texts, unique_text = parse_tweets_md(content)

    if not thread_texts and not unique_text:
        raise Exception(
            "Tweets.md not well formatted with Post thread or independent text."
        )

    image_bytes = None
    alt = None

    client = Client()
    client.login(login, password)

    scheduler = get_background_scheduler()
    jobs = []

    # Schedule or post thread
    if schedule_main:
        all_posts = thread_texts + unique_text
        times = parse_times(schedule_main, len(all_posts))
        now = datetime.now(ZoneInfo("Europe/Luxembourg"))

        save_social_media_campaign_in_database(
            pid=pid,
            platform='BLUESKY',
            url=None,
            scheduled_time=times[0].isoformat(),
            published_time=None,
        )

        future_count = sum(1 for dt in times if dt > now)
        if future_count:
            scheduler.add_listener(
                make_listener(future_count, scheduler),
                EVENT_JOB_EXECUTED | EVENT_JOB_ERROR,
            )

        for idx, (text, dt) in enumerate(zip(all_posts, times)):
            # Thread items chain as replies; independent posts are always standalone
            post_index = idx if idx < len(thread_texts) else 0

            if dt <= now:
                logger.info(
                    f"Scheduled time {dt.isoformat()} has passed; posting immediately"
                )
                post_item(
                    pid, client, text, article_link, image_bytes, alt, post_index, video_url
                )
            else:
                job = scheduler.add_job(
                    post_item_scheduled,
                    "date",
                    run_date=dt,
                    args=[
                        pid,
                        login,
                        password,
                        text,
                        article_link,
                        image_bytes,
                        alt,
                        post_index,
                        video_url,
                    ],
                )
                jobs.append(job)
                logger.info(f"Scheduled item {idx + 1} at {dt.isoformat()}")
    else:
        for idx, txt in enumerate(thread_texts):
            logger.info(f"Posting thread item {idx + 1} now")
            post_item(pid, client, txt, article_link, image_bytes, alt, idx, video_url)
        for txt in unique_text:
            logger.info("Posting independent post now")
            post_item(pid, client, txt, article_link, image_bytes, alt, 0, video_url)

    return {
        "message": "Bluesky campaign completed",
        "total_posts": len(thread_texts),
        "scheduled_jobs": len(jobs),
    }
