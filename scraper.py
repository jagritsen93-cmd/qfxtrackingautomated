"""Everything that touches the QFX website - in ONE browser tab.
   discover():  reads movies (+ posters) and showtimes by itself
   capture():   opens one show's seat map and screenshots it (never clicks a seat)
   probe():     saves what the browser sees, for debugging when the site changes"""
import json
import os
import re
from datetime import timedelta

from playwright.sync_api import sync_playwright

import config
import datastore
import pricing

# Runs inside the page. Finds headers like "PLATINUM NPR 250.00" / "SOFA NPR 300.00",
# the legend ("Available" icon label) and the horizontal extent of the seat grid.
JS_LAYOUT = r"""
() => {
  const re = /^\s*([A-Za-z][A-Za-z ]*?)\s*NPR\.?\s*([\d,]+(?:\.\d+)?)\s*$/i;
  const text = el => (el.innerText || '').trim();
  const all = [...document.querySelectorAll('body *')];
  const heads = [];
  for (const el of all) {
    const m = re.exec(text(el));
    if (!m) continue;
    if ([...el.children].some(c => re.test(text(c)))) continue;      // keep deepest match
    const r = el.getBoundingClientRect();
    if (!r.width) continue;
    let box = el.parentElement, left = r.left, right = r.right;      // seat-grid width:
    while (box && box.getBoundingClientRect().width < 400) box = box.parentElement;
    if (box) { const b = box.getBoundingClientRect(); left = b.left; right = b.right; }
    heads.push({name: m[1].trim(), price: parseFloat(m[2].replace(/,/g, '')),
                top: r.top + scrollY, bottom: r.bottom + scrollY, left, right});
  }
  heads.sort((a, b) => a.top - b.top);
  let legend = null;
  for (const el of all) {
    if (el.children.length === 0 && /^available$/i.test(text(el))) {
      const y = el.getBoundingClientRect().top + scrollY;
      if (heads.length && y > heads[heads.length - 1].top) {
        legend = y - 45;                                   // the legend ICONS sit above their labels
        const p = el.parentElement;
        if (p) { const py = p.getBoundingClientRect().top + scrollY;
                 if (py > y - 90 && py < legend) legend = py - 4; }
        break;
      }
    }
  }
  return {heads, legend, pageHeight: document.documentElement.scrollHeight};
}
"""

# distance between two neighbouring seats (px): used to detect the effective zoom.
JS_PITCH = r"""
() => {
  const c = [...document.querySelectorAll('.seat_cell')].slice(0, 60)
              .map(e => e.getBoundingClientRect()).filter(r => r.width);
  for (let i = 1; i < c.length; i++)
    if (Math.abs(c[i].top - c[0].top) < 3 && c[i].left > c[0].left + 2) return c[i].left - c[0].left;
  return null;
}
"""

