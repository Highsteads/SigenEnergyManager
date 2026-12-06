#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    storm_watch.py
# Description: Storm/wind warning detection for SigenEnergyManager.
#              Polls the MeteoAlarm CAP Atom feed — the official Met Office
#              warning source for the UK (free, no API key required).
#              Each CAP entry is filtered by polygon to confirm the warning
#              area actually covers the configured site before acting.
#              Severity is read from the current feed schema (cap:event colour +
#              cap:severity) with a legacy awareness_* fallback and a schema-drift
#              guard. Onset time is checked: warnings are only acted on when the
#              storm is due within STORM_ACTIVATE_HOURS (default 24h), so
#              early announcements do not prematurely alter battery behaviour.
#              Met Office warnings are calibrated for real disruption/power-cut
#              risk, avoiding false positives from ordinary windy days.
#              Returns a severity string: "none", "yellow", "amber", or "red".
# Author:      CliveS & Claude Fable 5; v1.7, v1.9 Claude Opus 5.5
# Date:        27-09-2026; v1.7 02-10-2026; v1.9 01-11-2026
# Version:     1.10 (06-12-2026: an active warning's reason also carries the warnings as records)
# Previous:    1.9 (01-11-2026: a Met Office window over New Year is dated correctly)
#              1.8 (Met Office RSS as a second source, check_met_office_level; RSS times are UTC)
#              1.7 (a non-Atom body is unknown, not all-clear; CAP "Minor" is green, not yellow)
#              1.6 (no built-in site: lat/lon are required, the caller skips the check without them)
#              1.5 (failure paths return None — caller holds previous level, no false all-clear)

import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# There is deliberately NO default site (v1.6). A baked-in position meant a
# user with none configured got storm warnings for somebody else's area. The
# caller passes the configured coordinates, or skips the check.

# ============================================================
# How far ahead (hours) to activate the storm battery override.
# Warnings issued beyond this horizon are logged but ignored —
# the override activates only when the storm is genuinely imminent.
# ============================================================
STORM_ACTIVATE_HOURS = 24

# ============================================================
# Severity hierarchy (index = severity; higher = worse)
# ============================================================
_LEVELS = ["none", "yellow", "amber", "red"]


def _level_max(a, b):
    """Return the more severe of two storm level strings."""
    ia = _LEVELS.index(a) if a in _LEVELS else 0
    ib = _LEVELS.index(b) if b in _LEVELS else 0
    return _LEVELS[max(ia, ib)]


class StormReason(str):
    """The reason text of an active warning, carrying the warnings as records.

    Review 06-12-2026, findings 40 and 41. The reason is source text joined with
    " | " and, for MeteoAlarm, a start time in UTC. It was pasted into the
    Pushover as it stood. It is still the same string, so every reader of the
    text is unchanged, but it now also holds `warnings`: one dict per warning
    with "source", "level", "hazards" (the hazard words found, in order) and
    "start" (a timezone-aware datetime, or None when the feed gave no time).
    A notifier builds its sentences from those and never quotes the text.
    """

    def __new__(cls, text, warnings=()):
        obj = super().__new__(cls, text)
        obj.warnings = tuple(warnings)
        return obj


# One word for each hazard. The feeds use both forms, sometimes in one title
# ("wind" in MeteoAlarm, "winds" in a Met Office headline), and a message built
# from both read "a warning for wind and winds".
_HAZARD_SAME_AS = {"winds": "wind", "gales": "gale", "storms": "storm",
                   "thunderstorms": "thunderstorm", "flood": "flooding"}


def hazard_word(word):
    """The one word a hazard is said with: "winds" is "wind", "flood" is "flooding"."""
    word = str(word).strip().lower()
    return _HAZARD_SAME_AS.get(word, word)


def _hazard_words(hazard_lower):
    """The power-cut hazards in a normalised hazard text, each once, in order."""
    words = []
    for word in _HAZARD_RE.findall(hazard_lower or ""):
        word = hazard_word(word)
        if word not in words:
            words.append(word)
    return words


