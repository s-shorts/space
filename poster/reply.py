#!/usr/bin/env python3
"""Automatic, careful comment replies for the YouTube channels.

Runs from GitHub Actions every hour (.github/workflows/reply.yml). For every
YouTube channel whose accounts.json entry has "replies": true it:
  1. lists the newest comment threads on the channel,
  2. skips anything the channel owner already answered, anything too new or too
     old, spam/links, and anything negative or abusive (those are left for you),
  3. answers friendly comments and plain questions with a short, varied reply.

Settings live in config.json under "comment_replies":
    enabled               master switch (false = do nothing)
    max_replies_per_run   cap per channel per run (each reply costs 50 quota units)
    min_age_minutes       wait this long before answering, so it doesn't look instant
    max_age_hours         ignore comments older than this (no mass-replying to history)
    reply_to_questions    answer questions with the generic "sources are in the description" reply
    reply_to_neutral      also thank neutral comments (default false)

Needs the YouTube scope https://www.googleapis.com/auth/youtube.force-ssl.
Secret YT_<KEY>_COMMENTS_REFRESH_TOKEN is used when present, otherwise
YT_<KEY>_REFRESH_TOKEN (which then has to include that scope).

Environment: SECRETS_JSON (all repo secrets), DRY_RUN=1 to print replies without posting.
"""
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRETS = json.loads(os.environ.get("SECRETS_JSON") or "{}")
ACCOUNTS = json.loads((ROOT / "accounts.json").read_text())["accounts"]
CONFIG = json.loads((ROOT / "config.json").read_text())
SETTINGS = {
    "enabled": True, "max_replies_per_run": 4, "min_age_minutes": 20,
    "max_age_hours": 48, "reply_to_questions": True, "reply_to_neutral": False,
    **CONFIG.get("comment_replies", {}),
}
DRY_RUN = os.environ.get("DRY_RUN") == "1"
API = "https://www.googleapis.com/youtube/v3"

# ---------------------------------------------------------------- what to say
THANKS = [
    "Thank you{name}! Glad you liked it. More space and Earth mysteries coming every day.",
    "Really appreciate that{name}! Stick around, there is a new Short most days.",
    "Thanks for watching{name}! Happy you enjoyed it.",
    "That means a lot{name}, thank you! More science Shorts on the way.",
    "Thank you{name}! If there is a space or Earth topic you want next, tell us.",
    "Glad it helped{name}! Thanks for the kind words.",
]
QUESTION = [
    "Good question{name}! The sources are in the description if you want to dig deeper. "
    "Tell us what else you want covered.",
    "Great question{name}. Check the description for the sources we used, and we may "
    "make a follow-up Short on this.",
    "Nice question{name}! The links in the description go deeper, and more Shorts on "
    "this topic may follow.",
]
NEUTRAL = [
    "Thanks for watching{name}!",
    "Thanks for the comment{name}! More Shorts coming soon.",
]

POSITIVE = re.compile(
    r"\b(thanks?|thank you|thx|great|good|nice|cool|awesome|amazing|love|loved|wow|"
    r"fascinating|interesting|informative|brilliant|excellent|perfect|best|helpful|"
    r"underrated|subscribed|liked|keep it up|well done|mind.?blowing|incredible|"
    r"insane|beautiful|superb|fantastic|goat)\b|[❤✨\U0001F44D\U0001F44F"
    r"\U0001F525\U0001F60D\U0001F929\U0001F64F\U0001F4AF\U0001F60A\U0001F970]", re.I)
NEGATIVE = re.compile(
    r"\b(crap|trash|garbage|stupid|idiot|dumb|fake|scam|clickbait|click bait|lie|lies|"
    r"liar|wrong|misleading|hate|hated|worst|boring|useless|waste|stop|bad|terrible|"
    r"awful|cringe|disgusting|annoying|ai slop|slop|bot|spam|reported|unsubscribe|"
    r"unsubscribed|sucks|nonsense|bs|bullshit|shit|fuck\w*|damn|wtf|ridiculous|"
    r"propaganda|misinformation|disinformation|who cares|why do i care|why should i care|"
    r"what.?s the point|so what|not true|doesn.?t make sense|make no sense|nobody asked)\b", re.I)
SPAM = re.compile(r"(https?://|www\.|\.com\b|t\.me/|wa\.me/|telegram|whatsapp|"
                  r"subscribe to my|check my channel|sub4sub|promo\s?sm|giveaway|crypto|"
                  r"forex|invest|\bdm me\b|@\w+\s+(?:dm|contact))", re.I)
SENSITIVE = re.compile(r"\b(suicide|kill myself|die|death threat|racist|nazi|"
                       r"religion|muslim|hindu|christian|jew\w*|trump|biden|modi|"
                       r"election|vote)\b", re.I)


def classify(text):
    """Return 'thanks', 'question', 'neutral' or a skip reason."""
    t = (text or "").strip()
    if not t or len(t) > 400:
        return "skip: empty or very long"
    if SPAM.search(t):
        return "skip: spam or link"
    if NEGATIVE.search(t):
        return "skip: negative (left for you)"
    if SENSITIVE.search(t):
        return "skip: sensitive topic (left for you)"
    if t.count("?") >= 3 or re.search(r"[?!]{2,}.*[?!]{2,}", t):
        return "skip: reads as frustrated (left for you)"
    asks = "?" in t or re.match(r"\s*(how|why|what|when|where|which|who|is|are|does|do|can|could|"
                                r"will|would|did|was|were)\b", t, re.I)
    if POSITIVE.search(t) and not asks:
        return "thanks"
    if asks:
        return "question"
    return "neutral"