JS_CARDS = r"""
() => {
  const out = [];
  const generic = /^(movie poster|poster|image|now showing|buy now|book now|cinema|movie|select cinema|select movie|select date|select time)$/i;
  const ignored = new Set(['u', 'ua', 'a', 'advance', 'super hit', 'nepali', 'english', 'hindi', 'drama', 'action', 'comedy', 'thriller', 'animation', 'adventure']);
  for (const a of document.querySelectorAll('article')) {
    if (a.offsetParent === null || a.querySelectorAll('.book_now_btn').length !== 1) continue;
    const img = a.querySelector('img');
    const h = a.querySelector('h1,h2,h3,h4,h5,h6,[class*="movie_name"],[class*="movie-name"],[class*="movie_title"],[class*="movie-title"],[class*="title"]');
    const lines = (a.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
    const valid = s => !!s && !generic.test(s.trim()) && !ignored.has(s.trim().toLowerCase()) && !/^now showing$/i.test(s.trim()) && !/^\d+(?:\.\d+)?$/.test(s.trim());

    let title = h ? (h.innerText || '').trim() : '';
    if (!valid(title)) title = '';
    if (!title && img && valid(img.alt || '')) title = img.alt.trim();
    if (!title) {
      // Prefer actual movie-name text from the card, not generic poster alt text or buttons.
      const candidates = lines.filter(valid).filter(s => s.length >= 3 && !/\|/.test(s));
      candidates.sort((x, y) => y.length - x.length);
      title = candidates[0] || '';
    }
    let poster = img ? (img.currentSrc || img.src || '') : '';
    if (poster.startsWith('data:')) poster = '';
    out.push({title, poster, text: lines.join(' | ').slice(0, 150)});
  }
  return out.filter(c => c.title);
}
"""
# Format (2D / 3D / ...) exactly as the seat-map page prints it. If the page shows more than one
# different format we do not guess: return '' and keep whatever was stored before.
JS_FMT = r"""
() => {
  const found = new Set();
  for (const m of (document.body.innerText || '').matchAll(/\b(2D|3D|4DX|IMAX(?:\s*3D)?)\b/gi))
    found.add(m[1].toUpperCase().replace(/\s+/g, ' '));
  return found.size === 1 ? [...found][0] : '';
}
"""
JS_DAYS = r"""
() => [...document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role=heading]')]
  .filter(e => e.offsetParent !== null && /^\d{1,2}$/.test((e.innerText || '').trim()))
  .map(e => e.innerText.trim())
"""
JS_TIMES = r"""
() => {
  const re = /^\s*\d{1,2}:\d{2}\s*[AaPp][Mm]\s*$/, out = [];
  for (const el of document.querySelectorAll('body *'))
    if (el.children.length === 0 && el.offsetParent !== null && re.test(el.textContent))
      out.push(el.textContent.trim());
  return out;
}
"""


def _day_to_date(day_text, today):
    """'03' -> the next calendar date (from today) whose day-of-month is 3."""
    n = int(day_text)
    for i in range(0, 40):
        d = today + timedelta(days=i)
        if d.day == n:
            return f"{d:%Y-%m-%d}"
    return f"{today:%Y-%m-%d}"