# ============================================================
# Geometry helpers — point-in-polygon (ray-casting)
# ============================================================

def _parse_cap_polygon(polygon_text):
    """
    Parse a CAP polygon string into a list of (lat, lon) tuples.
    CAP format: "lat,lon lat,lon lat,lon ..."  (space-separated pairs)
    Returns list of (float, float) or [] on parse failure.
    """
    points = []
    for pair in polygon_text.strip().split():
        parts = pair.split(",")
        if len(parts) == 2:
            try:
                points.append((float(parts[0]), float(parts[1])))
            except ValueError:
                pass
    return points


def _point_in_polygon(lat, lon, polygon):
    """
    Ray-casting algorithm — returns True if (lat, lon) is inside the polygon.
    polygon: list of (lat, lon) tuples.
    Returns False for degenerate polygons (< 3 points).
    """
    n = len(polygon)
    if n < 3:
        return False
    inside = False
    x, y = lon, lat          # work in lon/lat (x/y) space
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i][1], polygon[i][0]   # lon, lat
        xj, yj = polygon[j][1], polygon[j][0]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def _warning_covers_location(entry, ns, lat, lon):
    """
    Check whether a CAP entry's area polygon covers (lat, lon).
    Rules:
    - If the entry has one or more polygons, return True only if at least
      one polygon contains our point.
    - If the entry has NO polygon element (some entries omit it), return True
      conservatively so we do not silently miss a warning without area data.
    - If it has polygon elements but not one of them can be read as an area
      (empty text, another separator, fewer than three points), that is also
      "no area data", so it also returns True. Before 06-12-2026 such an entry
      was dropped as "elsewhere", and the day read as all clear.
    """
    polygons = entry.findall(".//cap:polygon", ns)
    if not polygons:
        return True   # No polygon — include conservatively
    any_readable = False
    for poly_el in polygons:
        if poly_el.text:
            pts = _parse_cap_polygon(poly_el.text)
            if len(pts) >= 3:
                any_readable = True
                if _point_in_polygon(lat, lon, pts):
                    return True
    return not any_readable


# ============================================================
# MeteoAlarm CAP feed (official Met Office UK warnings)
# ============================================================

# MeteoAlarm severity mapping.
#
# The MeteoAlarm feed schema CHANGED (confirmed live 26-Jun-2026): the old
# <cap:awareness_type> / <cap:awareness_level> elements are no longer served. The
# current feed carries <cap:event> (e.g. "Yellow thunderstorm warning") + a CAP
# <cap:severity> (Minor/Moderate/Severe/Extreme). We classify from the colour word
# in the event/title FIRST (most direct — MeteoAlarm titles are literally colour-led),
# then fall back to cap:severity, then to the legacy numeric awareness code. Keeping
# all three paths means a future schema flip can't silently disable storm watch again.

# Legacy MeteoAlarm numeric awareness-level codes -> severity string (fallback)
_MA_LEVEL_MAP = {"2": "yellow", "3": "amber", "4": "red"}

# CAP severity -> colour, used when the title carries no explicit colour word.
# review 02-10-2026: "minor" is MeteoAlarm's GREEN level (no special awareness),
# so it maps to nothing and the entry is skipped, as the legacy path skips code 1.
# It used to map to yellow and engaged the storm reserve on a green day.
_MA_SEVERITY_MAP = {"moderate": "yellow",
                    "severe": "amber", "extreme": "red"}

