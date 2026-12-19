"""Schedule this week's Wednesday "Last call" or Thursday menu email in Klaviyo, the morning of the send.

Why: a campaign scheduled days ahead kept the audience it had on the day it was scheduled, so
customers who came off the 6-day new-customer hold in between never got it (found 2026-10-07).
Scheduling the same morning keeps the audience current.

Scope (authorized by Luke 2026-10-07): these two weekly campaigns ONLY. The script copies last
week's campaign (same template, subject, sender), sets the fixed audience below and today's send
time, and schedules it. It never writes new content and never touches any other campaign.

Dry run is the default. --go makes the changes. Exits non-zero when something needs a human,
which makes GitHub email the account owner.

    python menu_send_scheduler.py                # dry run, decides Wed/Thu from today's date
    python menu_send_scheduler.py --day thu      # dry run as if it were Thursday
    python menu_send_scheduler.py --go
    python menu_send_scheduler.py --go --wait 10 # wait up to 10 min for a just-rebuilt feed to publish

Never sends an out-of-date menu: the live web feed must show the right ordering deadline (today for
Wednesday, next Wednesday for Thursday) before anything is scheduled. Added 2026-10-12 after the 10/8
Thursday email went out with the previous week's menu because the feed had not rebuilt yet.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
API = "https://a.klaviyo.com/api"
# 2026-10-15: Klaviyo started rejecting the 2024-10-15 send_strategy shape (options_static) on PATCH, so 4 of
# 5 Thursday runs failed. From 2025-10-15 on, the send time sits directly on send_strategy.datetime.
REVISION = "2026-07-15"
FEED = "https://thestrongkitchen.github.io/merchant-feed/products.json"   # Klaviyo web feed TSK_MENU reads this

# RHnbkL added back 12/19 (Luke): it was in the menu emails through 7/3/2026 and got dropped 7/6, so 63 current
# customers who are on neither list never got a menu email.
LISTS = ["TnEuwQ", "Upt57m", "RHnbkL"]        # Account Created, Newsletter, Active Purchasers - 90 Days
EXCLUDE_ALWAYS = ["U9cFGd",                   # first order in the last 6 days (welcome emails only)
                  "Vj59k9",                   # bot registrations
                  "X9grHS"]                   # not engaged 30 days
QUIET = "X9grHS"
# Luke 12/19: from this send date on, the Wednesday and Thursday emails go to the FULL list again (quiet people
# included), as before. Reason: the full-list Monday email ended 10/5, so anyone who went 30 days without opening
# was dropped and never mailed again (2,361 recipients on 10/7 -> 1,834 on 12/16). Bots stay out.
FULL_LIST_FROM = datetime(2026, 12, 20).date()
FIRST_MONTH = "Y6NRej"                        # 1-4 orders, ordered in last 35 days: skip Thursday only

# Holiday moves: the run on the key date schedules its email for the value date instead (same time of day).
# The run still happens on the usual day, so the feed check and the Google/GitHub triggers are unchanged.
# 2026-11-26 is Thanksgiving: Luke moved that Thursday menu email to Friday 11/27 noon.
SEND_DATE_MOVES = {
    datetime(2026, 11, 26).date(): datetime(2026, 11, 27).date(),
    # Christmas break (Luke 12/10): ordering reopens Thu 12/24, but the menu email goes Sat 12/26.
    # Luke 12/19: the SK Insider invite goes Thu 12/24 9 AM (the burrito moved to 12/31); this one goes Sat 9 AM.
    datetime(2026, 12, 24).date(): datetime(2026, 12, 26).date(),
}

# One-off send hours: send date -> hour ET (Luke 12/18: "Sat morning").
SEND_HOUR_MOVES = {
    datetime(2026, 12, 26).date(): 9,
}

# Send dates when newer customers (FIRST_MONTH) get the Thursday menu email too. Luke skips them on a normal week
# because they get an email about their last order and next gift; on 12/26 they come off a closed week (Luke 12/18).
INCLUDE_FIRST_MONTH_ON = {
    datetime(2026, 12, 26).date(),
    datetime(2026, 12, 31).date(),     # two new meals announced (Luke 12/19)
}

# One-time extra exclusions: send date -> lists. 12/26 (Luke 12/19): the SK Insider invite recipients already heard
# "the menu is open again" on 12/24, so they skip Saturday (standard list + Delivery Plus list).
EXTRA_EXCLUDE = {
    # V73sZR = 69 quiet regulars who get their own "A gift for you" email on Sun 12/27 (Luke 12/19).
    datetime(2026, 12, 26).date(): ["WMgQcS", "VsBuCe", "V73sZR"],
}

# Christmas break (Luke 12/10): the menu is CLOSED for ordering 12/17-12/23, no deliveries 12/27-28.
# No Thursday menu email on 12/17 and no Wednesday last call on 12/23.
NO_EMAIL_DAYS = {
    datetime(2026, 12, 17).date(),
    datetime(2026, 12, 23).date(),
}

# One-off holiday versions (Luke 12/10): never copy these as "last week's" email, or the next copy would
# repeat their holiday wording. 12/10 = Thursday "last menu before the break"; 12/16 = Wednesday "last call
# before the break" (Claude prepared it as a draft with that day's name, so the 12/16 run reuses it).
NOT_A_COPY_SOURCE = {
    "01M9F8BFZ3883NS24RFT9KXHRJ",
    "01M9FXM1JX265K03D0SG88TVM1",
    # 12/31 = one email announcing two new meals (Luke 12/19); pre-made draft with its own subject line.
    "01MA745F442QX3KR7FSDPHVQQ1",
}

SENDS = {
    "wed": {"name": "Weekly Menu Send - Wednesday", "hour": 9, "minute": 0, "cutoff_hour": 14,
            "excluded": EXCLUDE_ALWAYS},
    "thu": {"name": "Weekly Menu Send - Thursday", "hour": 12, "minute": 0, "cutoff_hour": 15,
            "excluded": EXCLUDE_ALWAYS + [FIRST_MONTH]},
}


def call(method, path, body=None, params=None):
    key = os.environ.get("KLAVIYO_API_KEY")
    if not key:
        sys.exit("KLAVIYO_API_KEY is not set")
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(5):
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": "Klaviyo-API-Key " + key, "revision": REVISION,
            "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                time.sleep(2 ** attempt + 1)
                continue
            sys.exit("Klaviyo %s %s failed: %s %s" % (method, path, e.code, e.read()[:500].decode(errors="replace")))
    sys.exit("Klaviyo %s %s failed after retries" % (method, path))


def feed_deadline():
    """The ordering deadline the live web feed shows, as a date (None if unreadable)."""
    try:
        with urllib.request.urlopen(FEED + "?t=%d" % time.time(), timeout=30) as r:
            d = json.loads(r.read())
        if not d.get("meals"):
            return None
        m = re.search(r"([A-Za-z]+) (\d+)", d.get("deadline", "").split(",", 1)[-1])
        today = datetime.now(ET).date()
        dl = datetime.strptime("%s %s %d" % (m.group(1), m.group(2), today.year), "%B %d %Y").date()
        if (dl - today).days < -180:      # deadline in early January, read in late December
            dl = dl.replace(year=today.year + 1)
        return dl
    except Exception as e:
        print("Could not read the web feed: %s" % e)
        return None


def feed_is_current(day, today, wait_minutes):
    """Wednesday's email needs today's deadline; Thursday's needs next Wednesday's (the new menu).
    Polls for a few minutes because a feed rebuilt earlier in this run takes a minute or two to publish."""
    want = today if day == "wed" else today + timedelta(days=6)
    stop = time.time() + wait_minutes * 60
    while True:
        got = feed_deadline()
        if got == want:
            print("Web feed is current: deadline %s." % got.strftime("%a %m/%d"))
            return True
        if time.time() >= stop:
            print("Web feed is NOT current: shows deadline %s, this email needs %s." %
                  (got.strftime("%a %m/%d") if got else "nothing", want.strftime("%a %m/%d")))
            return False
        time.sleep(30)


def campaigns_named(prefix):
    out, params = [], {"filter": "and(equals(messages.channel,'email'),contains(name,'%s'))" % prefix,
                       "sort": "-created_at"}
    d = call("GET", "/campaigns", params=params)
    out += d.get("data", [])
    return out


def strategy_datetime(a):
    """Send time from a campaign's attributes. Reads the current shape (send_strategy.datetime) and the
    pre-2025 one (send_strategy.options_static.datetime) in case Klaviyo ever answers in the old format."""
    s = a.get("send_strategy") or {}
    return s.get("datetime") or (s.get("options_static") or {}).get("datetime")


def send_dt(c):
    t = strategy_datetime(c["attributes"]) or c["attributes"].get("send_time")
    return datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(ET) if t else None


def main():
    go = "--go" in sys.argv
    wait = int(sys.argv[sys.argv.index("--wait") + 1]) if "--wait" in sys.argv else 0
    now = datetime.now(ET)
    day = sys.argv[sys.argv.index("--day") + 1] if "--day" in sys.argv else {2: "wed", 3: "thu"}.get(now.weekday())
    if day not in SENDS:
        print("Not a menu-email day (%s). Nothing to do." % now.strftime("%A"))
        return
    cfg = SENDS[day]
    today = now.date() if "--day" not in sys.argv else now.date() + timedelta(days=({"wed": 2, "thu": 3}[day] - now.weekday()) % 7)
    if today in NO_EMAIL_DAYS:
        print("Holiday break: no %s email on %s. Nothing to do." % (cfg["name"], today.strftime("%a %m/%d")))
        return
    send_day = SEND_DATE_MOVES.get(today, today)
    if send_day in INCLUDE_FIRST_MONTH_ON:
        cfg = dict(cfg, excluded=[x for x in cfg["excluded"] if x != FIRST_MONTH])
        print("Newer customers are included in this send.")
    if send_day >= FULL_LIST_FROM:
        cfg = dict(cfg, excluded=[x for x in cfg["excluded"] if x != QUIET])
        print("Full list: quiet people are included in this send.")
    if send_day in EXTRA_EXCLUDE:
        cfg = dict(cfg, excluded=cfg["excluded"] + EXTRA_EXCLUDE[send_day])
        print("One-time exclusions for this send: %s" % EXTRA_EXCLUDE[send_day])
    if send_day != today:
        print("Holiday move: this email goes out %s instead of %s." % (send_day.strftime("%a %m/%d"), today.strftime("%a %m/%d")))
    when = datetime(send_day.year, send_day.month, send_day.day, SEND_HOUR_MOVES.get(send_day, cfg["hour"]), cfg["minute"], tzinfo=ET)
    cutoff = datetime(send_day.year, send_day.month, send_day.day, cfg["cutoff_hour"], 0, tzinfo=ET)
    print("%s | %s send %s ET | %s" % (now.strftime("%a %m/%d %H:%M"), cfg["name"], when.strftime("%a %m/%d %H:%M"),
                                       "LIVE" if go else "DRY RUN"))

    found = campaigns_named(cfg["name"])
    todays = [c for c in found if send_dt(c) and send_dt(c).date() == send_day
              and c["attributes"]["status"] not in ("Draft", "Cancelled")]
    for c in todays:
        a = c["attributes"]
        sched = a.get("scheduled_at")
        sched_day = datetime.fromisoformat(sched.replace("Z", "+00:00")).astimezone(ET).date() if sched else None
        if a["status"] in ("Sent", "Sending", "Adding Recipients", "Preparing to send") or sched_day == today:
            print("Already handled today: '%s' (%s, scheduled %s). Nothing to do." % (a["name"], a["status"], sched_day))
            if a["status"] == "Scheduled" and not feed_is_current(day, today, 0):
                sys.exit("'%s' is scheduled but the menu feed is out of date. Needs a human." % a["name"])
            return
        # Scheduled on an earlier day: its audience is stale. Put it back to draft and reschedule it below.
        if not menu_ready(day, today, when, now, wait):
            return
        if now >= cutoff or now >= when - timedelta(minutes=15):
            print("'%s' was scheduled early, but it is too close to send time to redo safely. Leaving it." % a["name"])
            return
        print("'%s' was scheduled on %s, before today. Its audience is stale; rescheduling it this morning." % (a["name"], sched_day))
        if go:
            call("PATCH", "/campaign-send-jobs/%s" % c["id"],
                 {"data": {"type": "campaign-send-job", "id": c["id"], "attributes": {"action": "revert"}}})
        return schedule(c["id"], a["name"], cfg, when, cutoff, now, go)

    if now >= cutoff:
        sys.exit("It is past %s ET and no %s is scheduled for today. Needs a human." % (cutoff.strftime("%H:%M"), cfg["name"]))
    if not menu_ready(day, today, when, now, wait):
        return
    sent = [c for c in found if c["attributes"]["status"] == "Sent" and c["id"] not in NOT_A_COPY_SOURCE]
    if not sent:
        sys.exit("No previously sent '%s' campaign to copy. Needs a human." % cfg["name"])
    src = sent[0]
    new_name = "%s (Merchant Feed) %s auto" % (cfg["name"], f"{send_day.month}/{send_day.day}")
    print("Copying last week's '%s' (sent %s) as '%s'" % (src["attributes"]["name"], send_dt(src).strftime("%m/%d"), new_name))
    # A run that failed after cloning leaves a draft with today's name (4 of them on 10/15). Reuse it
    # instead of cloning again, so a retry never piles up orphan drafts.
    leftover = [c for c in found if c["attributes"]["name"] == new_name and c["attributes"]["status"] == "Draft"]
    if leftover:
        print("Reusing today's draft %s left by an earlier run (no new copy)." % leftover[0]["id"])
        return schedule(leftover[0]["id"], new_name, cfg, when, cutoff, now, go)
    if not go:
        return schedule(None, new_name, cfg, when, cutoff, now, go)
    d = call("POST", "/campaign-clone", {"data": {"type": "campaign", "id": src["id"], "attributes": {"new_name": new_name}}})
    return schedule(d["data"]["id"], new_name, cfg, when, cutoff, now, go)


NEW_MEALS_MARK = "<!-- TSK new-meals block -->"


def ensure_new_meals_block(cid):
    """Luke 12/12: the menu emails carry a "New on the menu" block, filled from the feed's new_meals
    (empty most weeks, so it stays hidden). Older campaigns being copied don't have it yet: add it
    to this campaign's own template copy, as the top section. Never blocks the send."""
    try:
        block = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "email_blocks", "new_meals.html"),
                     encoding="utf-8").read().strip()
        msg = call("GET", "/campaigns/%s/campaign-messages" % cid)["data"][0]["id"]
        tpl = call("GET", "/campaign-messages/%s/template" % msg)["data"]
        html = tpl["attributes"]["html"]
        if NEW_MEALS_MARK in html:
            print("New-meals block: already in the template.")
            return
        # Luke 12/12: top section, just under the header bar (above "This week's menu").
        tr = html.find("{% if feeds.TSK_MENU.delivery %}<tr>")
        if tr < 0:   # fallback: just above the dish grid
            loop = html.find("{% for item in feeds.TSK_MENU.meals %}")
            td = html.rfind('<td class="inner-pad-34"', 0, loop) if loop >= 0 else -1
            tr = html.rfind("<tr>", 0, td) if td >= 0 else -1
        if tr < 0:
            print("WARNING: new-meals block not added (no place for it found in the template).")
            return
        html = html[:tr] + block + "\n" + html[tr:]
        call("PATCH", "/templates/%s" % tpl["id"],
             {"data": {"type": "template", "id": tpl["id"], "attributes": {"html": html}}})
        print("New-meals block: added to template %s." % tpl["id"])
    except SystemExit as e:
        print("WARNING: new-meals block not added (%s). Sending without it." % e)