class Scraper:
    """One browser, one tab, used for a whole run. Use as:  with Scraper() as sc: ..."""

    def __init__(self, headless=None, log=print):
        self.headless = config.HEADLESS if headless is None else headless
        self.log = log

    def __enter__(self):
        self._pw = sync_playwright().start()
        self._launch()
        return self

    def __exit__(self, *exc):
        try:
            self.browser.close()
        except Exception:
            pass
        self._pw.stop()

    def _launch(self):
        self.browser = self._pw.chromium.launch(headless=self.headless)
        self.ctx = self.browser.new_context(viewport=config.VIEWPORT)
        self.page = self.ctx.new_page()

    def _tab(self):
        if not self.browser.is_connected():
            self._launch()                       # browser died -> start a fresh one
        elif self.page.is_closed():
            self.page = self.ctx.new_page()
        return self.page

    # ---------------------------------------------------------------- navigation
    def _open_home(self):
        """Home page -> cinema chosen -> movie cards visible. Always starts from a clean state."""
        p = self._tab()
        p.goto(config.SITE_URL, wait_until="domcontentloaded", timeout=60000)
        try:                                      # forget the last visit so the site asks for the cinema again
            self.ctx.clear_cookies()
            p.evaluate("() => { try { localStorage.clear(); sessionStorage.clear(); } catch (e) {} }")
            p.reload(wait_until="domcontentloaded", timeout=60000)
        except Exception:
            pass
        btn = p.get_by_role("button", name=config.CINEMA)
        try:
            btn.first.wait_for(state="visible", timeout=20000)
            btn.first.click(timeout=20000)
        except Exception:
            pass                                  # cinema was already chosen: carry on to the cards
        try:
            p.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass                                  # a busy site never goes idle
        p.locator(".movie_card_new:visible").first.wait_for(timeout=30000)
        return p

    def _find_card(self, title):
        p = self._tab()
        seen = []
        for _ in range(15):
            arts = p.locator("article:visible")
            seen = []
            for i in range(arts.count()):
                a = arts.nth(i)
                txt = a.inner_text().strip()
                seen.append(txt.replace("\n", " | ")[:50])
                if title.lower() in txt.lower() and a.locator(".book_now_btn").count() == 1:
                    return a
            p.wait_for_timeout(1000)
        raise RuntimeError(f'Movie "{title}" not found. Cards on the page: {seen}')

    def _click_buy(self, card):
        card.scroll_into_view_if_needed()
        card.hover()
        btn = card.locator(".book_now_btn")
        try:
            btn.click(timeout=5000)
        except Exception:                         # e.g. a "Super Hit" label covers the button
            btn.evaluate("el => el.click()")

    def _confirm_rating(self, timeout_ms=2500):
        """A-rated films show an 'Adult ... Cancel / Confirm' popup. Click Confirm so the page behind it
        (dates, times, seat map) becomes usable again. Does nothing when there is no popup."""
        p = self._tab()
        for loc in (p.get_by_role("button", name=re.compile(r"^\s*confirm\s*$", re.I)),
                    p.get_by_text(re.compile(r"^\s*confirm\s*$", re.I))):
            try:
                loc = loc.filter(visible=True)
                loc.first.wait_for(state="visible", timeout=max(400, timeout_ms // 2))
                loc.first.click(timeout=3000)
                p.wait_for_timeout(800)
                self.log("  (age-rating popup confirmed)")
                return True
            except Exception:
                continue
        return False

    def _wait_days(self):
        p = self._tab()
        self._confirm_rating()
        try:
            p.wait_for_function("() => (%s)().length > 0" % JS_DAYS.strip(), timeout=20000)
        except Exception:
            return []
        return p.evaluate(JS_DAYS)

    def _click_day(self, day_text):
        """Select a date and wait for QFX's asynchronous date change to finish.

        A fixed sleep is unsafe here: React can leave the previous day's time
        buttons in the DOM while the new date is loading. We require a DOM
        mutation after the click, wait for the page to go quiet, then require
        the visible time list to remain stable before returning.
        """
        p = self._tab()
        self._confirm_rating(800)                # popup still open? it hides the dates from the page
        p.evaluate("""() => {
          try { window.__qfxDateChangeObserver?.disconnect(); } catch (e) {}
          window.__qfxDateLastMutation = 0;
          window.__qfxDateChangeObserver = new MutationObserver(() => {
            window.__qfxDateLastMutation = Date.now();
          });
          window.__qfxDateChangeObserver.observe(document.body, {
            subtree: true, childList: true, attributes: true,
            attributeFilter: ['class', 'aria-selected', 'aria-pressed']
          });
        }""")
        clicked = False
        for name in dict.fromkeys([day_text, day_text.zfill(2), day_text.lstrip("0")]):
            loc = p.get_by_role("heading", name=name, exact=True).filter(visible=True)
            if loc.count():
                loc.first.click()
                clicked = True
                break
        if not clicked:
            raise RuntimeError(f"date {day_text} not shown on the page")

        try:
            p.wait_for_function("() => window.__qfxDateLastMutation > 0", timeout=10000)
        except Exception:
            # QFX may already have the first/default date selected. Accept that
            # case only when the clicked date exposes an explicit selected state.
            selected = loc.first.evaluate("""el => {
              let n = el;
              for (let i = 0; n && i < 5; i++, n = n.parentElement) {
                const c = String(n.className || '').toLowerCase();
                if (n.getAttribute('aria-selected') === 'true' ||
                    n.getAttribute('aria-pressed') === 'true' ||
                    /(active|selected|current)/.test(c)) return true;
              }
              return false;
            }""")
            if not selected:
                raise RuntimeError(f"QFX did not update the page after selecting date {day_text}")
            p.evaluate("() => { window.__qfxDateLastMutation = Date.now(); }")

        # Wait until the date-switching DOM updates have been quiet for 800ms.
        try:
            p.wait_for_function(
                "() => window.__qfxDateLastMutation > 0 && Date.now() - window.__qfxDateLastMutation >= 800",
                timeout=15000,
            )
        except Exception:
            raise RuntimeError(f"QFX date {day_text} kept changing; refusing possibly stale showtimes")
        try:
            p.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass

        # Require the displayed time list to be identical across three reads.
        previous = None
        stable = 0
        for _ in range(12):
            current = p.evaluate(JS_TIMES)
            if current == previous:
                stable += 1
                if stable >= 2:
                    return
            else:
                stable = 0
            previous = current
            p.wait_for_timeout(350)
        raise RuntimeError(f"Showtimes for date {day_text} did not stabilize; refusing stale results")

    def _click_time(self, t):
        p = self._tab()
        for label, exact in ((t, False), (t.lstrip("0"), True)):
            loc = p.get_by_text(label, exact=exact).filter(visible=True)
            if loc.count():
                loc.first.click()
                return
        raise RuntimeError(f"showtime {t} not shown on the page")

    # ---------------------------------------------------------------- discovery
    def discover(self):
        """-> {"movies": {slug: {title, poster_url}}, "shows": [{movie, slug, date, time}]}"""
        self._open_home()
        cards, movies, shows = self._tab().evaluate(JS_CARDS), {}, []
        today = pricing.now().date()
        for c in cards:
            c["title"] = datastore.clean_title(c["title"])
            if c["title"]:
                movies.setdefault(datastore.slugify(c["title"]), {"title": c["title"], "poster_url": c["poster"]})
        self.log(f"found {len(movies)} movie(s): " + ", ".join(m["title"] for m in movies.values()))
        for slug, m in movies.items():
            try:
                self._open_home()
                self._click_buy(self._find_card(m["title"]))
                days = self._wait_days()
                if config.DISCOVER_DAYS:                       # None / 0 = every date shown on screen
                    days = days[: config.DISCOVER_DAYS]
                if not days:
                    self.log(f'  {m["title"]}: no dates listed')
                for d in days:
                    self._click_day(d)
                    times = []
                    for t in self._tab().evaluate(JS_TIMES):
                        try:
                            t = datastore.norm_time(t)
                        except ValueError:
                            continue
                        if t not in times:
                            times.append(t)
                    date = _day_to_date(d, today)
                    for t in times:
                        shows.append({"movie": m["title"], "slug": slug, "date": date, "time": t})
                    self.log(f'  {m["title"]} {date}: {", ".join(times) or "no times"}')
            except Exception as e:
                self.log(f'  {m["title"]}: discovery failed - {str(e).splitlines()[0]}')
        return {"movies": movies, "shows": shows}

    def download(self, url, path):
        """Save a poster. Returns True on success."""
        try:
            r = self.ctx.request.get(url, timeout=30000)
            if r.ok and len(r.body()) > 500:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(r.body())
                return True
        except Exception as e:
            self.log(f"poster download failed: {e}")
        return False

    # ---------------------------------------------------------------- capture
    def capture(self, show, out_path):
        """Open this show's seat map, save a screenshot cropped to the seats, return tier geometry."""
        self._open_home()
        self._click_buy(self._find_card(show["movie"]))
        self._wait_days()
        self._click_day(show["date"][-2:])
        p = self._tab()
        # _click_day waits for QFX's date-change DOM updates and stable times.
        # Verify the requested time is present before opening the seat map.
        available_times = [datastore.norm_time(t) for t in p.evaluate(JS_TIMES)]
        if show["time"] not in available_times:
            raise RuntimeError(
                f"showtime {show['time']} is not listed for {show['date']}; "
                f"current page shows: {', '.join(available_times) or 'no times'}"
            )
        self._click_time(show["time"])
        self._confirm_rating(1500)
        p.locator(".seat_cell").first.wait_for(timeout=20000)
        p.wait_for_timeout(5000)                           # let the seat colours finish rendering
        info = self._screenshot(p, out_path)
        try:
            info["fmt"] = p.evaluate(JS_FMT)
        except Exception:
            info["fmt"] = ""
        return info

    def _screenshot(self, page, out_path):
        z, mult = float(config.PAGE_ZOOM), 1.0           # mult: converts JS rects -> screenshot px
        if z != 1.0:
            pitch0 = page.evaluate(JS_PITCH)
            page.evaluate("z => { document.documentElement.style.zoom = z; }", z)
            page.wait_for_timeout(1500)
            pitch1 = page.evaluate(JS_PITCH)
            ratio = (pitch1 / pitch0) if (pitch0 and pitch1) else z
            mult = 1.0 if abs(ratio - z) < 0.08 * z else z

        layout = page.evaluate(JS_LAYOUT)
        heads = layout["heads"]
        if not heads:
            raise RuntimeError("No price headers (e.g. 'PLATINUM NPR 250.00') found - is the seat map open?")
        page_h = layout["pageHeight"] * mult
        end = (layout["legend"] * mult) if layout["legend"] else page_h

        if config.CROP_TO_SEATMAP:
            cx = max(0, min(h["left"] for h in heads) * mult - 20)
            cy = max(0, heads[0]["top"] * mult - 14)
            cw = min(config.VIEWPORT["width"], max(h["right"] for h in heads) * mult + 20) - cx
            ch = max(50, min(page_h, end + 4) - cy)
            page.screenshot(path=out_path, full_page=True, clip={"x": cx, "y": cy, "width": cw, "height": ch})
        else:
            cx = cy = 0
            cw = config.VIEWPORT["width"]
            page.screenshot(path=out_path, full_page=True)

        tiers = []
        for i, h in enumerate(heads):
            nxt = heads[i + 1]["top"] * mult if i + 1 < len(heads) else end
            tiers.append({"name": h["name"], "price": h["price"],
                          "y0": h["bottom"] * mult - cy, "y1": nxt - cy})
        x_range = (0, cw) if config.CROP_TO_SEATMAP else (
            min(h["left"] for h in heads) * mult - 10, max(h["right"] for h in heads) * mult + 10)
        return {"tiers": tiers, "x_range": x_range, "scale": z}

    def failed_shot(self, path):
        try:
            self._tab().screenshot(path=path)
        except Exception:
            pass

    # ---------------------------------------------------------------- debugging
    def probe(self, outdir="probe"):
        """Dump what the browser sees (pages, screenshots, JSON the site loads). Send this folder to get help."""
        os.makedirs(outdir, exist_ok=True)
        net = []

        def on_resp(r):
            try:
                if "json" in r.headers.get("content-type", ""):
                    net.append({"url": r.url, "status": r.status, "body": r.text()[:20000]})
            except Exception:
                pass

        p = self._tab()
        p.on("response", on_resp)

        def dump(name):
            p.screenshot(path=f"{outdir}/{name}.png", full_page=True)
            with open(f"{outdir}/{name}.html", "w", encoding="utf-8") as f:
                f.write(p.content())

        self._open_home()
        dump("1_home")
        cards = p.evaluate(JS_CARDS)
        with open(f"{outdir}/cards.json", "w", encoding="utf-8") as f:
            json.dump(cards, f, indent=1, ensure_ascii=False)
        if cards:
            self._click_buy(self._find_card(cards[0]["title"]))
            days = self._wait_days()
            p.wait_for_timeout(1500)
            dump("2_after_buy_now")
            if days:
                self._click_day(days[0])
                p.wait_for_timeout(1500)
                dump("3_after_day")
                with open(f"{outdir}/times.json", "w") as f:
                    json.dump({"days": days, "times": p.evaluate(JS_TIMES)}, f, indent=1)
                try:
                    times = p.evaluate(JS_TIMES)
                    if times:
                        self._click_time(datastore.norm_time(times[0]))
                        self._confirm_rating(1500)
                        p.locator(".seat_cell").first.wait_for(timeout=20000)
                        p.wait_for_timeout(2000)
                        dump("4_seatmap")
                        self.log(f"format read from page: {p.evaluate(JS_FMT) or '(none found)'}")
                except Exception as e:
                    self.log(f"probe: seat map step failed - {str(e).splitlines()[0]}")
        with open(f"{outdir}/network.json", "w", encoding="utf-8") as f:
            json.dump(net, f, indent=1, ensure_ascii=False)
        self.log(f"probe saved to {outdir}/")