# Hazard keywords (matched against cap:event / atom:title) that carry genuine
# power-cut / disruption risk — the reason storm watch exists.
# Matched on WORD BOUNDARIES: bare substring matching made "ice" match
# notice/service and "rain" match training — the title-fallback path feeds
# whole sentences into this matcher, exactly where loose matching bites.
# v5.65.0: MeteoAlarm's cap:event vocabulary joins compound hazards with an
# UNDERSCORE — snow_ice, rain_flood, coastal_flooding — and `_` is a word
# character in Python's re, so `\b` cannot fire beside it and every compound
# token was silently discarded. Measured against the shipped regex: snow_ice,
# rain_flood and coastal_flooding all MISSED while the hyphenated snow-ice
# matched. The live UK feed carries the underscored form today.
#
# This is the power-cut reserve feature, so a missed warning means the 50%
# reserve never engages, the plugin keeps exporting and grid-charging into the
# warning, and check_storm_level returns a confident "no active warnings".
#
# Fix: normalise the separators BEFORE matching rather than trying to enumerate
# every compound in the keyword set — a vocabulary we do not control. The word
# boundaries stay: they are what stops "ice" matching notice/service and "rain"
# matching training on the title-fallback path, and tests pin that.
# "flood" joins "flooding" — a plain flood warning missed on its own, separators
# or not.
_WIND_TYPES = {"wind", "winds", "gale", "gales", "thunderstorm", "thunderstorms",
               "storm", "storms", "snow", "ice", "rain", "flood", "flooding"}
_HAZARD_RE = re.compile(
    r"\b(" + "|".join(sorted(_WIND_TYPES, key=len, reverse=True)) + r")\b")
# Separators MeteoAlarm uses to join compound event tokens. Collapsed to spaces
# so the word-boundary matcher can see each component word.
_SEPARATOR_RE = re.compile(r"[_\-/]+")


def _normalise_hazard(text):
    """Lower-case and split compound tokens so `\\b` can match each component."""
    return _SEPARATOR_RE.sub(" ", (text or "").lower())

# Colour words likewise on word boundaries ("red" is a substring of
# predicted/hundred/covered); worst of ALL matches wins, not first-found.
_COLOUR_RE = re.compile(r"\b(red|amber|yellow)\b")


# ============================================================
# Public API
# ============================================================

# Limits on reading a feed (06-12-2026). The 15 s timeout applies to each wait
# on the socket, not to the whole answer, so a server that sent a byte every
# few seconds could keep a read going for as long as it liked. FEED_DEADLINE_S
# is the whole fetch; FEED_MAX_BYTES is far above either feed (about 100 KB).
FEED_TIMEOUT_S  = 15
FEED_DEADLINE_S = 30
FEED_MAX_BYTES  = 8 * 1024 * 1024
_FEED_CHUNK     = 65536


def _fetch_feed(url):
    """The feed's bytes, or an exception: a network error, the whole fetch
    taking longer than FEED_DEADLINE_S, or a body larger than FEED_MAX_BYTES."""
    req = urllib.request.Request(url, headers={"User-Agent": "SigenEnergyManager/1.0"})
    started = time.monotonic()
    chunks, size = [], 0
    with urllib.request.urlopen(req, timeout=FEED_TIMEOUT_S) as resp:
        while True:
            # read1 returns what has arrived rather than waiting to fill the
            # request, so the clock is looked at after every wait on the socket.
            chunk = resp.read1(_FEED_CHUNK)
            if not chunk:
                break
            size += len(chunk)
            if size > FEED_MAX_BYTES:
                raise ValueError(f"the feed is larger than {FEED_MAX_BYTES // (1024 * 1024)} MB")
            chunks.append(chunk)
            if time.monotonic() - started > FEED_DEADLINE_S:
                raise TimeoutError(
                    f"the feed had not all arrived after {FEED_DEADLINE_S} seconds")
    return b"".join(chunks)


