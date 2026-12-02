# Box Office Tracker (QFX Pokhara) - local version

Finds movies + showtimes by itself, captures seat-map screenshots, estimates sold tickets and box office per show/movie, and shows a dashboard on your own PC. No GitHub needed.

Revenue is an estimate (detected sold seats x the prices QFX shows on each seat map), not an official QFX figure.

## Setup (once)
    pip install -r requirements.txt
    playwright install chromium

## Run
    python worker.py --discover --show     # test: finds movies + showtimes? (--show = watch the browser)
    python serve.py --track                # website + tracker -> http://localhost:8000
Or double-click `run_local.bat`.

`python serve.py` alone shows the website only; `python worker.py --loop` runs only the tracker.

## How tracking works
* Tracking starts at 05:00 Nepal time. Listings are refreshed every 5 min, for every date QFX shows on screen (no limit).
* Each show today is captured every 10 min until it starts; shows on later days every 30 min (`FUTURE_DAY_INTERVAL_MIN`).
* Prices and the 2D/3D format are read from the website on every capture - nothing is hardcoded.
* QFX keeps the seat map listed for 10 minutes after the start. In that window it is captured 4 times:
  +2, +4, +6 and +9 min (a 6:45 show -> 6:47, 6:49, 6:51, 6:54). Then tracking for that show finishes.
* A-rated films show an age-confirmation popup; the tracker clicks "Confirm" automatically.

Edit timings in `config.py` (`POST_START_SLOTS_MIN`, `INTERVAL_MIN`, ...).
Screenshots are kept in `shots/` for checking and deleted automatically after 24 hours (`SHOT_KEEP_HOURS` in `config.py`).
