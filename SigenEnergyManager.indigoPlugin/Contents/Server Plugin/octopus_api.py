#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    octopus_api.py
# Description: Octopus Energy API client - tariff rates for Tracker/Go/Flux/iGo/iFlux
#              and historical consumption profile for overnight drain prediction
# Author:      CliveS & Claude Opus 4.8; 1.9 to 1.11 Claude Fable 5.2
# Date:        02-10-2026; 1.9 to 1.11 06-12-2026
# Version:     1.12 (24-12-2026: the closed statements can be read, see below)
#
# v1.12 (24-12-2026, Claude Opus 5.6) — get_statements gives the account's newest
#   closed statements with their charge lines, for /api/bills. For show only: it
#   stands aside when the hour's requests run high, never drops the sign-in that
#   the price reads share, and is given up after STATEMENT_DEADLINE.
#
# v1.11 (06-12-2026) — deep review, batch I and its audit. How a Happy Hour
#   booking error is read, as it stands now (this replaces what 1.9 and 1.10 say
#   of it below). No reply at all (a timeout, a dropped connection, an HTTP
#   error, a body that is not JSON) is tried again and never counted. A reply
#   from Octopus is a refusal at once when its code is OE-1305 or OE-1308, or
#   when its words are a refusal's or a limit's and report no fault, with or
#   without a code. Words that are a refusal's and a fault's together
#   ("Connection closed.", "fully booked, please try again") count towards the
#   three tries, and so does any reply not recognised. A coded reply whose words
#   report only a fault is tried again and never counted. The fault words gained
#   "request ended" and "request closed".
#
# v1.10 (06-12-2026) — deep review, batch H. get_import_prices_for_day and
#   get_import_halfhours_for_date give one past day's prices on the agreement in
#   force that day and Octopus's own half-hourly readings for it, each whole or
#   not at all, so a day recorded with no import price can be priced later. A
#   Happy Hour booking that fails on the way was tried again and never counted
#   towards the three tries (the rule has since been re-cut: see 1.11).
#   is_memory_only says whether this thread is inside memory_only.
#
# v1.9 (06-12-2026) — deep review. The rate caches carry the London day they were
#   filled on: a day-old entry is a miss, and when the refetch fails yesterday's entry
#   is served only as what it said about today (its "tomorrow"), never as today's.
#   A failed Flexible rate is no longer cached as an answer. get_import_rate_at
#   answers None under a tariff override and otherwise prices a past moment on the
#   agreement in force then. A Happy Hour booking error is a permanent refusal only
#   for a known refusal code or wording, or after three hourly tries. The Kraken
#   tariff fallback survives explicit nulls and purges a dead token. A next-page
#   link is followed only inside the Octopus API, and a missing later page is a
#   failure, not a short list. The unused get_consumption_profile is gone.
#
# v1.8 (02-11-2026) — get_import_rate_at reads the price Octopus published for a past
#   moment, for a free hour older than the plugin's own two-day band list.
#
# v1.7 (01-11-2026) — _active_rate returns {} when no row covers now. It returned the
#   LAST row of a newest-first page, about ten days old, as today's price, and
#   _get_tracker_rates cached it as a success. get_agile_rates no longer caches a
#   failed fetch for 30 minutes (it looked exactly like "not published yet"), and a
#   failure for one day serves that day's previous slots, so a failed TODAY next to a
#   good tomorrow no longer drops tonight's remaining slots.
#
# v1.6 (01-11-2026) — _fetch_rate_schedule(..., failed_as_none=True) returns None when the
#   fetch FAILED (error, timeout, rate-limit guard, 404) and [] only when Octopus answered
#   with no slots. The Flux refresh uses it so one failed day cannot replace a good
#   schedule with one that has a gap in it. Every other caller is unchanged.
#
# v1.5 (02-10-2026) — review fixes: _get_tou_rates serves the last good bands and
#   negative-caches a failed refetch; _find_product_code uses the account's billed
#   product for whichever tariff is ACTIVE (not just Tracker/Agile); import/export
#   per-day sums carry the `complete` flag; Saving Sessions reward rates parsed
#   per event so one odd value cannot fail the fetch.
#
# v1.4 (26-06-2026) — gas_unit m3/kwh selection (avoids ~11x overstatement on kWh meters).
#
# v1.3 (21-06-2026) — GraphQL queries parameterised (variables, not raw
#   account/key string-interpolation); import-vs-export classified by MPAN not
#   just the OUTGOING code; first active agreement wins; zoneinfo TZ fallback.
#
# v1.2 (21-06-2026) — get_account_financials negative-caches failures
#   (FINANCIALS_NEG_CACHE_TTL) and returns the last good value, so a Kraken
#   outage can't make the dashboard's /api/status poll hammer the API.
#
# v1.1 (21-06-2026) — whole-house cost support:
#   • get_account_financials() — bill-exact standing/unit rates (elec, gas,
#     export) + account balance from the Kraken ledger via active:true
#     agreements (survives tariff changes with no config change).
#   • get_import_kwh_for_date() / get_gas_kwh_for_date() — per-day settled
#     consumption, mirroring get_export_kwh_for_date(); gas m3->kWh via a
#     configurable calorific factor.
#
# Octopus REST v1 API: https://docs.octopus.energy/rest/guides/endpoints/
# Kraken GraphQL API: https://api.oegb-kraken.energy/v1/graphql/
#
# Auth:
#   - Rate endpoints (30xxx): no auth required (public)
#   - Consumption endpoint: HTTP Basic (API key as username, empty password)
#   - Account endpoint: HTTP Basic
#   - Balance/tariff codes: GraphQL with Kraken JWT

import base64
import json
import logging
import math
import re
import threading
import time
from datetime import datetime, timedelta, timezone

# Europe/London from the ONE shared implementation. These four sites were
# already zoneinfo-first (v5.22.1 fixed this module before any other), but
# they were still four hand-rolled copies, and two of them ended in a bare
# naive datetime — `.astimezone()` then reads it as the SERVER clock, which
# on a UTC-hosted machine is an hour out for eight months of the year.
from london_time import london_localise, london_now, london_tz

try:
    import requests
    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False


# ============================================================
# Constants
# ============================================================

# Octopus moved its API to api.oegb-kraken.energy (Dec-2026). The old api.octopus.energy
# host now answers some requests with HTTP 410 "This API address has changed" (first seen
# 02-Dec-2026 on a rate fetch; a signed-in account read was refused the same day). The new
# host serves every endpoint used here, signed-in reads and GraphQL included, and puts
# itself in its own next-page links.
OCTOPUS_API_BASE  = "https://api.oegb-kraken.energy/v1"
KRAKEN_GRAPHQL    = "https://api.oegb-kraken.energy/v1/graphql/"
# Saving Sessions is served ONLY from the backend host — the main KRAKEN_GRAPHQL host 404s
# it. Confirmed live 03-Sep-2026 (and matches barnybug/savingsessions, the only public
# reference for this query). The JWT from obtainKrakenToken on the main host works
# unchanged against this one — no separate auth step needed.
KRAKEN_GRAPHQL_BACKEND = "https://api.backend.octopus.energy/v1/graphql/"
REQUEST_TIMEOUT   = 15   # seconds

# The closed statements with every line on them. Change nothing in this query without
# trying it: Octopus refuses the whole of a query with one field wrong.
STATEMENT_QUERY = """query($a:String!,$n:Int!){account(accountNumber:$a){
 bills(first:$n){edges{node{__typename id billType fromDate toDate issuedDate
  ... on StatementType{status isFinal openingBalance closingBalance
    totalCharges{grossTotal} totalCredits{grossTotal}
    transactions(first:100){pageInfo{hasNextPage} edges{node{__typename id title postedDate isReversed
      amounts{grossDetails{amount} taxDetails{amount}}
      ... on Charge{isExport consumption{startDate endDate quantity unit usageCost supplyCharge}}}}}}}}}}}"""

# get_statements answers this when it stood aside for calls that matter more. It is no
# failure of Octopus's, so nobody is to be told of one.
NOT_ASKED = object()

# How long get_statements may take from start to end, in seconds. REQUEST_TIMEOUT is for
# each wait by itself, so a reply that comes a few bytes at a time never runs into it.
STATEMENT_DEADLINE = 60

# Cache TTLs
RATES_CACHE_TTL       = 1800   # 30 min - rates change daily but check frequently for tomorrow
RATES_NEG_CACHE_TTL   = 120    # 2 min - debounce failed rate/tariff fetches (keep last good)
FINANCIALS_CACHE_TTL  = 1800   # 30 min - standing/unit rates change at most daily; balance slowly

# Whether THIS thread may go to Octopus for the account's ledger (06-12-2026).
# The dashboard's web server answers /api/status on its own threads, and when
# the 30-minute ledger had just expired the first such request made the Kraken
# call itself: up to 15 s on a slow day, against the 12 s the Dashboards plugin
# waits. A thread that sets this is answered from what is already held, however
# old, and the plugin's own thread does the refreshing as it always has.
_THIS_THREAD = threading.local()


def memory_only(on):
    """Bar (True) or allow (False) ledger fetches on the calling thread.

    Returns what it was, so a caller can put it back:
        was = memory_only(True)
        try: ...
        finally: memory_only(was)
    """
    was = bool(getattr(_THIS_THREAD, "memory_only", False))
    _THIS_THREAD.memory_only = bool(on)
    return was


def is_memory_only():
    """True when the calling thread has been barred from fetching (see memory_only).

    For a caller that does its own fetching in several steps and has to decide
    BEFORE the first one, such as the plugin's export comparison, which asks for
    a week of days one at a time (batch E audit, 06-12-2026).
    """
    return bool(getattr(_THIS_THREAD, "memory_only", False))
FINANCIALS_NEG_CACHE_TTL = 120 # 2 min - debounce failures so /api/status can't hammer Kraken
FINANCIALS_FAIL_WARN_COUNT = 5    # consecutive failures before one WARNING at default level
FINANCIALS_STALE_WARN_AGE  = 7200 # 2h - warn once when served financials are older than this
# Octopus tells you which WAY a session runs, and it is not optional information.
# SavingSessionsFlowDirection, introspected from the live schema 03-Sep-2026:
SAVING_SESSION_TURN_DOWN   = "TURN_DOWN"           # use LESS  -> exporting earns
SAVING_SESSION_TURN_UP     = "TURN_UP"             # use MORE  -> exporting is BACKWARDS
SAVING_SESSION_HAPPY_HOUR  = "WEEKEND_HAPPY_HOUR"  # FREE power -> exporting wastes it
# OctoPoints are not pence. Octopus states the rate on its own Octoplus page as
# "800 Octopoints = £1", so ONE POINT IS AN EIGHTH OF A PENNY. Checked against
# octopus.energy/octoplus/ on 15-Sep-2026.
#
# This matters far more than the arithmetic suggests. A session here pays 61-85
# points/kWh, i.e. 7.6-10.6p/kWh, NOT the pounds-per-kWh an Axle dispatch pays —
# and a bare "85 Octopoints/kWh" in an alert reads to a human like a big number.
# Anything shown to a person prices it in pence; the raw points figure is never
# published on its own.
OCTOPOINTS_PER_PENNY = 8.0


def octopoints_to_pence(points):
    """Convert an OctoPoints figure to pence. Returns 0.0 on anything unusable."""
    try:
        return float(points) / OCTOPOINTS_PER_PENNY
    except (TypeError, ValueError):
        return 0.0


SAVING_SESSIONS_CACHE_TTL     = 1800  # 30 min - new events are announced at most a few times/day
SAVING_SESSIONS_NEG_CACHE_TTL = 300   # 5 min - debounce failures (this is a non-urgent poll)

# Gas volume (m3) -> kWh conversion.  Octopus bills gas in kWh but the
# consumption API returns m3 for metric SMETS meters.  kWh = m3 * VCF * CV / 3.6.
# CV (calorific value, MJ/m3) varies slightly by region/day and is printed on each
# bill; default 39.5 gives ~11.22 kWh/m3.  Override via the gas_kwh_per_m3 ctor arg
# to match your bill exactly.
GAS_VCF          = 1.02264
GAS_CALORIFIC_MJ = 39.5
GAS_KWH_PER_M3   = GAS_VCF * GAS_CALORIFIC_MJ / 3.6   # ~11.22

# Tariff key constants
TARIFF_TRACKER  = "tracker"
TARIFF_GO       = "go"
TARIFF_FLUX     = "flux"
TARIFF_IGO      = "igo"
TARIFF_IFLUX    = "iflux"
TARIFF_AGILE    = "agile"
TARIFF_FLEXIBLE = "flexible"   # Octopus Flexible / standard variable rate
TARIFF_UNKNOWN  = "unknown"

# Human-readable names, keyed by tariff key. Hoisted out of _detect_tariff_from_account()
# (v5.98.0) so the manual override below names a forced tariff the same way detection does.
TARIFF_DISPLAY_NAMES = {
    TARIFF_TRACKER:  "Octopus Tracker",
    TARIFF_GO:       "Octopus Go",
    TARIFF_FLUX:     "Octopus Flux",
    TARIFF_IGO:      "Intelligent Go",
    TARIFF_IFLUX:    "Intelligent Flux",
    TARIFF_AGILE:    "Octopus Agile",
    TARIFF_FLEXIBLE: "Octopus Flexible",
}

# Tariff keys a user may force from PluginConfig. TARIFF_UNKNOWN is deliberately absent:
# forcing it would select the planner branch that imports immediately at half inverter
# power, which is a fallback, never a choice.
TARIFF_OVERRIDE_CHOICES = (
    TARIFF_TRACKER, TARIFF_GO, TARIFF_FLUX, TARIFF_IGO,
    TARIFF_IFLUX, TARIFF_AGILE, TARIFF_FLEXIBLE,
)

# Product code prefixes for auto-detection
# Product-code prefixes used to classify the account's tariff.
#
# THESE GO STALE WHEN OCTOPUS RE-VERSIONS A PRODUCT, AND THE FAILURE IS SILENT AND
# EXPENSIVE. An unmatched code falls through to TARIFF_UNKNOWN, whose planner branch imports
# immediately at half inverter power — on Intelligent Go that means buying at the 32.4p day
# rate instead of waiting for the 8p window. Measured 08-Aug-2026: EVERY live Intelligent Go
# product is `INTELLI-FIX-*` (INTELLI-FIX-12M-…, INTELLI-FIX-OEV-12M-…), which matched
# NEITHER of the old INTELLI-VAR / INTELLI-GO prefixes, and Go 12M Fixed is `GO-FIX-*`, which
# did not match `GO-VAR`. So both tariffs on the forward plan were unrecognisable.
# Re-check against `/v1/products/` whenever a switch is planned.
# NB `INTELLI-FIX` cannot collide with `INTELLI-FLUX` — they diverge at the 9th character.
TARIFF_PRODUCT_PREFIXES = {
    TARIFF_TRACKER:  ("SILVER", "TRACKER"),
    TARIFF_GO:       ("GO-VAR", "GO-FIX"),
    TARIFF_FLUX:     ("FLUX-IMPORT",),
    TARIFF_IGO:      ("INTELLI-VAR", "INTELLI-GO", "INTELLI-FIX"),
    TARIFF_IFLUX:    ("INTELLI-FLUX",),
    TARIFF_AGILE:    ("AGILE-",),
    TARIFF_FLEXIBLE: ("VAR-", "FLEX-", "SILVER-FLEX"),
}

# EXPORT product prefixes. Deliberately a SEPARATE table from the import one:
# adding "FLUX-EXPORT" to TARIFF_PRODUCT_PREFIXES would let an export agreement be
# returned as the house's import tariff on any account whose import MPAN is not
# configured. Longest prefix wins, so AGILE-OUTGOING is never read as OUTGOING.
EXPORT_PRODUCT_PREFIXES = {
    TARIFF_FLUX:  ("FLUX-EXPORT",),
    TARIFF_IFLUX: ("INTELLI-FLUX-EXPORT",),
    "agile_outgoing": ("AGILE-OUTGOING",),
    "outgoing":       ("OUTGOING",),
}

# Time-of-use windows, LOCAL time (Europe/London), 24h.
#
# FALLBACK ONLY as of v5.60.0 — _get_tou_rates now DERIVES the window from the live rates and
# only consults this table when the shape is not a single nightly window. Keep it roughly
# right, but do not rely on it.
#
# The Go entry was wrong from v5.47.0 until v5.60.0: stored 23:30-04:30, when the product has
# always been **00:30-05:30 local**. Verified 08-Aug-2026 against both a GMT day (2026-01-14:
# cheap from 00:30 UTC = 00:30 local) and a BST day (2026-08-07: cheap from 23:30 UTC = 00:30
# local) — the window is fixed in LOCAL time and the UTC timestamps move with the clocks. The
# earlier "fix" read UTC timestamps as local. Cost of the error: an hour bought at the ~30p
# day rate and an hour of 8.5p missed, every night.
TARIFF_WINDOWS = {
    TARIFF_GO:    {"cheap_start": "00:30", "cheap_end": "05:30"},  # 5h, local — verified 08-Aug-2026 in BOTH GMT and BST
    TARIFF_FLUX:  {"cheap_start": "02:00", "cheap_end": "05:00"},
    TARIFF_IGO:   {"cheap_start": "23:30", "cheap_end": "05:30"},  # 6h, local — verified 08-Aug-2026 (BST)
    TARIFF_IFLUX: {"cheap_start": "19:00", "cheap_end": "16:00"},  # 21h non-peak window (avoids 16:00-19:00 peak)
}


def fixed_tou_window(tariff_key):
    """The published local-time bands of a fixed-band tariff, or None for any other.

    v5.132.3. Go, Flux, iGo and iFlux run on the clock, so when Octopus cannot be
    reached the windows are still known: only the prices are missing. The manager used
    to hold its import with "the cheap window times are not known" in that case. A
    window read from live rates (_derive_cheap_window) still wins over this table.
    """
    window = TARIFF_WINDOWS.get(tariff_key)
    if not window:
        return None
    out = {"cheap_start": window["cheap_start"], "cheap_end": window["cheap_end"]}
    if tariff_key == TARIFF_FLUX:
        out["peak_start"], out["peak_end"] = "16:00", "19:00"
    return out


