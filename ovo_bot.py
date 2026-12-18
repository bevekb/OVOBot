#!/usr/bin/env python3
"""OVO Bot: watches for Drake tour dates and tickets, and pushes alerts to an iPhone via ntfy.

  python3 ovo_bot.py             check once (this is what the schedule runs)
  python3 ovo_bot.py --dry-run   check once, print alerts, send and save nothing
  python3 ovo_bot.py --test      send a test notification
  python3 ovo_bot.py --topic     show the private ntfy topic to subscribe to

Standard library only. Settings come from config.json or the NTFY_TOPIC variable.
"""
import gzip
import html
import json
import os
import re
import secrets
import ssl
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "config.json"
STATE = Path(os.environ.get("OVO_BOT_STATE", HERE / "state.json"))

# Live Nation lists every Ticketmaster show, with sale and presale times. Ticketmaster's own
# site isn't used because it refuses requests from GitHub's servers.
# This ID is Drake the rapper. Drake White, Drake Milligan etc. have their own.
LIVENATION_ID = "K8vZ917Gp47"
LIVENATION = f"https://www.livenation.com/artist/{LIVENATION_ID}/drake-events"
OFFICIAL = "https://drakerelated.com/"
NEWS = ("https://news.google.com/rss/search?q=Drake+(tour+OR+tickets+OR+presale)+when:1d"
        "&hl=en-US&gl=US&ceid=US:en")

URGENT, NORMAL, QUIET = 5, 3, 2
BROKEN_AFTER = timedelta(hours=2)     # warn if a source is unreadable this long
NEWS_COOLDOWN = timedelta(hours=12)   # one news alert per announcement, not fifty
HEARTBEAT = timedelta(days=7)         # silent "still watching" message

USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/18.0 Safari/605.1.15")


class Unreadable(Exception):
    """The page loaded but doesn't look the way we expect."""


# ---------- network ----------

def tls():
    ctx = ssl.create_default_context()
    # python.org builds on macOS can ship without root certificates
    if not ctx.cert_store_stats()["x509_ca"] and os.path.exists("/etc/ssl/cert.pem"):
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    return ctx


def fetch(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Accept-Language": "en-US,en", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=30, context=tls()) as r:
        body = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return body.decode("utf-8", "replace")


def push(title, message, url=None, priority=URGENT, tags=()):
    payload = {"topic": topic(), "title": title, "message": message,
               "priority": priority, "tags": list(tags)}
    if url:
        payload["click"] = url
    req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30, context=tls()) as r:
        return json.load(r)


def topic():
    """The topic name works like a password: anyone who knows it can read the alerts."""
    if os.environ.get("NTFY_TOPIC"):
        return os.environ["NTFY_TOPIC"].strip()
    if os.environ.get("GITHUB_ACTIONS"):
        sys.exit("The NTFY_TOPIC secret is missing, so alerts have nowhere to go.")
    if CONFIG.exists():
        return json.loads(CONFIG.read_text())["ntfy_topic"]
    name = "ovo-bot-" + secrets.token_hex(8)
    CONFIG.write_text(json.dumps({"ntfy_topic": name}, indent=2) + "\n")
    return name


# ---------- sources ----------