def check_storm_level(lat, lon, location_name="your location"):
    """
    Check the MeteoAlarm CAP feed for active wind/storm warnings covering the
    site at (lat, lon).

    Args:
        lat, lon       site coordinates, required. The plugin passes its own
                       configured site and skips the check when it has none.
        location_name  label used in the human-readable reason string.

    Filters for:
      - wind/storm/snow/ice hazards only (power-cut risk)
      - non-expired warnings
      - warnings whose CAP polygon covers the site

    Returns:
        level  (str|None): "none", "yellow", "amber", or "red" — or None when the
                           check FAILED (feed unreachable, XML unparseable, or
                           schema drift). None means "unknown", NOT all-clear:
                           the caller must hold its previous level rather than
                           dropping an active storm reserve on a flaky poll.
        reason (str):      human-readable explanation
    """
    url = "https://feeds.meteoalarm.org/feeds/meteoalarm-legacy-atom-united-kingdom"
    try:
        xml_bytes = _fetch_feed(url)
    except Exception as exc:
        return None, f"MeteoAlarm unavailable: {exc}"

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        return None, f"MeteoAlarm XML parse error: {exc}"

    # Atom + CAP namespaces used in MeteoAlarm feeds
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "cap":  "urn:oasis:names:tc:emergency:cap:1.2",
    }

    # review 02-10-2026: a body that parses but is not an Atom feed (an XML error
    # document, an XHTML maintenance page) has no entries, so the drift guard
    # below cannot fire and it read as a confident all-clear — dropping an active
    # storm reserve on one bad poll. Only a real feed can say "no warnings".
    if root.tag != "{http://www.w3.org/2005/Atom}feed":
        return None, f"MeteoAlarm returned a non-Atom document (root <{root.tag}>)"

    now_utc       = datetime.now(timezone.utc)
    horizon_utc   = now_utc + timedelta(hours=STORM_ACTIVATE_HOURS)
    highest       = "none"
    reasons       = []
    warnings      = []   # the same warnings as records (see StormReason)
    pending       = []   # warnings that exist but are beyond the activation horizon
    entries_total = 0    # CAP entries seen
    entries_known = 0    # entries whose schema we could read (cap:event or awareness_type)
    # v5.65.0: events read successfully but rejected by the hazard filter. The
    # rejection used to be a silent `continue`, so a vocabulary change (the
    # underscore compounds) left no trace anywhere — and the schema-drift guard
    # cannot catch it either, because such an entry parses fine and increments
    # entries_known. Surfaced in the all-clear reason so "no warnings" can never
    # again mean "warnings I could not read".
    ignored       = []

    for entry in root.findall(".//atom:entry", ns):
        entries_total += 1

        # --- Read the hazard text + level from whichever schema the feed uses ---
        # Current MeteoAlarm: <cap:event>"Yellow thunderstorm warning"</cap:event>
        #                     + <cap:severity>Moderate</cap:severity>
        # Legacy MeteoAlarm:  <cap:awareness_type> + <cap:awareness_level>"2; Yellow; …"
        event_el = entry.find(".//cap:event", ns)
        atype_el = entry.find(".//cap:awareness_type", ns)
        title_el = entry.find("atom:title", ns)

        if event_el is not None and event_el.text:
            hazard_text  = event_el.text.strip()
            known_schema = True
        elif atype_el is not None and atype_el.text:
            hazard_text  = atype_el.text.strip()
            known_schema = True
        elif title_el is not None and title_el.text:
            # Title alone still carries hazard + colour ("Yellow thunderstorm warning…")
            hazard_text  = title_el.text.strip()
            known_schema = False
        else:
            hazard_text  = ""
            known_schema = False

        if known_schema:
            entries_known += 1
        if not hazard_text:
            continue

        # --- Hazard filter (power-cut-relevant only, word-boundary match) ---
        # Separators collapsed first — see _normalise_hazard. A rejection is now
        # logged at DEBUG: the old silent `continue` meant a vocabulary change
        # left no trace anywhere, and the schema-drift guard cannot catch it
        # either (the entry parsed fine, so entries_known was incremented).
        hazard_lower = _normalise_hazard(hazard_text)
        if not _HAZARD_RE.search(hazard_lower):
            ignored.append(hazard_text.strip())
            continue

        # --- Severity: colour word in the event/title first, then cap:severity,
        #     then the legacy numeric awareness code ---
        level = None
        for colour in _COLOUR_RE.findall(hazard_lower):
            level = colour if level is None else _level_max(level, colour)
        if level is None:
            sev_el = entry.find(".//cap:severity", ns)
            if sev_el is not None and sev_el.text:
                level = _MA_SEVERITY_MAP.get(sev_el.text.strip().lower())
        if level is None:
            alevel_el = entry.find(".//cap:awareness_level", ns)
            if alevel_el is not None and alevel_el.text:
                code  = alevel_el.text.strip().split(";")[0].strip()
                level = _MA_LEVEL_MAP.get(code)
        if level is None:
            continue   # Green / unknown severity — skip

        # --- Skip expired warnings ---
        expires_el = entry.find(".//cap:expires", ns)
        if expires_el is not None and expires_el.text:
            try:
                exp_dt = datetime.fromisoformat(expires_el.text.strip())
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                if exp_dt <= now_utc:
                    continue
            except (ValueError, OverflowError):
                pass   # Cannot parse — include conservatively

        # --- Location check: does this warning's polygon cover the site? ---
        if not _warning_covers_location(entry, ns, lat, lon):
            continue   # Warning is for another part of the UK — ignore

        # --- Onset horizon check: only activate if storm is within 24 hours ---
        # Try cap:onset first, fall back to cap:effective, then treat as imminent
        onset_dt = None
        for tag in ("cap:onset", "cap:effective"):
            el = entry.find(f".//{tag}", ns)
            if el is not None and el.text:
                try:
                    onset_dt = datetime.fromisoformat(el.text.strip())
                    if onset_dt.tzinfo is None:
                        onset_dt = onset_dt.replace(tzinfo=timezone.utc)
                    break
                except (ValueError, OverflowError):
                    pass

        # Title for logging (full title preferred, else the hazard text)
        title = (title_el.text.strip() if title_el is not None and title_el.text
                 else hazard_text)

        if onset_dt is not None and onset_dt > horizon_utc:
            # Storm is forecast but still more than STORM_ACTIVATE_HOURS away
            hrs_away = (onset_dt - now_utc).total_seconds() / 3600
            pending.append(
                f"MeteoAlarm {level.upper()} (in {hrs_away:.0f}h - monitoring, not yet active): {title}"
            )
            continue   # Do not activate override yet

        # Storm is imminent (onset within 24h, or onset unknown — conservative)
        highest = _level_max(highest, level)
        warnings.append({"source": "MeteoAlarm", "level": level,
                         "hazards": _hazard_words(hazard_lower), "start": onset_dt})
        if onset_dt is not None:
            onset_str = onset_dt.strftime("%a %d %b %H:%M UTC")
            reasons.append(f"MeteoAlarm {level.upper()} onset {onset_str}: {title}")
        else:
            reasons.append(f"MeteoAlarm {level.upper()}: {title}")

    # Schema-drift guard: a non-empty feed where NO entry exposed a readable schema
    # means MeteoAlarm changed its format again (the awareness_* -> event/severity
    # change of 2026 silently disabled this feature for weeks). Surface it loudly via
    # a distinctive reason the caller escalates to WARNING, so it can't go unnoticed.
    # Fire it only when NOTHING usable was extracted — entries parsed via the
    # atom:title fallback still yield valid levels/pending items, and discarding
    # a real title-parsed warning is exactly the failure this guard exists to stop.
    if entries_total > 0 and entries_known == 0 and highest == "none" and not pending:
        return None, (f"MeteoAlarm feed format unrecognised - {entries_total} "
                      f"entries, 0 parseable (storm_watch parser may need updating)")
    if entries_known == 0 and highest != "none":
        reasons.append("(parsed from titles only - MeteoAlarm schema may have drifted)")

    if highest == "none":
        base = f"MeteoAlarm: no active wind/storm warnings covering {location_name}"
        if pending:
            base += " | " + " | ".join(pending[:2])
        if ignored:
            # Names what was seen and set aside, so a warning the filter cannot
            # read is visible rather than indistinguishable from a quiet day.
            base += (f" | {len(ignored)} non-power-cut event(s) ignored: "
                     + ", ".join(sorted(set(ignored))[:3]))
        return "none", base
    return highest, StormReason(" | ".join(reasons[:3]), warnings)