def carry_slots_forward_one_day(slots):
    """The same rate bands one LONDON calendar day later, for a day Octopus has not
    published yet. [] when any slot cannot be read: half a day of prices is worse than
    none, because the optimiser plans on whatever list it is given.

    Local time is moved, not the UTC instant, so a 02:00 band stays at 02:00 across
    the clocks changing (24 Oct 01:00Z becomes 25 Oct 02:00Z, not 01:00Z). Only for
    fixed-band tariffs: a Tracker or Agile price is different every day.
    """
    tz = london_tz()
    if tz is None or not slots:
        return []
    out = []
    try:
        for slot in slots:
            if not slot.get("valid_from"):
                return []
            moved = dict(slot)
            for key in ("valid_from", "valid_to"):
                raw = slot.get(key)
                if not raw:
                    continue                      # open-ended stays open-ended
                local   = datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(tz)
                shifted = london_localise(local.replace(tzinfo=None) + timedelta(days=1))
                if shifted is None:
                    return []
                moved[key] = shifted.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            moved["carried_from_today"] = True
            out.append(moved)
    except (TypeError, ValueError, AttributeError):
        return []
    return out



# A Happy Hour refusal that is really a success says THIS slot is already booked;
# one that mentions a limit is a refusal whatever else it says (review 02-10-2026).
_ALREADY_BOOKED_RE = re.compile(
    r"\balready\s+(?:been\s+)?(?:booked|signed\s+up|joined)\b"
    r"(?:\s+(?:on|to|for|in|onto))?(?:\s+(?:this|that|the))?"
    r"\s*(?:event|slot|session|hour|happy\s+hour)?\s*[.!]?\s*$",
    re.IGNORECASE)
_BOOKING_LIMIT_RE = re.compile(r"\b(?:maximum|max|limit|no\s+more|too\s+many|other)\b",
                               re.IGNORECASE)

# What makes a Happy Hour booking error a refusal of THIS slot, to be given up on,
# and not a fault that may have passed in an hour (review 06-12-2026). The two
# codes are the ones this backend has been seen to give for a Saving Sessions
# event: OE-1305 (no such event, measured 22-Sep-2026) and OE-1308 (ineligible or
# full, measured 10-Sep-2026 on the join). The words cover a refusal whose code
# has not been seen, and are believed at once only when the same words report no
# fault (see _BOOKING_FAULT_RE). Anything else is retried, and given up on only
# after BOOKING_UNKNOWN_REFUSAL_TRIES answers the same way.
_BOOKING_REFUSAL_CODES = frozenset({"OE-1305", "OE-1308"})
_BOOKING_REFUSAL_RE = re.compile(
    r"\b(?:full|fully\s+booked|not\s+found|could\s+not\s+be\s+found|ended|finished|"
    r"closed|ineligible|not\s+eligible|insufficient|not\s+(?:have\s+)?enough|too\s+few)\b", re.I)
BOOKING_UNKNOWN_REFUSAL_TRIES = 3

# ...and what makes one a fault on the way (audit of batch E, 06-12-2026; re-cut by
# the audits of batches H and I the same day). Who wrote the error decides how it
# is read, and then what its words say:
#   - Nothing answered (a timeout, a dropped connection, HTTP 5xx, a body that is
#     not JSON): a fault on the way. The words are the transport's and are never
#     read. Tried again for as long as the slot is wanted, and never counted.
#   - Octopus answered, in an `errors` entry with or without an error code
#     (OE-0102, OE-1305 and OE-1308 measured on this backend, KT-CT-11xx on the
#     main host). Read in this order:
#       1. a code known to be a refusal (_BOOKING_REFUSAL_CODES): a refusal on
#          sight, whatever the words (unless they say this very slot is already
#          booked, which is a booking: see _ALREADY_BOOKED_RE);
#       2. a code, and words that report a fault and say nothing of a refusal
#          or a limit (Kraken's catch-all "internal server error"): a fault of
#          Octopus's own, tried again and never counted;
#       3. words that are a refusal's or a limit's and report no fault ("Event
#          is full"): a refusal on sight, with or without a code;
#       4. words that are a refusal's or a limit's AND report a fault: believed
#          neither way, and counted. "Connection closed." has "closed" in it,
#          and as an entry with no code it gave a Sunday's free hour up at first
#          sight (batch I); "This slot is fully booked, please try again with
#          another slot" read as a fault was asked for every hour until the slot
#          had passed (batch H). Counted, the first is not given up on one reply
#          and the second is given up after BOOKING_UNKNOWN_REFUSAL_TRIES;
#       5. anything else, an entry with no code and only a fault's words
#          included: unknown, and counted.
# "request ended" and "request closed" are in the pattern because the transport's
# way of saying so shares its last word with "the event has ended" and "has
# closed". Each of the two also matches _BOOKING_REFUSAL_RE, so they can only move
# an answer from kind 3 to kind 4, never into kind 2.
_BOOKING_FAULT_RE = re.compile(
    r"\b(?:connection|connect|disconnect\w*|timed?\s*out|timeout|gateway|upstream|"
    r"unavailable|unreachable|internal\s+server\s+error|server\s+error|network|socket|"
    r"reset|try\s+again|temporar\w+|overloaded|"
    r"request\s+(?:has\s+|was\s+)?(?:ended|closed))\b", re.I)


class OctopusApiError(Exception):
    pass


def _booking_error_code_and_words(err):
    """(Octopus's error code or None, the words) for one entry of a reply's `errors`.

    The code is None when the entry carries none: it is then read on its words
    alone, and never as a booking (see _BOOKING_FAULT_RE). Never raises, whatever
    shape the entry has.
    """
    if not isinstance(err, dict):
        return None, str(err or "").strip()
    ext = err.get("extensions")
    if not isinstance(ext, dict):
        ext = {}
    code = ext.get("errorCode")
    code = code.strip() if isinstance(code, str) else None
    words = ext.get("reason") or err.get("message") or ""
    return (code or None), str(words).strip()


