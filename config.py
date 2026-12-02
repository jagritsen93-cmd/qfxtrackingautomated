# ---- What to track ----------------------------------------------------------
CINEMA = "Pokhara"
SITE_URL = "https://www.qfxcinemas.com/"
TZ = "Asia/Kathmandu"          # all showtimes are Nepal time, wherever this runs (PC)

# ---- Schedule ---------------------------------------------------------------
TRACKING_START_HOUR = 5   # begin daily tracking at 05:00 Nepal time
INTERVAL_MIN = 10         # capture each visible, not-yet-started show every N minutes until the show starts
# QFX keeps a show's seat map listed for 10 minutes AFTER it starts. In that window we capture at
# fixed points: for a 6:45 show -> 6:47, 6:49, 6:51 (every 2 min) and a last one at 6:54 (minute 9).
AFTER_START_WINDOW_MIN = 10
POST_START_SLOTS_MIN = [2, 4, 6, 9]   # minutes AFTER the show starts
SLOT_LEAD_MIN = 0.5              # start a slot this much early (opening the seat map takes ~20 s)
LOOP_SLEEP_SEC = 15              # how often --loop checks what is due
DISCOVER_EVERY_MIN = 5    # refresh movie + showtime listings every N minutes
DISCOVER_DAYS = None      # None = every date QFX shows on screen (no limit); or a number to cap it
FUTURE_DAY_INTERVAL_MIN = 30   # shows on a LATER day are re-captured this often (today's shows use INTERVAL_MIN)

# ---- Browser ----------------------------------------------------------------
HEADLESS = True           # invisible. Use `python worker.py --once --show` to watch it
VIEWPORT = {"width": 1920, "height": 1080}
PAGE_ZOOM = 1.0           # if the capture still looks too big try 0.8
CROP_TO_SEATMAP = True
SHOT_KEEP_HOURS = 24      # screenshots older than this are deleted automatically (0 = never delete)
KEEP_SHOTS = True         # Keep original + annotated screenshots for audit/debugging

# ---- Folders ----------------------------------------------------------------
DATA_DIR = "docs/data"
POSTER_DIR = "docs/posters"
SHOT_DIR = "shots"