def pick(options, key):
    h = int(hashlib.sha1(key.encode()).hexdigest(), 16)
    return options[h % len(options)]


def first_name(display):
    name = re.sub(r"^@", "", (display or "").strip())
    name = re.split(r"[\s_.\-0-9]", name)[0]
    if 2 <= len(name) <= 14 and name.isalpha() and name.isascii():
        return name.capitalize()
    return ""


def make_reply(kind, comment_id, author):
    pool = {"thanks": THANKS, "question": QUESTION, "neutral": NEUTRAL}[kind]
    nm = first_name(author)
    text = pick(pool, comment_id).format(name=f", {nm}" if nm else "")
    return text.replace(" ,", ",")


# ---------------------------------------------------------------- YouTube
def log(msg):
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {msg}", flush=True)


def token_for(requests, acc):
    key = acc["key"].upper()
    refresh = SECRETS.get(f"YT_{key}_COMMENTS_REFRESH_TOKEN") or SECRETS.get(f"YT_{key}_REFRESH_TOKEN")
    if not (SECRETS.get("YT_CLIENT_ID") and SECRETS.get("YT_CLIENT_SECRET") and refresh):
        raise RuntimeError("YouTube keys are missing")
    r = requests.post("https://oauth2.googleapis.com/token", timeout=30, data={
        "client_id": SECRETS["YT_CLIENT_ID"], "client_secret": SECRETS["YT_CLIENT_SECRET"],
        "refresh_token": refresh, "grant_type": "refresh_token"})
    if r.status_code != 200:
        raise RuntimeError(f"sign-in failed ({r.status_code}): {r.text[:200]}")
    return r.json()["access_token"]


def api(requests, token, method, path, **kw):
    r = requests.request(method, f"{API}/{path}", timeout=30,
                         headers={"Authorization": f"Bearer {token}"}, **kw)
    return r


def run_channel(requests, acc):
    token = token_for(requests, acc)
    me = api(requests, token, "GET", "channels", params={"part": "id", "mine": "true"})
    if me.status_code != 200 or not me.json().get("items"):
        raise RuntimeError(f"cannot read own channel ({me.status_code}): {me.text[:200]}")
    own = me.json()["items"][0]["id"]

    r = api(requests, token, "GET", "commentThreads", params={
        "part": "snippet,replies", "allThreadsRelatedToChannelId": own,
        "order": "time", "maxResults": 50, "textFormat": "plainText"})
    if r.status_code in (401, 403):
        raise RuntimeError("YouTube refused to read comments. The key probably lacks the "
                           "youtube.force-ssl permission (see docs/SETUP.md, Part C). "
                           + r.text[:200])
    if r.status_code != 200:
        raise RuntimeError(f"comment list failed ({r.status_code}): {r.text[:200]}")

    now = datetime.now(timezone.utc)
    newest = now - timedelta(minutes=SETTINGS["min_age_minutes"])
    oldest = now - timedelta(hours=SETTINGS["max_age_hours"])
    left, done = [], 0
    for th in r.json().get("items", []):
        top = th["snippet"]["topLevelComment"]
        s = top["snippet"]
        cid = top["id"]
        if (s.get("authorChannelId") or {}).get("value") == own:
            continue
        when = datetime.fromisoformat(s["publishedAt"].replace("Z", "+00:00"))
        if when > newest or when < oldest:
            continue
        if th["snippet"].get("totalReplyCount", 0) > 0:
            continue   # already answered (by you or someone else): never double-reply
        text = s.get("textOriginal") or s.get("textDisplay") or ""
        kind = classify(text)
        if kind.startswith("skip"):
            left.append(f"{cid}: {kind}: {text[:70]!r}")
            continue
        if kind == "question" and not SETTINGS["reply_to_questions"]:
            left.append(f"{cid}: question (left for you): {text[:70]!r}")
            continue
        if kind == "neutral" and not SETTINGS["reply_to_neutral"]:
            continue
        if done >= SETTINGS["max_replies_per_run"]:
            break
        reply = make_reply(kind, cid, s.get("authorDisplayName"))
        if DRY_RUN:
            log(f"  DRY RUN would reply to {text[:60]!r} -> {reply!r}")
            done += 1
            continue
        w = api(requests, token, "POST", "comments", params={"part": "snippet"},
                json={"snippet": {"parentId": cid, "textOriginal": reply}})
        if w.status_code == 200:
            log(f"  replied to {text[:60]!r} -> {reply!r}")
            done += 1
        else:
            log(f"  reply failed ({w.status_code}): {w.text[:200]}")
            if w.status_code in (401, 403):
                break
    for line in left[:15]:
        log("  left for you: " + line)
    log(f"{acc['name']}: {done} repl{'y' if done == 1 else 'ies'} sent, {len(left)} left for you")


def main():
    if not SETTINGS["enabled"]:
        log("comment replies are switched off in config.json")
        return 0
    chans = [a for a in ACCOUNTS if a["platform"] == "youtube" and a.get("replies")
             and a.get("mode") != "off"]
    if not chans:
        log("No channel has \"replies\": true in accounts.json")
        return 0
    import requests
    problems = 0
    for acc in chans:
        try:
            run_channel(requests, acc)
        except Exception as exc:
            problems += 1
            log(f"{acc['name']}: {exc}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
