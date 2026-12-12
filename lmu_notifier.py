#!/usr/bin/env python3
"""
Le Mans Ultimate Special Events -> Discord notifier.

Run it every 10-15 minutes (GitHub Actions, cron, a Raspberry Pi...).
Each run it:
  1. posts a "this weekend" announcement for any event whose weekend is
     coming up (default: 5 days before),
  2. posts a reminder shortly before each race time slot (default: 60 min),
  3. optionally checks the official LMU news feed and posts new articles
     that mention Special Events (calendar changes, time slots, etc.).

It remembers what it has already posted in state.json, so nothing is
posted twice. Standard library only, no installs needed.

Usage:
  python lmu_notifier.py              # normal run
  python lmu_notifier.py --dry-run    # print what would be posted, post nothing
  python lmu_notifier.py --test       # send one test message to the webhook
  python lmu_notifier.py --list       # show upcoming events and their times

The webhook URL comes from the DISCORD_WEBHOOK_URL environment variable.
"""

import argparse
import html
import json
import re
import os
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVENTS_FILE = HERE / "events.json"
STATE_FILE = HERE / "state.json"
USER_AGENT = "DiscordBot (lmu-discord-notifier, 1.0)"
EMBED_COLOUR = 0xE30613  # red


# ---------------------------------------------------------------- helpers

def now_utc():
    override = os.environ.get("LMU_NOW")  # for testing: e.g. 2026-12-14T09:00:00Z
    if override:
        return parse_dt(override)
    return datetime.now(timezone.utc)


def parse_dt(value):
    """Parse an ISO date-time. Values without a timezone are treated as UTC."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def discord_time(dt, style="F"):
    """Discord shows <t:...> tags in each reader's own local time."""
    return f"<t:{int(dt.timestamp())}:{style}>"


def load_json(path, default):
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def post_to_discord(webhook_url, payload, dry_run):
    if dry_run:
        print("---- would post ----")
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"Discord returned HTTP {resp.status}")


def mention(config):
    role_id = str(config.get("ping_role_id") or "").strip()
    return f"<@&{role_id}>" if role_id else ""


def allowed_mentions(config):
    role_id = str(config.get("ping_role_id") or "").strip()
    return {"parse": [], "roles": [role_id] if role_id else []}


# ---------------------------------------------------------------- events

class Event:
    def __init__(self, raw):
        self.id = raw["id"]
        self.name = raw["name"]
        self.track = raw.get("track", "TBA")
        self.duration = raw.get("duration", "")
        self.classes = raw.get("classes", [])
        self.notes = raw.get("notes", "")
        self.link = raw.get("link", "")
        self.weekend_start = date.fromisoformat(raw["weekend_start"])
        self.weekend_end = date.fromisoformat(raw.get("weekend_end", raw["weekend_start"]))
        self.slots = sorted(parse_dt(s) for s in raw.get("slots_utc", []))

    @property
    def starts(self):
        return datetime.combine(self.weekend_start, time(0, 0), timezone.utc)

    @property
    def ends(self):
        # end of the last day, or 30 h after the last slot, whichever is later
        end = datetime.combine(self.weekend_end, time(23, 59), timezone.utc)
        if self.slots:
            end = max(end, self.slots[-1] + timedelta(hours=30))
        return end

    def title(self):
        bits = [self.duration, self.track]
        return f"{self.name}: " + " · ".join(b for b in bits if b)

    def fields(self):
        fields = [
            {"name": "Track", "value": self.track or "TBA", "inline": True},
            {"name": "Length", "value": self.duration or "-", "inline": True},
            {"name": "Classes", "value": ", ".join(self.classes) or "-", "inline": True},
        ]
        if self.slots:
            lines = [f"• {discord_time(s, 'F')} ({discord_time(s, 'R')})" for s in self.slots]
            fields.append({"name": "Race start times (your local time)",
                           "value": "\n".join(lines)[:1024], "inline": False})
        else:
            fields.append({"name": "Race start times",
                           "value": "Not announced yet. Check in game or on RaceControl.",
                           "inline": False})
        return fields