def menu_ready(day, today, when, now, wait):
    """Never send an out-of-date menu. If the feed is stale, stand down and let a later run retry;
    within an hour of send time, stop and ask for a human instead."""
    if feed_is_current(day, today, wait):
        return True
    if now >= when - timedelta(hours=1):
        sys.exit("The menu feed is still out of date close to send time. NOT sending. Needs a human.")
    print("Not scheduling yet; the next run will check the feed again.")
    return False


def schedule(cid, name, cfg, when, cutoff, now, go):
    if now >= cutoff:
        sys.exit("It is past %s ET; too late to send '%s' today. Needs a human." % (cutoff.strftime("%H:%M"), name))
    if now >= when - timedelta(minutes=5):
        when = now + timedelta(minutes=20)    # leaves time for Klaviyo's 15-minute feed cache
        print("Running late; sending at %s ET instead." % when.strftime("%H:%M"))
    attrs = {
        "audiences": {"included": LISTS, "excluded": cfg["excluded"]},
        "send_strategy": {"method": "static", "datetime": when.astimezone(ZoneInfo("UTC")).isoformat(),
                          "options": {"is_local": False}},
        "send_options": {"use_smart_sending": False},
    }
    print("Audience: lists %s, excluding %s" % (LISTS, cfg["excluded"]))
    print("Send time: %s ET" % when.strftime("%a %m/%d %H:%M"))
    if not go:
        print("DRY RUN: nothing changed in Klaviyo.")
        return
    ensure_new_meals_block(cid)
    call("PATCH", "/campaigns/%s" % cid, {"data": {"type": "campaign", "id": cid, "attributes": attrs}})
    call("POST", "/campaign-send-jobs", {"data": {"type": "campaign-send-job", "id": cid}})
    # Klaviyo schedules asynchronously; right after the send job the status can still be a
    # transitional one (this false-alarmed on 10/14 although the campaign was scheduled fine).
    for _ in range(12):
        a = call("GET", "/campaigns/%s" % cid)["data"]["attributes"]
        if a["status"] in ("Scheduled", "Sending", "Adding Recipients", "Preparing to send", "Sent"):
            break
        print("Status is '%s'; checking again in 10 s." % a["status"])
        time.sleep(10)
    print("Scheduled '%s': status %s, send %s" % (a["name"], a["status"], strategy_datetime(a)))
    if a["status"] not in ("Scheduled", "Sending", "Adding Recipients", "Preparing to send", "Sent"):
        sys.exit("Campaign did not end up scheduled. Needs a human.")


if __name__ == "__main__":
    main()