# ============================================================
# Met Office RSS (second source, v1.8)
# ============================================================
#
# MeteoAlarm is a relay, and it can lag the Met Office. On 24-Oct-2026 the Met
# Office issued an amber wind warning for County Durham at 08:43; the MeteoAlarm
# feed still carried only the yellow at 06:51 and the next poll had no amber for
# North East England. The Met Office's own RSS names the region, the colour and
# the hours, so it is read alongside MeteoAlarm and the higher level wins.

MET_OFFICE_WARNINGS_URL = "https://www.metoffice.gov.uk/public/data/PWSCache/WarningsRSS/Region/UK"

# The region names the Met Office uses for its warnings. A name on this list that
# matches no item in the feed is a real "no warnings for that region". A name that
# is NOT on it and matches nothing cannot be told from a spelling mistake, so it
# reads as unknown (see check_met_office_level). Only "North East England" is taken
# from a real feed (24-Oct-2026); the others are the Met Office's published region
# names and were not checked against a live feed. A wrong one fails safe: that
# region reads unknown, and MeteoAlarm decides alone.
MET_OFFICE_REGIONS = frozenset(name.lower() for name in (
    "Orkney & Shetland", "Highlands & Eilean Siar", "Grampian", "Strathclyde",
    "Central, Tayside & Fife", "SW Scotland, Lothian Borders", "Northern Ireland",
    "Wales", "North West England", "North East England", "Yorkshire & Humber",
    "West Midlands", "East Midlands", "East of England", "South West England",
    "London & South East England",
))