def announcement_payload(event, config):
    days = (event.weekend_start - now_utc().date()).days
    if days < 0:
        when = "is underway"
    elif days == 0:
        when = "starts today"
    else:
        when = f"starts in {days} day{'s' if days != 1 else ''}"
    embed = {
        "title": f"🏁 {event.title()}",
        "description": (
            f"Special Event weekend {when}: "
            f"{event.weekend_start:%a %d %b} to {event.weekend_end:%a %d %b %Y}."
            + (f"\n\n{event.notes}" if event.notes else "")
        ),
        "color": EMBED_COLOUR,
        "fields": event.fields(),
        "footer": {"text": "Register in game or on racecontrol.gg"},
    }
    if event.link:
        embed["url"] = event.link
    return {
        "content": f"{mention(config)} New Special Event this week!".strip(),
        "embeds": [embed],
        "allowed_mentions": allowed_mentions(config),
    }


def slot_reminder_payload(event, slot, minutes, config):
    embed = {
        "title": f"⏱️ {event.title()}",
        "description": (
            f"The **{slot:%H:%M} UTC** race starts {discord_time(slot, 'R')} "
            f"({discord_time(slot, 't')} your time). Get registered and warmed up!"
        ),
        "color": EMBED_COLOUR,
        "fields": [
            {"name": "Classes", "value": ", ".join(event.classes) or "-", "inline": True},
            {"name": "Length", "value": event.duration or "-", "inline": True},
        ],
    }
    if event.link:
        embed["url"] = event.link
    return {
        "content": f"{mention(config)} Race starts in about {minutes} minutes".strip(),
        "embeds": [embed],
        "allowed_mentions": allowed_mentions(config),
    }


def check_events(events, config, state, webhook, dry_run):
    now = now_utc()
    sent = set(state.setdefault("sent", []))
    announce_days = int(config.get("announce_days_before", 5))
    remind_mins = int(config.get("remind_minutes_before", 60))
    posted = 0

    for ev in events:
        if now > ev.ends:
            continue

        # 1. weekend announcement
        key = f"{ev.id}:announce"
        if key not in sent and now >= ev.starts - timedelta(days=announce_days):
            post_to_discord(webhook, announcement_payload(ev, config), dry_run)
            sent.add(key)
            posted += 1

        # 2. per-slot reminders (skipped if remind_minutes_before is 0)
        if remind_mins > 0:
            for slot in ev.slots:
                key = f"{ev.id}:slot:{slot.isoformat()}"
                due = slot - timedelta(minutes=remind_mins)
                if key not in sent and due <= now < slot:
                    post_to_discord(webhook, slot_reminder_payload(ev, slot, remind_mins, config), dry_run)
                    sent.add(key)
                    posted += 1

    state["sent"] = sorted(sent)
    return posted


# ---------------------------------------------------------------- news feed

def check_news(config, state, webhook, dry_run):
    feed_url = config.get("news_feed_url")
    if not feed_url:
        return 0
    keywords = [k.lower() for k in config.get("news_keywords", ["special event"])]

    try:
        root = ET.fromstring(http_get(feed_url))
    except Exception as exc:  # feed down or changed: don't break the reminders
        print(f"News feed check skipped: {exc}", file=sys.stderr)
        return 0

    items = []
    for item in root.iter("item"):
        items.append({
            "id": (item.findtext("guid") or item.findtext("link") or "").strip(),
            "title": (item.findtext("title") or "").strip(),
            "link": (item.findtext("link") or "").strip(),
            "summary": (item.findtext("description") or "").strip(),
        })

    seen = set(state.get("seen_news", []))
    first_run = "seen_news" not in state
    posted = 0

    for it in reversed(items):  # oldest first
        if not it["id"] or it["id"] in seen:
            continue
        seen.add(it["id"])
        if first_run:
            continue  # don't flood the channel with old articles on day one
        text = f"{it['title']} {it['summary']}".lower()
        if any(k in text for k in keywords):
            payload = {
                "content": "📰 New from Le Mans Ultimate. Check if the schedule needs updating.",
                "embeds": [{"title": it["title"][:256], "url": it["link"], "color": EMBED_COLOUR}],
                "allowed_mentions": {"parse": []},
            }
            post_to_discord(webhook, payload, dry_run)
            posted += 1

    state["seen_news"] = sorted(seen)[-300:]
    return posted


# ---------------------------------------------------------------- official calendar

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
LINE_RE = re.compile(
    r"w\s*/\s*c\.?\s*(\d{1,2})\s*/\s*(\d{1,2})(?:\s*/\s*(\d{2,4}))?\s*[–—\-:]\s*(.+)", re.I)
DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?\s*(?:hours?|hrs?|h)\b)\s*(?:of\s+)?(.*)$", re.I)
CLASS_RE = re.compile(r"\b(?:WEC\s+|ELMS\s+)?(?:Hypercar|LMP2|LMP3|LMGT3|LMGTE|GTE|GT3)\b", re.I)
LINK_RE = re.compile(r"""href=["'](https?://(?:www\.)?lemansultimate\.com/[^"'#?]*special-events?-calendar[^"'#?]*)["']""", re.I)


def fetch_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


def html_to_lines(page):
    page = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", page)
    page = re.sub(r"(?i)<br\s*/?>|</(p|div|h\d|li|tr|td)>", "\n", page)
    page = html.unescape(re.sub(r"<[^>]+>", " ", page)).replace("\xa0", " ")
    return [re.sub(r"\s+", " ", ln).strip() for ln in page.splitlines() if ln.strip()]


MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], 1)}


def page_date(page, fallback):
    """When the calendar page was last updated: its 'modified' tag, else the
    latest written date in the page (e.g. 'UPDATED 15th October 2026')."""
    m = re.search(r"""(?:article:modified_time|dateModified)["']?\s*(?:content=|:)\s*["'](\d{4}-\d{2}-\d{2})""", page)
    if m:
        return date.fromisoformat(m[1])
    found = []
    for d, mon, y in re.findall(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(20\d\d)\b", page):
        if mon.lower() in MONTHS:
            try:
                found.append(date(int(y), MONTHS[mon.lower()], int(d)))
            except ValueError:
                pass
    return max(found) if found else fallback


def guess_year(day, month, ref):
    """Calendar lines have no year. Calendars list the coming months, so pick
    the year that puts the date from about 4 months before to 8 months after
    the page was updated."""
    for y in (ref.year - 1, ref.year, ref.year + 1):
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        if -120 <= (d - ref).days <= 245:
            return d
    return None


def parse_calendar_line(line, today):
    m = LINE_RE.search(line)
    if not m:
        return None
    day, month, year, rest = int(m[1]), int(m[2]), m[3], m[4].strip()
    if year:
        y = int(year) + (2000 if len(year) == 2 else 0)
        try:
            wc = date(y, month, day)
        except ValueError:
            return None
    else:
        wc = guess_year(day, month, today)
    if not wc:
        return None

    duration = ""
    dm = DURATION_RE.match(rest)
    if dm:
        duration, rest = dm[1].strip(), dm[2]
    cm = CLASS_RE.search(rest)
    track = (rest[:cm.start()] if cm else rest).strip(" –—-,/:")
    track = re.sub(r"\s*special event\s*$", "", track, flags=re.I).strip(" –—-,/:") or "TBA"
    classes = []
    if cm:
        classes = [c.strip(" .") for c in re.split(r",|/|&|\band\b", rest[cm.start():]) if c.strip(" .")]
    if duration:
        num = re.match(r"\d+(?:\.\d+)?", duration)[0]
        duration = f"{num} Hour" + ("" if num == "1" else "s")

    # Special Events run Friday to Sunday of the week given
    fri = wc + timedelta(days=(4 - wc.weekday()) % 7)
    return {
        "id": f"se-{fri.isoformat()}",
        "name": "LMU Special Event",
        "duration": duration,
        "track": track,
        "classes": classes,
        "weekend_start": fri.isoformat(),
        "weekend_end": (fri + timedelta(days=2)).isoformat(),
    }


def calendar_pages(config):
    """Newest calendar articles first: whatever the news page links to, then the
    fixed fallback URLs from the config."""
    urls = []
    index = config.get("calendar_index_url", "https://lemansultimate.com/news/")
    if index:
        try:
            for u in LINK_RE.findall(fetch_text(index)):
                u = u.rstrip("/") + "/"
                if u not in urls:
                    urls.append(u)
        except Exception as exc:
            print(f"Couldn't read the news page: {exc}", file=sys.stderr)
    fallback = config.get("calendar_urls",
                          ["https://lemansultimate.com/special-events-calendar-q3-4-2026/"])
    for u in fallback:
        u = u.rstrip("/") + "/"
        if u not in urls:
            urls.append(u)
    return urls[:5]


def fetch_calendar_events(config, state):
    """Returns (events, ok). ok is False if no calendar page could be read."""
    if not config.get("auto_calendar", True):
        return [], True
    today = now_utc().date()
    found, pages_read = {}, 0
    for url in calendar_pages(config):
        try:
            page = fetch_text(url)
        except Exception as exc:
            print(f"Couldn't read {url}: {exc}", file=sys.stderr)
            continue
        pages_read += 1
        ref = min(page_date(page, today), today)
        for ln in html_to_lines(page):
            ev = parse_calendar_line(ln, ref)
            if ev and ev["weekend_start"] not in found:  # newest page wins
                ev["link"] = url
                found[ev["weekend_start"]] = ev
    # healthy = the calendar was readable and still lists something upcoming
    ok = pages_read > 0 and any(date.fromisoformat(e["weekend_end"]) >= today for e in found.values())
    print(f"Calendar: read {pages_read} page(s), found {len(found)} event(s).")
    return list(found.values()), ok


def calendar_health(ok, config, state, webhook, dry_run):
    """If the calendar can't be read for a week (e.g. the site changed), say so once."""
    today = now_utc().date()
    if ok:
        state["calendar_last_ok"] = today.isoformat()
        state.pop("calendar_warned", None)
        return 0
    last = state.setdefault("calendar_last_ok", today.isoformat())
    if (config.get("warn_if_calendar_breaks", True)
            and not state.get("calendar_warned")
            and (today - date.fromisoformat(last)).days >= 7):
        post_to_discord(webhook, {
            "content": "⚠️ The LMU notifier hasn't found any upcoming Special Events on the official "
                       "calendar for a week. Either none have been announced yet, or the Le Mans "
                       "Ultimate website has changed and new events may be missed.",
            "allowed_mentions": {"parse": []},
        }, dry_run)
        state["calendar_warned"] = True
        return 1
    return 0


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print messages instead of posting")
    ap.add_argument("--test", action="store_true", help="send a single test message")
    ap.add_argument("--list", action="store_true", help="list upcoming events")
    args = ap.parse_args()

    data = load_json(EVENTS_FILE, None)
    if data is None:
        sys.exit(f"Missing {EVENTS_FILE.name}")
    config = data.get("config", {})
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "")

    if args.test:
        if not webhook and not args.dry_run:
            sys.exit("Set the DISCORD_WEBHOOK_URL environment variable (or use --dry-run).")
        post_to_discord(webhook, {"content": "✅ LMU Special Events notifier is connected.",
                                  "allowed_mentions": {"parse": []}}, args.dry_run)
        return

    state = load_json(STATE_FILE, {})

    # Start from the official calendar; anything filled in by hand in events.json
    # for the same weekend (other than blanks or "TBA") overrides it.
    auto, calendar_ok = fetch_calendar_events(config, state)
    merged = {a["weekend_start"]: a for a in auto}
    for m in data.get("events", []):
        base = dict(merged.get(m["weekend_start"], {}))
        base.update({k: v for k, v in m.items() if v not in ("", [], None, "TBA")})
        base.setdefault("track", "TBA")
        merged[m["weekend_start"]] = base
    events = sorted((Event(e) for e in merged.values()), key=lambda e: e.weekend_start)

    if args.list:
        now = now_utc()
        for ev in events:
            if now <= ev.ends:
                slots = ", ".join(f"{s:%a %d %b %H:%M}Z" for s in ev.slots) or "times TBA"
                print(f"{ev.weekend_start}  {ev.title()}  [{', '.join(ev.classes)}]  [{slots}]")
        return

    if not webhook and not args.dry_run:
        sys.exit("Set the DISCORD_WEBHOOK_URL environment variable (or use --dry-run).")

    n = calendar_health(calendar_ok, config, state, webhook, args.dry_run)
    n += check_events(events, config, state, webhook, args.dry_run)
    n += check_news(config, state, webhook, args.dry_run)

    # Keep-alive: GitHub switches off scheduled runs in public repos after
    # 60 days without a commit. Touching state.json every 30 days makes the
    # workflow commit it, which counts as activity.
    today = now_utc().date()
    last = state.get("keepalive")
    if not last or (today - date.fromisoformat(last)).days >= 30:
        state["keepalive"] = today.isoformat()

    if not args.dry_run:
        save_json(STATE_FILE, state)
    print(f"Done: {n} message(s) {'would be ' if args.dry_run else ''}posted.")


if __name__ == "__main__":
    main()