def parse_time(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def sale_details(page):
    """Sale times by event ID, from the data embedded in Live Nation's page."""
    data = ""
    for chunk in re.findall(r'self\.__next_f\.push\((\[1,.*?\])\)</script>', page, re.S):
        try:
            data += json.loads(chunk)[1]
        except ValueError:
            continue
    details, decoder = {}, json.JSONDecoder()
    for m in re.finditer(r'\{"event_data_type":', data):
        try:
            e = decoder.raw_decode(data, m.start())[0]
        except ValueError:
            continue
        onsale = parse_time(e.get("sales_start_datetime_utc"))
        presales = [t for p in e.get("presales") or [] if (t := parse_time(p.get("start_datetime_utc")))
                    and (not onsale or t < onsale)]
        details[e.get("discovery_id")] = {
            "url": e.get("url"), "onsale": onsale.isoformat() if onsale else None,
            "presale": min(presales).isoformat() if presales else None}
    return details


def livenation_shows(page, now):
    if LIVENATION_ID not in page:
        raise Unreadable("not Drake's page")
    details, shows = sale_details(page), {}
    for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for e in data if isinstance(data, list) else [data]:
            if not isinstance(e, dict) or "Event" not in str(e.get("@type")):
                continue
            if re.search("Completed|Cancelled", str(e.get("eventStatus"))):
                continue
            start = parse_time(e.get("startDate"))
            if start and start < now - timedelta(days=1):
                continue
            url = e.get("url") or LIVENATION
            m = re.search(r"/event/([^/?]+)", url)
            extra = details.get(m[1] if m else None, {})
            place = e.get("location") or {}
            place = place[0] if isinstance(place, list) and place else place
            place = place if isinstance(place, dict) else {}
            address = place.get("address")
            city = (address.get("addressLocality") if isinstance(address, dict) else "") or ""
            date = start.date().isoformat() if start else ""
            # VIP and other extra listings for the same night count as one show
            key = f"{date}|{city.strip().lower()}" if date and city else f"id|{url}"
            shows.setdefault(key, {
                "key": key, "date": date, "city": city, "venue": place.get("name") or e.get("name", ""),
                "url": extra.get("url") or url, "onsale": extra.get("onsale"),
                "presale": extra.get("presale")})
    if not shows and not re.search(r"no upcoming shows", page, re.I):
        raise Unreadable("found neither shows nor the 'no upcoming shows' message")
    return list(shows.values())


def official_mentions_tour(page):
    if "Drake Related" not in page:
        raise Unreadable("not Drake's site")
    links = " ".join(re.findall(r'href="([^"]*)"', page))
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return bool(re.search(r"\b(tour|tickets?|presale)\b", f"{links} {text}", re.I))


OTHER_DRAKES = (r"(?:White|Milligan|Bell|Maye|London|Jensen|University|Bulldogs?|Relays|Hotel|"
                r"(?:&|and) Josh|Night|Party|Tribute|Theat(?:re|er))\b")
DRAKE = rf"(?<!Nick )\bDrake\b(?!['’]?s?\s+{OTHER_DRAKES})"
ANNOUNCED = re.compile(
    rf"{DRAKE}.*\b(?:announc|unveil|reveal|drops?\b|releas|adds?\b|sets?\b).*\b(?:tour|dates|shows|tickets?|presale)\b"
    rf"|{DRAKE}.*\bconfirms?\b.*\b(?:dates|tickets?|presale)\b"
    rf"|{DRAKE}.*\btour\b.*\b(?:announced|on sale|presale|pre-sale|dates (?:revealed|released))\b"
    rf"|{DRAKE}.*\btickets?\b.*\b(?:on sale|go on sale|presale|pre-sale)\b", re.I)
SPECULATION = re.compile(
    r"\?|rumou?r|speculat|everything we know|so far|could|might|when will|will drake|prediction|odds|"
    r"expected|teas|hint|fans (?:want|think)|no (?:dates|tickets)|yet to|hasn['’]t", re.I)


def news_matches(xml, now):
    try:
        items = ET.fromstring(xml).iter("item")
    except ET.ParseError as e:
        raise Unreadable(f"bad news feed ({e})")
    found = []
    for item in items:
        outlet = item.findtext("source") or ""
        title = html.unescape(item.findtext("title") or "").removesuffix(f" - {outlet}")
        try:
            published = parsedate_to_datetime(item.findtext("pubDate"))
        except (TypeError, ValueError):
            continue
        if now - published < timedelta(days=1) and ANNOUNCED.search(title) and not SPECULATION.search(title):
            found.append({"title": title, "outlet": outlet, "url": item.findtext("link"),
                          "published": published.isoformat()})
    return found


# ---------- deciding what to send ----------

def pretty_date(iso):
    return datetime.fromisoformat(iso).strftime("%a %b %-d, %Y") if iso else "Date TBA"


def describe(shows, limit=8):
    shows = sorted(shows, key=lambda s: s["date"] or "9999")
    lines = [" · ".join(x for x in (pretty_date(s["date"]), s["city"], s["venue"]) if x)
             for s in shows[:limit]]
    if len(shows) > limit:
        lines.append(f"…and {len(shows) - limit} more")
    return "\n".join(lines)


def local_time(dt):
    return dt.astimezone().strftime("%a %b %-d, %-I:%M %p %Z")


SALES = {"presale": "DRAKE PRESALE IS OPEN", "onsale": "DRAKE TICKETS ON SALE NOW"}


def sale_summary(shows, now):
    lines = []
    for sale, name in (("presale", "Presale"), ("onsale", "General sale")):
        times = [t for s in shows if (t := parse_time(s[sale]))]
        upcoming = sorted(t for t in times if t > now)
        if upcoming:
            some = " (open now for some shows)" if len(upcoming) < len(times) else ""
            first = "from " if len(set(upcoming)) > 1 else ""
            lines.append(f"{name}: {first}{local_time(upcoming[0])}{some}")
        elif times:
            lines.append(f"{name}: open now")
    return "\n".join(lines) or "Sale times aren't listed yet."


def check(state, now, get=fetch, send=push, log=print):
    """Run every source once. State only records an alert after it was really sent."""
    known = state.setdefault("shows", {})
    seen_news = state.setdefault("news", {})
    broken = state.setdefault("broken", {})

    def read(name, url, parse):
        try:
            result = parse(get(url))
        except Exception as e:  # one bad source must never stop the others
            log(f"{name}: FAILED {type(e).__name__}: {e}")
            b = broken.setdefault(name, {"since": now.isoformat(), "fails": 0, "warned": False})
            b["fails"] += 1  # the count keeps one failure either side of a sleep from warning
            if not b["warned"] and b["fails"] >= 6 and now - datetime.fromisoformat(b["since"]) >= BROKEN_AFTER:
                send("OVO Bot needs a look",
                     f"{name} has been unreadable for 2+ hours. The other sources are still checked.",
                     url, NORMAL, ["warning"])
                b["warned"] = True
            return None
        broken.pop(name, None)
        return result

    listed = read("Live Nation", LIVENATION, lambda p: livenation_shows(p, now))
    log(f"shows listed: {'-' if listed is None else len(listed)}")
    listed = listed or []
    started = lambda s, sale: bool(parse_time(s.get(sale)) and parse_time(s[sale]) <= now)

    new = [s for s in listed if s["key"] not in known]
    if new:
        send(f"DRAKE TOUR: {len(new)} new show{'s' if len(new) != 1 else ''} listed",
             describe(new) + "\n\n" + sale_summary(new, now),
             new[0]["url"] if len(new) == 1 else LIVENATION, URGENT, ["rotating_light", "owl"])
        for s in new:
            known[s["key"]] = {**s, "alerted": [x for x in SALES if started(s, x)]}

    # Sale times can be added or moved later, so keep them current
    for s in listed:
        for sale in SALES:
            old = known[s["key"]]
            if s[sale] and s[sale] != old.get(sale):
                old[sale] = s[sale]
                if not started(s, sale) and sale in old["alerted"]:
                    old["alerted"].remove(sale)
    for sale, title in SALES.items():
        opened = [s for s in known.values() if sale not in s["alerted"] and started(s, sale)]
        if opened:
            send(title, describe(opened), opened[0]["url"] if len(opened) == 1 else LIVENATION,
                 URGENT, ["tickets", "rotating_light"])
            for s in opened:
                s["alerted"].append(sale)

    tour_on_site = read("Drake's website", OFFICIAL, official_mentions_tour)
    if tour_on_site and not state.get("official"):
        send("Drake's official site now mentions a tour", "Tap to check drakerelated.com.",
             OFFICIAL, URGENT, ["eyes"])
    if tour_on_site is not None:
        state["official"] = tour_on_site

    # News catches an Instagram-style announcement before the ticket sites update.
    # Two separate outlets are required, so one odd headline can't set it off.
    articles = read("News", NEWS, lambda p: news_matches(p, now))
    if articles is not None:
        fresh = [a for a in articles if a["url"] not in seen_news]
        outlets = {a["outlet"] for a in articles}
        last = state.get("news_alerted")
        cooling = last and now - datetime.fromisoformat(last) < NEWS_COOLDOWN
        log(f"news: {len(articles)} announcement headlines from {len(outlets)} outlets")
        if fresh and len(outlets) >= 2 and not cooling:
            send("Drake tour news just broke",
                 "\n".join(f"{a['title']} ({a['outlet']})" for a in fresh[:3]),
                 fresh[0]["url"], URGENT, ["newspaper", "owl"])
            state["news_alerted"] = now.isoformat()
        if cooling or len(outlets) >= 2:
            for a in articles:
                seen_news[a["url"]] = a["published"]
        week_ago = (now - timedelta(days=7)).isoformat()
        for url in [u for u, when in seen_news.items() if when < week_ago]:
            del seen_news[url]

    beat = state.get("heartbeat")
    if beat is None:
        state["heartbeat"] = now.isoformat()
    elif now - datetime.fromisoformat(beat) >= HEARTBEAT:
        send("OVO Bot is still watching", f"{len(known)} shows found so far.", None, QUIET, ["owl"])
        state["heartbeat"] = now.isoformat()


def save(state):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    tmp.replace(STATE)


def main(args):
    if "--topic" in args:
        print(topic())
        return
    if "--test" in args:
        r = push("OVO Bot is connected", "Real alerts will look like this. Tap to open Drake's "
                 "Live Nation page.", LIVENATION, URGENT, ["owl"])
        print("ntfy accepted message", r["id"])
        return
    dry = "--dry-run" in args
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    print(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    sender = (lambda t, m, *a: print(f"[would send] {t}\n{m}")) if dry else push
    try:
        check(state, datetime.now(timezone.utc), send=sender)
    finally:
        if not dry:
            save(state)


if __name__ == "__main__":
    main(sys.argv[1:])
