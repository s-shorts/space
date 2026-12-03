#!/usr/bin/env python3
"""Private video scheduler: posts due videos from the queue to YouTube and Instagram.

Runs from GitHub Actions on a timer. The queue lives on the `media` branch:
    queue/<id>.mp4    the video
    queue/<id>.json   title, caption, publish time, per-platform results
When every enabled platform has the video, both files are deleted and a line
is added to published.jsonl.

Environment:
    MEDIA_DIR        checkout of the media branch (default: media)
    GITHUB_REPOSITORY owner/repo, used to build the public video URL for Instagram
    MEDIA_BRANCH     default: media
    SECRETS_JSON     all repo secrets as JSON (toJSON(secrets) in the workflow)
    IG_API_VERSION   optional, e.g. v25.0

Channels are listed in accounts.json. Each has a platform, a mode and a key:
    youtube    mode off | private | public   secret YT_<KEY>_REFRESH_TOKEN
               (plus YT_CLIENT_ID and YT_CLIENT_SECRET, shared by all channels)
    instagram  mode off | on                 secret IG_<KEY>_TOKEN
    DRY_RUN=1        do everything except call YouTube/Instagram
    GIT_SYNC=1       commit and push the queue state after every result
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MEDIA_DIR = Path(os.environ.get("MEDIA_DIR", "media")).resolve()
QUEUE = MEDIA_DIR / "queue"
LOG = MEDIA_DIR / "published.jsonl"
REPO = os.environ.get("GITHUB_REPOSITORY", "s-shorts/space")
BRANCH = os.environ.get("MEDIA_BRANCH", "media")
SECRETS = json.loads(os.environ.get("SECRETS_JSON") or "{}")
ACCOUNTS = json.loads((ROOT / "accounts.json").read_text())["accounts"]
DRY_RUN = os.environ.get("DRY_RUN") == "1"
GIT_SYNC = os.environ.get("GIT_SYNC") == "1"
CONFIG = json.loads((ROOT / "config.json").read_text())


class PostError(Exception):
    pass


def now():
    return datetime.now(timezone.utc)


def log(msg):
    print(f"[{now():%H:%M:%S}] {msg}", flush=True)


def secret_names(acc):
    key = acc["key"].upper()
    if acc["platform"] == "youtube":
        return ["YT_CLIENT_ID", "YT_CLIENT_SECRET", f"YT_{key}_REFRESH_TOKEN"]
    return [f"IG_{key}_TOKEN"]


def enabled_accounts():
    """Channels that are switched on and have their keys saved."""
    out = {}
    for acc in ACCOUNTS:
        mode = str(acc.get("mode", "off")).lower()
        ok = mode in (("private", "public") if acc["platform"] == "youtube" else ("on",))
        if not ok:
            continue
        missing = [n for n in secret_names(acc) if not SECRETS.get(n)]
        if missing and not DRY_RUN:
            log(f"{acc['name']}: switched on but keys are missing ({', '.join(missing)}). Skipped.")
            continue
        out[acc["id"]] = acc
    return out


# ---------------------------------------------------------------- git state
def git(*args, check=True):
    return subprocess.run(["git", "-C", str(MEDIA_DIR), *args], check=check,
                          capture_output=True, text=True)


def sync(message):
    """Commit and push the queue state so a later run never posts twice."""
    if not GIT_SYNC:
        return
    git("add", "-A")
    if git("diff", "--cached", "--quiet", check=False).returncode == 0:
        return
    git("commit", "-m", message)
    for attempt in range(5):
        git("pull", "--rebase", "origin", BRANCH, check=False)
        if git("push", "origin", f"HEAD:{BRANCH}", check=False).returncode == 0:
            return
        time.sleep(3 * (attempt + 1))
    raise SystemExit("Could not push queue state. Stopping so nothing is posted twice.")


# ---------------------------------------------------------------- YouTube
def youtube_token(requests, acc):
    r = requests.post("https://oauth2.googleapis.com/token", timeout=30, data={
        "client_id": SECRETS["YT_CLIENT_ID"],
        "client_secret": SECRETS["YT_CLIENT_SECRET"],
        "refresh_token": SECRETS[f"YT_{acc['key'].upper()}_REFRESH_TOKEN"],
        "grant_type": "refresh_token",
    })
    if r.status_code != 200:
        raise PostError(f"YouTube sign-in failed ({r.status_code}): {r.text[:300]}")
    return r.json()["access_token"]


def post_youtube(item, video, acc):
    yt = {**CONFIG.get("youtube", {}), **item.get("youtube", {})}
    privacy = "public" if acc["mode"] == "public" else "private"
    # Uploaded ahead of time: YouTube itself flips the video to public at the due time,
    # so the exact minute no longer depends on GitHub's (often late) cron.
    publish_at = None
    if privacy == "public" and item.get("_due") and (item["_due"] - now()).total_seconds() > 120:
        publish_at = item["_due"].astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    body = {
        "snippet": {
            "title": item["title"][:100],
            "description": fill_link(item.get("description", ""), linked_url(item, acc["id"])[0]),
            "tags": item.get("tags", []),
            "categoryId": str(yt.get("category_id", "28")),
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": bool(yt.get("made_for_kids", False)),
            "containsSyntheticMedia": bool(yt.get("ai_disclosure", False)),
        },
    }
    if publish_at:
        body["status"]["privacyStatus"] = "private"
        body["status"]["publishAt"] = publish_at
        log(f"  scheduled on YouTube for {publish_at}")
    if yt.get("default_language"):  # e.g. "hi" for the Hindi Owl Files / Raat Files Shorts
        body["snippet"]["defaultLanguage"] = yt["default_language"]
        body["snippet"]["defaultAudioLanguage"] = yt["default_language"]
    locs = {k: v for k, v in (yt.get("localizations") or {}).items()
            if isinstance(v, dict) and v.get("title")}
    if locs:  # translated titles/descriptions; YouTube needs a default language to accept them
        body["snippet"].setdefault("defaultLanguage", "en")
        body["snippet"].setdefault("defaultAudioLanguage", body["snippet"]["defaultLanguage"])
        body["localizations"] = {k: {"title": v["title"][:100],
                                     "description": v.get("description", "")[:5000]}
                                 for k, v in locs.items()}
    if DRY_RUN:
        log(f"  DRY RUN {acc['name']} ({privacy}): {body['snippet']['title']}")
        return {"id": "dry-run", "url": "https://youtube.com/shorts/dry-run", "privacy": privacy}

    import requests
    token = youtube_token(requests, acc)
    notify = "true" if yt.get("notify_subscribers", True) else "false"
    def start_upload(payload):
        parts = "snippet,status" + (",localizations" if "localizations" in payload else "")
        return requests.post(
            "https://www.googleapis.com/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": parts, "notifySubscribers": notify},
            headers={"Authorization": f"Bearer {token}",
                     "X-Upload-Content-Type": "video/mp4",
                     "X-Upload-Content-Length": str(video.stat().st_size)},
            json=payload, timeout=60)

    start = start_upload(body)
    if start.status_code != 200 and "localizations" in body:
        # never lose a video over translations: retry once without them
        log(f"  YouTube refused the translations ({start.status_code}); posting without them")
        body.pop("localizations")
        start = start_upload(body)
    if start.status_code != 200:
        raise PostError(f"YouTube refused the upload ({start.status_code}): {start.text[:300]}")
    with open(video, "rb") as fh:
        up = requests.put(start.headers["Location"], data=fh,
                          headers={"Content-Type": "video/mp4"}, timeout=900)
    if up.status_code not in (200, 201):
        raise PostError(f"YouTube upload failed ({up.status_code}): {up.text[:300]}")
    data = up.json()
    got = data.get("status", {}).get("privacyStatus")
    result = {"id": data["id"], "url": f"https://youtube.com/shorts/{data['id']}", "privacy": got}
    if publish_at:
        result["scheduled_for"] = publish_at
    elif privacy == "public" and got != "public":
        result["warning"] = ("YouTube stored this as private. The Google Cloud project has "
                             "probably not passed the API audit yet.")
        log("  WARNING: " + result["warning"])
    return result


# ---------------------------------------------------------------- Instagram
def ig_base(token=""):
    """Tokens from "API setup with Instagram login" start with IG and use graph.instagram.com.
    Facebook-login tokens (user or Page tokens, they start with EAA) use graph.facebook.com."""
    version = os.environ.get("IG_API_VERSION", "").strip()
    host = "https://graph.instagram.com" if token.startswith("IG") else "https://graph.facebook.com"
    return host + (f"/{version}" if version else "")


def ig_call(requests, token, method, path, **params):
    params["access_token"] = token
    r = requests.request(method, f"{ig_base(token)}/{path}", params=params, timeout=60)
    try:
        data = r.json()
    except ValueError:
        data = {"raw": r.text[:300]}
    if r.status_code != 200 or "error" in data:
        raise PostError(f"Instagram error ({r.status_code}): {json.dumps(data)[:400]}")
    return data


def ig_user_id(requests, token, acc):
    """The Instagram professional account ID to publish to."""
    fixed = SECRETS.get(f"IG_{acc['key'].upper()}_USER_ID")
    if fixed:
        return fixed
    if token.startswith("IG"):
        me = ig_call(requests, token, "GET", "me", fields="user_id,username")
        return me.get("user_id") or me["id"]
    # Facebook login: a Page token, or a user token that manages the Page linked to Instagram.
    try:  # a Page token: "me" is the Page itself
        me = ig_call(requests, token, "GET", "me", fields="id,name,instagram_business_account")
        if me.get("instagram_business_account"):
            return me["instagram_business_account"]["id"]
    except PostError:
        pass  # a user token: "me" is a person, who has no such field
    pages = ig_call(requests, token, "GET", "me/accounts", fields="name,instagram_business_account")
    for page in pages.get("data", []):
        if page.get("instagram_business_account"):
            return page["instagram_business_account"]["id"]
    raise PostError("This token can't see an Instagram account. Link the Instagram professional "
                    "account to a Facebook Page and include instagram_basic, instagram_content_publish, "
                    "pages_show_list and pages_read_engagement when making the token.")


def ensure_cover(item, video):
    """Videos added from the dashboard have no cover yet: make one from the video
    and title, and push it so Instagram can fetch it."""
    if item.get("cover") and (QUEUE / item["cover"]).is_file():
        return
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from cover import make_cover
        name = f"{item['id']}-cover.jpg"
        make_cover(video, item["title"], QUEUE / name)
        item["cover"] = name
        save(item)
        sync(f"{item['id']}: cover")
        if GIT_SYNC:
            time.sleep(8)   # let raw.githubusercontent.com see the new file
        log(f"  made cover {name}")
    except Exception as exc:
        log(f"  no cover ({exc}); Instagram will use a frame 3 s in")


def post_instagram(item, video, acc):
    ig = {**CONFIG.get("instagram", {}), **item.get("instagram", {})}
    video_url = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/queue/{video.name}"
    caption = item.get("instagram_caption") or item.get("description") or item["title"]
    if DRY_RUN:
        log(f"  DRY RUN {acc['name']}: {video_url}")
        return {"id": "dry-run", "url": "https://instagram.com/reel/dry-run"}

    import requests
    token = SECRETS[f"IG_{acc['key'].upper()}_TOKEN"]
    user = ig_user_id(requests, token, acc)
    extra = {}
    ensure_cover(item, video)
    if item.get("cover") and (QUEUE / item["cover"]).is_file():
        extra["cover_url"] = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/queue/{item['cover']}"
    else:   # skip the dark first frames
        extra["thumb_offset"] = str(ig.get("thumb_offset_ms", 3000))
    container = ig_call(requests, token, "POST", f"{user}/media",
                        media_type="REELS", video_url=video_url, caption=caption[:2200],
                        share_to_feed="true" if ig.get("share_to_feed", True) else "false",
                        **extra)["id"]
    deadline = time.time() + 600
    while True:
        st = ig_call(requests, token, "GET", container, fields="status_code,status")
        code = st.get("status_code")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise PostError(f"Instagram could not process the video: {st.get('status', code)}")
        if time.time() > deadline:
            raise PostError("Instagram took more than 10 minutes to process the video.")
        time.sleep(15)
    media_id = ig_call(requests, token, "POST", f"{user}/media_publish", creation_id=container)["id"]
    url = None
    try:
        url = ig_call(requests, token, "GET", media_id, fields="permalink").get("permalink")
    except PostError:
        pass
    return {"id": media_id, "url": url}



# ---------------------------------------------------------------- links between videos
LINK_TOKEN = "{FULL_VIDEO_URL}"


def linked_url(item, platform):
    """For an item with "link_to": the URL of that video on the same channel.
    Returns (url, wait): wait=True means the linked video is still queued, so hold this one back."""
    target = item.get("link_to")
    if not target:
        return None, False
    if LOG.is_file():
        for line in LOG.read_text().splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            res = entry.get("results", {}).get(platform, {})
            if entry.get("id") == target and res.get("status") == "done" and res.get("id"):
                return f"https://youtu.be/{res['id']}", False
    path = QUEUE / f"{target}.json"
    if path.is_file():
        other = json.loads(path.read_text())
        res = other.get("results", {}).get(platform, {})
        if res.get("status") == "done" and res.get("id"):
            return f"https://youtu.be/{res['id']}", False
        if other.get("attempts", {}).get(platform, 0) < CONFIG.get("max_attempts", 5):
            return None, True
    return None, False  # linked video failed for good or is unknown: post without the link


def fill_link(text, url):
    if LINK_TOKEN not in text:
        return text
    if url:
        return text.replace(LINK_TOKEN, url)
    return "\n".join(l for l in text.split("\n") if LINK_TOKEN not in l)

POSTERS = {"youtube": post_youtube, "instagram": post_instagram}


# ---------------------------------------------------------------- queue
def load_items():
    items = []
    for path in sorted(QUEUE.glob("*.json")):
        try:
            item = json.loads(path.read_text())
            item["_path"] = path
            item["_due"] = datetime.fromisoformat(item["publish_at"])
            if item["_due"].tzinfo is None:
                raise ValueError("publish_at needs a time zone offset")
            items.append(item)
        except Exception as exc:  # a broken file must not block the others
            log(f"SKIP {path.name}: {exc}")
    return sorted(items, key=lambda i: i["_due"])


def save(item):
    data = {k: v for k, v in item.items() if not k.startswith("_")}
    item["_path"].write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def wanted(item, enabled):
    targets = item.get("targets") or [a["id"] for a in ACCOUNTS]
    return [t for t in targets if t in enabled]


def pending(item, enabled):
    max_attempts = CONFIG.get("max_attempts", 5)
    out = []
    for p in wanted(item, enabled):
        if item.get("results", {}).get(p, {}).get("status") == "done":
            continue
        if item.get("attempts", {}).get(p, 0) >= max_attempts:
            continue
        last = item.get("results", {}).get(p, {})
        if last.get("status") == "failed" and last.get("at"):
            try:  # retry a failed channel at most once an hour
                if (now() - datetime.fromisoformat(last["at"])).total_seconds() < 3300:
                    continue
            except ValueError:
                pass
        out.append(p)
    return out


def finished(item, enabled):
    want = wanted(item, enabled)
    return bool(want) and all(
        item.get("results", {}).get(p, {}).get("status") == "done" for p in want)


def retire(item):
    """Everything is posted: log it and delete the video."""
    entry = {"id": item["id"], "title": item["title"], "publish_at": item["publish_at"],
             "results": item.get("results", {})}
    with open(LOG, "a") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    (QUEUE / item["file"]).unlink(missing_ok=True)
    if item.get("cover"):
        (QUEUE / item["cover"]).unlink(missing_ok=True)
    item["_path"].unlink(missing_ok=True)
    log(f"  cleared {item['file']} from storage")


def main():
    enabled = enabled_accounts()
    names = ", ".join(f"{a['name']} ({a['mode']})" for a in enabled.values())
    log(f"channels on: {names or 'none'}" + ("  DRY RUN" if DRY_RUN else ""))
    if not enabled:
        log("No channel is switched on yet. Switch one on in the dashboard.")
        return 0
    if not QUEUE.is_dir():
        log("No queue folder yet.")
        return 0

    failures = 0
    posted = 0
    limit = CONFIG.get("max_posts_per_run", 1)
    for item in load_items():
        if finished(item, enabled):          # left over from an interrupted run
            retire(item)
            sync(f"clear {item['id']}")
            continue
        if item["id"] in CONFIG.get("skip_ids", []):   # withdrawn: drop without posting
            log(f"{item['id']}: on skip_ids, removed without posting")
            retire(item)
            sync(f"clear {item['id']} (skip_ids)")
            continue
        todo = pending(item, enabled)
        if not todo and wanted(item, enabled):   # every channel either done or out of attempts
            log(f"{item['id']}: giving up on the failed channel(s) after {CONFIG.get('max_attempts', 5)} attempts")
            retire(item)
            sync(f"clear {item['id']} (gave up on failed channels)")
            continue
        early = timedelta(minutes=CONFIG.get("early_upload_minutes", 0))
        yt_only = bool(todo) and all(enabled[p]["platform"] == "youtube" for p in todo)
        if not todo or item["_due"] > now() + (early if yt_only else timedelta(0)):
            continue
        if posted >= limit and any(item.get("attempts", {}).get(p, 0) == 0 for p in todo):
            log(f"{item['id']} is due too; it goes out on the next run.")
            continue
        waiting = [p for p in todo if enabled[p]["platform"] == "youtube" and linked_url(item, p)[1]]
        if waiting:
            log(f"{item['id']} waits for {item['link_to']} to be published first.")
            continue
        video = QUEUE / item["file"]
        if not video.is_file():
            log(f"SKIP {item['id']}: {item['file']} is missing")
            failures += 1
            continue
        log(f"POST {item['id']}  (due {item['publish_at']})")
        if any(item.get("attempts", {}).get(p, 0) == 0 for p in todo):
            posted += 1   # retries of a failed channel don't use up the run's posting slot
        for platform in todo:
            acc = enabled[platform]
            item.setdefault("attempts", {})
            item["attempts"][platform] = item["attempts"].get(platform, 0) + 1
            try:
                result = POSTERS[acc["platform"]](item, video, acc)
                result.update(status="done", at=now().isoformat(timespec="seconds"))
                log(f"  {acc['name']}: {result.get('url')}")
            except Exception as exc:
                failures += 1
                result = {"status": "failed", "error": str(exc)[:500],
                          "at": now().isoformat(timespec="seconds")}
                log(f"  {acc['name']} FAILED (attempt {item['attempts'][platform]}): {exc}")
            item.setdefault("results", {})[platform] = result
            save(item)
            sync(f"{item['id']}: {platform} {result['status']}")
        if finished(item, enabled):
            retire(item)
            sync(f"clear {item['id']}")
    log(f"done: {posted} posted, {failures} problem(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
