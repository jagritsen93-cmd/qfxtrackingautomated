"""The whole tracker in one script (runs locally). Finds movies + showtimes by itself, captures the seat
maps that are due and stores everything in docs/data/*.json (which the local website reads).

  python worker.py --once              one cycle
  python worker.py --loop              keep running on your PC (checks every few seconds)
  python worker.py --discover          only read movies + showtimes (good first test)
  python worker.py --probe             save what the browser sees into probe/ (for debugging)
Add --show to watch the browser window.
"""
import argparse
import os
import time
from datetime import datetime, timedelta

import config
import datastore as ds
import pricing
from analyze import count_tiers


def log(msg):
    print(f"[{pricing.now():%H:%M:%S}] {msg}", flush=True)


# ------------------------------------------------------------------ what is due?
def tracking_active(now=None):
    """Tracking starts at the configured local Nepal-time hour each day."""
    now = now or pricing.now()
    return now.hour >= config.TRACKING_START_HOUR


def mins_to_start(s, now):
    return (ds.show_start(s["date"], s["time"]) - now).total_seconds() / 60


def is_due(s, now):
    mins = mins_to_start(s, now)                    # negative once the show has started
    elapsed = -mins
    if elapsed > config.AFTER_START_WINDOW_MIN:     # seat map no longer listed: tracking is over
        return False
    if s.get("fails", 0) >= 4:                      # time listed but repeatedly fails to open
        return False
    if s.get("fail_at"):                            # short pause after a failed attempt
        if (now - datetime.fromisoformat(s["fail_at"])).total_seconds() < 45:
            return False
    caps = s["captures"]
    if not caps:
        return True
    last_at = datetime.fromisoformat(caps[-1]["at"])
    if elapsed < 0:                                 # before the show: every INTERVAL_MIN
        every = config.INTERVAL_MIN if s["date"] == f"{now:%Y-%m-%d}" else config.FUTURE_DAY_INTERVAL_MIN
        return (now - last_at).total_seconds() / 60 >= every
    # After the start: fixed slots (+2, +4, +6, +9 min). A slot is due once reached, unless the
    # previous capture was already taken after that slot began.
    lead = config.SLOT_LEAD_MIN
    passed = [x for x in config.POST_START_SLOTS_MIN if elapsed >= x - lead]
    if not passed:
        return False
    last_elapsed = -mins_to_start(s, last_at)
    return last_elapsed < max(passed) - lead


def due_shows(now=None):
    """Shows on ANY day QFX has listed (today onwards) that need a capture right now, earliest first."""
    now = now or pricing.now()
    if not tracking_active(now):
        return []
    out = []
    today = f"{now:%Y-%m-%d}"
    for date in ds.list_dates():
        if date < today:
            continue
        for s in ds.load_day(date)["shows"]:
            if is_due(s, now):
                out.append(s)
    out.sort(key=lambda s: ds.show_start(s["date"], s["time"]))
    return out


def in_final_window(shows, now=None):
    """True when a due show has already started (its 10-minute seat-map window is running)."""
    now = now or pricing.now()
    return any(mins_to_start(s, now) <= 0 for s in shows)


def need_discover(now=None, force=False):
    now = now or pricing.now()
    if force:
        return True
    if not tracking_active(now):
        return False

    sched = ds.load_schedule()
    age = lambda iso: (now - datetime.fromisoformat(iso)).total_seconds() / 60
    # If discovery failed, avoid retrying every minute in --loop mode.
    tried = sched.get("tried_at")
    if tried and age(tried) < 3:
        return False
    at = sched.get("discovered_at")
    return not at or age(at) >= config.DISCOVER_EVERY_MIN

# ------------------------------------------------------------------ one cycle
def run_discovery(sc):
    sched = ds.load_schedule()
    sched["tried_at"] = f"{pricing.now():%Y-%m-%dT%H:%M:%S}"
    ds.save_schedule(sched)
    res = sc.discover()
    sched = ds.load_schedule()
    for slug, m in res["movies"].items():
        cur = sched["movies"].get(slug, {"title": m["title"], "poster": ""})
        cur["title"] = m["title"]
        if m["poster_url"] and not (cur["poster"] and os.path.exists(os.path.join("docs", cur["poster"]))):
            ext = ".png" if ".png" in m["poster_url"].lower() else ".webp" if ".webp" in m["poster_url"].lower() else ".jpg"
            rel = f"posters/{slug}{ext}"
            if sc.download(m["poster_url"], os.path.join("docs", rel)):
                cur["poster"] = rel
                log(f'poster saved: {rel}')
        sched["movies"][slug] = cur
    for s in res["shows"]:
        ds.upsert_show(s["movie"], s["slug"], s["date"], s["time"])
    if res["shows"] or res["movies"]:                      # don't mark discovery done if the site gave us nothing
        sched["discovered_at"] = f"{pricing.now():%Y-%m-%dT%H:%M:%S}"
    ds.save_schedule(sched)
    return res