def _safe_float(value, default=None):
    """Coerce to float, returning default on None / non-numeric."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _readings_inside(intervals, start_utc, end_utc):
    """The meter readings that START inside [start_utc, end_utc), nothing else.

    Octopus's consumption endpoint treats period_to as INCLUSIVE: it also returns
    the half hour that begins at period_to (measured 05-10-2026 — a 12:00-13:00Z
    request returned 12:00, 12:30 AND 13:00, and a local day returned 49 slots,
    the 49th being the next day's 00:00). Summing everything it hands back
    therefore added one extra half hour to every free hour and every daily total.
    A reading with no readable start cannot be placed, so it is left out rather
    than guessed into the window.
    """
    out = []
    for interval in intervals or []:
        try:
            st = datetime.fromisoformat(
                str((interval or {}).get("interval_start", "")).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if st.tzinfo is None:
            continue
        if start_utc <= st < end_utc:
            out.append(interval)
    return out


def _half_hourly_unit_rates(raw):
    """Kraken HalfHourlyTariff unitRates as [{valid_from, valid_to, value_inc_vat}].

    The same keys the REST rate endpoints use, so one reader serves both. Rows
    with an unreadable price are dropped; an open-ended row keeps valid_to None.
    """
    out = []
    for row in raw or []:
        if not isinstance(row, dict):
            continue
        p = _safe_float(row.get("value"))
        if p is None or not row.get("validFrom"):
            continue
        out.append({"valid_from": str(row.get("validFrom")),
                    "valid_to":   str(row["validTo"]) if row.get("validTo") else None,
                    "value_inc_vat": p})
    return out


def _rate_in_force(rates, when_utc):
    """The price of the row covering `when_utc`, or None. Absent is not zero."""
    for row in rates or []:
        try:
            start = datetime.fromisoformat(str(row["valid_from"]).replace("Z", "+00:00"))
            end = row.get("valid_to")
            end = datetime.fromisoformat(str(end).replace("Z", "+00:00")) if end else None
        except (KeyError, TypeError, ValueError):
            continue
        if start.tzinfo is None or (end is not None and end.tzinfo is None):
            continue
        if start <= when_utc and (end is None or when_utc < end):
            return row["value_inc_vat"]
    return None


# Octopus's numeric Saving Sessions region id for each GSP-group letter. Octopus
# publish no table, so a letter is listed only once measured, and an unlisted
# letter gives None: region unknown, and no session is ever hidden.
# Region F = 4, measured 25-Nov-2026 over 28 events on this account: all 23
# region-listed sessions it had joined include 4, and all five that Octopus
# refused with "Account's region is outside of the target regions" (EVENT_77,
# 86, 106, 137 and 152) leave 4 out. No other number fits both. The old table
# took the letters in order (F = 6, set 17-Sep-2026 on 13 joins and one refusal,
# which 4 and 6 fitted equally); four refusals of sessions listing 6 disproved it.
GSP_REGION_IDS = {"F": 4}


def _points(raw):
    """A Saving Sessions reward rate as an int, or 0 when absent or unreadable.

    review 02-10-2026: a bare int() sat outside any try, so one event carrying a
    numeric string like "1600.0" (or junk) failed the WHOLE fetch and lost every
    other session with it. Per-event tolerance instead.
    """
    if raw is None or isinstance(raw, bool):
        return 0
    try:
        return int(float(raw))
    except (TypeError, ValueError, OverflowError):
        return 0


def _region_ids(raw):
    """targetRegion [{regionId: n}, ...] -> sorted ints; None if absent/unreadable."""
    if raw is None or not isinstance(raw, list):
        return None
    out = []
    for item in raw:
        try:
            out.append(int((item or {}).get("regionId")))
        except (TypeError, ValueError, AttributeError):
            return None
    return sorted(out)


def _joined_history(joined):
    """Every event this account joined, with Octopus's own result for it (v5.116.0).

    Octopus scores a Power Down about three working days later: `results` is
    CALCULATING until then, and SUCCESS or FAIL after. Each figure is carried
    exactly as sent — None stays None, because "not scored yet" is not zero.
    Newest first.
    """
    def _f(v):
        if isinstance(v, bool):
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def _i(v):
        f = _f(v)
        return int(f) if f is not None else None

    out = []
    for e in joined:
        out.append({
            "id":               e.get("eventId"),
            "start":            e.get("startAt"),
            "end":              e.get("endAt"),
            "direction":        e.get("eventType") or "UNKNOWN",
            "status":           e.get("eventStatus"),        # UPCOMING | ... | DONE
            "results":          e.get("resultsStatus"),      # CALCULATING | SUCCESS | FAIL
            "points":           _i(e.get("rewardGivenInOctoPoints")),
            "pence":            _i(e.get("rewardGivenInPence")),
            "energy_delta_kwh": _f(e.get("energyDeltaKwh")),
            "baseline_kwh":     _f(e.get("baselineConsumptionDeltaKwh")),
            "consumption_kwh":  _f(e.get("consumptionDeltaKwh")),
            "energy_used_kwh":  _f(e.get("energyUsedInKwh")),
            "co2_g":            _f(e.get("co2SavedInGrams")),
            "results_set_at":   e.get("resultsSetAt"),
        })
    out.sort(key=lambda r: str(r.get("start") or ""), reverse=True)
    return out


class OctopusAPI:
    """Octopus Energy API client for SigenEnergyManager.

    Responsibilities:
    - Auto-detect current tariff from account endpoint
    - Fetch today's and tomorrow's rates for the active tariff
    - Fetch rates for Tracker, Go, and Flux for monitoring display
    - Fetch 30-day historical consumption to build overnight profile
    - Compare tariff costs

    All rate data is returned in pence per kWh (inc. VAT).
    """

    def __init__(self, api_key, account_id, mpan, serial,
                 region="F", data_dir=None, logger=None,
                 gas_mprn="", gas_serial="",
                 export_mpan="", export_serial="",
                 gas_kwh_per_m3=GAS_KWH_PER_M3, gas_unit="m3",
                 tariff_override=""):
        """Initialise Octopus API client.

        Args:
            api_key:        Octopus API key (sk_live_...)
            account_id:     Octopus account number (A-XXXXXXXX)
            mpan:           13-digit electricity import meter point number
            serial:         Electricity import meter serial number
            region:         Grid region code A-P (default F = North East)
            data_dir:       Cache directory
            logger:         Logger instance
            gas_mprn:       Gas meter point reference number (optional)
            gas_serial:     Gas meter serial number (optional)
            export_mpan:    Electricity export meter point number (optional)
            export_serial:  Electricity export meter serial number (optional)
            gas_kwh_per_m3: m3->kWh calorific factor (default ~11.22)
            tariff_override: Force the active tariff instead of detecting it. One of
                            TARIFF_OVERRIDE_CHOICES, or "" / "auto" to detect normally.
                            Rehearses a tariff you have not switched to yet; it does not
                            change what Octopus bills.
            gas_unit:       Native unit the gas meter reports — "m3" (metric SMETS,
                            needs the calorific conversion) or "kwh" (some SMETS2
                            report kWh directly, so the conversion must be skipped to
                            avoid an ~11x overstatement). Default "m3".
        """
        self.api_key        = api_key
        self.account_id     = account_id
        self.mpan           = mpan
        self.serial         = serial
        self.region         = region.upper()
        self.data_dir       = data_dir or ""
        self.logger         = logger or logging.getLogger("SigenEnergyManager.Octopus")
        self.gas_mprn       = gas_mprn or ""
        self.gas_serial     = gas_serial or ""
        self.export_mpan    = export_mpan or ""
        self.export_serial  = export_serial or ""
        self.gas_kwh_per_m3 = _safe_float(gas_kwh_per_m3, GAS_KWH_PER_M3) or GAS_KWH_PER_M3
        self.gas_unit       = (gas_unit or "m3").strip().lower()
        if self.gas_unit not in ("m3", "kwh"):
            self.gas_unit = "m3"

        # Manual tariff override. Anything unrecognised is IGNORED with a warning rather
        # than honoured — a typo must never select a planner branch, and silently falling
        # back to detection is the safe direction.
        override = (tariff_override or "").strip().lower()
        if override in ("", "auto", "none"):
            self.tariff_override = ""
        elif override in TARIFF_OVERRIDE_CHOICES:
            self.tariff_override = override
        else:
            self.tariff_override = ""
            self.logger.warning(
                f"[Octopus] Tariff override '{tariff_override}' is not one of "
                f"{', '.join(TARIFF_OVERRIDE_CHOICES)} - ignoring it and detecting "
                f"the tariff from your account as usual.")

        # HTTP Basic auth header (api_key as username, empty password)
        if api_key:
            credentials        = base64.b64encode(f"{api_key}:".encode()).decode()
            self._auth_header  = {"Authorization": f"Basic {credentials}"}
        else:
            self._auth_header  = {}

        # In-memory cache
        self._rates_cache      = {}     # tariff_key -> {data, cached_at}
        self._tariff_cache     = None   # detected tariff info
        self._tariff_cache_at  = 0.0
        self._kraken_token     = None
        self._kraken_token_at  = 0.0
        self._financials_cache    = None   # Kraken ledger rates + balance
        self._financials_cache_at = 0.0
        self._financials_neg_at   = 0.0    # last failure (negative-cache debounce)
        self._financials_fail_count   = 0     # consecutive failures (reset on success)
        self._financials_stale_warned = False # 2h-stale WARNING fired (reset on success)
        self._saving_sessions_cache    = None   # {"has_joined", "events", "fetched_at"}
        self._saving_sessions_cache_at = 0.0
        self._saving_sessions_neg_at   = 0.0    # last failure (negative-cache debounce)
        self._rates_neg_at        = {}     # cache_key -> last failed fetch (debounce)
        self._tariff_neg_at       = 0.0    # last failed tariff detection (debounce)
        self._last_agile_slots    = []     # last NON-EMPTY Agile slot list (v5.100.0)
        self._agile_stale_warned  = False  # one WARNING per empty-fetch run

        # Rate-limit tracker.  Octopus permits roughly 100 requests/hour per
        # endpoint family.  We're nowhere near that under normal poll cadence
        # (every 30 min), but multiple plugin reloads in quick succession can
        # spike the count.  When the rolling hourly window passes
        # _RATE_LIMIT_WARN we log a WARNING; above _RATE_LIMIT_HARD we short
        # the request and let the caller fall back to cache.
        self._request_log       = []     # list of wall-clock timestamps (time.time)
        self._RATE_LIMIT_WINDOW = 3600   # seconds
        self._RATE_LIMIT_WARN   = 80     # log warning above this
        self._RATE_LIMIT_HARD   = 95     # refuse new requests above this

    def _record_request(self):
        """Note a single API call for the rate-limit tracker.  Returns True if
        the request is permitted, False if we're at the hard cap (caller
        should bail and use cached data)."""
        now = time.time()
        cutoff = now - self._RATE_LIMIT_WINDOW
        # Prune older entries
        self._request_log = [t for t in self._request_log if t >= cutoff]
        count = len(self._request_log)
        if count >= self._RATE_LIMIT_HARD:
            self.logger.warning(
                f"[Octopus] Rate-limit guard: {count} requests in last hour "
                f"(cap {self._RATE_LIMIT_HARD}). Skipping this call - using cache."
            )
            return False
        if count >= self._RATE_LIMIT_WARN and (count - self._RATE_LIMIT_WARN) % 5 == 0:
            self.logger.warning(
                f"[Octopus] Rate-limit approaching: {count} requests in last hour "
                f"(soft cap {self._RATE_LIMIT_WARN}). Consider increasing poll intervals."
            )
        self._request_log.append(now)
        return True

    # ================================================================
    # Public: Tariff Detection
    # ================================================================

    def get_current_tariff(self, force=False, skip_failure_wait=False):
        """Detect the currently active tariff from the account endpoint.

        Returns dict:
            tariff_key:     "tracker" | "go" | "flux" | "igo" | "iflux" | "agile" | "unknown"
            tariff_code:    Full tariff code (e.g. "E-1R-TRACKER-VAR-25-04-01-F")
            product_code:   Product code (e.g. "TRACKER-VAR-25-04-01")
            display_name:   Human-readable name
        """
        if self.tariff_override:
            return self._forced_tariff_info(force=force)

        now = time.time()
        if (not force and self._tariff_cache
                and now - self._tariff_cache_at < RATES_CACHE_TTL):
            return self._tariff_cache

        # Failure debounce: after a recent failed detection serve the last good
        # value (or the UNKNOWN fallback) without re-hitting the network.
        if (not force and not skip_failure_wait
                and now - self._tariff_neg_at < RATES_NEG_CACHE_TTL):
            return self._tariff_cache or {
                "tariff_key":   TARIFF_UNKNOWN,
                "tariff_code":  "",
                "product_code": "",
                "display_name": "Unknown",
                # 5.152.5: no usable tariff and nothing good held. Both detectors
                # return None when Octopus cannot be reached AND when it names a
                # tariff the plugin cannot classify, so this covers both: the
                # manager waits for it and the refresh retries soon.
                "fetch_failed": True,
            }

        tariff_info = self._detect_tariff_from_account()
        if not tariff_info:
            # REST account endpoint failed — try Kraken GraphQL as fallback
            tariff_info = self._detect_tariff_from_kraken()
        if not tariff_info:
            # Detection failed — keep any previous good cache (serve stale) and
            # stamp a short negative-cache window instead of pinning UNKNOWN
            # for the full 30-min TTL (mirrors the v1.2 financials pattern).
            self._tariff_neg_at = now
            return self._tariff_cache or {
                "tariff_key":   TARIFF_UNKNOWN,
                "tariff_code":  "",
                "product_code": "",
                "display_name": "Unknown",
                # 5.152.5: no usable tariff and nothing good held. Both detectors
                # return None when Octopus cannot be reached AND when it names a
                # tariff the plugin cannot classify, so this covers both: the
                # manager waits for it and the refresh retries soon.
                "fetch_failed": True,
            }

        self._tariff_cache    = tariff_info
        self._tariff_cache_at = now
        return tariff_info

    def _forced_tariff_info(self, force=False):
        """Resolve the tariff the user has FORCED in PluginConfig.

        Rehearsal, not billing. The point is that every downstream consumer — the
        import planner, the agile_slots fetch, the monitor device, the dashboard —
        behaves exactly as it would on the forced tariff, so a switch can be proven
        before it happens rather than on the first morning of it. What Octopus
        actually charges is untouched, and the Kraken financials path still reports
        the real agreement.

        The forced tariff's OWN product code is resolved, not the detected one: a
        Tracker product code sitting under an "agile" key would make
        get_active_tariff_schedule() fetch Tracker rates and label them Agile.
        """
        now = time.time()
        if (not force and self._tariff_cache
                and self._tariff_cache.get("overridden")
                and self._tariff_cache.get("tariff_key") == self.tariff_override
                and now - self._tariff_cache_at < RATES_CACHE_TTL):
            return self._tariff_cache

        key = self.tariff_override

        # Detect anyway, purely so the log and the dashboard can say what is really
        # being billed alongside what is being rehearsed.
        detected = (self._detect_tariff_from_account()
                    or self._detect_tariff_from_kraken() or {})

        if detected.get("tariff_key") == key:
            # Forcing the tariff already active — reuse the real codes. Tracker needs
            # this: it is delisted from the public products listing, so the prefix
            # probe below cannot find it.
            product_code = detected.get("product_code", "")
            tariff_code  = detected.get("tariff_code", "")
        else:
            product_code = self._probe_product_by_prefix(
                TARIFF_PRODUCT_PREFIXES.get(key, ())) or ""
            tariff_code  = self._build_tariff_code(product_code) if product_code else ""

        if not product_code or not tariff_code:
            self.logger.warning(
                f"[Octopus] Tariff override is set to '{key}' but no live product could "
                f"be found for it, so there are no rates to plan from. Check the product "
                f"is still listed at {OCTOPUS_API_BASE}/products/ - until then the "
                f"planner falls back to its no-rates branch.")

        info = {
            "tariff_key":            key,
            "tariff_code":           tariff_code or "",
            "product_code":          product_code or "",
            "display_name":          f"{TARIFF_DISPLAY_NAMES.get(key, key.title())} (forced)",
            "overridden":            True,
            "detected_key":          detected.get("tariff_key", TARIFF_UNKNOWN),
            "detected_product_code": detected.get("product_code", ""),
        }
        self._tariff_cache    = info
        self._tariff_cache_at = now
        return info

    # ================================================================
    # Public: Rate Fetching
    # ================================================================

    def get_tracker_rates(self, force=False):
        """Fetch Tracker unit rate for today and tomorrow (if published ~16:00).

        Returns dict:
            today_p:    float rate in pence/kWh (inc. VAT)
            tomorrow_p: float or None if not yet published
        """
        return self._get_tracker_rates(force=force)

    def get_tou_rates(self, tariff_key, force=False):
        """Fetch time-of-use rates for Go, Flux, iGo, or iFlux.

        Returns dict:
            cheap_start:  "HH:MM" (local time)
            cheap_end:    "HH:MM"
            cheap_p:      float pence/kWh
            standard_p:   float pence/kWh
            peak_p:       float or None (Flux has peak 16:00-19:00)
            peak_start:   "HH:MM" or None
            peak_end:     "HH:MM" or None
        """
        if tariff_key not in (TARIFF_GO, TARIFF_FLUX, TARIFF_IGO, TARIFF_IFLUX):
            return {}
        return self._get_tou_rates(tariff_key, force=force)

    def get_all_monitored_rates(self, force=False):
        """Fetch rates for all monitored tariffs (Tracker, Go, Flux, Flexible if active).

        Returns dict keyed by tariff_key with rate sub-dicts.
        Used to populate the tariffMonitor device.
        """
        result = {}

        # Active tariff from cache — no extra API call
        tariff_info = self.get_current_tariff()

        tracker = self._get_tracker_rates(force=force)
        if tracker:
            result[TARIFF_TRACKER] = tracker

        # IGO and IFLUX were missing here until v5.60.0, and that alone broke Intelligent Go
        # even once detection was fixed: _build_tariff_data reads rates[tariff_key] for the
        # ACTIVE tariff's cheap window, so an absent entry left cheap_start/cheap_end None and
        # _plan_tou_import took its "cheap window unavailable, importing now" branch at 10 kW.
        # Go and Flux are always fetched for the monitor display; the other two are fetched
        # when active, since each costs an API round-trip.
        monitored = [TARIFF_GO, TARIFF_FLUX]
        active_key = (tariff_info or {}).get("tariff_key")
        if active_key in (TARIFF_IGO, TARIFF_IFLUX) and active_key not in monitored:
            monitored.append(active_key)
        for tariff_key in monitored:
            tou = self._get_tou_rates(tariff_key, force=force)
            if tou:
                result[tariff_key] = tou

        # Fetch Flexible unit rate only when that is the active tariff
        if tariff_info and tariff_info.get("tariff_key") == TARIFF_FLEXIBLE:
            flexible = self._get_flexible_rate(tariff_info=tariff_info, force=force)
            if flexible.get("today_p") is not None:
                result[TARIFF_FLEXIBLE] = flexible

        # Agile is priced per half-hour, so it needs its SLOTS, not a headline rate:
        # battery_manager._plan_agile_import picks the cheapest slot before dawn.
        #
        # This wiring was missing until v5.59.0. get_agile_rates() existed and
        # _plan_agile_import() existed, but nothing ever put an "agile_slots" key into the
        # rates dict, so `rates.get("agile_slots", [])` in plugin._build_tariff_data was
        # ALWAYS empty and the planner fell straight through to its no-rates branch —
        # "importing now" at 10 kW, at whatever the current price happened to be, which on
        # Agile can be the 38p evening peak. A facade: both halves present, never joined.
        #
        # TODAY AND TOMORROW BOTH MATTER. Dawn is tomorrow morning, and the planner filters
        # `now < dt < dawn_dt`, so today's slots alone can never cover the decision. Octopus
        # publishes tomorrow's Agile rates around 16:00; before then that fetch returns [],
        # which is correct rather than fatal — the planner simply chooses from what exists.
        if tariff_info and tariff_info.get("tariff_key") == TARIFF_AGILE:
            # London's date, not the host's (06-12-2026): Agile days are London
            # days, and on a machine set to another zone the host's "today" can
            # be London's tomorrow, so the slot in force now was never fetched.
            today = london_now().date()
            slots = []
            for day in (today, today + timedelta(days=1)):
                try:
                    slots.extend(self.get_agile_rates(day, force=force))
                except Exception as exc:                       # noqa: BLE001
                    self.logger.warning(
                        f"[Octopus] Agile slot fetch failed for {day}: "
                        f"{type(exc).__name__}: {exc}")
            slots.sort(key=lambda s: s[0])
            if slots:
                self._last_agile_slots   = list(slots)
                self._agile_stale_warned = False
            else:
                # v5.100.0: an empty fetch (probe failed, rate-limit guard, HTTP
                # error, 404) used to REPLACE the slots the planner already held,
                # and the planner then imported 10 kW with no price on it. Keep
                # the last good list instead. Slots carry their own times, so the
                # ones that have ended fall out of the planner's window by
                # themselves — a stale list is self-limiting, an empty one is not.
                _cutoff = datetime.now(timezone.utc) - timedelta(minutes=30)
                kept = [s for s in self._last_agile_slots if s[0] > _cutoff]
                if kept and not self._agile_stale_warned:
                    self.logger.warning(
                        f"[Octopus] Agile rate fetch returned nothing - planning on "
                        f"the {len(kept)} slot(s) still ahead from the last good fetch")
                    self._agile_stale_warned = True
                slots = kept
            result["agile_slots"] = slots

            # The monitor device and dashboards read today_p. On Agile a single "today's
            # rate" is ill-defined, so report the CURRENTLY ACTIVE half-hour slot — the
            # price actually being paid right now. Without this the display falls back to
            # the Tracker rate, i.e. a number from a tariff the house is not on.
            now_utc = datetime.now(timezone.utc)
            current = [r for dt, r in slots if dt <= now_utc]
            if current:
                result[TARIFF_AGILE] = {"today_p": current[-1]}

        return result

    def get_agile_rates(self, target_date=None, force=False):
        """Fetch Agile half-hourly rates for a given date.

        Returns list of (datetime, rate_p) tuples sorted by time, or [].
        """
        if target_date is None:
            target_date = london_now().date()       # an Agile day is a London day

        cache_key = f"agile_{target_date}"
        now = time.time()
        cached = self._rates_cache.get(cache_key)
        if not force and cached and now - cached["cached_at"] < RATES_CACHE_TTL:
            return cached["data"]

        # Find Agile product code for this region
        product_code = self._find_product_code(TARIFF_AGILE)
        if not product_code:
            return []

        tariff_code = self._build_tariff_code(product_code)
        slots = self._fetch_rate_schedule(product_code, tariff_code, target_date,
                                          failed_as_none=True)
        if slots is None:
            # v1.7: a FAILED fetch is not cached, and serves this day's previous
            # slots (expired or not — slots carry their own times) so the next
            # call retries instead of waiting out RATES_CACHE_TTL on an empty list.
            return list(cached["data"]) if cached else []

        result = []
        for slot in slots:
            try:
                dt = datetime.fromisoformat(
                    slot["valid_from"].replace("Z", "+00:00")
                )
                result.append((dt, slot["value_inc_vat"]))
            except (KeyError, ValueError):
                continue

        result.sort(key=lambda x: x[0])
        self._rates_cache[cache_key] = {"data": result, "cached_at": now}
        # Per-date agile_* entries are otherwise never evicted — prune anything
        # older than 2 days so a long-running plugin doesn't accumulate them.
        cutoff = str(target_date - timedelta(days=2))
        for key in [k for k in self._rates_cache
                    if k.startswith("agile_") and k[len("agile_"):] < cutoff]:
            del self._rates_cache[key]
        return result

    # ================================================================
    # Public: Export-MPAN consumption (v5.19+)
    # ================================================================

    def _sum_consumption_for_date(self, url, date_str):
        """Sum all half-hourly readings at `url` for one local (Europe/London) day.

        Shared by the import / export / gas per-day helpers.  Octopus settles
        readings over ~24-48h, so callers should only query dates at least a
        couple of calendar days old.  Returns:
            { "value": float, "slots": int }   on success (value in the meter's
                                                native unit: kWh for elec, m3 for gas)
            { "value": None,  "slots": 0 }      if no data yet (unsettled / missing)
            None                                 on auth/network failure
        """
        try:
            day_start = london_localise(datetime.strptime(date_str, "%Y-%m-%d"))
            if day_start is None:
                self._warn_no_tz()
                return None
            day_end = day_start + timedelta(days=1)
            period_from = day_start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            period_to   = day_end.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        except ValueError:
            return None

        params = {
            "period_from": period_from,
            "period_to":   period_to,
            "page_size":   100,
            "order_by":    "period",
        }
        try:
            intervals = self._paginate(url, params, authenticated=True)
        except Exception as exc:
            self.logger.debug(f"[Octopus] Consumption fetch failed for {date_str} @ {url}: {exc}")
            return None
        if intervals is None:
            return None
        intervals = _readings_inside(intervals, day_start, day_end)
        if not intervals:
            return {"value": None, "slots": 0, "complete": False}

        total = 0.0
        slots = 0
        latest_end = None
        readings = []          # (start, end, value) in UTC, for pricing each half hour
        for interval in intervals:
            try:
                v = float(interval.get("consumption", 0))
                if v < 0:
                    continue
                total += v
                slots += 1
            except (TypeError, ValueError):
                continue
            try:
                a, b = (datetime.fromisoformat(str(interval.get(k, "")).replace("Z", "+00:00"))
                        for k in ("interval_start", "interval_end"))
                if a.tzinfo is not None and b.tzinfo is not None:
                    readings.append((a.astimezone(timezone.utc), b.astimezone(timezone.utc), v))
            except (TypeError, ValueError):
                pass
            try:
                e = datetime.fromisoformat(
                    str(interval.get("interval_end", "")).replace("Z", "+00:00"))
                if latest_end is None or e > latest_end:
                    latest_end = e
            except (TypeError, ValueError):
                pass
        # Full-day coverage: do the readings reach the end of the local day?
        # A half-hourly meter's final slot ends AT day_end and a daily-read
        # meter's single reading spans the whole day — both read complete. A
        # PARTIALLY settled day (only the first slots in so far) ends mid-day;
        # settling one freezes a near-zero figure permanently (the 03-07-2026
        # gas bug: 1 Jul froze at 0.034 kWh off a single 00:00-00:30 slot), so
        # per-day callers gate on this flag.
        try:
            complete = (latest_end is not None
                        and latest_end >= day_end - timedelta(minutes=90))
        except TypeError:   # naive/aware mismatch on the no-tz fallback path
            complete = slots >= 40
        return {"value": round(total, 3), "slots": slots, "complete": complete,
                "readings": readings}

    def get_export_kwh_for_date(self, date_str, export_mpan, export_serial):
        """Sum all half-hourly export readings for one local (Europe/London) day.

        Returns { "kwh": float|None, "slots": int, "complete": bool } or None on failure
        ("complete" present whenever the day sum reports it).
        """
        if not export_mpan or not export_serial:
            return None
        url = (
            f"{OCTOPUS_API_BASE}/electricity-meter-points/{export_mpan}/"
            f"meters/{export_serial}/consumption/"
        )
        r = self._sum_consumption_for_date(url, date_str)
        if r is None:
            return None
        # review 02-10-2026: carry `complete` through — settling gated on a fixed slot
        # count alone, which a 50-slot clocks-back day passes four slots short.
        out = {"kwh": r["value"], "slots": r["slots"]}
        if "complete" in r:
            out["complete"] = r["complete"]
        if r.get("readings"):
            out["readings"] = r["readings"]
        return out

    def get_import_kwh_for_date(self, date_str):
        """Sum grid-import kWh for one local day (settled data only).

        Returns { "kwh": float|None, "slots": int, "complete": bool } or None on failure
        ("complete" present whenever the day sum reports it).
        """
        if not self.mpan or not self.serial:
            return None
        url = (
            f"{OCTOPUS_API_BASE}/electricity-meter-points/{self.mpan}/"
            f"meters/{self.serial}/consumption/"
        )
        r = self._sum_consumption_for_date(url, date_str)
        if r is None:
            return None
        # review 02-10-2026: carry `complete` through — settling gated on a fixed slot
        # count alone, which a 50-slot clocks-back day passes four slots short.
        out = {"kwh": r["value"], "slots": r["slots"]}
        if "complete" in r:
            out["complete"] = r["complete"]
        if r.get("readings"):
            out["readings"] = r["readings"]
        return out

    def get_gas_kwh_for_date(self, date_str):
        """Sum gas consumption for one local day, returning both m3 and kWh.

        The Octopus consumption value is in the meter's NATIVE unit: m3 for metric
        SMETS meters (needs the calorific conversion) or kWh for meters that report
        kWh directly. self.gas_unit selects which — applying the ~11x conversion to a
        kWh-reporting meter would overstate gas cost ~11-fold.
        Returns { "m3": float|None, "kwh": float|None, "slots": int } or None.
        """
        if not self.gas_mprn or not self.gas_serial:
            return None
        url = (
            f"{OCTOPUS_API_BASE}/gas-meter-points/{self.gas_mprn}/"
            f"meters/{self.gas_serial}/consumption/"
        )
        r = self._sum_consumption_for_date(url, date_str)
        if r is None:
            return None
        value = r["value"]
        if value is None:
            return {"m3": None, "kwh": None, "slots": r["slots"], "complete": False}
        if self.gas_unit == "kwh":
            # Meter already reports kWh — no conversion. m3 is back-derived for display.
            kwh = round(value, 3)
            m3  = round(value / self.gas_kwh_per_m3, 3) if self.gas_kwh_per_m3 else None
        else:
            m3  = value
            kwh = round(value * self.gas_kwh_per_m3, 3)
        return {"m3": m3, "kwh": kwh, "slots": r["slots"],
                "complete": r.get("complete", False)}

    # ================================================================
    # Public: Account financials (Kraken ledger — bill-exact)
    # ================================================================

    def _financials_failed(self, now):
        """Stamp the negative-cache window and return the last good value (stale)
        or None if financials were never successfully fetched.  Prevents a Kraken
        outage from making every /api/status poll fire a fresh GraphQL request.

        Individual failures stay DEBUG-quiet; one WARNING fires after
        FINANCIALS_FAIL_WARN_COUNT consecutive failures, and one more when the
        served data first exceeds FINANCIALS_STALE_WARN_AGE — so a prolonged
        Kraken outage is visible at default log level without heartbeat noise.
        The cached value carries fetched_at so consumers can see its age."""
        self._financials_neg_at = now
        self._financials_fail_count += 1
        age = ((now - self._financials_cache_at)
               if self._financials_cache is not None else None)
        if self._financials_fail_count == FINANCIALS_FAIL_WARN_COUNT:
            if age is not None:
                self.logger.warning(
                    f"[Octopus] Kraken financials failing "
                    f"({self._financials_fail_count} consecutive) - serving "
                    f"cached data {age / 3600.0:.1f}h old")
            else:
                self.logger.warning(
                    f"[Octopus] Kraken financials failing "
                    f"({self._financials_fail_count} consecutive) - no cached data")
        elif (age is not None and age > FINANCIALS_STALE_WARN_AGE
                and not self._financials_stale_warned):
            self._financials_stale_warned = True
            self.logger.warning(
                f"[Octopus] Kraken financials stale - serving cached data "
                f"{age / 3600.0:.1f}h old (fetches still failing)")
        return self._financials_cache

    def get_account_financials(self, force=False):
        """Bill-exact standing/unit rates + account balance from the Kraken ledger.

        Uses the account's ACTIVE agreements (active:true), so it always reflects
        the tariff currently in force and survives a tariff change with no config
        change.  Import vs export is distinguished by meter-point MPAN.  All rates
        in pence inc-VAT; balance in GBP (positive = in credit).  Returns:
            {
              "elec":   {"standing_p","unit_p","tariff_code","display_name"} | None,
              "export": {"unit_p","display_name"} | None,
              "gas":    {"standing_p","unit_p","tariff_code","display_name"} | None,
              "balance_gbp": float | None,
            }
        or None on auth/network failure.  Note: for Tracker the elec unit_p is
        TODAY's rate (changes daily) — use the dated rate endpoints for history.
        """
        now = time.time()
        if (not force and self._financials_cache is not None
                and now - self._financials_cache_at < FINANCIALS_CACHE_TTL):
            return self._financials_cache
        # A thread that must not wait on Octopus (a dashboard request) is given
        # what is held, old or absent, and the failure counters are left alone:
        # nothing was tried. A forced refresh is never held back.
        if not force and getattr(_THIS_THREAD, "memory_only", False):
            return self._financials_cache
        # Debounce failures: after a recent failure return the last good value
        # (or None) without re-hitting the network on every /api/status poll.
        if not force and now - self._financials_neg_at < FINANCIALS_NEG_CACHE_TTL:
            return self._financials_cache
        if not self.api_key or not self.account_id:
            return self._financials_failed(now)
        token = self._get_kraken_token()
        if not token:
            return self._financials_failed(now)
        if not self._record_request():      # Kraken counts against the same API
            return self._financials_failed(now)

        query = json.dumps({
            "query": (
                "query ($a: String!) { account(accountNumber: $a) {"
                "  balance"
                "  electricityAgreements(active: true) { meterPoint { mpan } tariff { __typename"
                "    ...on StandardTariff   { tariffCode displayName standingCharge unitRate }"
                "    ...on HalfHourlyTariff { tariffCode displayName standingCharge"
                "        unitRates { validFrom validTo value } } } }"
                "  gasAgreements(active: true) { tariff { __typename"
                "    ...on GasTariffType { tariffCode displayName standingCharge unitRate } } }"
                "}}"
            ),
            "variables": {"a": self.account_id},
        })
        try:
            response = requests.post(
                KRAKEN_GRAPHQL,
                data=query.encode(),
                headers={"Content-Type": "application/json",
                         "Authorization": f"JWT {token}"},
                timeout=REQUEST_TIMEOUT,
            )
            if not response.ok:
                self.logger.debug(f"Kraken financials query failed: HTTP {response.status_code}")
                if response.status_code in (401, 403):
                    # Dead/expired JWT — purge it so the next attempt
                    # re-authenticates instead of resending the same token
                    # for the remainder of its ~55-min cache lifetime.
                    self._kraken_token = None
                return self._financials_failed(now)
            payload = response.json()
        except (requests.RequestException, ValueError) as e:
            self.logger.debug(f"Kraken financials error: {e}")
            return self._financials_failed(now)

        acct = ((payload or {}).get("data") or {}).get("account") or {}
        if not acct:
            errs = (payload or {}).get("errors")
            if errs:
                self.logger.debug(f"Kraken financials GraphQL errors: {errs}")
                # GraphQL errors + empty account is auth-shaped (e.g. an
                # expired JWT, KT-CT-11xx) — purge the cached token so the
                # next attempt re-runs obtainKrakenToken.
                self._kraken_token = None
            return self._financials_failed(now)

        result = {"elec": None, "export": None, "gas": None, "balance_gbp": None}

        bal = acct.get("balance")
        if isinstance(bal, (int, float)):
            result["balance_gbp"] = round(bal / 100.0, 2)

        for agr in acct.get("electricityAgreements", []) or []:
            t    = agr.get("tariff") or {}
            # Tariff types with no matching GraphQL fragment (e.g. DayNightTariff,
            # prepay) resolve to only __typename — skip them rather than letting
            # an all-None dict claim the elec/export slot ahead of a populated
            # agreement (first-agreement-wins below).
            if not any(k != "__typename" for k in t):
                continue
            code = t.get("tariffCode", "") or ""
            mpan = ((agr.get("meterPoint") or {}).get("mpan")) or ""
            # Classify import vs export. Require POSITIVE export evidence (the export
            # MPAN, or an OUTGOING-family product code) — do NOT assume that any meter
            # whose MPAN simply isn't our import meter is an export meter, or a user
            # with a SECOND import supply would have it mis-tagged as export and its
            # tariff mistaken for the export rate.
            if mpan and self.mpan and mpan == self.mpan:
                is_export = False
            elif self.export_mpan and mpan == self.export_mpan:
                is_export = True
            elif "OUTGOING" in code.upper() or "EXPORT" in code.upper():
                # FLUX-EXPORT / INTELLI-FLUX-EXPORT carry no OUTGOING in the code.
                is_export = True
            else:
                is_export = False
            # A HalfHourlyTariff (Flux, Agile, Go...) has no single unitRate, only
            # dated unitRates. Until v5.110.0 the query did not ask for them, so on
            # Flux both unit_p values came back None and the published
            # elec_unit_rate_p / export_rate_p froze at their last Tracker and
            # Outgoing values. unit_p is now the rate in force at fetch time, and
            # the dated list is carried for anyone who needs the bands.
            unit_rates = _half_hourly_unit_rates(t.get("unitRates"))
            unit_p = _safe_float(t.get("unitRate"))
            if unit_p is None and unit_rates:
                unit_p = _rate_in_force(unit_rates, datetime.now(timezone.utc))
            # First active agreement wins (active:true should return one each).
            if is_export:
                if result["export"] is None:
                    result["export"] = {
                        "unit_p":       unit_p,
                        "unit_rates":   unit_rates,
                        "tariff_code":  code,
                        "display_name": t.get("displayName"),
                    }
            elif result["elec"] is None:
                result["elec"] = {
                    "standing_p":   _safe_float(t.get("standingCharge")),
                    "unit_p":       unit_p,
                    "unit_rates":   unit_rates,
                    "tariff_code":  code,
                    "display_name": t.get("displayName"),
                }

        for agr in acct.get("gasAgreements", []) or []:
            if result["gas"] is not None:
                break
            t = agr.get("tariff") or {}
            result["gas"] = {
                "standing_p":   _safe_float(t.get("standingCharge")),
                "unit_p":       _safe_float(t.get("unitRate")),
                "tariff_code":  t.get("tariffCode", "") or "",
                "display_name": t.get("displayName"),
            }

        # Stamp when this data was fetched so consumers can distinguish fresh
        # from stale (the failure path serves this same dict unaltered).
        result["fetched_at"] = now

        self._financials_cache    = result
        self._financials_cache_at = now
        self._financials_fail_count   = 0
        self._financials_stale_warned = False
        return result

    # ================================================================
    # Public: Saving Sessions
    # ================================================================

    def _saving_sessions_failed(self, now):
        """Stamp the negative-cache window and return the last good value (stale)
        or None if never successfully fetched. Same shape as _financials_failed —
        this is a non-urgent poll, so failures stay DEBUG-quiet rather than
        warning (unlike financials, nothing downstream depends on freshness)."""
        self._saving_sessions_neg_at = now
        return self._saving_sessions_cache

    def get_saving_sessions(self, force=False):
        """Octopus Saving Sessions events for this account (past + any announced future ones).

        Uses KRAKEN_GRAPHQL_BACKEND — this query 404s on the main graphql host. The JWT
        from _get_kraken_token() (obtained against the main host) works unchanged here.

        Returns:
            {
              "has_joined": bool,   # hasJoinedCampaign — the account-level Saving
                                     # Sessions membership flag, not per-event
              "token_balance": int|None,  # Weekend Happy Hour tokens, reported
                                     # verbatim. None = not reported, NOT zero.
              "events": [
                  {"id": str, "code": str,
                   "start_at": datetime (aware, UTC), "end_at": datetime (aware, UTC),
                   "reward_per_kwh_points": int,
                   "capacity": str|None,  # capacityStatus, e.g. "AVAILABLE"
                   "joined": bool,    # per-EVENT opt-in; NOT implied by has_joined
                   "direction": str},  # TURN_DOWN | TURN_UP | WEEKEND_HAPPY_HOUR | UNKNOWN
                  ...
              ],  # sorted by start_at ascending
              "fetched_at": float,
            }
        or None on failure (no account configured / auth / network — never successfully
        fetched). Serves the last good value (stale) through a network blip once one
        successful fetch has happened, same pattern as get_account_financials.
        """
        now = time.time()
        if (not force and self._saving_sessions_cache is not None
                and now - self._saving_sessions_cache_at < SAVING_SESSIONS_CACHE_TTL):
            return self._saving_sessions_cache
        if not force and now - self._saving_sessions_neg_at < SAVING_SESSIONS_NEG_CACHE_TTL:
            return self._saving_sessions_cache
        if not self.api_key or not self.account_id:
            return self._saving_sessions_failed(now)
        token = self._get_kraken_token()
        if not token:
            return self._saving_sessions_failed(now)
        if not self._record_request():      # Kraken counts against the same API
            return self._saving_sessions_failed(now)

        query = json.dumps({
            "query": (
                "query ($a: String!) { savingSessions {"
                "  account(accountNumber: $a) { hasJoinedCampaign tokenBalance"
                "    joinedEvents { eventId startAt endAt eventType eventStatus resultsStatus"
                "      rewardGivenInOctoPoints rewardGivenInPence energyDeltaKwh"
                "      baselineConsumptionDeltaKwh consumptionDeltaKwh energyUsedInKwh"
                "      co2SavedInGrams resultsSetAt } }"
                "  events { id code startAt endAt eventType capacityStatus"
                "           rewardPerKwhInOctoPoints targetRegion { regionId } }"
                "}}"
            ),
            "variables": {"a": self.account_id},
        })
        try:
            response = requests.post(
                KRAKEN_GRAPHQL_BACKEND,
                data=query.encode(),
                headers={"Content-Type": "application/json",
                         # RAW token, NOT the "JWT <token>" form every other call in this
                         # module uses — the two hosts take DIFFERENT auth conventions, and
                         # getting it wrong here fails in the worst possible way. MEASURED
                         # 03-Sep-2026 against the live API: raw and "Bearer <token>" both
                         # resolve the account block; "JWT <token>" returns
                         #   errors[].extensions.errorCode = OE-0102 ("'Authorization'
                         #   header is invalid") on path ["savingSessions","account"]
                         # while STILL returning HTTP 200 with the full events list,
                         # because `events` is public and only `account` needs auth. So a
                         # wrong header looks like a healthy reply from an account that has
                         # simply never joined. The main host is the mirror image: it 400s
                         # a raw token and wants the JWT prefix. Do not "make these
                         # consistent".
                         "Authorization": token},
                timeout=REQUEST_TIMEOUT,
            )
            if not response.ok:
                self.logger.debug(f"Saving Sessions query failed: HTTP {response.status_code}")
                if response.status_code in (401, 403):
                    # Dead/expired JWT — purge it so the next attempt re-authenticates
                    # instead of resending the same token for the rest of its ~55-min life.
                    self._kraken_token = None
                return self._saving_sessions_failed(now)
            payload = response.json()
        except (requests.RequestException, ValueError) as e:
            self.logger.debug(f"Saving Sessions error: {e}")
            return self._saving_sessions_failed(now)

        ss = ((payload or {}).get("data") or {}).get("savingSessions") or {}
        errs = (payload or {}).get("errors") or []
        if not ss:
            if errs:
                self.logger.debug(f"Saving Sessions GraphQL errors: {errs}")
                # GraphQL errors + empty payload is auth-shaped — purge the cached
                # token so the next attempt re-runs obtainKrakenToken.
                self._kraken_token = None
            return self._saving_sessions_failed(now)

        # A PARTIAL failure is the dangerous shape here, and it is the one that shipped in
        # v5.80.0: `events` is public so it resolves, while `account` errors to null. Read
        # naively that is "a healthy reply from someone who never joined" — which makes the
        # whole feature go permanently silent with nothing logged. An account block that is
        # absent BECAUSE OF AN ERROR is UNKNOWN, never a membership answer.
        acct_errored = any("account" in (e.get("path") or []) for e in errs)
        if acct_errored or ss.get("account") is None:
            if acct_errored:
                codes = sorted({(e.get("extensions") or {}).get("errorCode", "?") for e in errs})
                self.logger.warning(
                    f"[Octopus] Saving Sessions: the account block came back as an error "
                    f"({', '.join(codes)}) - cannot tell whether this account has joined the "
                    f"campaign, so no session alerts will fire until this clears.")
                self._kraken_token = None   # auth-shaped; force a fresh token next attempt
            else:
                self.logger.warning(
                    "[Octopus] Saving Sessions: no account block returned - cannot tell "
                    "whether this account has joined the campaign.")
            return self._saving_sessions_failed(now)

        acct       = ss["account"]
        has_joined = bool(acct.get("hasJoinedCampaign"))
        # Weekend Happy Hour tokens. Reported VERBATIM and never derived: the
        # accrual rule cannot be reconstructed from the account history — measured
        # 03-Sep-2026, 24 successful turn-downs and one booking leave a balance of
        # 1, which fits no simple "N per success, M per booking" arithmetic, and the
        # scheme itself only began on 16-Aug-2026. So this is the API's own number
        # or nothing; None means "not reported", which is NOT the same as zero.
        raw_tokens = acct.get("tokenBalance")
        try:
            token_balance = int(raw_tokens) if raw_tokens is not None else None
        except (TypeError, ValueError):
            token_balance = None
        # Per-EVENT opt-in, and it is NOT implied by campaign membership. Measured
        # 03-Sep-2026: this account reads hasJoinedCampaign=True with 36 joined events
        # ending 16-Aug-2026, while ALL 17 events since — the new season — are
        # un-joined. An un-joined session pays NOTHING, so anything that spends
        # battery for a session must gate on THIS set, never on has_joined.
        joined_ids = {str(e.get("eventId")) for e in (acct.get("joinedEvents") or [])
                      if e.get("eventId") is not None}

        events = []
        for e in ss.get("events") or []:
            try:
                start_at = datetime.fromisoformat(str(e["startAt"]).replace("Z", "+00:00"))
                end_at   = datetime.fromisoformat(str(e["endAt"]).replace("Z", "+00:00"))
            except (KeyError, ValueError, TypeError):
                continue   # malformed event — skip it rather than fail the whole fetch
            events.append({
                "id":                    e.get("id"),
                "code":                  e.get("code"),
                "start_at":              start_at,
                "end_at":                end_at,
                "reward_per_kwh_points": _points(e.get("rewardPerKwhInOctoPoints")),
                "joined":                str(e.get("id")) in joined_ids,
                # WHICH WAY the session runs. Only TURN_DOWN is earned by exporting;
                # TURN_UP wants MORE consumption and WEEKEND_HAPPY_HOUR is free power
                # you want to USE. Both arrive in this same feed — 12 of the 62 events
                # on this account are happy hours — so anything that spends battery
                # MUST gate on this. An absent/unknown value is never TURN_DOWN.
                "direction":             (e.get("eventType") or "") or "UNKNOWN",
                # Whether the slot can still be booked at all. Octopus offers four
                # Happy Hour slots per Sunday and they fill; telling someone to book
                # a full one is worse than saying nothing. Absent -> None, meaning
                # unknown rather than available.
                "capacity":              e.get("capacityStatus") or None,
                # The regions a session is OPEN to, as Octopus region numbers. An
                # empty list means every region (Weekend Happy Hours arrive that
                # way). None means the field was not in the reply, which is
                # UNKNOWN and never read as "not for us".
                "target_regions":        _region_ids(e.get("targetRegion")),
            })
        events.sort(key=lambda ev: ev["start_at"])

        result = {"has_joined": has_joined, "events": events, "fetched_at": now,
                  "token_balance": token_balance,
                  "history": _joined_history(acct.get("joinedEvents") or []),
                  "points_balance": self._points_balance(token)}
        self._saving_sessions_cache    = result
        self._saving_sessions_cache_at = now
        self._saving_sessions_neg_at   = 0.0
        return result

    def _points_balance(self, token):
        """OctoPoints balance, or None. Backend host, RAW token (see
        get_saving_sessions). Measured 26-Sep-2026: 3,524. Never raises."""
        if not self._record_request():
            return None
        try:
            response = requests.post(
                KRAKEN_GRAPHQL_BACKEND,
                data=json.dumps({"query": "query ($a: String!) { loyaltyPointsBalance"
                                          "(accountNumber: $a) { balance } }",
                                 "variables": {"a": self.account_id}}).encode(),
                headers={"Content-Type": "application/json", "Authorization": token},
                timeout=REQUEST_TIMEOUT)
            if not response.ok:
                return None
            bal = (((response.json() or {}).get("data") or {})
                   .get("loyaltyPointsBalance") or {}).get("balance")
            return int(bal) if bal is not None and not isinstance(bal, bool) else None
        except (requests.RequestException, ValueError, TypeError) as e:
            self.logger.debug(f"OctoPoints balance error: {e}")
            return None

    def get_account_credits(self, first=40):
        """Recent CREDIT transactions on the account, newest first, or None on failure.

        [{"id", "posted": "YYYY-MM-DD", "amount_p": int, "title", "reason", "note",
          "reversed": bool}]. Main host, JWT auth (the mirror image of the backend).
        Used to find Octopus's payment for the electricity used in a booked free
        hour (v5.116.0). Charges, payments and refunds are left out: a refund is money
        sent to the bank, not a credit against the bill.
        """
        if not self.api_key or not self.account_id:
            return None
        token = self._get_kraken_token()
        if not token or not self._record_request():
            return None
        query = json.dumps({
            "query": ("query ($a: String!, $n: Int!) { account(accountNumber: $a) {"
                      "  transactions(first: $n) { edges { node { __typename id postedDate"
                      "    amount title note reasonCode isReversed } } } } }"),
            "variables": {"a": self.account_id, "n": int(first)},
        })
        try:
            response = requests.post(
                KRAKEN_GRAPHQL, data=query.encode(),
                headers={"Content-Type": "application/json",
                         "Authorization": f"JWT {token}"},
                timeout=REQUEST_TIMEOUT)
            if not response.ok:
                if response.status_code in (401, 403):
                    self._kraken_token = None
                return None
            payload = response.json()
        except (requests.RequestException, ValueError) as e:
            self.logger.debug(f"Account credits error: {e}")
            return None
        if (payload or {}).get("errors"):
            self.logger.debug(f"Account credits GraphQL errors: {payload['errors']}")
            self._kraken_token = None
            return None
        edges = ((((payload or {}).get("data") or {}).get("account") or {})
                 .get("transactions") or {}).get("edges")
        if edges is None:
            return None
        out = []
        for edge in edges:
            n = (edge or {}).get("node") or {}
            if n.get("__typename") != "Credit":
                continue
            try:
                amount = int(n.get("amount"))
            except (TypeError, ValueError):
                continue
            out.append({"id": str(n.get("id")), "posted": str(n.get("postedDate") or ""),
                        "amount_p": amount, "title": n.get("title") or "",
                        "reason": n.get("reasonCode") or "", "note": n.get("note") or "",
                        "reversed": bool(n.get("isReversed"))})
        return out

    def get_statements(self, first=6):
        """The account's newest CLOSED statements as Octopus sends them, or None on failure.

        For /api/bills (bills.py reads them). They hold ids, so a caller keeps only
        what bills.read_statement takes out. [] means Octopus answered and has closed
        none. None means it could not be read, or that a statement came with only part
        of its lines, which would read as a smaller bill.

        For show only, so it gives way to everything that is not: it does not ask when
        the hour's requests are near the soft limit (NOT_ASKED), and a refusal leaves the
        shared sign-in alone. What went wrong is said at debug, by its code and never by
        Octopus's own words, which can name the account.

        The asking is done on a thread of its own, which is left behind when
        STATEMENT_DEADLINE is up. It then ends itself at the next piece that arrives.
        """
        if not self.api_key or not self.account_id:
            return None
        answer, late = [], threading.Event()

        def ask():
            try:
                answer.append(self._read_statements(first, late))
            except Exception as e:                      # noqa: BLE001
                self.logger.debug(f"Statements error: {type(e).__name__}")
                answer.append(None)

        asker = threading.Thread(target=ask, name="SigenStatements", daemon=True)
        asker.start()
        asker.join(STATEMENT_DEADLINE)
        if not answer:
            late.set()
            self.logger.debug(f"Statements: no whole reply in {STATEMENT_DEADLINE} seconds")
            return None
        return answer[0]

    def _read_statements(self, first, late):
        """The asking itself, for get_statements only. `late` is set once nobody waits."""
        cutoff = time.time() - self._RATE_LIMIT_WINDOW
        if sum(1 for t in self._request_log if t >= cutoff) >= self._RATE_LIMIT_WARN - 2:
            self.logger.debug("Statements not asked for: too many requests this hour")
            return NOT_ASKED
        token = self._get_kraken_token()
        if not token or late.is_set() or not self._record_request():
            return None
        query = json.dumps({"query": STATEMENT_QUERY,
                            "variables": {"a": self.account_id, "n": int(first)}})
        try:
            response = requests.post(
                KRAKEN_GRAPHQL, data=query.encode(),
                headers={"Content-Type": "application/json",
                         "Authorization": f"JWT {token}"},
                timeout=REQUEST_TIMEOUT, stream=True)
            try:
                if not response.ok:
                    self.logger.debug(f"Statements: HTTP {response.status_code}")
                    return None
                body = b""
                for piece in response.iter_content(1024):
                    if late.is_set():
                        return None
                    body += piece
            finally:
                response.close()
            payload = json.loads(body)
        except (requests.RequestException, ValueError) as e:
            self.logger.debug(f"Statements error: {type(e).__name__}")
            return None
        payload = payload if isinstance(payload, dict) else {}
        if payload.get("errors"):
            # A partial answer would read as a bill with no lines, so any error is a failure.
            code = ""
            try:
                code = str(payload["errors"][0]["extensions"]["errorCode"])
            except (KeyError, IndexError, TypeError):
                pass
            self.logger.debug(f"Statements refused: {code or 'no code given'}")
            return None
        edges = (((payload.get("data") or {}).get("account") or {})
                 .get("bills") or {}).get("edges")
        if edges is None:
            return None
        out = []
        for edge in edges:
            node = (edge or {}).get("node") or {}
            if node.get("__typename") != "StatementType" or node.get("status") != "CLOSED":
                continue
            lines = node.get("transactions") or {}
            if lines.get("edges") is None or (lines.get("pageInfo") or {}).get("hasNextPage"):
                self.logger.debug("Statements: one came without all its lines")
                return None
            out.append(node)
        return out

    def get_import_rate_at(self, when_utc):
        """The import price Octopus published for a moment, pence inc VAT as it stood
        then, or None. For an hour already past: the plugin's own band list only holds
        today and tomorrow."""
        if when_utc is None:
            return None
        # Review 06-12-2026 (finding 60). The price is the one on the agreement in
        # force AT THAT MOMENT, not on today's. Under a tariff override the
        # "current tariff" is a rehearsal, not what was billed, so there is no
        # answer. Otherwise the account's own list of agreements for this house's
        # import meter says which tariff covered the moment; if the account
        # cannot be read, or no single agreement covers it, the price is not
        # known, and the caller asks again later.
        tariff = self.get_current_tariff() or {}
        if tariff.get("overridden"):
            return None
        tariff_code = self._import_tariff_code_at(when_utc)
        if not tariff_code:
            return None
        product_code = self._product_from_tariff_code(tariff_code)
        if not product_code:
            return None
        tz = london_tz()
        if tz is None:
            self._warn_no_tz()
            return None
        day = when_utc.astimezone(tz).date()
        for slot in self._fetch_rate_schedule(product_code, tariff_code, day) or []:
            try:
                start = datetime.fromisoformat(str(slot["valid_from"]).replace("Z", "+00:00"))
                raw_end = slot.get("valid_to")
                end = (datetime.fromisoformat(str(raw_end).replace("Z", "+00:00"))
                       if raw_end else None)
                if start <= when_utc and (end is None or when_utc < end):
                    return float(slot["value_inc_vat"])
            except (KeyError, TypeError, ValueError):
                continue
        return None

    def _import_tariff_code_at(self, when_utc):
        """The tariff code of this house's import agreement in force at a moment.

        None when the account cannot be read, when the import meter cannot be
        told from the others, or when no single dated agreement covers the
        moment. Never the current agreement as a stand-in for an older one.
        """
        history = (self.get_account_agreements() or {}).get("import_agreements")
        if not history:
            return None
        covering = []
        for ag in history:
            if not isinstance(ag, dict):
                continue
            try:
                start = datetime.fromisoformat(str(ag["valid_from"]).replace("Z", "+00:00"))
                if start.tzinfo is None or start > when_utc:
                    continue
                end = ag.get("valid_to")
                if end:
                    end = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
                    if end.tzinfo is None or end <= when_utc:
                        continue
            except (KeyError, ValueError, TypeError):
                continue
            if ag.get("tariff_code"):
                covering.append(str(ag["tariff_code"]))
        return covering[0] if len(set(covering)) == 1 else None

    def get_import_prices_for_day(self, date_str):
        """The import prices of the agreement in force on one London day, in order.

        [(start_utc, end_utc, pence inc VAT), ...] covering the WHOLE day with no
        hole, or None when that is not known. The whole-day partner of
        get_import_rate_at, built from the same two parts (the account's dated
        agreements, then the prices Octopus published for that tariff and day),
        so that a day can be priced with one request and not one for each half
        hour (audit of batch E, 06-12-2026).

        None, never a guess, when: a tariff override is on (the "current tariff"
        is then a rehearsal, not what was billed); the account cannot be read;
        the day does not sit inside ONE agreement from its first second to its
        last; the prices could not be fetched; or what was published leaves any
        part of the day uncovered. An open-ended price (a flat tariff's single
        row) is taken to run to the end of the day.
        """
        tariff = self.get_current_tariff() or {}
        if tariff.get("overridden"):
            return None
        try:
            start_local = london_localise(datetime.strptime(str(date_str), "%Y-%m-%d"))
            if start_local is None:
                self._warn_no_tz()
                return None
            nxt = (start_local.replace(tzinfo=None) + timedelta(days=1)).date()
            end_local = london_localise(datetime(nxt.year, nxt.month, nxt.day))
            if end_local is None:
                return None
        except (TypeError, ValueError):
            return None
        day_start = start_local.astimezone(timezone.utc)
        day_end   = end_local.astimezone(timezone.utc)
        first = self._import_tariff_code_at(day_start)
        last  = self._import_tariff_code_at(day_end - timedelta(seconds=1))
        if not first or first != last:
            return None
        product_code = self._product_from_tariff_code(first)
        if not product_code:
            return None
        slots = self._fetch_rate_schedule(product_code, first, start_local.date(),
                                          failed_as_none=True)
        if not slots:
            return None
        spans = []
        for slot in slots:
            try:
                a = datetime.fromisoformat(str(slot["valid_from"]).replace("Z", "+00:00"))
                raw_end = slot.get("valid_to")
                b = (datetime.fromisoformat(str(raw_end).replace("Z", "+00:00"))
                     if raw_end else day_end)
                price = float(slot["value_inc_vat"])
            except (AttributeError, KeyError, TypeError, ValueError):
                return None                    # a row that cannot be read is a hole
            if a.tzinfo is None or b.tzinfo is None or not math.isfinite(price):
                return None
            a, b = max(a, day_start), min(b, day_end)
            if b > a:
                spans.append((a.astimezone(timezone.utc), b.astimezone(timezone.utc), price))
        spans.sort(key=lambda span: span[0])
        reached = day_start
        for a, b, _price in spans:
            if abs((a - reached).total_seconds()) > 1.0:
                return None                    # a hole, or two prices for one moment
            reached = b
        if abs((day_end - reached).total_seconds()) > 1.0:
            return None
        return spans

    def get_import_halfhours_for_date(self, date_str):
        """Octopus's own half-hourly import readings for one London day, in order.

        [(start_utc, end_utc, kWh), ...], or None until EVERY half hour of the
        day is there, and on any failure. These are what the bill is worked out
        from, so they can weigh a day's imports by price band when the plugin's
        own half-hour record cannot. Never a part day: weighing the half hours
        that have arrived would price the day by the hours Octopus settled first.
        """
        if not self.mpan or not self.serial:
            return None
        try:
            start_local = london_localise(datetime.strptime(str(date_str), "%Y-%m-%d"))
            if start_local is None:
                self._warn_no_tz()
                return None
            nxt = (start_local.replace(tzinfo=None) + timedelta(days=1)).date()
            end_local = london_localise(datetime(nxt.year, nxt.month, nxt.day))
            if end_local is None:
                return None
        except (TypeError, ValueError):
            return None
        day_start = start_local.astimezone(timezone.utc)
        day_end   = end_local.astimezone(timezone.utc)
        url = (f"{OCTOPUS_API_BASE}/electricity-meter-points/{self.mpan}/"
               f"meters/{self.serial}/consumption/")
        params = {
            "period_from": day_start.isoformat().replace("+00:00", "Z"),
            "period_to":   day_end.isoformat().replace("+00:00", "Z"),
            "page_size":   100, "order_by": "period",
        }
        try:
            intervals = self._paginate(url, params, authenticated=True)
        except Exception as exc:                      # noqa: BLE001
            self.logger.debug(f"[Octopus] Half-hour import fetch failed for {date_str}: {exc}")
            return None
        want = int(round((day_end - day_start).total_seconds() / 1800.0))
        out  = {}
        for interval in _readings_inside(intervals, day_start, day_end):
            try:
                a   = datetime.fromisoformat(
                    str(interval.get("interval_start")).replace("Z", "+00:00"))
                b   = datetime.fromisoformat(
                    str(interval.get("interval_end")).replace("Z", "+00:00"))
                kwh = float(interval.get("consumption"))
            except (AttributeError, TypeError, ValueError):
                return None
            if b.tzinfo is None or b <= a or not math.isfinite(kwh) or kwh < 0:
                return None
            out[a.astimezone(timezone.utc)] = (a.astimezone(timezone.utc),
                                               b.astimezone(timezone.utc), kwh)
        if len(out) < want:
            return None
        return [out[key] for key in sorted(out)]

    def get_import_kwh_between(self, start_utc, end_utc):
        """Metered grid import between two instants, from Octopus's own half-hourly
        readings — what they bill on. None until every half hour has settled, and on
        any failure. Never a partial figure: a half-read hour is not a smaller hour."""
        if not self.mpan or not self.serial or start_utc is None or end_utc is None:
            return None
        url = (f"{OCTOPUS_API_BASE}/electricity-meter-points/{self.mpan}/"
               f"meters/{self.serial}/consumption/")
        params = {
            "period_from": start_utc.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "period_to":   end_utc.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "page_size":   100, "order_by": "period",
        }
        try:
            intervals = self._paginate(url, params, authenticated=True)
        except Exception as exc:                      # noqa: BLE001
            self.logger.debug(f"[Octopus] Import fetch failed {start_utc}-{end_utc}: {exc}")
            return None
        intervals = _readings_inside(intervals, start_utc, end_utc)
        if not intervals:
            return None
        want = int(round((end_utc - start_utc).total_seconds() / 1800.0))
        total, slots = 0.0, 0
        for interval in intervals:
            try:
                v = float(interval.get("consumption"))
            except (TypeError, ValueError):
                continue
            if v >= 0:
                total += v
                slots += 1
        return round(total, 3) if slots >= want else None

    @property
    def saving_session_region_id(self):
        """This account's Octopus region number, or None if the region is unknown."""
        return GSP_REGION_IDS.get(str(self.region or "").strip().upper()[:1])

    def join_saving_session_event(self, event_code):
        """Opt this account in to ONE Saving Sessions event. Returns a result dict.

        Being JOINED is the difference between earning and not earning: campaign
        membership does NOT enrol you in each event (measured 03-Sep-2026 — this
        account read hasJoinedCampaign=True while every session since 16-Aug was
        un-joined, and they were all missed in silence).

        Returns:
            {"ok": bool,          # the account IS now joined to this event
             "already": bool,     # it was joined before this call (a no-op)
             "permanent": bool,   # refused for a reason retrying cannot fix
             "reason": str}       # human-readable, safe to log or push

        `ok` is only ever True when the mutation's OWN reply lists the event code
        among the account's joined events, or when Octopus says it was already
        signed up. The API vouches for itself and nothing here infers success
        from the absence of an error.

        THERE IS NO WAY BACK. Introspected 10-Sep-2026: the schema has
        joinSavingSessionsEvent and no leave/withdraw/unjoin counterpart, so a
        join is one-way. That is tolerable only because failing a session costs
        nothing (this account has 11 fails against 24 successes and no penalty) —
        do not extend this pattern to anything that can.
        """
        blank = {"ok": False, "already": False, "permanent": False, "reason": ""}
        if not event_code:
            return dict(blank, permanent=True, reason="no event code given")
        if not self.api_key or not self.account_id:
            return dict(blank, reason="no Octopus account configured")
        token = self._get_kraken_token()
        if not token:
            return dict(blank, reason="could not obtain a Kraken token")
        if not self._record_request():
            return dict(blank, reason="Octopus API rate limit reached")

        mutation = json.dumps({
            "query": ("mutation ($a: String!, $c: String!) {"
                      "  joinSavingSessionsEvent(input: {accountNumber: $a, eventCode: $c}) {"
                      "    joinedEventCodes"
                      "  }"
                      "}"),
            "variables": {"a": self.account_id, "c": event_code},
        })
        try:
            response = requests.post(
                KRAKEN_GRAPHQL_BACKEND,
                data=mutation.encode(),
                headers={"Content-Type": "application/json",
                         # RAW token, exactly as get_saving_sessions above — the
                         # backend host and the main host take DIFFERENT auth
                         # conventions. MEASURED 10-Sep-2026 against the live API
                         # with all three forms: raw and "Bearer <token>" both
                         # authenticate; "JWT <token>" returns errorCode OE-0102.
                         # And EVERY one of the three answered HTTP 200, so
                         # response.ok cannot tell them apart — this is the same
                         # failure shape that shipped v5.80.0 silently dead.
                         "Authorization": token},
                timeout=REQUEST_TIMEOUT,
            )
        except (requests.RequestException, ValueError) as e:
            return dict(blank, reason=f"network error: {e}")

        if not response.ok:
            if response.status_code in (401, 403):
                self._kraken_token = None
            return dict(blank, reason=f"HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as e:
            return dict(blank, reason=f"malformed reply: {e}")

        errs = (payload or {}).get("errors") or []
        for err in errs:
            ext    = err.get("extensions") or {}
            code   = ext.get("errorCode") or "?"
            # `reason` is where Octopus says WHICH ineligibility this is, and the
            # distinction decides whether retrying is sane.
            detail = (ext.get("reason") or err.get("message") or "").strip()
            if code == "OE-0102":
                # Invalid Authorization header — purge so the next attempt
                # re-authenticates rather than resending a dead token.
                self._kraken_token = None
                return dict(blank, reason=f"auth rejected ({code}): {detail}")
            if code == "OE-1308":
                # Overloaded: "already signed up" is a SUCCESS wearing an error's
                # clothes, while a full or ineligible event is a permanent no.
                # Measured 10-Sep-2026 on an already-joined event: OE-1308,
                # reason "Account is already signed up to this event and cannot
                # join again." Treating the whole code as failure would make a
                # correct state look broken and retry hourly for ever.
                if "already" in detail.lower():
                    return {"ok": True, "already": True, "permanent": False,
                            "reason": "already opted in"}
                return dict(blank, permanent=True,
                            reason=f"Octopus refused ({code}): {detail}")
            return dict(blank, reason=f"{code}: {detail}")

        data = ((payload or {}).get("data") or {}).get("joinSavingSessionsEvent")
        if not data:
            # HTTP 200, no errors, no data. Never seen, and never assumed to mean
            # success — an unknown answer is not a licence to guess.
            return dict(blank, reason="no data returned")

        joined_codes = data.get("joinedEventCodes") or []
        if event_code not in joined_codes:
            return dict(blank,
                        reason="the reply did not list this event as joined")

        # The account state changed, so the cached read is now wrong. Drop it
        # rather than letting a 30-minute TTL keep reporting the old answer.
        self._saving_sessions_cache_at = 0.0
        return {"ok": True, "already": False, "permanent": False,
                "reason": "opted in"}

    def book_happy_hour_event(self, event_code, event_id=None):
        """Book ONE Weekend Happy Hour slot, spending tokens. Returns a result dict.

        v5.112.0. Same shape as join_saving_session_event:
            {"ok": bool, "already": bool, "permanent": bool, "reason": str}

        `ok` is True only when the mutation's own reply carries the booked event
        — and, when `event_id` is given, the SAME event. Nothing here reads
        success into the absence of an error: the backend answers HTTP 200 to
        everything, refusals included (measured 22-Sep-2026 with a code that
        cannot exist: HTTP 200, `bookSavingSessionsWeekendHappyHourEvent: null`,
        errorCode OE-1305 "The Saving Sessions event could not be found").

        UNLIKE A SESSION JOIN, A BOOKING CAN BE UNDONE: the schema carries
        cancelSavingSessionsWeekendHappyHourBooking. Whether a cancel hands the
        tokens back is NOT documented and has not been measured, so nothing in
        the plugin cancels — a booking is made only when it is meant.

        A refusal Octopus gives in a code or words known to be one (a full slot,
        a finished event, too few tokens) is `permanent` for THIS slot. The caller
        picks another slot rather than asking again every hour. Network, HTTP and
        auth failures are transient, and so is an error that is not recognised,
        until it has come back BOOKING_UNKNOWN_REFUSAL_TRIES times running.

        Batches H and I and the audit of batch I (06-12-2026): only an answer
        Octopus wrote counts towards those tries. No answer at all (a timeout, a
        dropped connection, HTTP 5xx, a body that is not JSON) is a fault on the
        way: tried again at the next pass, never counted, however often it
        comes. So is a coded error whose words report a fault and say nothing of
        a refusal. An answer is a refusal on sight when its code is a known
        refusal code, or when its words are a refusal's or a limit's and report
        no fault. Words that are a refusal's AND report a fault ("Connection
        closed.", "fully booked, please try again") are believed neither way:
        they are counted, so the slot is given up on the third such answer and
        not on the first. Any other answer is unknown and counted. See
        _BOOKING_FAULT_RE. NOT VERIFIED: the code and wording Octopus really
        sends for each kind of refusal. Only OE-1305 has been measured (above);
        the rest of the table is from the schema and the wording, so an unknown
        refusal still takes three tries to be believed.
        """
        blank = {"ok": False, "already": False, "permanent": False, "reason": ""}
        if not event_code:
            return dict(blank, permanent=True, reason="no event code given")
        if not self.api_key or not self.account_id:
            return dict(blank, reason="no Octopus account configured")
        token = self._get_kraken_token()
        if not token:
            return dict(blank, reason="could not obtain a Kraken token")
        if not self._record_request():
            return dict(blank, reason="Octopus API rate limit reached")

        mutation = json.dumps({
            "query": ("mutation ($a: String!, $c: String!) {"
                      "  bookSavingSessionsWeekendHappyHourEvent("
                      "      input: {accountNumber: $a, eventCode: $c}) {"
                      "    bookedEvent { eventId eventType }"
                      "  }"
                      "}"),
            "variables": {"a": self.account_id, "c": event_code},
        })
        try:
            response = requests.post(
                KRAKEN_GRAPHQL_BACKEND,
                data=mutation.encode(),
                # RAW token on the backend host — see join_saving_session_event.
                headers={"Content-Type": "application/json", "Authorization": token},
                timeout=REQUEST_TIMEOUT,
            )
        except (requests.RequestException, ValueError) as e:
            return dict(blank, reason=f"network error: {e}")

        if not response.ok:
            if response.status_code in (401, 403):
                self._kraken_token = None
            return dict(blank, reason=f"HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as e:
            return dict(blank, reason=f"malformed reply: {e}")

        errs = (payload or {}).get("errors") if isinstance(payload, dict) else None
        if errs and not isinstance(errs, list):
            errs = [errs]
        for err in errs or []:
            code, detail = _booking_error_code_and_words(err)
            if code == "OE-0102" or str(code).startswith("KT-CT-11"):
                # OE-0102 is this host's "invalid Authorization header"; KT-CT-11xx
                # is Kraken's family for an expired or bad token. Either way the
                # token is dropped and the booking is tried again.
                self._kraken_token = None
                return dict(blank, reason=f"auth rejected ({code}): {detail}")
            # Octopus answered. What it wrote is read in this order (audits of
            # batches E, H and I, 06-12-2026; the kinds of answer are set out at
            # _BOOKING_FAULT_RE). Reaching here at all means there WAS an
            # answer: a timeout, a dropped connection, an HTTP error and a body
            # that is not JSON have all returned above, never counted.
            says_no    = bool(_BOOKING_LIMIT_RE.search(detail)
                              or _BOOKING_REFUSAL_RE.search(detail))
            says_fault = bool(_BOOKING_FAULT_RE.search(detail))
            known_no   = code in _BOOKING_REFUSAL_CODES
            named      = f"({code})" if code else "(with no error code)"
            if code is not None and not known_no and not says_no and says_fault:
                # A coded error that only reports a fault of Octopus's own. It is
                # tried again within the hour for as long as the slot is wanted
                # and does not count towards the answers that give a slot up.
                return dict(blank, reason=(f"Octopus reported a fault, not a refusal "
                                           f"({code}): {detail}"))
            if (code is not None and _ALREADY_BOOKED_RE.search(detail)
                    and not _BOOKING_LIMIT_RE.search(detail)):
                # The join mutation reports "already signed up" as an error that
                # is really a success (OE-1308). Read a booking the same way, but
                # only on the words, since the booking code has not been seen —
                # and only words that say THIS slot is booked (review 02-10-2026).
                # "You have already booked the maximum number of slots" is a
                # refusal; read as a booking it would have the battery import at
                # the day rate in an hour that is not free. An error with no code
                # is never read as a booking: it is counted below.
                self._booking_unknown_refusals().pop(event_code, None)
                return {"ok": True, "already": True, "permanent": False,
                        "reason": "already booked"}
            # Review 06-12-2026 (finding 58): only a KNOWN refusal is permanent on
            # sight. Every other error used to be, so one internal error from the
            # backend during a Sunday booking gave the slot up for good. An error
            # nobody has seen is retried within the hour, as a session join is,
            # and counts as a refusal only once it has come back
            # BOOKING_UNKNOWN_REFUSAL_TRIES times running for the same slot, so a
            # real refusal in words not listed here cannot be asked for ever.
            #
            # Audit of batch I: a refusal known by its WORDS is one only while
            # the same words report no fault. "Connection closed." and "The
            # request ended" are a refusal's words and a fault's at once, and
            # were given up on at the first reply. They are counted with the
            # unknown answers, and so is "fully booked, please try again".
            if known_no or (says_no and not says_fault):
                return dict(blank, permanent=True,
                            reason=f"Octopus refused {named}: {detail}")
            seen  = self._booking_unknown_refusals()
            tries = seen.get(event_code, 0) + 1
            seen[event_code] = tries
            words = detail or "no words given"
            if tries >= BOOKING_UNKNOWN_REFUSAL_TRIES:
                return dict(blank, permanent=True,
                            reason=(f"Octopus answered the same way {tries} times running "
                                    f"{named}: {words}"))
            if says_no:
                return dict(blank, reason=(f"an answer from Octopus that reads as a refusal "
                                           f"and as a passing fault {named}: {words}"))
            return dict(blank, reason=f"an error Octopus has not been seen to give "
                                      f"{named}: {words}")

        data   = ((payload or {}).get("data") or {}).get(
            "bookSavingSessionsWeekendHappyHourEvent") or {}
        booked = data.get("bookedEvent") or {}
        if not booked:
            return dict(blank, reason="no booking returned")
        if event_id is not None and str(booked.get("eventId")) != str(event_id):
            return dict(blank, reason=(f"the reply booked event {booked.get('eventId')}, "
                                       f"not {event_id}"))

        # Tokens and the joined flag both changed; drop the cached read.
        self._saving_sessions_cache_at = 0.0
        self._booking_unknown_refusals().pop(event_code, None)
        return {"ok": True, "already": False, "permanent": False, "reason": "booked"}

    def _booking_unknown_refusals(self):
        """event code -> how many times running an unrecognised error has come back."""
        seen = getattr(self, "_booking_unknown_seen", None)
        if seen is None:
            seen = self._booking_unknown_seen = {}
        return seen

    # ================================================================
    # Internal: Tracker Rates
    # ================================================================

    def _dated_cache(self, cache_key):
        """(entry or None, age in London days or None) for one rate-cache entry.

        Review 06-12-2026 (finding 57). The entries for "today" and "tomorrow"
        carried no date, so the one filled at 23:50 was served as today's until
        00:20, and for as long as Octopus could not be reached after that. Each
        entry now records the London day it was filled on. Age 0 is today's
        entry; 1 is yesterday's, whose "tomorrow" is today; anything else, or an
        entry with no day on it, has nothing to say about today.
        """
        cached = self._rates_cache.get(cache_key)
        if not cached:
            return None, None
        day = cached.get("day")
        try:
            age = (self._london_today() - day).days
        except TypeError:
            age = None
        return cached, age

    def _get_tracker_rates(self, force=False):
        """Fetch Tracker rates for today and (if published) tomorrow."""
        cache_key = "tracker_rates"
        now = time.time()
        cached, age = self._dated_cache(cache_key)
        if not force and age == 0 and now - cached["cached_at"] < RATES_CACHE_TTL:
            return cached["data"]
        # What may be served when the fetch cannot be made. Today's own entry as
        # it stands. Yesterday's entry knows today's price only as its
        # "tomorrow"; its "today" was yesterday's price and is never today's.
        if age == 0:
            last_good = cached["data"]
        elif age == 1:
            last_good = {"today_p": (cached["data"] or {}).get("tomorrow_p"),
                         "tomorrow_p": None}
        else:
            last_good = {"today_p": None, "tomorrow_p": None}
        # Failure debounce: after a recent failed fetch serve the last good
        # value without re-hitting the network on every call.
        if not force and now - self._rates_neg_at.get(cache_key, 0.0) < RATES_NEG_CACHE_TTL:
            return last_good

        product_code = self._find_product_code(TARIFF_TRACKER)
        if not product_code:
            self.logger.debug("Tracker product code not found (tariff may be suspended)")
            return {"today_p": None, "tomorrow_p": None}

        tariff_code = self._build_tariff_code(product_code)

        # Today's rate
        today_rate = self._fetch_current_rate(product_code, tariff_code)

        # Tomorrow's rate (published around 16:00 each day) — Europe/London day
        tomorrow_date   = self._london_today() + timedelta(days=1)
        tomorrow_slots  = self._fetch_rate_schedule(product_code, tariff_code, tomorrow_date)
        tomorrow_rate   = tomorrow_slots[0].get("value_inc_vat") if tomorrow_slots else None

        result = {
            "today_p":    today_rate,
            "tomorrow_p": tomorrow_rate,
        }
        if today_rate is None:
            # Fetch failed — keep the previous good cache entry (serve stale)
            # and stamp a short negative-cache window so the next call after
            # the debounce retries, instead of pinning the failure for the
            # full 30-min positive TTL (mirrors the v1.2 financials pattern).
            self._rates_neg_at[cache_key] = now
            return last_good
        self._rates_neg_at.pop(cache_key, None)
        self._rates_cache[cache_key] = {"data": result, "cached_at": now,
                                        "day": self._london_today()}
        return result

    def _warn_no_tz(self):
        """Report a missing tz database once per instance, not once per call.

        Every use of Europe/London in this module bounds a BILLING day. An hour
        of error moves half-hourly consumption slots between days and prices
        them against the wrong tariff window, so this must never pass silently.
        """
        if getattr(self, "_tz_warned", False):
            return
        self._tz_warned = True
        self.logger.error(
            "No Europe/London time zone available (neither zoneinfo nor pytz) - "
            "consumption day windows and rate schedules cannot be built correctly."
        )

    def _london_today(self):
        """Today's date in Europe/London. Rate-schedule windows are LOCAL calendar
        days — using the UTC date picks the wrong day in the 00:00-01:00 BST hour."""
        now = london_now()
        if now is None:
            self._warn_no_tz()
            return datetime.now(timezone.utc).date()
        return now.date()

    def get_active_rate_schedule(self, force=False):
        """Today's and tomorrow's raw rate slots for the ACTIVE import tariff.

        Single source of truth for the elec_rates_today_json / elec_rates_tomorrow_json
        Indigo variables the openmeteo battery optimiser consumes — this lets the plugin
        replace the standalone octopus_tracker_rate.py script. Each slot is the raw
        Octopus dict {valid_from, valid_to, value_inc_vat, ...}; tomorrow_slots stays
        empty until Octopus publishes (~16:00 local). Tariff-agnostic (uses whatever
        get_current_tariff() resolves), so it is correct for non-Tracker users too.
        """
        cache_key = "active_schedule"
        now = time.time()
        cached, age = self._dated_cache(cache_key)
        if not force and age == 0 and now - cached["cached_at"] < RATES_CACHE_TTL:
            return cached["data"]
        # What may be served when the fetch cannot be made (finding 57). These
        # slots carry dates. Yesterday's entry holds today's slots as its
        # "tomorrow"; served as it stood, yesterday's slots went out as today's
        # and today's as tomorrow's. Older than that, nothing in it is today's.
        if age == 0:
            last_good = cached["data"]
        elif age == 1:
            last_good = {"product_code":   (cached["data"] or {}).get("product_code"),
                         "today_slots":    list((cached["data"] or {}).get("tomorrow_slots") or []),
                         "tomorrow_slots": []}
        else:
            last_good = None
        # Failure debounce: after a recent failed fetch serve the last good
        # value without re-hitting the network on every call.
        if not force and now - self._rates_neg_at.get(cache_key, 0.0) < RATES_NEG_CACHE_TTL:
            if last_good is not None:
                return last_good
            return {"product_code": None, "today_slots": [], "tomorrow_slots": []}

        tariff_info  = self.get_current_tariff(force=force) or {}
        product_code = tariff_info.get("product_code")
        tariff_code  = tariff_info.get("tariff_code")
        if not product_code or not tariff_code:
            return {"product_code": product_code, "today_slots": [], "tomorrow_slots": []}

        today_date    = self._london_today()      # LOCAL day, not UTC
        tomorrow_date = today_date + timedelta(days=1)
        result = {
            "product_code":   product_code,
            "today_slots":    self._fetch_rate_schedule(product_code, tariff_code, today_date),
            "tomorrow_slots": self._fetch_rate_schedule(product_code, tariff_code, tomorrow_date),
        }
        if not result["today_slots"]:
            # Today's slots always exist for an active tariff, so an empty list
            # means the fetch failed — keep the previous good cache (serve
            # stale) and stamp a short negative-cache window so the next call
            # after the debounce retries, instead of pinning empty lists for
            # the full 30-min positive TTL. (Tomorrow's slots being empty is
            # normal before ~16:00 and does NOT indicate failure.)
            self._rates_neg_at[cache_key] = now
            return last_good if last_good is not None else result
        self._rates_neg_at.pop(cache_key, None)
        self._rates_cache[cache_key] = {"data": result, "cached_at": now,
                                        "day": today_date}
        return result

    # ================================================================
    # Internal: TOU (Go/Flux) Rates
    # ================================================================

    def _get_tou_rates(self, tariff_key, force=False):
        """Fetch time-of-use rates for Go or Flux tariff."""
        cache_key = f"tou_{tariff_key}"
        now = time.time()
        # Finding 57: an entry filled on an earlier London day is refetched, not
        # served as fresh. It is still what is served when the refetch FAILS,
        # however old: this result holds no dates, only the band times and
        # prices, which repeat every day on these tariffs, and without it the
        # cheap window vanishes and the 2am charge with it (review 02-10-2026).
        cached, age = self._dated_cache(cache_key)
        if not force and age == 0 and now - cached["cached_at"] < RATES_CACHE_TTL:
            return cached["data"]
        # review 02-10-2026: a failed refetch used to return {} — the Flux bands and
        # cheap window vanished, the manager's cheap-window and reserve charges held,
        # and every tick refetched with no back-off. Same pattern as
        # _get_tracker_rates: debounce failures, serve the last good value meanwhile.
        if not force and now - self._rates_neg_at.get(cache_key, 0.0) < RATES_NEG_CACHE_TTL:
            return cached["data"] if cached else {}

        product_code = self._find_product_code(tariff_key)
        if not product_code:
            self.logger.debug(f"Cannot find product code for {tariff_key}")
            self._rates_neg_at[cache_key] = now
            return cached["data"] if cached else {}

        tariff_code = self._build_tariff_code(product_code)
        today       = self._london_today()   # local day — UTC date is yesterday 23:00-00:00Z in BST
        slots       = self._fetch_rate_schedule(product_code, tariff_code, today)

        if not slots:
            self._rates_neg_at[cache_key] = now
            if cached:
                self.logger.debug(
                    f"[Octopus] {tariff_key} rate fetch returned nothing - serving the "
                    f"last good bands")
            return cached["data"] if cached else {}

        # Prefer the window the RATES actually show; fall back to the table only when the
        # shape is not a single nightly window. See _derive_cheap_window.
        window  = dict(TARIFF_WINDOWS.get(tariff_key, {}))
        derived = self._derive_cheap_window(slots, london_tz())
        if derived:
            if (window.get("cheap_start"), window.get("cheap_end")) != derived:
                self.logger.warning(
                    f"[Octopus] {tariff_key} cheap window from live rates is "
                    f"{derived[0]}-{derived[1]}, not the {window.get('cheap_start')}-"
                    f"{window.get('cheap_end')} in TARIFF_WINDOWS - using the live one")
            window["cheap_start"], window["cheap_end"] = derived
        else:
            self.logger.debug(
                f"[Octopus] {tariff_key}: no single cheap window derivable, using table "
                f"{window.get('cheap_start')}-{window.get('cheap_end')}")

        result = self._parse_tou_slots(slots, window)

        self._rates_neg_at.pop(cache_key, None)
        self._rates_cache[cache_key] = {"data": result, "cached_at": now, "day": today}
        return result

    def _get_flexible_rate(self, tariff_info=None, force=False):
        """Fetch the unit rate for the active Flexible Octopus tariff.

        Flexible Octopus is a simple flat rate with no time-of-use windows.
        The rate is fetched from the standard-unit-rates endpoint using the
        product_code and tariff_code already identified by get_current_tariff().

        Returns dict: {"today_p": float_or_None}
        """
        cache_key = "flexible_rate"
        now = time.time()
        cached, age = self._dated_cache(cache_key)
        if not force and age == 0 and now - cached["cached_at"] < RATES_CACHE_TTL:
            return cached["data"]
        # A flat rate that changes a few times a year: the last one read is the
        # best answer while a read is failing, whatever day it was read on.
        last_good = cached["data"] if cached else {"today_p": None}
        neg_at = getattr(self, "_rates_neg_at", None)
        if neg_at is None:
            neg_at = self._rates_neg_at = {}
        if not force and now - neg_at.get(cache_key, 0.0) < RATES_NEG_CACHE_TTL:
            return last_good

        if not tariff_info:
            tariff_info = self.get_current_tariff()

        product_code = (tariff_info or {}).get("product_code")
        tariff_code  = (tariff_info or {}).get("tariff_code")

        if not product_code or not tariff_code:
            self.logger.debug("Flexible rate: no product/tariff code available")
            return {"today_p": None}

        rate   = self._fetch_current_rate(product_code, tariff_code)
        result = {"today_p": rate}
        if rate is None:
            # Review 06-12-2026 (finding 116): a failed read used to be cached
            # as the answer for 30 minutes. It is not an answer: keep the last
            # good rate, and ask again after the short debounce.
            neg_at[cache_key] = now
            return last_good
        neg_at.pop(cache_key, None)
        self._rates_cache[cache_key] = {"data": result, "cached_at": now,
                                        "day": self._london_today()}
        self.logger.debug(f"Flexible rate: {rate:.4f}p/kWh ({product_code})")
        return result

    @staticmethod
    def _derive_cheap_window(slots, tz):
        """Work the cheap window out from the RATES, in local time. None if not derivable.

        A hardcoded window is a standing liability: Octopus re-versions products, and the
        window is published in LOCAL time while the API serves UTC, so any hand-transcribed
        value is one BST/GMT mix-up away from being an hour out — which is exactly what
        happened to the Go window (stored 23:30-04:30 when the product has always been
        00:30-05:30 local, so the manager would have bought an hour at the ~30p day rate
        and skipped an hour at 8.5p, every night, all year).

        Returns ("HH:MM", "HH:MM") for the cheapest span, or None when the shape is not a
        single nightly window — a flat tariff, a dynamic one like Agile, or a multi-window
        one like Cosy. Returning None rather than guessing is deliberate: a wrong window is
        worse than a known-missing one, because it silently buys at peak.

        A two-rate tariff does NOT publish 48 half-hourly records — it publishes a handful of
        SPANS carrying valid_from and valid_to (measured 08-Aug-2026: Go returns 5 records
        over two days, e.g. 8.625p from 23:30Z to 04:30Z). Reading those spans is the whole
        job. An earlier attempt here assumed the Agile half-hourly shape, passed its unit
        tests against a fixture built the same wrong way, and returned None for every real
        time-of-use tariff — so the fixtures in the test file now mirror the API.
        """
        if not slots or tz is None:
            return None
        spans, rates = [], set()
        for s in slots:
            try:
                if not s.get("valid_to"):
                    continue                 # open-ended: a flat tariff, no window
                f = datetime.fromisoformat(s["valid_from"].replace("Z", "+00:00")).astimezone(tz)
                t = datetime.fromisoformat(s["valid_to"].replace("Z", "+00:00")).astimezone(tz)
                r = round(float(s["value_inc_vat"]), 4)
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
            spans.append((f, t, r))
            rates.add(r)
        # 2 rates is a Go/iGo shape; 3 is Flux-like. Many rates means a dynamic tariff such
        # as Agile, where "the cheap window" is not a meaningful idea — refuse rather than
        # hand back the single cheapest half hour, which is what a naive minimum would do.
        if len(spans) < 2 or not 2 <= len(rates) <= 4:
            return None

        cheapest = min(rates)
        windows = {(f.strftime("%H:%M"), t.strftime("%H:%M"))
                   for f, t, r in spans if r == cheapest}
        if len(windows) != 1:
            return None                      # spans disagree (a DST changeover day) — fall back
        start, end = windows.pop()
        return None if start == end else (start, end)

    def _parse_tou_slots(self, slots, window):
        """Parse rate slots into cheap/standard/peak breakdown.

        TARIFF_WINDOWS values (cheap_start, cheap_end, peak times) are LOCAL
        time strings (Europe/London). Slot timestamps from Octopus are UTC.
        Convert each slot to Europe/London before comparing — otherwise during
        BST the cheap window is detected 1 hour earlier than reality.
        """
        if not slots:
            return {}

        cheap_start = window.get("cheap_start", "02:00")
        cheap_end   = window.get("cheap_end", "05:00")

        # Europe/London resolved once, from the shared implementation.
        _tz_l = london_tz()
        if _tz_l is None:
            self._warn_no_tz()

        # Group rates by time window
        cheap_rates    = []
        peak_rates     = []
        standard_rates = []

        for slot in slots:
            try:
                valid_from = datetime.fromisoformat(
                    slot["valid_from"].replace("Z", "+00:00")
                )
                # Convert UTC slot to Europe/London for window comparison.
                # TARIFF_WINDOWS are stored in local time.
                if _tz_l is not None:
                    valid_local = valid_from.astimezone(_tz_l)
                else:
                    # Fallback: assume UTC == local (wrong in BST but won't crash)
                    valid_local = valid_from
                hour_min = valid_local.strftime("%H:%M")
                rate     = slot["value_inc_vat"]
            except (KeyError, ValueError):
                continue

            if self._time_in_window(hour_min, cheap_start, cheap_end):
                cheap_rates.append(rate)
            elif self._time_in_window(hour_min, "16:00", "19:00"):
                peak_rates.append(rate)
            else:
                standard_rates.append(rate)

        result = {
            "cheap_start": cheap_start,
            "cheap_end":   cheap_end,
            "cheap_p":     round(sum(cheap_rates) / len(cheap_rates), 4) if cheap_rates else None,
            "standard_p":  round(sum(standard_rates) / len(standard_rates), 4) if standard_rates else None,
            "peak_p":      round(sum(peak_rates) / len(peak_rates), 4) if peak_rates else None,
            "peak_start":  "16:00" if peak_rates else None,
            "peak_end":    "19:00" if peak_rates else None,
        }
        return result

    # ================================================================
    # Internal: Product Code Discovery
    # ================================================================

    def _find_product_code(self, tariff_key):
        """Find the current product code for a given tariff key.

        All tariffs: tries public products listing via _probe_product_by_prefix().
        Tracker additionally checks the account endpoint first (when credentials
        are configured) so the exact active product code is used.
        """
        if tariff_key == TARIFF_TRACKER:
            # Prefer account endpoint when credentials are available
            info = self.get_current_tariff()
            if info and info.get("tariff_key") == TARIFF_TRACKER:
                return info.get("product_code", "")
            # Fall back to public products listing (SILVER-* or TRACKER-VAR-* prefixes)
            return self._probe_product_by_prefix(TARIFF_PRODUCT_PREFIXES.get(tariff_key, ()))

        # v5.100.0 (Agile), review 02-10-2026 (every tariff): the account names the
        # product the house is billed on; the public listing is a guess that picks the
        # NEWEST product with the prefix, which diverges the day Octopus relaunches
        # Flux / Go / Agile and this account is not moved — the planner would then
        # price the cheap and peak bands off a product nobody is billed on. Same shape
        # as Tracker above. The probe remains the route for comparison-only tariffs.
        info = self.get_current_tariff()
        if (info and info.get("tariff_key") == tariff_key
                and info.get("product_code")):
            return info.get("product_code", "")

        return self._probe_product_by_prefix(TARIFF_PRODUCT_PREFIXES.get(tariff_key, ()))

    def _probe_product_by_prefix(self, prefixes):
        """Search public products listing for a product matching given prefixes.

        Returns the most recently launched matching product (highest available_from)
        so that when Octopus issues a new Tracker product (e.g. SILVER-26-04-XX),
        it is preferred over the older SILVER-25-04-11.

        No is_variable filter: Tracker (SILVER-*) is a daily-changing flat
        rate that Octopus does not flag as is_variable in their products API,
        so filtering on that flag silently excludes it.
        """
        if not prefixes:
            return None

        url = f"{OCTOPUS_API_BASE}/products/"
        params = {"page_size": 100}

        try:
            response = self._api_get(url, params=params, authenticated=False)
            if not response:
                return None

            results   = response.get("results", [])
            best_code = None
            best_date = ""   # ISO string — lexicographic sort is correct for YYYY-MM-DD

            for product in results:
                code = product.get("code", "")
                for prefix in prefixes:
                    if code.startswith(prefix):
                        avail_from = product.get("available_from") or ""
                        if avail_from > best_date:
                            best_date = avail_from
                            best_code = code
                        break   # matched a prefix — no need to check others

            return best_code

        except Exception as e:
            # v5.100.0: WARNING, not debug. None here empties the Agile slot list,
            # and until v5.100.0 the planner then imported 10 kW at whatever the
            # price happened to be. It was the one failure on the path that logged
            # below the level anything watches.
            self.logger.warning(
                f"[Octopus] Product probe failed ({e}) - no product code for "
                f"{prefixes}, so no rates can be fetched for it this cycle")

        return None

    def _build_tariff_code(self, product_code):
        """Build a full tariff code from a product code and region."""
        # Pattern: E-1R-{PRODUCT_CODE}-{REGION}
        return f"E-1R-{product_code}-{self.region}"

    # ================================================================
    # Internal: Account / Tariff Detection
    # ================================================================

    def _detect_tariff_from_account(self):
        """Fetch account endpoint to discover the active electricity tariff.

        If self.mpan is configured, only the matching meter point is checked —
        this prevents the export MPAN (OUTGOING tariff) from being returned
        first and mis-classified as TARIFF_UNKNOWN.
        """
        if not self.api_key or not self.account_id:
            return None

        url = f"{OCTOPUS_API_BASE}/accounts/{self.account_id}"
        try:
            data = self._api_get(url, authenticated=True)
            if not data:
                return None

            # Walk properties -> electricity_meter_points -> agreements
            for prop in data.get("properties", []):
                for point in prop.get("electricity_meter_points", []):
                    # Skip non-import MPANs when we know our import MPAN
                    if self.mpan and point.get("mpan") != self.mpan:
                        continue
                    agreements = point.get("agreements", [])
                    active     = self._active_agreement(agreements)
                    if active:
                        tariff_code = active.get("tariff_code", "")
                        result = self._classify_tariff_code(tariff_code)
                        if result.get("tariff_key") != TARIFF_UNKNOWN:
                            return result

        except OctopusApiError as e:
            self.logger.warning(f"Account endpoint failed: {e}")
        except Exception as e:
            self.logger.warning(f"Account detection error: {e}")

        return None

    def _get_kraken_token(self):
        """Obtain (or return cached) a Kraken JWT for GraphQL authentication.

        The Kraken token is obtained via GraphQL mutation using the API key.
        Cached for 55 minutes (Octopus tokens are typically valid for 60 min).
        Returns the token string or None on failure.
        """
        now = time.time()
        if self._kraken_token and now - self._kraken_token_at < 3300:
            return self._kraken_token

        if not self.api_key:
            return None

        if not self._record_request():      # Kraken counts against the same API
            return None

        mutation = json.dumps({
            "query": "mutation ($k: String!) { obtainKrakenToken(input: { APIKey: $k }) { token } }",
            "variables": {"k": self.api_key},
        })
        try:
            response = requests.post(
                KRAKEN_GRAPHQL,
                data=mutation.encode(),
                headers={"Content-Type": "application/json"},
                timeout=REQUEST_TIMEOUT,
            )
            if not response.ok:
                self.logger.debug(f"Kraken token request failed: HTTP {response.status_code}")
                self._kraken_token = None       # invalidate any stale cache
                return None
            try:
                payload = response.json()
            except ValueError as e:
                self.logger.debug(f"Kraken token malformed JSON: {e}")
                self._kraken_token = None
                return None
            # Kraken answers an auth failure with HTTP 200 + data.obtainKrakenToken
            # = null (live-verified: KT-CT-1139) — chained .get() defaults don't
            # survive explicit nulls, so each level needs the or-{} idiom or this
            # raises AttributeError and bypasses the negative cache.
            token = (((payload or {}).get("data") or {})
                     .get("obtainKrakenToken") or {}).get("token")
            if not token and (payload or {}).get("errors"):
                self.logger.warning(
                    f"Kraken auth failed - check the Octopus API key: "
                    f"{payload['errors']}")
            if token:
                self._kraken_token    = token
                self._kraken_token_at = now
                self.logger.debug("Kraken token obtained")
            else:
                # Empty/null token means auth failed — purge any stale cache so
                # subsequent calls don't keep sending a token that won't work.
                self._kraken_token = None
            return token
        except (requests.Timeout, requests.ConnectionError) as e:
            self.logger.debug(f"Kraken token network error: {e}")
            self._kraken_token = None
            return None
        except requests.RequestException as e:
            self.logger.debug(f"Kraken token request error: {e}")
            self._kraken_token = None
            return None

    def _detect_tariff_from_kraken(self):
        """Fetch active electricity tariff via Kraken GraphQL API.

        Used as fallback when the REST v1/accounts/ endpoint returns 500.
        Queries the active electricity agreement for the configured account
        and returns the same tariff_info dict as _detect_tariff_from_account().

        Review 06-12-2026: the same two guards as the REST path. Kraken lists
        every active agreement on the account, the export one included, in an
        order it does not promise. An agreement for another MPAN is passed over
        when ours is configured, one that does not classify is passed over
        either way, and when nothing is left the answer is None (detection
        failed, the caller keeps its last good tariff), never "unknown".
        """
        if not self.api_key or not self.account_id:
            return None

        token = self._get_kraken_token()
        if not token:
            return None
        if not self._record_request():      # Kraken counts against the same API
            return None

        query = json.dumps({
            "query": (
                "query ($a: String!) { account(accountNumber: $a) {"
                "  electricityAgreements(active: true) {"
                "    meterPoint { mpan }"
                "    tariff {"
                "      ...on TariffType       { displayName productCode tariffCode }"
                "      ...on HalfHourlyTariff { displayName productCode tariffCode }"
                "    }"
                "  }"
                "}}"
            ),
            "variables": {"a": self.account_id},
        })
        try:
            response = requests.post(
                KRAKEN_GRAPHQL,
                data=query.encode(),
                headers={
                    "Content-Type":  "application/json",
                    "Authorization": f"JWT {token}",
                },
                timeout=REQUEST_TIMEOUT,
            )
            if not response.ok:
                self.logger.debug(f"Kraken tariff query failed: HTTP {response.status_code}")
                if response.status_code in (401, 403):
                    # Dead/expired JWT — purge it so the next attempt
                    # re-authenticates rather than resending it for up to 55 min.
                    self._kraken_token = None
                return None

            try:
                payload = response.json()
            except ValueError as e:
                self.logger.debug(f"Kraken tariff query malformed JSON: {e}")
                return None
            # Review 06-12-2026 (finding 59): `or {}` at every level. GraphQL
            # answers an auth or resolver error with HTTP 200 and "data": null
            # or "account": null, and a .get() default does not stand in for an
            # explicit null: the chain raised AttributeError, the except below
            # swallowed it, and the purge on the next line was never reached,
            # so a dead token was resent for up to 55 minutes.
            if not isinstance(payload, dict):
                payload = {}
            account = (payload.get("data") or {}).get("account") or {}
            agreements = account.get("electricityAgreements") if isinstance(account, dict) else None
            if not isinstance(agreements, list):
                agreements = []
            if not agreements and (payload or {}).get("errors"):
                # Errors + no agreements is auth-shaped — purge the cached JWT
                # so the next attempt re-runs obtainKrakenToken.
                self._kraken_token = None
            for agr in agreements or []:
                if not isinstance(agr, dict):
                    continue
                tariff_node   = agr.get("tariff", {}) or {}
                tariff_code   = tariff_node.get("tariffCode", "")
                if not tariff_code:
                    continue
                # Another meter's agreement is not this house's import tariff.
                # An agreement that came back with no meter number is not
                # "another meter": it is judged on its code alone, below.
                agr_mpan = str((agr.get("meterPoint") or {}).get("mpan") or "")
                if self.mpan and agr_mpan and agr_mpan != self.mpan:
                    continue
                result = self._classify_tariff_code(tariff_code)
                if result.get("tariff_key") == TARIFF_UNKNOWN:
                    continue    # e.g. the export agreement, with no MPAN configured
                self.logger.info(
                    f"[Kraken] Active tariff: {result.get('display_name')} "
                    f"({tariff_code})"
                )
                return result

        except Exception as e:
            self.logger.debug(f"Kraken tariff detection error: {e}")

        return None

    def _classify_tariff_code(self, tariff_code):
        """Classify a full tariff code into one of our tariff keys."""
        product_code = self._product_from_tariff_code(tariff_code)

        for tariff_key, prefixes in TARIFF_PRODUCT_PREFIXES.items():
            for prefix in prefixes:
                if product_code.upper().startswith(prefix):
                    return {
                        "tariff_key":   tariff_key,
                        "tariff_code":  tariff_code,
                        "product_code": product_code,
                        "display_name": TARIFF_DISPLAY_NAMES.get(
                            tariff_key, tariff_key.title()),
                    }

        # An unrecognised tariff is NOT a cosmetic problem: the planner's unknown branch
        # imports immediately at half inverter power, so on a time-of-use tariff it buys at
        # the day rate every time. It has to be loud, and it has to name the code so the
        # prefix table can be corrected.
        self.logger.warning(
            f"[Octopus] UNRECOGNISED tariff product '{product_code}' (from '{tariff_code}'). "
            f"The battery manager will fall back to importing on demand at whatever the "
            f"current rate is, which on a time-of-use tariff means buying at the day rate. "
            f"Add the prefix to TARIFF_PRODUCT_PREFIXES in octopus_api.py.")
        return {
            "tariff_key":   TARIFF_UNKNOWN,
            "tariff_code":  tariff_code,
            "product_code": product_code,
            "display_name": product_code or "Unknown",
        }

    @staticmethod
    def _product_from_tariff_code(tariff_code):
        """Extract product code from full tariff code.

        E.g. "E-1R-TRACKER-VAR-25-04-01-F" -> "TRACKER-VAR-25-04-01"
        """
        # Pattern: E-1R-{PRODUCT}-{REGION_CHAR}
        parts = tariff_code.split("-")
        if len(parts) >= 4:
            # Remove first 2 (E, 1R) and last 1 (region)
            return "-".join(parts[2:-1])
        return tariff_code

    def get_account_agreements(self, force=False):
        """Both live agreements from ONE account response, with their evidence.

        Returns {} on any failure, or:
            {"fetched_at": epoch, "import": {...} or {}, "export": {...} or {},
             "import_valid_to": iso or "", "export_valid_to": iso or ""}

        Each side carries tariff_key, tariff_code, product_code and mpan.

        THREE RULES, and all three exist because the alternative silently arms
        trading on evidence that is not evidence:

        1. **One response, one timestamp.** The proof ages with the ACCOUNT fetch
           that produced it, not with whatever else happened to succeed. Public
           prices refreshing does not make an account agreement current.
        2. **Live agreements only** — `_live_agreement`, never the display
           fallback that hands back the last agreement in the list.
        3. **This site's meters, unambiguously.** A configured MPAN is the only
           one that can prove anything; without one, the answer must be a single
           unmistakable meter point, because an account can hold several
           properties and another property's tariff says nothing about the
           battery being controlled here.
        """
        if not self.api_key or not self.account_id:
            return {}
        now = time.time()
        cached = self._rates_cache.get("account_agreements")
        if not force and cached and now - cached["cached_at"] < RATES_CACHE_TTL:
            return cached["data"]
        try:
            data = self._api_get(f"{OCTOPUS_API_BASE}/accounts/{self.account_id}",
                                 authenticated=True)
        except OctopusApiError as e:
            self.logger.warning(f"Account agreement lookup failed: {e}")
            return {}
        except Exception as e:
            self.logger.warning(f"Account agreement lookup error: {e}")
            return {}
        if not data:
            return {}

        points = [point for prop in data.get("properties", [])
                  for point in prop.get("electricity_meter_points", [])]

        def _pick(wanted_mpan, want_export):
            """(agreement, mpan) for one side, or (None, "") when ambiguous."""
            hits = []
            for point in points:
                mpan = point.get("mpan")
                if wanted_mpan:
                    if mpan != wanted_mpan:
                        continue
                elif bool(point.get("is_export")) != want_export:
                    continue
                live = self._live_agreement(point.get("agreements", []))
                if live:
                    hits.append((live, mpan or ""))
            # Exactly one, or it is not proof of anything about this site.
            return hits[0] if len(hits) == 1 else (None, "")

        # getattr: this is reachable on a partially built client (fixtures set
        # only what they need), and a missing configured MPAN must read as "none
        # configured" rather than raise.
        imp_ag, imp_mpan = _pick(getattr(self, "mpan", "") or "", False)
        exp_ag, exp_mpan = _pick(getattr(self, "export_mpan", "") or "", True)

        # Every agreement, past and present, on this house's import meter, for
        # pricing a moment already past (get_import_rate_at). The same rule as
        # _pick for which meter: the configured MPAN, else the one meter point
        # that is not an export one. More than one candidate is no answer.
        wanted = getattr(self, "mpan", "") or ""
        import_points = [pt for pt in points
                         if (pt.get("mpan") == wanted if wanted
                             else not bool(pt.get("is_export")))]
        import_history = []
        if len(import_points) == 1:
            import_history = [
                {"tariff_code": ag.get("tariff_code"), "valid_from": ag.get("valid_from"),
                 "valid_to": ag.get("valid_to")}
                for ag in (import_points[0].get("agreements") or []) if isinstance(ag, dict)]

        # valid_FROM matters as much as valid_to: a day BEFORE the agreement
        # started was billed on the previous tariff, and valuing it at today's
        # bands would rewrite history. The switch to Flux is a date, not a mood.
        result = {"fetched_at": now, "import": {}, "export": {},
                  "import_valid_to": "", "export_valid_to": "",
                  "import_valid_from": "", "export_valid_from": "",
                  "import_agreements": import_history}
        if imp_ag:
            info = self._classify_tariff_code(imp_ag.get("tariff_code", ""))
            result["import"] = dict(info, mpan=imp_mpan)
            result["import_valid_to"]   = str(imp_ag.get("valid_to") or "")
            result["import_valid_from"] = str(imp_ag.get("valid_from") or "")
        if exp_ag:
            info = self._classify_export_tariff_code(exp_ag.get("tariff_code", ""))
            if info.get("tariff_key") != TARIFF_UNKNOWN:
                result["export"] = dict(info, mpan=exp_mpan)
                result["export_valid_to"]   = str(exp_ag.get("valid_to") or "")
                result["export_valid_from"] = str(exp_ag.get("valid_from") or "")

        self._rates_cache["account_agreements"] = {"data": result, "cached_at": now}
        return result

    def get_export_agreement(self, force=False):
        """The ACCOUNT's live export agreement alone. {} when unknown or ambiguous.

        Thin wrapper over get_account_agreements, kept because the export side is
        asked for on its own; it carries `fetched_at` so a caller can tell proof
        from a memory of proof.
        """
        both = self.get_account_agreements(force=force)
        export = dict(both.get("export") or {})
        if export:
            export["fetched_at"] = both.get("fetched_at")
        return export

    @staticmethod
    def _live_agreement(agreements):
        """Exactly one dated agreement in force now; no display fallback."""
        now = datetime.now(timezone.utc)
        live = []
        for ag in agreements or []:
            try:
                start = datetime.fromisoformat(str(ag["valid_from"]).replace("Z", "+00:00"))
                if start.tzinfo is None or start > now:
                    continue
                end = ag.get("valid_to")
                if end:
                    end = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
                    if end.tzinfo is None or end <= now:
                        continue
                live.append(ag)
            except (KeyError, ValueError, TypeError):
                continue
        return live[0] if len(live) == 1 else None

    def _classify_export_tariff_code(self, tariff_code):
        """Classify an EXPORT tariff code. Longest matching prefix wins."""
        product = self._product_from_tariff_code(tariff_code).upper()
        best_key, best_len = TARIFF_UNKNOWN, -1
        for key, prefixes in EXPORT_PRODUCT_PREFIXES.items():
            for prefix in prefixes:
                if product.startswith(prefix) and len(prefix) > best_len:
                    best_key, best_len = key, len(prefix)
        return {
            "tariff_key":   best_key,
            "tariff_code":  tariff_code,
            "product_code": product,
        }

    @staticmethod
    def _active_agreement(agreements):
        """Return the currently active agreement from a list."""
        now_utc = datetime.now(timezone.utc)
        for ag in agreements:
            valid_from = ag.get("valid_from")
            valid_to   = ag.get("valid_to")
            if valid_from:
                try:
                    from_dt = datetime.fromisoformat(valid_from.replace("Z", "+00:00"))
                    if from_dt > now_utc:
                        continue  # future agreement
                except ValueError:
                    pass
            if valid_to:
                try:
                    to_dt = datetime.fromisoformat(valid_to.replace("Z", "+00:00"))
                    if to_dt <= now_utc:
                        continue  # expired
                except ValueError:
                    pass
            return ag
        # Fallback: last agreement
        return agreements[-1] if agreements else None

    # ================================================================
    # Internal: Rate Endpoints
    # ================================================================

    def _fetch_current_rate(self, product_code, tariff_code):
        """Fetch the currently active unit rate for a tariff."""
        url = (
            f"{OCTOPUS_API_BASE}/products/{product_code}/electricity-tariffs/"
            f"{tariff_code}/standard-unit-rates/"
        )
        try:
            data = self._api_get(url, params={"page_size": 10}, authenticated=False)
            if not data:
                return None
            rates  = data.get("results", [])
            active = self._active_rate(rates)
            return active.get("value_inc_vat") if active else None
        except Exception as e:
            self.logger.warning(f"Rate fetch error ({product_code}): {e}")
            return None

    def _fetch_rate_schedule(self, product_code, tariff_code, target_date, failed_as_none=False):
        """Fetch all rate slots overlapping a given date.

        For Tracker: returns 1 slot.
        For Agile: returns up to 48 half-hourly slots.
        For Go/Flux: returns 2-5 time-band slots.

        failed_as_none (v1.6): return None, not [], when the fetch itself failed,
        so a caller can tell "Octopus has published nothing for this day" from
        "we could not ask". The default keeps the old [] for every existing caller.
        """
        failed = None if failed_as_none else []
        # Octopus rate slots align to the Europe/London day (23:00Z boundaries
        # in BST) and the endpoint returns all slots OVERLAPPING the window —
        # a UTC-midnight window in BST gains a spurious extra Tracker slot each
        # afternoon and hour-skews Agile/Go day lists. Build the window from
        # LOCAL midnight to next local midnight, expressed in UTC.
        local_midnight = datetime(target_date.year, target_date.month,
                                  target_date.day, 0, 0, 0)
        start_dt = london_localise(local_midnight)
        if start_dt is None:
            self._warn_no_tz()
            return None
        end_dt      = start_dt + timedelta(days=1)
        period_from = start_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        period_to   = end_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

        url = (
            f"{OCTOPUS_API_BASE}/products/{product_code}/electricity-tariffs/"
            f"{tariff_code}/standard-unit-rates/"
        )
        params = {
            "period_from": period_from,
            "period_to":   period_to,
            "page_size":   100,
        }
        try:
            data = self._api_get(url, params=params, authenticated=False)
            if not data:
                return failed
            results = data.get("results", [])
            return sorted(results, key=lambda r: r.get("valid_from", ""))
        except Exception as e:
            self.logger.warning(f"Rate schedule fetch error ({product_code}, {target_date}): {e}")
            return failed

    @staticmethod
    def _active_rate(rates):
        """Return the rate with valid_from <= now < valid_to (or no valid_to)."""
        now_utc = datetime.now(timezone.utc)
        for rate in rates:
            valid_from = rate.get("valid_from")
            valid_to   = rate.get("valid_to")
            try:
                if valid_from:
                    from_dt = datetime.fromisoformat(valid_from.replace("Z", "+00:00"))
                    if from_dt > now_utc:
                        continue
                if valid_to:
                    to_dt = datetime.fromisoformat(valid_to.replace("Z", "+00:00"))
                    if to_dt <= now_utc:
                        continue
                return rate
            except ValueError:
                continue
        # v1.7: nothing in force is an answer of "unknown", never the oldest row.
        return {}

    # ================================================================
    # Internal: Consumption Profile
    # ================================================================

    @staticmethod
    def _default_consumption_profile():
        """Return a UK typical 48-slot half-hourly consumption profile (kWh/slot).

        Based on typical UK home: ~10 kWh/day overnight, ~12 kWh/day total.
        Higher slots in morning and evening.
        """
        # Flat overnight (~0.3 kWh/slot) with peaks at 07:00 and 18:00-21:00
        profile = [0.20] * 48  # base

        # Morning boost (06:00-08:30 = slots 12-16)
        for slot in range(12, 17):
            profile[slot] = 0.45

        # Evening peak (17:00-22:00 = slots 34-43)
        for slot in range(34, 44):
            profile[slot] = 0.55

        return profile

    # ================================================================
    # Internal: HTTP Helpers
    # ================================================================

    def _api_get(self, url, params=None, authenticated=False):
        """HTTP GET with optional Basic auth. Returns parsed JSON or raises."""
        if not REQUESTS_AVAILABLE:
            raise OctopusApiError("requests library not available")

        if not self._record_request():
            raise OctopusApiError("Rate-limit guard active - request skipped")

        headers = {"Accept": "application/json"}
        if authenticated:
            headers.update(self._auth_header)

        try:
            response = requests.get(
                url, headers=headers, params=params, timeout=REQUEST_TIMEOUT
            )
        except requests.exceptions.Timeout:
            raise OctopusApiError(f"Request timed out: {url}")
        except requests.exceptions.ConnectionError as e:
            raise OctopusApiError(f"Connection error: {url}: {e}")
        except Exception as e:
            raise OctopusApiError(f"Request error: {url}: {e}")

        if response.status_code == 401:
            raise OctopusApiError(f"Authentication failed (401): {url}")
        if response.status_code == 404:
            return None
        if not response.ok:
            body = response.text[:200].strip()
            detail = f" ({body})" if body else ""
            raise OctopusApiError(
                f"HTTP {response.status_code}{detail}: {url}"
            )

        try:
            return response.json()
        except Exception as e:
            raise OctopusApiError(f"JSON decode error: {url}: {e}")

    def _get(self, url, authenticated=False):
        """Simple HTTP GET, returns parsed JSON or None on 404."""
        try:
            return self._api_get(url, authenticated=authenticated)
        except OctopusApiError as e:
            self.logger.debug(f"GET failed: {e}")
            return None

    def _paginate(self, url, params, authenticated=False):
        """Follow pagination to collect all results."""
        all_results = []
        next_url    = url
        next_params = params
        page        = 0

        while next_url:
            page += 1
            data = self._api_get(next_url, params=next_params, authenticated=authenticated)
            if not data:
                if page == 1:
                    break                   # nothing at this address: an empty answer
                # Review 06-12-2026 (finding 114): a later page that is missing
                # leaves a part list, and a part list handed back as the answer
                # is a smaller total nobody can tell from a real one.
                raise OctopusApiError(
                    f"page {page} of the results was missing, so the list is incomplete")

            results = data.get("results", [])
            all_results.extend(results)

            # Follow 'next' link if present
            next_url    = data.get("next")
            next_params = None  # params are encoded in next URL
            # The link comes from the reply and the request carries the API key,
            # so it is followed only inside the Octopus API itself.
            if next_url and not str(next_url).startswith(OCTOPUS_API_BASE + "/"):
                raise OctopusApiError(
                    "the next-page link in the reply points outside the Octopus API, "
                    "so it was not followed and the list is incomplete")

            if len(all_results) > 50000:  # safety limit
                self.logger.warning("Pagination safety limit reached")
                break

        return all_results

    @staticmethod
    def _time_in_window(time_str, start_str, end_str):
        """Check if a HH:MM time string falls within a start-end window.

        Handles overnight windows (e.g. 23:30-05:30).
        """
        def to_minutes(t):
            h, m = t.split(":")
            return int(h) * 60 + int(m)

        t     = to_minutes(time_str)
        start = to_minutes(start_str)
        end   = to_minutes(end_str)

        if start <= end:
            return start <= t < end
        else:
            # Overnight window (e.g. 23:30 to 05:30)
            return t >= start or t < end