# Title shape: "Amber warning of wind affecting North East England"
_MO_TITLE_RE = re.compile(r"^(yellow|amber|red)\s+warning\s+of\s+(.+?)\s+affecting\s+(.+)$", re.I)
# Description shape: "... valid from 2000 Sat 24 Oct to 2100 Sun 25 Oct" (UTC, no year).
# The RSS is UTC: its yellow reads 1100 where the Met Office web page says 12:00 BST.
_MO_VALID_RE = re.compile(r"valid from (\d{4}) \w{3} (\d{1,2}) (\w{3}) to (\d{4}) \w{3} (\d{1,2}) (\w{3})", re.I)


def _mo_window(description, now_utc):
    """(start_utc, end_utc) for a Met Office item, or None when the text has no window."""
    m = _MO_VALID_RE.search(description or "")
    if not m:
        return None

    def _at(year, day, mon, hhmm):
        try:
            return datetime.strptime(f"{year} {day} {mon} {hhmm}",
                                     "%Y %d %b %H%M").replace(tzinfo=timezone.utc)
        except ValueError:
            return None

    # 01-11-2026: the text carries no year, and both ends used to take the current
    # one, so a warning over New Year was lost both ways: on 31 Dec "1800 Thu 31
    # Dec to 1200 Fri 01 Jan" ended on 1 Jan of THIS year (expired), and on 1 Jan
    # it started on 31 Dec of this year (eleven months away). The start is now the
    # year that puts it nearest to now, and an end before its start is next year's.
    starts = [s for s in (_at(y, m.group(2), m.group(3), m.group(1))
                          for y in (now_utc.year - 1, now_utc.year, now_utc.year + 1))
              if s is not None]
    if not starts:
        return None
    start = min(starts, key=lambda s: abs(s - now_utc))
    end   = _at(start.year, m.group(5), m.group(6), m.group(4))
    if end is not None and end < start:
        end = _at(start.year + 1, m.group(5), m.group(6), m.group(4))
    if end is None:
        return None
    return (start, end)