def run_capture(sc, show):
    os.makedirs(config.SHOT_DIR, exist_ok=True)
    path = os.path.join(config.SHOT_DIR, f'{show["key"]}_{pricing.now():%H%M%S}.png')
    label = f'{show["movie"]} {show["date"]} {show["time"]}'
    try:
        info = sc.capture(show, path)
        dbg = path.replace(".png", "_debug.png")
        r = count_tiers(path, info["tiers"], info["x_range"], debug_path=dbg, scale=info["scale"])
    except Exception as e:
        sc.failed_shot(path.replace(".png", "_FAILED.png"))
        ds.mark_fail(show["date"], show["key"], str(e).splitlines()[0])
        log(f"FAILED {label}: {str(e).splitlines()[0]}")
        return False
    now = pricing.now()
    by = {}
    tier_counts = []
    for t in r["tiers"]:
        name = t["name"].upper()
        a = by.setdefault(name, [0, 0])
        a[0] += t["sold"]
        a[1] += t["total"]
        tier_counts.append({"name": t["name"], "price": t["price"], "sold": t["sold"],
                            "available": t["available"], "reserved": t["reserved"],
                            "total": t["total"], "revenue": t["revenue"]})
    fmt = info.get("fmt", "")                              # 2D/3D as printed on the QFX page ('' = not found, keep old)
    mins = int((ds.show_start(show["date"], show["time"]) - now).total_seconds() // 60)

    # Compare against the previous screenshot for this same show. Large changes
    # are flagged for review rather than silently treated as verified sales.
    previous = show.get("captures", [])[-1] if show.get("captures") else None
    quality = dict(r.get("quality", {}))
    warnings = list(quality.get("warnings", []))
    if previous:
        if r["total"] != previous.get("total"):
            warnings.append("seat_total_changed")
        if r["sold"] < previous.get("sold", 0):
            warnings.append("sold_count_decreased")
        if r["sold"] - previous.get("sold", 0) > max(20, int(max(previous.get("total", 0), 1) * 0.25)):
            warnings.append("large_sold_count_jump")
    quality["warnings"] = sorted(set(warnings))
    quality["status"] = "warning" if warnings else "unverified"
    entry = {"at": f"{now:%Y-%m-%dT%H:%M:%S}", "min": mins, "sold": r["sold"], "available": r["available"],
             "reserved": r["reserved"], "total": r["total"], "revenue": r["revenue"],
             "tiers": tier_counts, "quality": quality,
             "plat": by.get("PLATINUM"), "sofa": by.get("SOFA")}
    ds.add_capture(show["date"], show["key"], entry, fmt)
    log(f'OK {label} {fmt}: sold {r["sold"]}/{r["total"]}  NPR {r["revenue"]:,.0f}')
    if config.KEEP_SHOTS:
        log(f"evidence saved: {path} and {dbg}")
    else:
        for f in (path, dbg):
            try:
                os.remove(f)
            except OSError:
                pass
    return True


def cleanup_shots():
    """Delete screenshots older than SHOT_KEEP_HOURS from shots/."""
    if not config.SHOT_KEEP_HOURS or not os.path.isdir(config.SHOT_DIR):
        return
    cutoff = time.time() - config.SHOT_KEEP_HOURS * 3600
    removed = 0
    for f in os.listdir(config.SHOT_DIR):
        p = os.path.join(config.SHOT_DIR, f)
        try:
            if os.path.isfile(p) and f.lower().endswith(".png") and os.path.getmtime(p) < cutoff:
                os.remove(p)
                removed += 1
        except OSError:
            pass
    if removed:
        log(f"cleaned up {removed} old screenshot(s)")


def run_cycle(force_discover=False, headless=None):
    """Returns True if the browser was used."""
    cleanup_shots()
    from scraper import Scraper                            # imported late: --check must work without Playwright
    disc = need_discover(force=force_discover)
    due = due_shows()
    if disc and not force_discover and in_final_window(due):
        disc = False                                       # a show's final window is running: capture first, discover later
    if not disc and not due:
        return False
    with Scraper(headless=headless, log=log) as sc:
        if disc:
            try:
                run_discovery(sc)
            except Exception as e:
                log(f"discovery failed: {str(e).splitlines()[0]}  (run: python worker.py --probe)")
        for show in due_shows():
            run_capture(sc, show)
    ds.write_index()
    return True


# ------------------------------------------------------------------ command line
def main():
    ap = argparse.ArgumentParser()
    for f in ("--once", "--loop", "--discover", "--probe", "--show"):
        ap.add_argument(f, action="store_true")
    a = ap.parse_args()
    headless = False if a.show else None

    if a.probe or a.discover:
        from scraper import Scraper
        with Scraper(headless=headless, log=log) as sc:
            if a.probe:
                sc.probe()
            else:
                run_discovery(sc)
                ds.write_index()
        return
    if a.loop:
        log("tracking - Ctrl+C to stop")
        while True:
            try:
                run_cycle(headless=headless)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                log(f"cycle error: {str(e).splitlines()[0]}")
            time.sleep(config.LOOP_SLEEP_SEC)
    else:
        used = run_cycle(headless=headless)
        log("done" if used else "nothing due right now")


if __name__ == "__main__":
    main()
