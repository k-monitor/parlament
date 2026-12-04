"""Download the media a post shows, before its signed CDN URL expires.

Images (photos, video thumbnails, link-preview images, profile/cover pictures)
are fetched right after the crawl that saw them — ``scontent*.fbcdn.net`` URLs
carry a signature that stops working after a few days, so "later" means
"never". Files are stored content-addressed (``media/ab/abcdef….jpg``), so the
same picture posted twice takes the space once.

Videos are optional (``--media all``) and go through ``yt-dlp`` with the
account's cookies, because Facebook mostly serves DASH (separate audio and video
streams) that only a downloader that merges them gets right; a progressive MP4
URL found in the payload is used directly when yt-dlp is not installed.
"""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable

from .cookies import to_netscape

logger = logging.getLogger(__name__)

_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif",
        "video/mp4": ".mp4", "image/heic": ".heic", "image/avif": ".avif"}

# (url) -> (status, content-type, body)
Fetcher = Callable[[str], "tuple[int, str | None, bytes]"]


def store_blob(media_root: Path, body: bytes, mime: str | None, url: str = "") -> tuple[str, str]:
    """Write ``body`` content-addressed under ``media_root``; returns
    (path relative to the data dir, sha256)."""
    sha = hashlib.sha256(body).hexdigest()
    ext = _EXT.get((mime or "").split(";")[0].strip().lower())
    if not ext:
        guess = Path(url.split("?")[0]).suffix.lower()
        ext = guess if guess in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4"} else \
            (mimetypes.guess_extension((mime or "").split(";")[0]) or ".bin")
    rel = Path("media") / sha[:2] / f"{sha}{ext}"
    path = media_root.parent / rel
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        # a name of its own: two exits' crawls may store the same picture at once
        tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.part")
        tmp.write_bytes(body)
        tmp.replace(path)
    return str(rel), sha


def download_pending(store, fetch: Fetcher, media_root: Path, *, page_url: str | None = None,
                     limit: int = 500, max_bytes: int = 50 * 1024 * 1024) -> int:
    """Fetch every not-yet-downloaded image of ``page_url`` (or all pages)."""
    done = 0
    for row in store.pending_media(page_url, limit=limit):
        url = row["source_url"]
        try:
            status, ctype, body = fetch(url)
            if status != 200:
                raise RuntimeError(f"HTTP {status}")
            if not body:
                raise RuntimeError("empty body")
            if len(body) > max_bytes:
                raise RuntimeError(f"too large ({len(body)} bytes)")
            rel, sha = store_blob(media_root, body, ctype, url)
            store.media_done(row["id"], local_path=rel, sha256=sha, mime=ctype, size=len(body))
            done += 1
        except Exception as e:                      # noqa: BLE001 — one bad file is not fatal
            logger.debug("media %s: %s", url[:120], e)
            store.media_failed(row["id"], str(e))
    store.commit()
    return done


def ytdlp_available() -> bool:
    return shutil.which("yt-dlp") is not None


def download_videos(store, cookies: list[dict], videos_root: Path, fetch: Fetcher | None, *,
                    page_url: str | None = None, limit: int = 10, max_mb: int = 500,
                    proxy: str | None = None) -> int:
    """Download the videos of archived posts (``--media all``). ``proxy`` is the
    browser's (``FBARCHIVE_PROXY`` or the SSH tunnel): yt-dlp sends the account's
    cookies, so it must leave from the same address as the browser."""
    rows = store.pending_videos(page_url, limit=limit)
    if not rows:
        return 0
    done = 0
    with tempfile.TemporaryDirectory() as tmp:
        cookie_file = Path(tmp) / "cookies.txt"
        cookie_file.write_text(to_netscape(cookies))
        cookie_file.chmod(0o600)
        for row in rows:
            target_dir = videos_root / (row["post_key"] or "page")
            target_dir.mkdir(parents=True, exist_ok=True)
            src = row["fb_page_url"] or row["post_url"]
            try:
                if ytdlp_available() and src:
                    path = _ytdlp(src, target_dir, row["fb_id"] or row["media_key"], cookie_file,
                                  max_mb, proxy)
                elif fetch and row["source_url"] and ".mp4" in row["source_url"]:
                    status, ctype, body = fetch(row["source_url"])
                    if status != 200 or not body:
                        raise RuntimeError(f"HTTP {status}")
                    path = target_dir / f"{row['fb_id'] or row['media_key']}.mp4"
                    path.write_bytes(body)
                else:
                    raise RuntimeError("no yt-dlp and no progressive video URL")
                store.video_result(row["id"], path=str(path.relative_to(videos_root.parent)))
                done += 1
            except Exception as e:                  # noqa: BLE001
                logger.warning("video %s: %s", src, e)
                store.video_result(row["id"], error=str(e))
            store.commit()
    return done


def _ytdlp(url: str, target_dir: Path, name: str, cookie_file: Path, max_mb: int,
           proxy: str | None = None) -> Path:
    out_tmpl = str(target_dir / f"{name}.%(ext)s")
    cmd = ["yt-dlp", "--no-progress", "--no-playlist", "--cookies", str(cookie_file),
           "--max-filesize", f"{max_mb}M", "--write-info-json", "--no-write-comments",
           "-f", "bv*+ba/b", "--merge-output-format", "mp4", "-o", out_tmpl, url]
    if proxy:
        cmd[1:1] = ["--proxy", proxy]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "yt-dlp failed").strip().splitlines()[-1])
    files = sorted(p for p in target_dir.glob(f"{name}.*") if p.suffix in (".mp4", ".mkv", ".webm"))
    if not files:
        raise RuntimeError("yt-dlp produced no file (over --video-max-mb?)")
    return files[0]