def check_met_office_level(region, now_utc=None, xml_bytes=None):
    """
    Check the Met Office warnings RSS for wind/storm warnings for one region.

    Args:
        region     the Met Office region name exactly as the feed writes it, e.g.
                   "North East England". The caller skips the check when blank.
        now_utc    test seam; defaults to the current time.
        xml_bytes  test seam; defaults to a live fetch of the feed.

    Returns (level, reason) like check_storm_level. level is None when the feed
    could not be read, which means "unknown", not all-clear.

    06-12-2026: "none" used to be returned whenever no item named the region,
    which could not tell "no warnings for my region" from "my region name matched
    nothing". A mistyped region, or a change to the feed's title wording, was a
    confident all-clear for ever. Now, when the feed holds items and none of them
    names the region, the answer is "none" only if the region is one the Met
    Office is known to use (MET_OFFICE_REGIONS); otherwise it is None, and the
    reason names the regions the feed did carry. Items whose titles cannot be
    read at all are unknown too.
    """
    now_utc = now_utc or datetime.now(timezone.utc)
    if xml_bytes is None:
        try:
            xml_bytes = _fetch_feed(MET_OFFICE_WARNINGS_URL)
        except Exception as exc:
            return None, f"Met Office unavailable: {exc}"

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        return None, f"Met Office XML parse error: {exc}"

    channel = root.find("channel") if root.tag == "rss" else None
    if channel is None:
        return None, f"Met Office returned a non-RSS document (root <{root.tag}>)"

    horizon_utc = now_utc + timedelta(hours=STORM_ACTIVATE_HOURS)
    wanted      = region.strip().lower()
    highest     = "none"
    reasons     = []
    warnings    = []   # the same warnings as records (see StormReason)
    pending     = []

    items        = channel.findall("item")
    regions_seen = []     # the region of every item whose title could be read
    matched      = False  # at least one item named the wanted region

    for item in items:
        title = (item.findtext("title") or "").strip()
        m = _MO_TITLE_RE.match(title)
        if not m:
            continue
        item_region = m.group(3).strip()
        if item_region not in regions_seen:
            regions_seen.append(item_region)
        if item_region.lower() != wanted:
            continue
        matched = True
        colour, hazard = m.group(1).lower(), m.group(2)
        if not _HAZARD_RE.search(_normalise_hazard(hazard)):
            continue   # fog, heat, etc. carry no power-cut risk

        window = _mo_window(item.findtext("description"), now_utc)
        start_utc, end_utc = window if window else (None, None)
        if end_utc is not None and end_utc <= now_utc:
            continue   # expired
        if start_utc is not None and start_utc > horizon_utc:
            hrs_away = (start_utc - now_utc).total_seconds() / 3600
            pending.append(f"Met Office {colour.upper()} (in {hrs_away:.0f}h, not yet active): {title}")
            continue

        highest = _level_max(highest, colour)
        warnings.append({"source": "Met Office", "level": colour,
                         "hazards": _hazard_words(_normalise_hazard(hazard)),
                         "start": start_utc})
        if start_utc is not None:
            reasons.append(f"Met Office {colour.upper()} {hazard} from "
                           f"{start_utc.astimezone(ZoneInfo('Europe/London')):%a %d %b %H:%M}: {title}")
        else:
            reasons.append(f"Met Office {colour.upper()} {hazard}: {title}")

    if items and not regions_seen:
        # Items are there and not one title reads as "<colour> warning of <hazard>
        # affecting <region>": the wording has changed, so nothing is known.
        return None, (f"Met Office: none of the {len(items)} warning titles in the feed "
                      f"could be read, so nothing is known for {region}")
    if items and not matched and wanted not in MET_OFFICE_REGIONS:
        seen = _join_and(sorted(regions_seen)[:6])
        return None, (f"Met Office: no warning in the feed names the region '{region}', "
                      f"and it is not a region name the Met Office is known to use. "
                      f"The feed names {seen}. Check the Met Office region in Configure")

    if highest == "none":
        base = f"Met Office: no active wind/storm warnings for {region}"
        if pending:
            base += " | " + " | ".join(pending[:2])
        return "none", base
    return highest, StormReason(" | ".join(reasons[:3]), warnings)


def _join_and(names):
    """'a', 'a and b', 'a, b and c'."""
    names = [str(n) for n in names]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]
