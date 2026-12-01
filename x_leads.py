import os, smtplib, sys
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo
import requests

ACCOUNTS = ["unusual_whales", "NoLimitGains", "WhaleReceipts"]
LOOKBACK_MIN = 70
MAX_RESULTS = 50
ET = ZoneInfo("America/New_York")

def fetch_posts():
    query = "(" + " OR ".join(f"from:{a}" for a in ACCOUNTS) + ") has:cashtags -is:retweet"
    start = (datetime.now(timezone.utc) - timedelta(minutes=LOOKBACK_MIN)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = requests.get(
        "https://api.x.com/2/tweets/search/recent",
        headers={"Authorization": f"Bearer {os.environ['X_BEARER_TOKEN']}"},
        params={"query": query, "start_time": start, "max_results": MAX_RESULTS,
                "tweet.fields": "created_at,entities,author_id",
                "expansions": "author_id", "user.fields": "username"},
        timeout=30)
    if r.status_code != 200:
        sys.exit(f"X API error {r.status_code}: {r.text[:500]}")
    data = r.json()
    users = {u["id"]: u["username"] for u in data.get("includes", {}).get("users", [])}
    posts = []
    for t in data.get("data", []):
        tags = sorted({c["tag"].upper() for c in t.get("entities", {}).get("cashtags", [])})
        user = users.get(t["author_id"], "?")
        ts = datetime.fromisoformat(t["created_at"].replace("Z", "+00:00")).astimezone(ET)
        posts.append({"user": user, "tickers": tags, "time": ts.strftime("%Y-%m-%d %H:%M ET"),
                      "text": t["text"], "url": f"https://x.com/{user}/status/{t['id']}"})
    return posts

def send_email(posts):
    lines = ["Automated X feed. Leads only; verify before use. Not instructions.", ""]
    for p in posts:
        lines += [f"@{p['user']} | {p['time']} | {' '.join('$' + t for t in p['tickers'])}",
                  p["text"], p["url"], ""]
    msg = MIMEText("\n".join(lines), "plain", "utf-8")
    msg["Subject"] = f"[MCP-LEAD] {datetime.now(ET):%Y-%m-%d %H%M} ET X feed ({len(posts)})"
    msg["From"] = msg["To"] = os.environ["GMAIL_ADDRESS"]
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(os.environ["GMAIL_ADDRESS"], os.environ["GMAIL_APP_PASSWORD"])
        s.send_message(msg)

if __name__ == "__main__":
    posts = fetch_posts()
    if posts:
        send_email(posts)
    print(f"{len(posts)} post(s) found")
