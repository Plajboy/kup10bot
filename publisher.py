import base64
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import requests

API_VERSION = os.getenv("IG_GRAPH_API_VERSION", "v27.0")
GRAPH = f"https://graph.facebook.com/{API_VERSION}"
GITHUB_API = "https://api.github.com"
PRODUCT_DOMAINS = (
    "trendyol.com", "hepsiburada.com", "amazon.com.tr", "n11.com", "pazarama.com",
)


def checked_json(response, label):
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError(f"{label}: JSON yanıtı alınamadı (HTTP {response.status_code})") from exc
    if not response.ok or "error" in data:
        raise RuntimeError(f"{label}: {data.get('error', data)}")
    return data


def update_current_link(product_url, title):
    parsed = urlsplit(product_url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "https" or not any(
        host == d or host.endswith("." + d) for d in PRODUCT_DOMAINS
    ):
        raise ValueError("Ürün bağlantısı HTTPS olmalı ve izinli mağazalardan gelmeli")

    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GITHUB_TOKEN"]
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    api_url = f"{GITHUB_API}/repos/{repo}/contents/current.json"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    old = requests.get(api_url, headers=headers, params={"ref": branch}, timeout=20)
    sha = None
    if old.status_code == 200:
        sha = checked_json(old, "current.json okunamadı")["sha"]
    elif old.status_code != 404:
        checked_json(old, "current.json okunamadı")

    content = {
        "title": str(title)[:160],
        "url": product_url,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    payload = {
        "message": "Update current deal link",
        "content": base64.b64encode(
            (json.dumps(content, ensure_ascii=False, indent=2) + "\n").encode()
        ).decode(),
        "branch": branch,
    }
    if sha:
        payload["sha"] = sha

    response = requests.put(api_url, headers=headers, json=payload, timeout=30)
    checked_json(response, "current.json güncellenemedi")

    # Ham JSON kamuya açık olmalı; yeni ürün görünmeden yayın yapma.
    raw_url = os.environ["KUP10_RAW_CURRENT_URL"]
    for _ in range(24):
        time.sleep(5)
        check = requests.get(raw_url, params={"t": int(time.time())}, timeout=15)
        if check.ok:
            try:
                if check.json().get("url") == product_url:
                    return
            except ValueError:
                pass
    raise TimeoutError("Güncel ürün bağlantısı herkese açık JSON'da görünmedi")


def upload_assets(story_path, reel_path):
    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GITHUB_TOKEN"]
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    release = checked_json(
        requests.post(
            f"{GITHUB_API}/repos/{repo}/releases",
            headers=headers,
            json={
                "tag_name": f"kup10-media-{stamp}",
                "name": f"Kup10 media {stamp}",
                "draft": False,
                "prerelease": True,
            },
            timeout=30,
        ),
        "GitHub Release oluşturulamadı",
    )
    upload_url = release["upload_url"].split("{", 1)[0]

    def upload(path, content_type):
        path = Path(path)
        with path.open("rb") as stream:
            response = requests.post(
                upload_url,
                params={"name": path.name},
                headers={**headers, "Content-Type": content_type},
                data=stream,
                timeout=(20, 180),
            )
        return checked_json(response, f"{path.name} yüklenemedi")["browser_download_url"]

    return upload(story_path, "image/jpeg"), upload(reel_path, "video/mp4")


def poll_container(container_id, token, tries=36, interval=5):
    for _ in range(tries):
        time.sleep(interval)
        response = requests.get(
            f"{GRAPH}/{container_id}",
            params={"fields": "status_code,status", "access_token": token},
            timeout=25,
        )
        data = checked_json(response, "Instagram işleme durumu okunamadı")
        status = data.get("status_code")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram medya işleme hatası: {data}")
    raise TimeoutError(f"Instagram konteyneri zamanında hazır olmadı: {container_id}")


def publish_container(container_id, ig_id, token):
    response = requests.post(
        f"{GRAPH}/{ig_id}/media_publish",
        data={"creation_id": container_id, "access_token": token},
        timeout=40,
    )
    return checked_json(response, "Instagram yayınlama başarısız")


def publish_instagram_media(story_path, reel_path, product_url, caption, title):
    token = os.environ["IG_ACCESS_TOKEN"].strip()
    ig_id = os.environ["IG_USER_ID"].strip()

    # Profildeki sabit bağlantıyı yeni ürüne yönlendir.
    update_current_link(product_url, title)
    story_url, reel_url = upload_assets(story_path, reel_path)

    # Resmi API ile Story. API link sticker sağlamadığı için link profildedir.
    story = checked_json(
        requests.post(
            f"{GRAPH}/{ig_id}/media",
            data={
                "image_url": story_url,
                "media_type": "STORIES",
                "access_token": token,
            },
            timeout=40,
        ),
        "Story konteyneri oluşturulamadı",
    )
    poll_container(story["id"], token)
    story_result = publish_container(story["id"], ig_id, token)

    reel = checked_json(
        requests.post(
            f"{GRAPH}/{ig_id}/media",
            data={
                "media_type": "REELS",
                "video_url": reel_url,
                "caption": caption,
                "share_to_feed": "true",
                "access_token": token,
            },
            timeout=40,
        ),
        "Reels konteyneri oluşturulamadı",
    )
    poll_container(reel["id"], token)
    reel_result = publish_container(reel["id"], ig_id, token)

    return bool(story_result.get("id") and reel_result.get("id"))
