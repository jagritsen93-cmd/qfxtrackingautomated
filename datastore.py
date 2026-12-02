"""All data lives in plain JSON files under docs/data/  (git-friendly, and the website reads them directly):
     schedule.json     movies + when we last read the site
     index.json        what the website loads first (dates + movies)
     YYYY-MM-DD.json   every show of that day with its list of captures"""
import json
import os
import re
from datetime import datetime

import config
import pricing


def _path(name):
    return os.path.join(config.DATA_DIR, name)


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def clean_title(raw):
    """QFX cards read 'Name\\n\\nNepali | Drama'. Keep only the movie name (first line)."""
    lines = [l.strip() for l in str(raw).replace("\r", "").split("\n") if l.strip()]
    name = lines[0] if lines else str(raw).strip()
    return re.sub(r"\s+", " ", name.split(" | ")[0]).strip()


def slugify(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "movie"


def norm_time(t):
    return datetime.strptime(t.strip().upper().replace("  ", " "), "%I:%M %p").strftime("%I:%M %p")


def show_start(date, time):
    return datetime.strptime(f"{date} {time}", "%Y-%m-%d %I:%M %p")


def show_key(date, time, slug):
    return f'{date}_{show_start(date, time):%H%M}_{slug}'


# ---- schedule / movies ----
def load_schedule():
    return _read(_path("schedule.json"), {"discovered_at": None, "movies": {}})


def save_schedule(s):
    _write(_path("schedule.json"), s)


# ---- day files ----
def load_day(date):
    return _read(_path(f"{date}.json"), {"date": date, "shows": []})


def save_day(day):
    _write(_path(f'{day["date"]}.json'), day)


def list_dates():
    if not os.path.isdir(config.DATA_DIR):
        return []
    return sorted(f[:-5] for f in os.listdir(config.DATA_DIR) if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json", f))


def upsert_show(movie, slug, date, time):
    """Make sure a show exists (created when discovery sees it). Returns its key."""
    time = norm_time(time)
    key = show_key(date, time, slug)
    day = load_day(date)
    if not any(s["key"] == key for s in day["shows"]):
        day["shows"].append({"key": key, "movie": movie, "slug": slug, "date": date, "time": time,
                             "fmt": "", "fails": 0, "captures": []})
        day["shows"].sort(key=lambda s: show_start(s["date"], s["time"]))
        save_day(day)
    return key


def _update(date, key, fn):
    day = load_day(date)
    for s in day["shows"]:
        if s["key"] == key:
            fn(s)
            save_day(day)
            return True
    return False


def add_capture(date, key, entry, fmt=""):
    def f(s):
        s.setdefault("captures", []).append(entry)
        s["fails"] = 0
        s.pop("error", None)
        if fmt:
            s["fmt"] = fmt
    return _update(date, key, f)


def mark_fail(date, key, err):
    def f(s):
        s["fails"] = s.get("fails", 0) + 1
        s["error"] = str(err)[:200]
        s["fail_at"] = f"{pricing.now():%Y-%m-%dT%H:%M:%S}"
    return _update(date, key, f)


def write_index():
    sched = load_schedule()
    _write(_path("index.json"), {"updated": f"{pricing.now():%Y-%m-%dT%H:%M:%S}",
                                 "today": f"{pricing.now():%Y-%m-%d}", "cinema": config.CINEMA,
                                 "dates": list_dates(), "movies": sched.get("movies", {})})
