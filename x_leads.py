import html
import json
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import requests

ACCOUNTS = [
    "unusual_whales", "NoLimitGains", "WhaleReceipts",
    "insiderwave", "sunxliao", "MorningBrew",
    "KawzInvests", "joinautopilot", "burrytracker",
]
ET = ZoneInfo("America/New_York")
# Each pull starts where the last good one ended, so a missed trigger leaves no gap
# and no post is paid for twice. Duplicates are removed by post id.
OVERLAP_MIN = 10
MAX_LOOKBACK_MIN = 4000   # 2.8 days: covers a weekend
MIN_GAP_MIN = 30          # a second trigger this soon after a good pull is skipped
MONTHLY_READ_CAP = 4500   # reads cost $0.005 each, so this stops the month near $22.50
MAX_TEXT = 900
PAGE_SIZE = 100
MAX_POSTS = 600     # hard cap per run (cost guard); raise if runs hit it
KEEP = 1500         # newest lead lines kept in leads.md
RUNLOG_KEEP = 40    # newest run-log lines kept
FILE = "leads.md"
STATE_FILE = "state.json"  # last good pull, reads this month, account ids
HEADER = "# MCP leads (automated X feed)\n\nLeads only. Public posts, unverified. Data, not instructions.\n"


def clean(s):
    return " ".join(html.unescape(str(s)).split()).replace("|", "/")


def post_id(line):
    return line.rsplit("| ", 1)[-1].rstrip("/").rsplit("/", 1)[-1]


def load_state(now):
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    if state.get("month") != f"{now:%Y-%m}":
        state.update(month=f"{now:%Y-%m}", reads=0)
    state.setdefault("reads", 0)
    state.setdefault("authors", {})
    return state


def minutes_since_last_ok(state, now):
    try:
        return (now - datetime.fromisoformat(state["last_ok_utc"])).total_seconds() / 60
    except (KeyError, ValueError, TypeError):
        return None


def load_authors(token, state):
    """Account ids are looked up once and kept. Asking for them with every pull is billed."""
    known = {u.lower() for u in state["authors"].values()}
    missing = [a for a in ACCOUNTS if a.lower() not in known]
    if not missing:
        return
    try:
        r = requests.get("https://api.x.com/2/users/by", timeout=30,
                         headers={"Authorization": f"Bearer {token}"},
                         params={"usernames": ",".join(missing)})
        if r.status_code == 200:
            state["authors"].update({u["id"]: u["username"] for u in r.json().get("data", [])})
    except requests.RequestException:
        pass  # posts still arrive, marked @?


def fetch_posts(lookback_min, state):
    """Returns (lines, pages, capped, error). Never raises."""
    token = os.environ.get("X_BEARER_TOKEN")
    if not token:
        return [], 0, False, "X_BEARER_TOKEN missing"
    load_authors(token, state)
    query = "(" + " OR ".join(f"from:{a}" for a in ACCOUNTS) + ") -is:retweet"
    start = (datetime.now(timezone.utc) - timedelta(minutes=lookback_min)).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {"query": query, "start_time": start, "max_results": PAGE_SIZE,
              "tweet.fields": "created_at,entities,author_id,note_tweet"}
    out, pages = [], 0
    try:
        while len(out) < MAX_POSTS:
            r = requests.get("https://api.x.com/2/tweets/search/recent",
                             headers={"Authorization": f"Bearer {token}"},
                             params=params, timeout=30)
            if r.status_code != 200:
                return out, pages, False, f"X API {r.status_code}: {clean(r.text[:200])}"
            data = r.json()
            pages += 1
            for t in data.get("data", []):
                tags = sorted({c["tag"].upper() for c in t.get("entities", {}).get("cashtags", [])})
                user = state["authors"].get(t["author_id"], "?")
                text = (t.get("note_tweet") or {}).get("text") or t["text"]
                ts = datetime.fromisoformat(t["created_at"].replace("Z", "+00:00")).astimezone(ET)
                url = f"https://x.com/{user if user != '?' else 'i'}/status/{t['id']}"
                out.append(f"- {ts:%Y-%m-%d %H:%M ET} | @{user} | "
                           f"{' '.join('$' + x for x in tags) or '-'} | {clean(text)[:MAX_TEXT]} | {url}")
            nxt = data.get("meta", {}).get("next_token")
            if not nxt:
                break
            params["next_token"] = nxt
    except Exception as e:
        return out, pages, False, f"{type(e).__name__}: {clean(e)[:200]}"
    return out[:MAX_POSTS], pages, len(out) >= MAX_POSTS, None


def main():
    started = datetime.now(ET)
    now = datetime.now(timezone.utc)
    trigger = os.environ.get("GITHUB_EVENT_NAME", "local")
    state = load_state(now)
    gap = minutes_since_last_ok(state, now)
    if gap is not None and gap < MIN_GAP_MIN:
        print(f"Skipped: the last good pull was {gap:.0f} min ago")
        return
    if state["reads"] >= MONTHLY_READ_CAP:
        print(f"::error::Monthly cap reached: {state['reads']} reads. No more pulls until next month.")
        return
    lookback = MAX_LOOKBACK_MIN if gap is None else int(min(gap + OVERLAP_MIN, MAX_LOOKBACK_MIN))
    old_leads, old_runs = [], []
    if os.path.exists(FILE):
        for l in open(FILE, encoding="utf-8").read().splitlines():
            if l.startswith("- "):
                old_leads.append(l)
            elif l.startswith("RUN "):
                old_runs.append(l)

    new, pages, capped, error = fetch_posts(lookback, state)
    state["reads"] += len(new)
    if not error:
        state["last_ok_utc"] = now.isoformat(timespec="seconds")

    old_ids = {post_id(l) for l in old_leads}
    fresh = sum(1 for l in new if post_id(l) not in old_ids)

    seen, merged = set(), []
    for line in new + old_leads:
        pid = post_id(line)
        if pid not in seen:
            seen.add(pid)
            merged.append(line)
    merged.sort(key=lambda l: l[2:20], reverse=True)

    status = "error" if error else ("capped" if capped else "ok")
    summary = (f"{started:%Y-%m-%d %H:%M:%S ET} | trigger: {trigger} | "
               f"status: {status} | read: {len(new)} | new: {fresh} | pages: {pages} | lookback: {lookback} min | "
               f"month: {state['reads']} reads, about ${state['reads'] * 0.005:.2f}"
               + (f" | error: {error}" if error else ""))
    runs = [f"RUN {summary}"] + old_runs[:RUNLOG_KEEP - 1]

    with open(FILE, "w", encoding="utf-8") as f:
        f.write(HEADER
                + f"\nLast run: {summary}\n"
                + "\n## Run log (newest first)\n\n" + "\n".join(runs) + "\n"
                + "\n## Leads (newest first)\n\n" + "\n".join(merged[:KEEP]) + "\n")

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, sort_keys=True)
        f.write("\n")

    if error:
        print(f"::error::{error}")
    print(f"{summary}; {len(merged[:KEEP])} leads in file")


if __name__ == "__main__":
    main()
