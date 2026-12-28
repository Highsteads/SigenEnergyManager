#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin.py
# Description: SigenEnergyManager - self-sufficiency battery management for
#              Sigenergy solar/battery systems. Replaces SigenergySolar v3.1.
#              Core philosophy: never import from grid unless battery cannot
#              reach next-day solar at minimum SOC. Export to prevent 100% cap.
# Author:      CliveS & Claude Fable 5 (5.67.0); Claude Opus 5 (5.68-5.69, 5.71.1,; Claude Opus 5.6 (5.157.2)
#              5.72.0, 5.75.0, 5.78.0-5.78.1); Claude Sonnet 5 (5.80.0); Claude Opus 5 (5.80.1, 5.81.0-5.88.0);
#              Claude Fable 5.1 (5.89.0-5.90.2); Claude Opus 5 (5.91.0-5.99.2); Claude Sonnet 5 (5.99.3);
#              Claude Fable 5.1 (5.100.0-5.101.0); Claude Opus 5 (5.102.0, 5.103.0, 5.104.0-5.108.0);
#              Claude Opus 5 & ChatGPT Astra/Codex (5.109.0 — native Flux controller)
#              Claude Opus 5 (5.109.1 — Flux floors on the backup reserve, site import cap)
#              Claude Opus 5 (5.109.2 — Saving Sessions for other regions stay silent)
#              Claude Opus 5 (5.109.3 — daytime solar paced to be full by the 4pm Flux peak)
#              Claude Opus 5 (5.109.4 — Saving Session Pushover in plain English)
#              Claude Opus 5 (5.109.5 — on Flux, bank to 100% once the day cannot clip)
#              Claude Opus 5 (5.110.0 — Flux import priced by band; every tier published)
#              Claude Opus 5 (5.110.1 — the Flux floor stops shouting its re-asserts)
#              Claude Opus 5 (5.110.2 — the day's first bank-first verdict survives a restart)
#              Claude Opus 5 (5.110.3 — the Flux plan note stops repeating itself)
#              Claude Opus 5 (5.110.4 — and stops again, now the watt figure is out of the key)
#              Claude Opus 5 (5.111.0 — no pacing at all once the day cannot clip)
#              Claude Opus 5 (5.111.1 — the bank-first log stops claiming a release that never happened)
#              Claude Opus 5 (5.111.3 — the bank-first line quotes the forecast it was actually classified on)
#              Claude Opus 5 (5.111.4 — the data directory refuses a path that is not one)
#              Claude Opus 5 (5.111.5 — a Plugin Store icon, at last)
#              Claude Opus 5 (5.111.6 — the Flux peak starts at 16:00, not 16:05)
#              Claude Opus 5 (5.111.7 — pre-charge never stops a running export; reserve moves are not drift)
#              Claude Opus 5.5 (5.111.8 — /api/status never queues behind a battery command)
#              Claude Opus 5.5 (5.112.0 — Weekend Happy Hours booked for you; the overnight charge leaves room)
#              Claude Opus 5.5 (5.112.1 — the plugin trusts its own bookings; a later second hour is counted)
#              Claude Opus 5.5 (5.112.2 — a clear Flux journal at startup is not a warning)
#              Claude Opus 5.5 (5.112.3 — saving the settings is not a Modbus fault)
#              Claude Opus 5.5 (5.112.4 — a Saving Session ends with one hand-back, not two)
#              Claude Opus 5.5 (5.112.5 — a session that ends under a VPP window lets go of the registers)
#              Claude Opus 5.5 (5.112.6 — a Sunday already booked is never pushed as held back)
#              Claude Opus 5.5 (5.113.0 — the overnight charge buys to sell only what the sun will not)
#              Claude Opus 5.5 (5.114.0 — the day rate buys only the peak; no peak export after it; Flux reclaims)
#              Claude Opus 5.5 (5.115.0 — Flux owns the 2am charge; a dull afternoon drains the dawn projection)
#              Claude Opus 5.5 (5.116.0 — every session's result published; free-hour credits chased until paid)
#              Claude Opus 5.5 (5.117.0 — guide faults: 0,0 secrets position unset, emergency event only for the reserve, labels,
#              no storm check without a position)
#              Claude Opus 5.5 (5.118.0 — Sundays get their own half-hourly pattern: the roast and the wash)
#              Claude Opus 5.5 (5.119.0 — Saturdays too; the half-hourly record is honest at midnight)
#              Claude Opus 5.5 (5.119.1 — the day-pattern note is logged once, not on every restart)
#              Claude Opus 5.5 (5.120.0 — Mondays get their own half-hourly pattern too)
#              Claude Opus 5.5 (5.121.0 — Tuesday to Friday share one measured pattern; every day now has one)
#              Claude Opus 5.5 (5.122.0 — /api/day-patterns: the day patterns, for the Dashboards Energy page)
#              Claude Opus 5.5 (5.123.0 — the run-up to the peak holds only what the peak can sell)
#              Claude Opus 5.5 (5.124.0 — the day never stops the battery; it buys only free hours and Axle cover)
#              Claude Opus 5.5 (5.125.0 — grid charges take the sun first; the panels are no longer switched off)
#              Claude Opus 5.5 (5.125.1 — a Flux change of mode no longer stops the battery for 15-30 s)
#              Claude Opus 5.5 (5.125.2 — an announced Axle event no longer raises the daytime floor)
#              Claude Opus 5.5 (5.125.3 — the Flux planner and Axle cover follow the day's measured sun)
#              Claude Opus 5.5 (5.125.4 — the Axle cover never counts on sun the day is not giving, and keeps a margin)
#              Claude Opus 5.5 (5.126.0 — on Flux a Saving Session has no kWh of its own and never drives an export)
#              Claude Opus 5.5 (5.127.0 — the 4pm-7pm sale is lined up with a joined Saving Session)
#              Claude Opus 5.5 (5.127.1 — an Axle pre-charge no longer stops a running 4pm-7pm sale)
#              Claude Opus 5.5 (5.128.0 — the 2am charge plans on 80% of the solar forecast, all year)
#              Claude Sonnet 5.5 (5.128.1 — a Saving Session no longer holds back energy an Axle event already covers, and the sale stops flipping)
#              Claude Sonnet 5.5 (5.129.0 — the 2am charge reaches at least 50% every night, except on a free-hour day)
#              Claude Opus 5.5 (5.129.1 — a Flux side Octopus has not published yet uses the last published day's prices)
#              Claude Opus 5.5 (5.129.2 — such a day is valued provisionally, then re-priced when Octopus publishes)
#              Claude Opus 5.5 (5.130.0 — the 50% minimum holds when Flux cannot plan; the manager runs the cheap window to 5am)
#              Claude Opus 5.5 (5.130.1 — fallback charge sized to site headroom; minimum shortfall always checked; 5am report has no hidden tolerance)
#              Claude Opus 5.5 (5.131.0 — the Axle 'pre-charge' writes nothing; the event floor is set at T-2min every time)
#              Claude Opus 5.5 (5.131.1 — the peak sale moves its floor without stopping, and logs its plan once)
#              Claude Opus 5.5 (5.131.2 — review batch 1: hand-back at shutdown, 2am charge band, Happy Hour refusals)
#              Claude Opus 5.5 (5.132.0 — review batches 2-3: control, money and records)
#              Claude Opus 5.5 (5.132.1 — Octopus meter sums no longer count the half hour after the window)
#              Claude Haiku 5.5 (5.132.2 — tomorrow's cheap window judged against its own night's dawn)
#              Claude Sonnet 5.5 (5.132.3 — a fixed-band tariff keeps its windows and last known prices when Octopus is silent)
#              Claude Opus 5.5 (5.134.1 — no import-held alert while the first tariff read is awaited)
#              Claude Opus 5.5 (5.135.0 — Solar Overflow leaves room for a booked free hour later today)
#              Claude Opus 5.5 (5.136.0 — a free hour is no longer held to Solar Overflow's charge cap)
#              Claude Haiku 5.5 (5.139.0 — Happy Hour scheme extended to 14 February 2027, token system)
#              Claude Opus 5.5 (5.139.1 — totals saved first at shutdown; two Happy Hours a weekend)
#              Claude Opus 5.5 (5.139.2 — one read-back per Flux write, so a hand-back fits Indigo's stop time)
#              Claude Opus 5.5 (5.140.0 - corrected solar figures come from a calibrated blend of three weather models)
#              Claude Opus 5.5 (5.144.2 - the first Modbus connect is not refused within 30 s of boot)
#              Claude Opus 5.5 (5.144.3 - the peak sale keeps 1.2 kWh above the reserve for the night)
#              Claude Opus 5.5 (5.144.4 - the Axle import says when it leaves payments out)
#              Claude Fable 5.2 (5.145.1 - message wording from the 10-11-2026 audit: pound sign, VPP summary, one free-hour valuation, blank dawn forecast)
#              Claude Fable 5.2 (5.145.2 - dawnViable is blank, not True, when there is no dawn forecast to judge)
#              Claude Opus 5.5 (5.145.0 - a dull day fills the battery overnight)
#              Claude Opus 5.5 (5.144.1 - quieter overnight log: energy check hysteresis, late charge worded apart)
#              Claude Opus 5.5 (5.144.0 - an Axle window inside the peak stays with a sale already at the cap)
#              Claude Opus 5.5 (5.143.0 - the 2am charge keeps a 4 kWh margin where the sun leaves room)
#              Claude Opus 5.5 (5.142.1 - free-hour record: paid Sundays stay paid, each credit finds its own hour)
#              Claude Opus 5.5 (5.140.3 - Axle emails no longer carry a sign-in link; say so)
#              Claude Opus 5.5 (5.140.2 - the last-tokens sentence in the Happy Hour booking message)
#              Claude Opus 5.5 (5.140.1 - a normal night's charge may reach 100% on a dull day)
#              Codex GPT-6 (5.137.0 - verify charging hand-back before blocking peak export)
#              Claude Opus 5.5 (5.141.0 - fixes from the 01-11-2026 code review)
#              Claude Opus 5.5 (5.142.0 - the rest of the 01-11-2026 code review)
#              Claude Opus 5.5 (5.146.0 - /api/halfhourly for the Dashboards Savings page)
#              Claude Fable 5.2 (5.146.1 - Flux claims the 2am charge at once after a weather warning)
#              Claude Fable 5.2 (5.147.0 - a cold battery is warmed with a small charge before the 2am window)
#              Claude Fable 5.2 (5.147.1 - the warm-up is switched off: 1 kW gave no heat on its first night)
#              Claude Fable 5.2 (5.147.2 - the missing Axle sign-in link is no longer logged at every start)
#              Claude Fable 5.2 (5.147.3 - the Flux "outside the Flux windows" line is no longer logged)
#              Claude Fable 5.2 (5.147.4 - the decision audit is logged only with debug on)
#              Claude Fable 5.2 (5.147.5 - the start-up "no Flux decision" lines are not logged before the first price read)
#              Claude Fable 5.2 (5.147.6 - the bank-first setting is no longer logged at start-up)
#              Claude Fable 5.2 (5.147.7 - the three "is ON" setting lines are no longer logged at start-up)
#              Claude Fable 5.2 (5.147.8 - Octopus's Saving Sessions number for region F is 4, not 6)
#              Claude Fable 5.2 (5.148.0 - a grid-only day priced half hour by half hour; /api/status flux block)
#              Claude Fable 5.2 (5.148.1 - older days priced from the prices Octopus published for them)
#              Claude Opus 5.5 (5.149.0 - a running record of what the house's energy cost)
#              Claude Opus 5.5 (5.150.0 - the Sunday wash and roast in the plan and the free-hour booking)
#              Claude Opus 5.5 (5.150.2 - the new Octopus API address)
#              Claude Sonnet 5.5 (5.150.3 - clip telemetry ignores a discharging battery; a stop is not a Flux fault)
#              Claude Sonnet 5.5 (5.150.4 - the balance check waits while power flows hard)
#              Claude Sonnet 5.5 (5.150.5 - the Flux methods move to plugin_flux.py, unchanged)
#              Claude Opus 5.5 (5.150.6 - a stopped peak sale restarts only from 1 kWh spare)
#              Claude Sonnet 5.5 (5.150.7 - the VPP and Axle methods move to plugin_vpp.py, unchanged)
#              Claude Sonnet 5.5 (5.150.8 - the Happy Hour, Saving Sessions and free-hour methods move to plugin_events.py, unchanged)
#              Claude Sonnet 5.5 (5.150.9 - the storm, power-cut, lockout and backup reserve methods move to plugin_resilience.py, unchanged)
#              Claude Sonnet 5.5 (5.150.10 - the web dashboard methods move to plugin_dashboard.py, unchanged)
#              Claude Sonnet 5.5 (5.150.11 - the menu and action callbacks move to plugin_menus.py, unchanged)
#              Claude Sonnet 5.5 (5.150.12 - the tariff and rate methods move to plugin_tariffs.py, unchanged)
#              Claude Sonnet 5.5 (5.150.13 - the energy accounting and history methods move to plugin_accounting.py, unchanged)
#              Claude Sonnet 5.5 (5.150.14 - the import-control and inverter register methods move to plugin_import.py, unchanged)
#              Claude Sonnet 5.5 (5.150.15 - the consumption profile and PV tracking methods move to plugin_profile.py, unchanged)
#              Claude Sonnet 5.5 (5.150.16 - the Indigo device and variable methods move to plugin_devices.py, unchanged)
#              Claude Sonnet 5.5 (5.150.17 - the battery decision engine moves to plugin_manager.py, unchanged)
#              Claude Sonnet 5.5 (5.150.18 - the last VPP, ledger and Flux helpers move to their mixins, unchanged)
#              Claude Fable 5.2 (5.150.19 - deep review batch A: after-midnight import day, unknown forecast, pause hand-back, Flux restart bar, Kraken tariff fallback, settings range checks)
#              Claude Fable 5.2 (5.150.20 - deep review batch B: tick isolation, history lock, half-hourly anchors)
#              Claude Fable 5.2 (5.150.21 - deep review batch C: an unknown reading is not zero)
#              Claude Fable 5.2 (5.150.22 - deep review batch D: messages kept and retried, plain alert text, export-stopped event)
#              Claude Fable 5.2 (5.150.23 - deep review batch E: Octopus, Axle and money)
#              Claude Fable 5.2 (5.150.24 - deep review batch F: settings, dashboard, London time, tidy)
#              Claude Fable 5.2 (5.150.25 - deep review batch H: audit follow-ups)
#              Claude Fable 5.2 (5.150.26 - deep review batch I: closing fixes)
#              Claude Fable 5.2 (5.150.27 - deep review batch J: two audit fixes)
#              Claude Opus 5.5 (5.151.0 - inverter and plant alarms named in plain English, with two events)
#              Claude Sonnet 5.5 (5.151.1 - Axle disagreement warning at 0.1 kWh)
#              Claude Fable 5.2 (5.152.0 - the plan ahead, published; solar forecast hours put right)
#              Claude Sonnet 5.5 (5.152.1 - the booked free hours saved to a file)
#              Claude Sonnet 5.5 (5.152.2 - a moved or cancelled free hour is dropped)
#              Claude Sonnet 5.5 (5.152.3 - slow-pass warning at 60 s)
#              Claude Sonnet 5.5 (5.152.4 - MeteoAlarm unreadable is not a disagreement)
#              Claude Opus 5.5 (5.152.5 - a failed first Octopus read is retried within minutes)
#              Claude Fable 5.2 (5.153.0 - the solar forecast knows what shades each array);
#              Claude Fable 5.2 (5.153.1 - a restart inside the peak keeps the stopped-sale
#              rule, and the plan ahead is tried again after 30 seconds);
#              Claude Opus 5.6 (5.153.2 - the last plan ahead stays on show through a restart);
#              Claude Opus 5.6 (5.154.0 - today's saving counts the battery, and the figure
#              at sunrise comes from the plan ahead);
#              Claude Opus 5.6 (5.154.1 - a log line is not written in and out);
#              Claude Opus 5.6 (5.154.2 - the plan ahead runs on today's Flux prices until tomorrow's arrive);
#              Claude Opus 5.6 (5.154.3 - the plan ahead ends a power cut's hold when it ends);
#              Claude Opus 5.6 (5.154.4 - log line only: on Flux, Go and fixed tariffs the tariff line gives the price now and no longer says tomorrow's is not published);
#              Claude Opus 5.6 (5.155.0 - money by the half hour, credits on their free hour, live figures in weak light; for show only);
#              Claude Opus 5.6 (5.155.1 - a dull day keeps its morning; the device's battery at sunrise comes from the plan ahead);
#              Claude Opus 5.6 (5.155.2 - on Agile the rest of today is planned first, and tomorrow waits for its prices);
#              Claude Opus 5.6 (5.155.3 - on Agile a full battery is topped up only when it has room for 2 kWh);
#              Claude Opus 5.6 (5.156.0 - Octopus's closed bills, read once a day, at /api/bills);
#              Claude Opus 5.6 (5.157.0 - what the inverter uses itself, measured; for show only);
#              Claude Opus 5.6 (5.157.1 - three charging faults on Go, the Intelligent tariffs and Agile)
# Date:        28-12-2026 UK
# Version:     5.157.2
#
# CHANGELOG: docs/plugin-changelog.md
#   The full technical history used to live here and had reached 2,002 lines - 17.4% of
#   this file - which cost every reader 2,000 lines of scrolling to reach the imports.
#   Moved out 25-Aug-2026. Nothing was lost: the AST of this module is byte-identical
#   either side of the move, because only comments were removed.
#   Add new entries to the TOP of that file, as they were added here.
#

import indigo
import json
import os
import math
import sqlite3  # noqa: F401  (used by the methods in plugin_profile.py)
import sys
import threading
import time
import copy  # noqa: F401  (used by the methods in plugin_manager.py)
from dataclasses import replace as _replace  # noqa: F401  (used by the methods in plugin_manager.py)
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime  # noqa: F401  (used by the methods in plugin_import.py)
from zoneinfo import ZoneInfo  # noqa: F401  (used by the methods in plugin_devices.py)

# ============================================================
# Secrets (from master IndigoSecrets.py - never committed to git)
# ============================================================

sys.path.insert(0, os.getcwd())
# Review 06-12-2026: the shared folder goes at the END of the path. At the front it
# won every import, so its own plugin_utils.py was the one that ran here and the
# copy in this bundle, which is the one the tests exercise, never did. Nothing in
# the bundle is called IndigoSecrets, so the credentials are still found.
sys.path.append("/Library/Application Support/Perceptive Automation")
# Master credentials file: IndigoSecrets.py at
# /Library/Application Support/Perceptive Automation/IndigoSecrets.py
# (renamed from `IndigoSecrets.py` on 10-May-2026 — see feedback_secrets_module_shadowing.md
# for why: avoid colliding with Python's stdlib `secrets` module).
# Per-key try/except so a missing single key does not blank the others.
try:
    from IndigoSecrets import OCTOPUS_API_KEY
except ImportError:
    OCTOPUS_API_KEY = ""
try:
    from IndigoSecrets import OCTOPUS_ACCOUNT
except ImportError:
    OCTOPUS_ACCOUNT = ""
try:
    from IndigoSecrets import OCTOPUS_MPAN
except ImportError:
    OCTOPUS_MPAN = ""
try:
    from IndigoSecrets import OCTOPUS_SERIAL
except ImportError:
    OCTOPUS_SERIAL = ""
try:
    from IndigoSecrets import OCTOPUS_EXPORT_MPAN
except ImportError:
    OCTOPUS_EXPORT_MPAN = ""
try:
    from IndigoSecrets import OCTOPUS_EXPORT_SERIAL
except ImportError:
    OCTOPUS_EXPORT_SERIAL = ""
try:
    from IndigoSecrets import OCTOPUS_GAS_MPRN
except ImportError:
    OCTOPUS_GAS_MPRN = ""
try:
    from IndigoSecrets import OCTOPUS_GAS_SERIAL
except ImportError:
    OCTOPUS_GAS_SERIAL = ""
try:
    from IndigoSecrets import AXLE_API_KEY
except ImportError:
    AXLE_API_KEY = ""
try:
    from IndigoSecrets import PUSHOVER_USER_TOKEN
except ImportError:
    PUSHOVER_USER_TOKEN = ""
try:
    from IndigoSecrets import POWERCUT_EMAIL
except ImportError:
    POWERCUT_EMAIL = ""
try:
    from IndigoSecrets import SIGENERGY_IP
except ImportError:
    SIGENERGY_IP = ""
try:
    from IndigoSecrets import DASHBOARD_HOST
except ImportError:
    DASHBOARD_HOST = ""
try:
    from IndigoSecrets import SIGEN_DASHBOARD_TOKEN
except ImportError:
    SIGEN_DASHBOARD_TOKEN = ""
# Site coordinates — IndigoSecrets first, PluginConfig fallback, no built-in default.
# Names match the existing IndigoSecrets convention (LATITUDE / LONGITUDE).
try:
    from IndigoSecrets import LATITUDE as SITE_LATITUDE
except ImportError:
    SITE_LATITUDE = None
try:
    from IndigoSecrets import LONGITUDE as SITE_LONGITUDE
except ImportError:
    SITE_LONGITUDE = None


def _usable_secrets_coords(lat, lon):
    """(lat, lon) from IndigoSecrets.py, with 0.0, 0.0 read as NOT SET.

    The shared example file ships LATITUDE = 0.0 and LONGITUDE = 0.0, and the
    file wins over the Configure dialog, so anyone who copied it and filled in
    the dialog instead had the roof put in the sea off West Africa (5.117.0).
    Nobody's house is at exactly 0,0, so both zero means "left at the
    template", and the dialog's figures are used. A blank string counts as not
    set too. Anything else is passed through unchanged for the callers' own
    guarded conversion.
    """
    if isinstance(lat, str) and not lat.strip():
        lat = None
    if isinstance(lon, str) and not lon.strip():
        lon = None
    try:
        if float(lat) == 0.0 and float(lon) == 0.0:
            return None, None
    except (TypeError, ValueError):
        pass
    return lat, lon


SITE_LATITUDE, SITE_LONGITUDE = _usable_secrets_coords(SITE_LATITUDE, SITE_LONGITUDE)


def _is_reserve_import(purpose):
    """True for a grid charge bought to hold the power-cut reserve.

    The only import the Emergency Import Triggered event is for (5.117.0).
    battery_manager tags it import_purpose "reserve": the flat/TOU resilience
    buffer and the Agile reserve block. Tomorrow's shortfall and the Flux peak
    top-up are economics, not emergencies.
    """
    return isinstance(purpose, str) and purpose == "reserve"
# Unified Dashboards plugin: menuOpenDashboard now points at the Dashboards
# hub rather than Sigenergy's internal mini-dashboard on WEB_DASHBOARD_PORT.
try:
    from IndigoSecrets import INDIGO_URL
except ImportError:
    INDIGO_URL = ""
# INDIGO_API_KEY and CLAUDEBRIDGE_BEARER_TOKEN are no longer read (06-12-2026):
# their one use was to put a full-control key in the address menuOpenDashboard
# opened. The hub's public address needs none.

try:
    from plugin_utils import log_startup_banner
except ImportError:
    log_startup_banner = None
try:
    from plugin_utils import install_timestamp_filter
except ImportError:
    install_timestamp_filter = None
try:
    # The correct checkbox-pref reader: Indigo re-serialises a saved checkbox as
    # the STRING "false", and bare bool("false") is True. NB most of this file
    # still uses bare bool() on prefs (exportEnabled, axleEnabled, …) — a real
    # latent trap, but an estate-wide sweep of its own, not this change's job.
    from plugin_utils import as_bool as _as_bool
except ImportError:                                     # pragma: no cover
    def _as_bool(value, default=False):
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            v = value.strip().lower()
            if v in ("true", "yes", "on", "1"):
                return True
            if v in ("false", "no", "off", "0", ""):
                return False
        return default

# Plugin modules
from sigenergy_modbus import SigenergyModbus
from sigenergy_modbus import shown_solar_w  # noqa: F401  (used by the methods in plugin_dashboard.py and plugin_accounting.py)
from sigenergy_modbus import ENERGY_BLOCK_KEYS  # noqa: F401  (used by the methods in plugin_accounting.py)
# v5.89.0: the daily figures derive from lifetime counters anchored at local
# midnight. See docs/daily-energy-revamp.md for why the accumulate-and-reset
# model went (it froze homeDailyKwh on yesterday's total for two days).
import day_shape as _day_shape  # noqa: F401  (used by the methods in plugin_profile.py)
from daily_energy import (DailyEnergy,
                          readings_from_data,  # noqa: F401  (used by the methods in plugin_accounting.py)
                          recovery_from_data,  # noqa: F401  (used by the methods in plugin_accounting.py)
                          local_midnight_epoch,  # noqa: F401  (used by the methods in plugin_accounting.py)
                          MAX_PLAUSIBLE_DAILY_KWH,  # noqa: F401  (used by the methods in plugin_accounting.py)
                          KEYS as ENERGY_KEYS)  # noqa: F401  (used by the methods in plugin_accounting.py)
from openmeteo_forecast import OpenMeteoForecast, open_sky_today_kwh  # noqa: F401  (the second is used by the mixins)
from forecast_blend import BLEND_MODELS
from solar_shade import load_mask as load_shade_mask
from octopus_api      import (OctopusAPI,
                              TARIFF_TRACKER, TARIFF_FLEXIBLE,  # noqa: F401  (used by the methods in plugin_tariffs.py)
                              TARIFF_AGILE,  # noqa: F401  (used by the methods in plugin_tariffs.py)
                              TARIFF_FLUX,  # noqa: F401  (used by the methods in plugin_manager.py)
                              TARIFF_GO,  # noqa: F401  (used by the methods in plugin_import.py)
                              TARIFF_IGO,  # noqa: F401  (used by the methods in plugin_import.py)
                              TARIFF_IFLUX,  # noqa: F401  (used by the methods in plugin_import.py)
                              TARIFF_UNKNOWN,  # noqa: F401  (used by the methods in plugin_accounting.py)
                              GAS_KWH_PER_M3)
from octopus_api      import SAVING_SESSION_TURN_DOWN, SAVING_SESSION_HAPPY_HOUR  # noqa: F401  (used by the methods in plugin_events.py)
from octopus_api      import NOT_ASKED as _OCTOPUS_NOT_ASKED  # noqa: F401  (used by the methods in plugin_events.py)
from octopus_api      import octopoints_to_pence as _points_to_pence  # noqa: F401  (used by the methods in plugin_menus.py)
from octopus_api      import fixed_tou_window  # noqa: F401  (used by the methods in plugin_manager.py)
from octopus_api      import carry_slots_forward_one_day  # noqa: F401  (used by the methods in plugin_tariffs.py)
from octopus_api      import memory_only as _octopus_memory_only  # noqa: F401  (used by the methods in plugin_dashboard.py)
from octopus_api      import is_memory_only as _octopus_is_memory_only  # noqa: F401  (used by the methods in plugin_accounting.py)

# ── Weekend Happy Hour scheme (v5.107.0) ─────────────────────────────────────
# All three are VENDOR FACTS read off Octopus's own pages on 15-09-2026 and all
# three will rot. Re-read the pages rather than trusting these; they are
# constants and not prefs because a change on Octopus's side is a release, not
# something an owner should have to discover and type in.
#
#   octopus.energy/saving-sessions/weekend-happy-hours/
#   octopus.energy/help-and-faqs/articles/how-to-earn-weekend-happy-hours/
#
# The end date is EXCLUSIVE here even though Octopus write "they expire on 14th
# February 2027", and 14 February 2027 is a Sunday. The wording is ambiguous and
# the two readings fail in opposite directions: assume it counts and be wrong,
# and a token is earned that can never be spent — which is the exact thing this
# guard exists to prevent. Assume it does not and be wrong, and the worst case
# is one cautious refusal.
# Extended from 1 November 2026 to 14 February 2027 on 28-10-2026, with the
# token system that replaced the flat two-per-hour rule (Octopus email and page).
HAPPY_HOUR_SCHEME_END        = date(2027, 2, 14)
# "You can use up to two per weekend."
HAPPY_HOUR_MAX_PER_WEEKEND   = 2
# "Results from your Power Down sessions will take about three working days to
# update, after which they'll count towards your Weekend Happy Hour tally." Three
# working days is five calendar days in the worst case (a Thursday session lands
# the following Tuesday), and a booking also has to be made before the weekend —
# "bookings open towards the end of the week" — so this is deliberately the
# pessimistic reading. A token that arrives too late to book is not a token.
HAPPY_HOUR_SETTLEMENT_DAYS   = 5
# The ONE Europe/London implementation. Imported, never re-declared: copies are
# what put two sites an hour out in the first place, and there is no version of
# "just this once" that does not end up as copy number six.
from london_time import (
    london_tz       as _london_tz,
    london_localise as _london_localise,
    to_london       as _to_london,
)
from battery_manager  import (
    BatteryManager,
    ManagerSnapshot,  # noqa: F401  (used by the methods in plugin_manager.py)
    TariffData,  # noqa: F401  (used by the methods in plugin_tariffs.py)
    ACTION_SELF_CONSUMPTION, ACTION_START_IMPORT, ACTION_STOP_IMPORT,
    ACTION_SCHEDULE_IMPORT, ACTION_START_EXPORT, ACTION_STOP_EXPORT,
    ACTION_VPP_EXPORT, ACTION_SAVING_SESSION, ACTION_HAPPY_HOUR_IMPORT,
    AGILE_PEAK_HOUR,  # noqa: F401  (used by the methods in plugin_import.py)
    HAPPY_HOUR_FAIR_USE_KWH,  # noqa: F401  (used by the methods in plugin_events.py)
    CHEAP_WINDOW_PURPOSE,  # noqa: F401  (used by the methods in plugin_manager.py)
    ACTION_SOLAR_OVERFLOW, FLOOD_PREV_SOC_THRESHOLD_PCT, FLOOD_PREV_TARGET_PCT,
    FLOOD_PREV_FORECAST_MULT,
    pv_tracking_factor as _pv_tracking_factor,  # noqa: F401  (used by the methods in plugin_flux.py)
    need_for_weekday as _need_for_weekday,  # noqa: F401  (used by the methods in plugin_devices.py)
    BANK_FIRST_HOLDING,  # noqa: F401  (used by the methods in plugin_manager.py)
    BANK_FIRST_RELEASED,  # noqa: F401  (used by the methods in plugin_manager.py)
    BANK_FIRST_NOT_ASKED,  # noqa: F401  (used by the methods in plugin_manager.py)
    SOLAR_OVERFLOW_TARGET_SOC_PCT,  # noqa: F401  (used by the methods in plugin_manager.py)
    SOLAR_OVERFLOW_MIN_END_SOC_PCT,  # noqa: F401  (used by the methods in plugin_manager.py)
    SOLAR_OVERFLOW_SHADOW_TARGET_SOC_PCT,  # noqa: F401  (used by the methods in plugin_manager.py)
    SOLAR_OVERFLOW_CAP_DEADBAND_W,  # noqa: F401  (used by the methods in plugin_manager.py)
    SOLAR_OVERFLOW_BANK_FIRST_MAX_KWH,  # noqa: F401  (used by the methods in plugin_manager.py)
    SOLAR_OVERFLOW_BANK_FIRST_SOC_PCT,  # noqa: F401  (used by the methods in plugin_manager.py)
    SOLAR_OVERFLOW_BANK_FIRST_SOC_MAX,  # noqa: F401  (used by the methods in plugin_manager.py)
    SOLAR_OVERFLOW_BANK_FIRST_KWH_MAX,  # noqa: F401  (used by the methods in plugin_manager.py)
    BANK_FIRST_PROMOTE_MARGIN_KWH,  # noqa: F401  (used by the methods in plugin_manager.py)
)
from axle_api      import AxleAPI
from storm_watch   import check_storm_level, check_met_office_level  # noqa: F401  (used by the methods in plugin_resilience.py)
from storm_watch   import hazard_word as _storm_hazard_word
from economics     import Economics  # noqa: F401  (used by the methods in plugin_accounting.py)
# One lock for daily_history.json, shared by every writer (review 06-12-2026).
# Used by the methods in plugin_accounting.py and plugin_tariffs.py.
from economics     import DAILY_HISTORY_LOCK as _DAILY_HISTORY_LOCK    # noqa: F401
from economics     import update_daily_history as _update_daily_history  # noqa: F401
import tick_stages as _tick_stages
import unsent_pushes as _unsent_pushes
import sigen_alarms as _sigen_alarms  # noqa: F401  (used by the methods in plugin_devices.py)
from web_dashboard import (WebDashboard,
                           DASHBOARD_BIND_ALL,  # noqa: F401  (used by the methods in plugin_dashboard.py)
                           DASHBOARD_BIND_LOOPBACK)  # noqa: F401  (used by the methods in plugin_dashboard.py)
import vpp_ledger as _vpp_ledger  # noqa: F401  (used by the methods in plugin_vpp.py)
import axle_email as _axle_email  # noqa: F401  (used by the methods in plugin_vpp.py)
import axle_account as _axle_account  # noqa: F401  (used by the methods in plugin_vpp.py)
from house_energy_cost import HouseCostLedger  # noqa: F401  (used by the methods in plugin_accounting.py)

# 5.152.0: the plan ahead. Pure standard library; guarded so that a broken file
# costs the plan and never the plugin. solar_shape is not guarded: the forecast
# (openmeteo_forecast, imported above) cannot key its hours without it.
try:
    import forward_plan as _forward_plan
except Exception:                           # noqa: BLE001
    _forward_plan = None
import solar_shape as _solar_shape  # noqa: F401  (used by the methods in plugin_menus.py)

# ── Octopus Flux (draft, off by default) ─────────────────────────────────────
# Two modules, imported together and guarded together. flux_strategy decides;
# flux_execution carries the decision out and owns the durable claim. Neither is
# reachable unless the owner has ticked BOTH the feature switch and the
# commissioning gate, so a missing module can only ever mean "the feature stays
# off" — never a plugin that will not start.
try:
    import flux_strategy as _flux_strategy
    from flux_execution import (FluxExecutor as _FluxExecutor, FluxTarget as _FluxTarget,
                                MAX_OBSERVATION_AGE_S as _FLUX_MAX_OBSERVATION_AGE_S)
    FLUX_AVAILABLE = True
except Exception as _flux_import_exc:       # noqa: BLE001 — a broken half must not stop the plugin
    _flux_strategy  = None
    _FluxExecutor   = None
    _FluxTarget     = None
    _FLUX_MAX_OBSERVATION_AGE_S = 60
    FLUX_AVAILABLE  = False
    FLUX_IMPORT_ERROR = repr(_flux_import_exc)
else:
    FLUX_IMPORT_ERROR = ""

# The Weekend Happy Hour booking check (v5.112.0). It simulates with the Flux
# planner's walk, so it rides on the same import: a missing module means the
# plugin books nothing, never a plugin that will not start.
try:
    import happy_hour_booking as _hh_booking
except Exception:                           # noqa: BLE001
    _hh_booking = None

# What Octopus owes back for a booked free hour, and whether it has paid (v5.116.0).
# Pure module; a missing one means the check does not run, never a plugin that
# will not start.
try:
    import free_hour_credits as _fh_credits
except Exception:                           # noqa: BLE001
    _fh_credits = None

# What Octopus really billed, for /api/bills. Pure module, for show only; a missing
# one means no bills are shown, never a plugin that will not start.
try:
    import bills as _bills
except Exception:                           # noqa: BLE001
    _bills = None

# ============================================================
# Constants
# ============================================================

# PLUGIN_VERSION is read dynamically from Info.plist by Indigo and passed to
# Plugin.__init__ as `plugin_version` (exposed as self.pluginVersion).  Do NOT
# add a hardcoded version constant here — Info.plist is the single source of truth.
PLUGIN_NAME        = "Sigenergy Manager"
WEB_DASHBOARD_PORT = 8179
# v5.111.8: how long /api/status waits for _state_lock before answering from
# the last copy it took. The control stages hold that lock across their Modbus
# writes (8-16 s measured), which is longer than any dashboard will wait; the
# endpoint itself answers in ~5 ms when the lock is free.
DASHBOARD_LOCK_WAIT_S = 1.0

# Maps the raw decision action (snake_case) to the camelCase token written to
# the batteryManager "currentMode" List-enum state. Indigo derives one
# BoolTrueFalse sub-state per token (currentMode.solarOverflow etc.) for
# per-mode triggering. Tokens MUST match the <Option value=> entries in
# Devices.xml. currentAction keeps the friendly display string separately.
ACTION_MODE_TOKEN = {
    ACTION_SELF_CONSUMPTION: "selfConsumption",
    ACTION_SOLAR_OVERFLOW:   "solarOverflow",
    ACTION_START_IMPORT:     "startImport",
    ACTION_SCHEDULE_IMPORT:  "scheduleImport",
    ACTION_STOP_IMPORT:      "stopImport",
    ACTION_START_EXPORT:     "startExport",
    ACTION_STOP_EXPORT:      "stopExport",
    ACTION_VPP_EXPORT:       "vppExport",     # dedicated enum token (currentMode.vppExport trigger)
    ACTION_SAVING_SESSION:   "savingSession",
    ACTION_HAPPY_HOUR_IMPORT: "happyHourImport",
}

# Minimum inverter readings required per half-hourly slot before we trust the
# accumulated average over the default profile.
# CAUTION (v5.104.0): the original comment here read "5 readings = ~5 days of
# data in that time-slot (one reading per day during that 30-min window)". That
# stopped being true when the poll got faster. MODBUS_POLL_INTERVAL is 10 s and
# the measured rate is ~147 readings per slot per DAY (counted off the dated
# tarballs in data_backup/, 30-Aug to 13-Sep-2026), so five readings is about
# one minute of one day. The guard is now only a "has this slot ever been fed"
# check, which is all the LIFETIME accumulator needs. The rolling window below
# counts DAYS instead, because a window seeded from a single day would swing the
# whole plan to whatever yesterday happened to be.
HOME_PROFILE_MIN_READINGS = 5

# --- Rolling consumption window (v5.104.0) -------------------------------
# The lifetime accumulator never forgot anything: 442,295 readings banked since
# go-live in March 2026, no decay, no window. Measured on 13-Sep-2026 it was
# accurate to ~1%, but only because the house's decline had been gradual — a
# real step change would have taken ~63 days to be HALF absorbed, and that
# horizon lengthened by a day for every day that passed. The window fixes the
# mechanism rather than the number.
#
# 63 days, not 60, is deliberate: it is exactly NINE WEEKS, so the window holds
# nine of every weekday and the blended profile carries no day-of-week
# composition bias. A flat 60 would hold nine of some days and eight of others,
# which tilts the blend by roughly 0.04 kWh given the 2.6 kWh Saturday/Sunday
# spread measured here. Small, and free to avoid.
PROFILE_WINDOW_DAYS     = 63    # 9 whole weeks
PROFILE_MIN_WINDOW_DAYS = 14    # before the window outranks the lifetime mean

# --- Away mode (v5.78.0) -------------------------------------------------
# An empty house draws a completely different load, and the occupied profile
# cannot represent it.  Measured off the Octopus import meter across the 45-day
# Oct-Nov 2025 absence (pre-battery, so import WAS house load): a flat 507 W,
# 12.16 kWh/day, varying only 1.2x from trough to peak.  Two consequences, and
# they are why away days get their own accumulators rather than a fudge factor:
#   1. A cumulative mean will not move far enough in six weeks to notice, so
#      the occupied profile would keep predicting a full house all trip.
#   2. Those six weeks would otherwise pollute the occupied profile for months
#      afterwards.
AWAY_PROFILE_MIN_READINGS = 5
AWAY_VARIABLE_DEFAULT     = "Away"
AWAY_DAILY_KWH_DEFAULT    = 12.0
AWAY_TRUTHY               = ("true", "1", "yes", "on", "away")

# Polling intervals (seconds).
# MODBUS_POLL_INTERVAL is the default fallback when no value is in pluginPrefs;
# the actual interval used at runtime is `self.modbus_poll_s`, set in
# _init_modules from pluginPrefs.pollInterval.  Wiring up the pref was added
# in v5.9 — previously the constant was used everywhere and the PluginConfig
# `pollInterval` field had no effect.
MODBUS_POLL_INTERVAL      = 10
MANAGER_EVAL_INTERVAL     = 60    # evaluation cadence — independent of poll cadence
FORECAST_FETCH_INTERVAL   = 1800  # 30 minutes (Open-Meteo: 10,000 calls/day free)
FORWARD_PLAN_INTERVAL     = 300   # the plan ahead is worked out again this often
FORWARD_PLAN_RETRY        = 30    # and this often while there is no fresh plan to show
FORWARD_PLAN_HOURS        = 24    # how far ahead it looks
FORWARD_PLAN_KEEP_S       = 1800  # a plan is kept this long when a new one cannot be made
FORWARD_PLAN_FILE         = "forward_plan.json"
# The tick and the menu item can both redo the plan. One at a time may swap the
# payload, write the file and write the states; held for nothing slow but those.
_FORWARD_PLAN_PUBLISH_LOCK = threading.Lock()
OCTOPUS_RATES_INTERVAL    = 1800  # 30 minutes
OCTOPUS_RETRY_FIRST_S     = 60    # 5.152.5: after a failed first read, retry in 1 min,
OCTOPUS_RETRY_MAX_S       = 1800  # doubling each time, never longer than the usual 30
OCTOPUS_PROFILE_INTERVAL  = 86400 # 24 hours
COST_SETTLE_INTERVAL      = 21600 # 6 hours - backfill settled whole-house costs into daily_history
HOUSE_COST_PUBLISH_INTERVAL = 60   # house_energy_*_total variables (5.149.0)
HOUSE_COST_SAVE_INTERVAL    = 300  # house_energy_cost.json
HOUSE_COST_FILE             = "house_energy_cost.json"
HOUSE_COST_VARIABLES        = ("house_energy_kwh_total", "house_energy_cost_gbp_total",
                               "battery_energy_cost_p")
VPP_POLL_NORMAL_INTERVAL  = 600   # 10 minutes
VPP_POLL_ACTIVE_INTERVAL  = 60    # 1 minute (near/during event)

# --- Octopus Flux supervisor (draft) -------------------------------------
# There is deliberately NO re-assert interval. An earlier draft skipped the
# executor for 60 s when the command had not changed, to spare the throttled
# bus — and a skip longer than the observation lease leaves the executor holding
# a decision whose reading has expired, with nothing on the inverter enforcing
# it. The target is renewed every tick from a fresh observation instead; the
# executor's renewal path is read-back only when the command is unchanged, which
# is what makes that affordable.
# Take a fresh SOC if the cached observation is older than six seconds, leaving
# the rest of the executor's observation budget for throttled, verified IO.
FLUX_OBSERVATION_MAX_AGE_S = 6.0
# This is observation freshness at commit, not a physical hardware watchdog.
FLUX_OBSERVATION_LEASE_S   = _FLUX_MAX_OBSERVATION_AGE_S
# A running plan is handed back on this many missed readings in a row, not on the
# first (review 06-12-2026): one dropped read cost ten seconds of a paid export.
FLUX_OBSERVATION_MISS_LIMIT = 3
# After being pre-empted by a manual action, a VPP window, a storm or anything
# else that outranks Flux, the supervisor stays out for at least this long AND
# until the pre-empting condition has been clear for FLUX_RECLAIM_TICKS
# consecutive ticks. One tick of a flag flickering clear must not be enough to
# take the inverter back off somebody who is still using it.
# How old the ACCOUNT evidence may be. The agreements come from the account
# endpoint and change perhaps twice a year, so six hours is generous — but it
# must have been fetched, and recently. Public prices refreshing is not evidence
# that the house is still on the tariff those prices belong to.
FLUX_ACCOUNT_EVIDENCE_MAX_AGE_S = 6 * 3600
FLUX_PREEMPT_COOLDOWN_S    = 300
FLUX_RECLAIM_TICKS         = 3
# Review 06-12-2026 (audit of batch B): a fault of the supervisor's own is not a
# pre-emption, so it owes no five-minute stand-down. With none at all, a fault
# after the claim made Flux claim and hand back on every 10 s tick. Flux now
# waits this long after a fault before it claims again. Handing back never waits.
FLUX_FAULT_BACKOFF_S       = 60
# The supervisor counts its own caught faults under this name. It must differ
# from "Flux supervisor", the name of the tick stage that wraps it: sharing one
# made that stage say "working again" on every tick of a lasting fault.
FLUX_STEP_FAULT_NAME       = "Flux supervisor step"
# The cheap window stays Flux's through that short wait (audit of batch D): one
# fault between 2am and 4:58am handed the window to the manager's own import,
# which then stood as another owner and kept Flux out of it. Not for ever: once
# faults have gone on this long with no clear minute between them, the window
# goes to the fallback, because a window nobody buys is the worse failure.
FLUX_FAULT_GIVE_UP_S       = 180
# 5.144.0: an Axle window wholly inside the peak stays with a sale already at the
# cap. The sale must stay within this fraction of the export limit, and a shortfall
# has this long to clear before the driver takes the paid window over.
VPP_CARRY_MIN_EXPORT_FRACTION = 0.9
VPP_CARRY_GRACE_S             = 30
# The one owner whose tenure ENDS ON THE CLOCK. Solar overflow outranks Flux
# only outside the 16:00-19:00 peak (see _flux_other_owner), so its hand-over at
# 16:00 is scheduled, not a pre-emption, and it cannot come back until 19:00.
# Stamping the stand-down while it held the inverter cost the first five minutes
# of every peak (live 17-Sep and 21-Sep-2026: export started ~16:05).
FLUX_OWNER_PRE_PEAK_OVERFLOW = "solar overflow is running"
FLUX_OWNER_POWER_CUT         = "a power-cut lockout is in force"
# 5.146.1: a weather warning writes nothing to the inverter. It is a reason for Flux
# to wait, not a writer Flux must give time to finish, so it owes no stand-down.
FLUX_OWNER_WARNING_PREFIX    = "a storm warning ("

# 5.147.0: the cold-night warm-up. Measured 24-Nov-2026 with the inverter asked for
# 10 kW at 02:00: coldest pack 4.4 C took 0.64 kW, 5.7 C 1.85 kW, 6.4 C 6.15 kW,
# 6.9 C 6.97 kW, and about 9 kW from 7.5 C. The packs warmed once charging was asked
# for (4.4 C to 7.7 C in the first 29 minutes), so a small charge before the cheap
# window should buy the full rate from 02:00. Five nights only: these figures are a
# first sketch, and the log line at the handover is there to correct them.
#
# 5.147.1: switched off (CliveS, 25-Nov-2026) after its first live night. Measured
# 25-Nov-2026, one night: 20 minutes at 0.99 kW took the coldest pack from 5.4 C to
# 5.3 C, so 1 kW gives no heat. The packs warm only once the charge itself is about
# 2.5 kW or more (0.3 C a minute from 02:10), so a warm-up that works buys about a
# kWh at the day rate for each kWh it gains at the cheap rate: break-even at best.
# The code and its tests stay, behind this switch, in case a full-demand trial is
# ever wanted.
COLD_WARMUP_ENABLED       = False
COLD_WARMUP_BELOW_C       = 6.0      # warm up when the coldest pack is under this
COLD_WARMUP_VERY_COLD_C   = 5.0      # under this, the longer lead
COLD_WARMUP_LEAD_MIN      = 20       # minutes before the cheap window
COLD_WARMUP_LONG_LEAD_MIN = 30
COLD_WARMUP_W             = 1000     # the cap: about half a kWh at the day rate
COLD_WARMUP_MAX_SOC_PCT   = 90.0     # nearly full has no long charge to speed up
COLD_WARMUP_RECENT_S      = 120.0    # the handover, for the day-rate guard
# The Remote EMS modes that discharge to the grid: 0x05 PV-first, 0x06 ESS-first.
# Either means the battery is not charging.
_VPP_EXPORT_MODES = (0x05, 0x06)
# The two Command Charging modes. Every grid import the plugin drives uses PV
# FIRST (5.125.0). Grid First draws the whole charge from the grid and holds the
# panels back to whatever the site import cap cannot cover -- measured live in
# the first Happy Hour, 27-Sep-2026: 10 kW from the grid, PV at 0 W for two
# hours with the string voltages up near open circuit, while the same sun made
# 1.7 kW either side of it. PV First charges from the panels and tops up from
# the grid, so the charge rate is the same and no sun is thrown away. Flux's own
# 02:00-05:00 charge keeps Grid First: its window is dark.
EMS_CHARGE_GRID_FIRST = 0x03
EMS_CHARGE_PV_FIRST   = 0x04
_IMPORT_EMS_MODES = (EMS_CHARGE_GRID_FIRST, EMS_CHARGE_PV_FIRST)
# PV First has not yet been seen topping up from the grid on this inverter, so
# every import watches for it: if the battery takes no more than the sun can
# give, well short of the commanded rate, for this many manager passes in a
# row, the import falls back to Grid First for the rest of its run.
PV_FIRST_SHORTFALL_PASSES = 2
# There is deliberately no give-up timeout for an unconfirmed claim. An earlier
# draft had one; it worked by telling the executor an external supervisor had
# taken over, which is a lie when nothing has. See _flux_note_pending.
# Backstop grace past the stored window end before the MANAGER force-ends an
# over-running VPP export (v5.62.0). The primary path stops at end+2min on a
# 60s poll, so 15 min leaves it ample room to do its job first; anything still
# exporting a quarter of an hour late is a fault, not a late poll.
VPP_OVERRUN_GRACE_MINS    = 15
# How often to check the Axle EARNINGS LEDGER is still being fed. Hours, not
# minutes: settlement runs days behind an event and the final revenue lands at
# the end of the following month, so a fast check would only re-log the same
# staleness. The check itself is local file work — no network, no Modbus.
VPP_LEDGER_CHECK_INTERVAL = 21600  # 6 hours
# How often to look in the local Mail store for new Axle settlement mail. Same
# reasoning as the ledger check: a settlement lands days after its event, so
# hours is ample, and the walk costs ~1.6 s of the plugin's only thread.
AXLE_MAIL_SCAN_INTERVAL   = 21600  # 6 hours
AXLE_ACCOUNT_POLL_INTERVAL = 21600 # 6 hours — settlement moves in days, not minutes
# How far our own in-window measurement may sit from what Axle settled before
# the plugin says so.
#
# MEASURED 10-12-2026 over every settled event with a measurement of ours (24):
# the 17 Axle paid from the house meter (settled_via boundary_meter) differ by
# 0.001 to 0.018 kWh, and the 7 they paid from the inverter's readings
# (asset_readings) are all SHORT by 0.130 to 0.199 kWh, because those readings
# run about four minutes late. 0.1 kWh sits between the two groups. It was 1.0
# until 5.151.1, which let two short payments (3 and 5 December) pass unsaid.
# The offset is absolute and does not scale (an 8 kWh event reads like a 4 kWh
# one), so this is a flat figure, not a percentage.
SETTLEMENT_DIVERGENCE_KWH = 0.1
# Only look this far back. Older events pre-date self-drive and have no
# measurement of ours to compare against, so scanning them would report the
# absence of a record as a fault.
SETTLEMENT_CHECK_DAYS     = 45
# The TIMING gate, and it is a fraction rather than a flat kWh on purpose.
# MEASURED over the eight driven events on disk: a healthy event lands 92.5% to
# 97.0% of what it drove inside the paid hour (the shortfall is the driver's
# deliberate two minutes either side). The one real failure in the ledger, the
# 11-Aug-2026 over-run, landed 56.7% inside. A flat kWh gate cannot work here:
# a 30-minute event is worth at most 2 kWh at the DNO cap, so any threshold
# clearing the noise would swallow the event whole.
SETTLEMENT_INSIDE_FRACTION = 0.85
# ...paired with an absolute floor, so a tiny event's noisy ratio cannot fire.
# Largest healthy gap observed is 0.323 kWh, giving about 2.5x margin.
SETTLEMENT_OUTSIDE_KWH     = 0.8
ACCUMULATOR_SAVE_INTERVAL = 300   # 5 minutes
# v5.89.0 — the energy tripwire. The identity residual and the derived-vs-device
# house gap each warn once per day above max(absolute, fraction * throughput).
ENERGY_BALANCE_ABS_KWH    = 0.5
ENERGY_BALANCE_FRACTION   = 0.03
ENERGY_HOUSE_FRACTION     = 0.05
ENERGY_REARM_FRACTION     = 0.5    # a tripped check clears below half its bound
# 4-Dec-2026: the balance check is skipped while power flows hard. During the 10 kW
# Flux charge at 2am the inverter's grid-import lifetime counter updates a few minutes
# behind its battery-charge counter, so the residual sat at about -0.52 to -0.57 kWh
# (once -0.72) for the whole charge and the warning tripped and cleared every ~9.5
# minutes: 130 warnings in 20 days, all between 02:00 and 04:00, all negative, all
# cleared within 25 s (02-12 02:03:56: pv 0.00 + import 0.14 + discharge 1.54 -
# export 0.00 - charge 0.58 - house 1.62 = -0.52). The check exists to catch a wrong
# midnight anchor (10.5 kWh on 4-Sep-2026), which persists when flows are quiet.
ENERGY_BALANCE_QUIET_W    = 2000.0
# How long the midnight task waits for a post-midnight lifetime read to replace
# the provisional anchor before recording the day anyway.
MIDNIGHT_ANCHOR_WAIT_S    = 600
# v5.90.0 — intraday PV tracking (Stage 3). A minute counts towards the ratio only
# while the inverter could take all the PV: at the export cap, or on a full
# battery no longer charging, it is turning PV away and the measured figure
# under-reads potential.
PV_TRACKING_EXPORT_CAP_FRACTION = 0.95
PV_TRACKING_RECORD_ROWS         = 2000   # intraday_pv_tracking.json ring, ~80 days of hours
# v5.90.0 — the weekend uplift is MEASURED from daily_history.json (was a hard-coded
# 1.30; measured here 1.10 over 26 weekends). Default until there is enough history.
# Four day types, not two. Measured here over the 90 days to 13-Sep-2026:
# Saturday 24.72 kWh, Monday 22.09, Sunday 22.05, against a Tue-Fri mean of
# 20.76. A single "weekend" figure of 22.9 split the 2.6 kWh Saturday/Sunday
# gap down the middle, and a single "weekday" figure buried a Monday that runs
# 1.3 kWh above the rest of the working week.
#
# Monday is not noise: the uplift measures 1.061 / 1.064 / 1.065 / 1.070 over
# 63 / 90 / 120 / all days of history, and the difference from Tue-Fri grows
# more significant with every extra sample (t = 2.18, 2.89, 3.48, 3.59). A
# ratio that barely moves as the window widens is a real effect, which is also
# what licenses the longer uplift window below.
#
# These defaults are starting points for a house with no history yet, not this
# one's measured values; `_measured_day_uplifts()` replaces them as soon as
# there is enough data.
MONDAY_UPLIFT_DEFAULT           = 1.06
SATURDAY_UPLIFT_DEFAULT         = 1.15
SUNDAY_UPLIFT_DEFAULT           = 1.05

# The uplifts get their OWN, longer window — 18 whole weeks against the
# profile's 9. They are measuring different things and want different spans.
# The profile is a LEVEL and has to be current, so it tracks the house as it is
# now. An uplift is a RATIO between day types, it reflects the household's
# weekly rhythm rather than the season, and the measurement above shows it
# barely moves as the window widens. Splitting a day out of a bucket costs
# sample size — at 63 days there are only 9 Mondays and the mean carries a
# standard error of +/-0.53 kWh, against +/-0.22 for the 36 Tue-Fri days — so a
# ratio estimated on the short window would trade a 1.3 kWh systematic error
# for a needlessly noisy one. 18 weeks roughly halves that noise and, because
# the ratio is stable, costs nothing in responsiveness.
DAY_UPLIFT_WINDOW_DAYS          = 126   # 18 whole weeks
DAY_UPLIFT_MIN_BASE_DAYS        = 20    # Tue-Fri days needed for a reference at all
DAY_UPLIFT_MIN_DAYS             = 6     # of that particular day, before its own uplift is used
# 5.118.0 (Sunday) / 5.119.0 (Saturday) / 5.120.0 (Monday) / 5.121.0 (Tue-Fri): each
# day's own half-hourly SHAPE, from the inverter's half-hourly records over the
# same 18 weeks as the uplift. The level stays with the uplift; the shape only
# says when in the day it goes.
# Days are shaped in GROUPS, and a group shares one shape measured from all its
# days. Tuesday to Friday are one group because they are not distinguishable:
# measured 27-Sep-2026, each sat 0.02 kWh an hour from the other three on
# average, less than the 0.03 between two halves of its OWN history, so four
# separate shapes would each learn a quarter of the data's noise.
DAY_SHAPE_GROUPS                = ((0,), (1, 2, 3, 4), (5,), (6,))  # Python weekday numbers
SHAPED_WEEKDAYS                 = tuple(sorted(wd for g in DAY_SHAPE_GROUPS for wd in g))
# Each shaped day's level comes from its own _need_scales() entry, which returns
# (tuefri, monday, saturday, sunday).
_NEED_SCALE_INDEX               = {0: 1, 1: 0, 2: 0, 3: 0, 4: 0, 5: 2, 6: 3}
DAY_SHAPE_MIN_DAYS              = 6       # whole, covered days of that weekday before its shape is used
# 5.150.0 (CliveS, 29-Nov-2026): the Sunday routine the planner allows for, as
# (name, hours pref, kWh pref, default hours, default kWh). "washing and tumble drier
# is usually done in the morning and the roast dinner between 13:30/14:00 to
# 15:30/16:00". Measured from the half-hourly records: the two laundry Sundays
# (8 and 15 Nov) drew 3 to 4 kWh over a weekday between 10:30 and 1pm, and the roast
# 1.5 to 3 kWh between 13:30 and 4pm. Settings in Configure; blank hours switch one off.
WEEKLY_ROUTINE_PREFS = (
    ("the washing and drying", "sundayLaundryHours", "sundayLaundryKwh", "09:00-12:00", "3.5"),
    ("the roast",              "sundayRoastHours",   "sundayRoastKwh",   "13:30-16:00", "2.0"),
)
WEEKLY_ROUTINE_WEEKDAY = 6               # Sunday
# Review 06-12-2026: save-time range checks, read by validatePrefsConfigUi.
# (field id, lowest, highest, what the dialog says). Blank passes for every one:
# each reader falls back to its default through _as_float. A number outside the
# range was saved and then USED (an efficiency typed as 0.94 is 0.0094 once it is
# divided by 100; a reserve of 150% can never be met).
_PCT_OF_CHARGE = "Enter a percentage of battery charge between 0 and 100."
PREF_RANGE_CHECKS = (
    ("batteryEfficiency",            50.0, 100.0,
     "Enter the round-trip efficiency as a percentage between 50 and 100 (e.g. 94, not 0.94)."),
    # 0 is refused, on purpose (review 06-12-2026): the planner reads it as a site
    # that can import nothing and defers every plan (flux_strategy._validate needs
    # at least 1 W), it does not read it as "no limit". Blank is the way to say
    # that: _flux_site then plans on the inverter rating, and the verify pass
    # writes no cap to register 40040.
    ("fluxSiteImportLimitKw",         1.0, 100.0,
     "Enter the most the site can import in kW, between 1 and 100 (e.g. 16.0). "
     "0 does not mean no limit: leave the box blank for that."),
    ("fluxReservePct",                0.0, 100.0, _PCT_OF_CHARGE),
    ("winterBufferPct",               0.0, 100.0, _PCT_OF_CHARGE),
    ("batteryHealthCutoff",           0.0, 100.0, _PCT_OF_CHARGE),
    ("powerCutLockoutSocFloor",       0.0, 100.0, _PCT_OF_CHARGE),
    ("powerCutLockoutMinSocPct",      0.0, 100.0, _PCT_OF_CHARGE),
    ("solarOverflowTargetSoc",        0.0, 100.0, _PCT_OF_CHARGE),
    ("solarOverflowMinEndSoc",        0.0, 100.0, _PCT_OF_CHARGE),
    ("solarOverflowBankFirstSoc",     0.0, 100.0, _PCT_OF_CHARGE),
    ("solarOverflowShadowTargetSoc",  0.0, 100.0, _PCT_OF_CHARGE),
    ("stormExportReleasePct",         0.0, 100.0, _PCT_OF_CHARGE),
)
_WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                  "Saturday", "Sunday")
STORM_WATCH_INTERVAL = 7200  # 2 hours
# Octopus announces a new Saving Session at most a few times a day (usually the evening
# before), so hourly is ample — no reason to poll it on the 30-min Octopus-rates cadence.
SAVING_SESSIONS_INTERVAL = 3600  # 1 hour
SAVING_SESSIONS_SOON_INTERVAL = 600   # 10 min once a session is imminent
SAVING_SESSIONS_SOON_HOURS    = 2.0   # how far ahead counts as imminent
# v5.116.0: how often the free-hour credit check runs. CliveS asked for "every
# day"; four times a day costs two small requests each and means a credit posted
# in the morning shows the same day.
FREE_HOUR_CHECK_INTERVAL      = 6 * 3600
# What Octopus billed: kept in this file, owner-only, for /api/bills. The worker looks
# every six hours and asks Octopus once a day (bills.READ_EVERY_S), so a day that failed
# is tried again six hours later. The first look waits until the start is over.
BILLS_FILE           = "octopus_bills.json"
BILLS_CHECK_INTERVAL = 6 * 3600
BILLS_START_WAIT     = 120
# Review 06-12-2026 (finding 77): how often a Pushover that did not go is tried
# again. Half an hour, so a message held through quiet hours arrives soon after
# they end, and a Pushover plugin that is off logs two lines an hour, not 360.
UNSENT_PUSH_RETRY_INTERVAL    = 1800
FREE_HOUR_NOW_RATE_HOURS      = 3     # the rate in force now may price an hour this recent
SESSION_HISTORY_DAYS          = 45    # how far back the Energy page lists results


def _away_seed_profile(daily_kwh):
    """Flat 48-slot half-hourly profile (kWh per slot) for an empty house.

    Flat because the measurement says flat — 1.2x trough to peak over 45 days
    is noise, not a shape.  Used until enough real away readings accumulate,
    and as the permanent fallback for any slot that never fills.

    Guarded like every other config coercion here: a blank, non-numeric or
    absurd value falls back to the documented default rather than raising in
    the middle of a manager evaluation.
    """
    try:
        total = float(daily_kwh)
    except (TypeError, ValueError):
        total = AWAY_DAILY_KWH_DEFAULT
    if not (0.0 < total <= 100.0):
        total = AWAY_DAILY_KWH_DEFAULT
    return [round(total / 48.0, 4)] * 48


PUSHOVER_BODY_CAP = 1024

# How many Axle polls must fail in a row before it is logged as an Error rather
# than a Warning (5.145.1).
VPP_API_ERROR_AFTER_FAILS = 3


def _fit_pushover_body(essential, optional, tail, cap=PUSHOVER_BODY_CAP):
    """Join three groups of lines into a Pushover body that fits the 1024 cap.

    Pushover's free tier truncates SILENTLY above 1024 characters, so a body
    that grows past it loses its end mid-sentence with nothing to say so. The
    VPP summary walked into exactly that when its headline was rewritten into
    plain English (v5.91.0): 1062 characters, and the casualty would have been
    the last line of the Ask Claude prompt.

    Three groups, because they are not equally worth keeping:
      essential  the money -- what was sold, and what it is worth.
      optional   diagnostics, every one of which is in the JSONL anyway.
      tail       the Ask Claude block, which is what makes the file actionable.
    Only OPTIONAL lines are shed, from the bottom up, and the message SAYS how
    many went rather than going quietly shorter. Shedding to nothing and still
    not fitting is possible in principle, so the result is then cut at the end
    of a line and says so in a sentence -- never a silent cut.
    """
    def build(keep, dropped):
        lines = list(essential) + list(optional[:keep])
        if dropped:
            # A sentence, not a bracketed marker (5.145.1).
            lines.append("One more detail is in the file below." if dropped == 1 else
                         f"{_count_words(dropped).capitalize()} more details are "
                         f"in the file below.")
        return "\n".join(lines + list(tail))

    n = len(optional)
    for keep in range(n, -1, -1):
        body = build(keep, n - keep)
        if len(body) <= cap:
            return body
    # The sentence saying details were shed can itself be what does not fit
    # (both warnings in one window, 10-Nov-2026). The essentials and the Ask
    # Claude block matter more than it does, and the file holds every detail.
    body = "\n".join(list(essential) + list(tail))
    if len(body) <= cap:
        return body
    # Even the essentials do not fit: cut those alone. The shed marker points at
    # a file path that would be cut off, and a bare Ask Claude heading is no use.
    closing = "The rest is in the saved file."
    kept = "\n".join(essential)[:cap - len(closing) - 1]
    if "\n" in kept:
        kept = kept[:kept.rindex("\n")]
    return kept.rstrip() + "\n" + closing


PUSHOVER_CUT_CLOSING = "The rest is in the event log."


def _cap_pushover_body(text, cap=PUSHOVER_BODY_CAP):
    """(body, was_cut): a Pushover body that fits the cap, cut at the end of a sentence.

    Review 06-12-2026, finding 22. Pushover drops everything past 1024 characters
    and says nothing, so a long body lost its end mid-word. A body that fits is
    returned as it is. A longer one is cut back to the last whole sentence (or
    line) that fits and ends with a sentence saying where the rest is; the caller
    writes the full text to the event log so that sentence is true.
    """
    text = "" if text is None else str(text)
    if len(text) <= cap:
        return text, False
    room = max(0, cap - len(PUSHOVER_CUT_CLOSING) - 1)
    kept = text[:room]
    if kept.endswith((".", "!", "?")) and text[room:room + 1] in (" ", "\n"):
        cut = len(kept)
    else:
        # The end of the last whole sentence, or failing that the last whole line.
        cut = max([kept.rfind(mark) + 1 for mark in
                   (". ", ".\n", "! ", "!\n", "? ", "?\n")] + [kept.rfind("\n")])
    if cut <= 0:
        cut = kept.rfind(" ")           # no sentence fits: the last whole word
    if cut <= 0:
        cut = len(kept)                 # one unbroken run of characters
    head = kept[:cut].rstrip()
    return (head + " " + PUSHOVER_CUT_CLOSING if head else PUSHOVER_CUT_CLOSING), True


def _remember_ids(existing, new, cap=200):
    """The ids already remembered with the new ones added at the end, oldest dropped.

    Review 06-12-2026, finding 80. The dedupe lists were kept as sets and trimmed
    with list(a_set)[-200:], which drops ids in hash order: past the cap a recent
    id could go and an old one stay, so an upcoming event was announced twice.
    Order is kept here, so what goes is always what was remembered longest ago.
    """
    out, seen = [], set()
    for item in list(existing or []) + list(new or []):
        key = str(item)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out[-cap:] if cap and cap > 0 else out


def _as_float(value, fallback):
    """Coerce a config value to float, returning fallback on blank/None/non-numeric.
    Config textfields come back as strings (blank after a dialog save), so float() must
    be guarded everywhere a pref reaches the battery-evaluate maths. The fallback is
    coerced too: several callers pass a string default ('35.04', '94'), which must never
    leak unconverted into arithmetic (e.g. `_as_float(blank, '94') / 100.0` → TypeError)."""
    try:
        if value not in (None, ""):
            return float(value)
    except (TypeError, ValueError):
        pass
    try:
        return float(fallback)
    except (TypeError, ValueError):
        return fallback


def _as_int(value, fallback):
    """Coerce a config value to int, returning fallback on blank/None/non-numeric.
    The fallback is coerced too so a string default can't leak into arithmetic."""
    try:
        if value not in (None, ""):
            return int(value)
    except (TypeError, ValueError):
        pass
    try:
        return int(fallback)
    except (TypeError, ValueError):
        return fallback


def _need_scales(mon_uplift, sat_uplift, sun_uplift):
    """(tuefri_scale, monday_scale, saturday_scale, sunday_scale) for a profile P.

    P is the blended mean over ALL days, so the four figures must be chosen to
    put the WEEK back where P says it is:
        4*wd + wd*um + wd*us + wd*uu = 7   ->   wd = 7 / (4 + um + us + uu)
    with monday = wd * um, saturday = wd * us, sunday = wd * uu.

    Tue-Fri is the reference bucket and therefore carries no uplift of its own.
    That is what makes the three ratios independent of each other: pulling
    Monday out cannot move Saturday, because neither is measured against a mean
    the other belongs to. v5.105.0 — v5.104.0 was the same algebra over three
    buckets, and v5.90.0 over two.
    """
    def _clamp(u):
        try:
            v = float(u)
        except (TypeError, ValueError):
            v = 1.0
        return max(0.5, min(2.0, v))
    um, us, uu = _clamp(mon_uplift), _clamp(sat_uplift), _clamp(sun_uplift)
    wd = 7.0 / (4.0 + um + us + uu)
    return round(wd, 4), round(wd * um, 4), round(wd * us, 4), round(wd * uu, 4)


def _num_state(key, value, dp):
    """Build a numeric device-state dict that stores the real number (so Indigo's
    history charts it) with a `decimalPlaces` hint so the device UI renders it
    cleanly (e.g. '99.6', not the raw float '99.59999999999999'). We deliberately
    do NOT set an explicit uiValue — that would make the history log a separate
    `<state>_ui` text column. decimalPlaces alone is the idiomatic Indigo pattern
    (matches the first-party Ecowitt etc.). Coercion is guarded."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = 0.0
    return {"key": key, "value": round(v, dp), "decimalPlaces": dp}


def _atomic_write_json(path, data, indent=2):
    """Write JSON atomically: serialise to a sibling temp file, fsync, then
    os.replace() over the target.  A crash mid-write can never truncate the
    destination (matters for the never-pruned daily_history.json)."""
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=indent)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _flux_reserve_pct(owner):
    """The Flux reserve from the settings, as a percentage of the battery.

    A box left blank, or holding something that is not a number, gives the
    house's own reserve (flux_strategy.DEFAULT_RESERVE_PCT, 15) and says so
    once, and again only if the setting is put right and then goes wrong again.
    A setting that has never been saved gives the same figure without comment:
    it is what the dialog would save.
    """
    fallback = _flux_strategy.DEFAULT_RESERVE_PCT
    raw = owner.pluginPrefs.get("fluxReservePct")
    if raw is None:
        return fallback
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = None
    if value is not None and math.isfinite(value):
        owner._flux_reserve_fallback_said = False
        return value
    if not getattr(owner, "_flux_reserve_fallback_said", False):
        owner._flux_reserve_fallback_said = True
        log(f"[Flux] The battery reserve in the plugin's settings is blank or is "
            f"not a number, so the Flux controller is keeping back {fallback:.0f}% "
            f"of the battery, the usual reserve for this house. Enter the reserve "
            f"in the settings to choose another.", level="WARNING")
    return fallback


DEFAULT_MAX_EXPORT_KW = 4.0     # what the Configure dialog starts with


def _max_export_kw(owner):
    """The export limit from the settings, in kW, safe to do sums with.

    Every reader comes through here: the Flux sale, the VPP, the planner and the
    start-up reset read the limit whether "Enable grid export" is ticked or not,
    and the Configure dialog does not check the box while it is hidden (export
    off). So a limit that is blank, not a number, not finite, or outside the
    0.5 kW to 100 kW the dialog allows reads as DEFAULT_MAX_EXPORT_KW (4 kW,
    the figure the dialog starts with), and that is said once, and again only if
    the setting is put right and then goes wrong again. A limit that has never
    been saved gives the same figure without comment.
    """
    raw = owner.pluginPrefs.get("maxExportKw")
    if raw is None:
        return DEFAULT_MAX_EXPORT_KW
    value = None
    if not isinstance(raw, bool):
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = None
    if value is not None and math.isfinite(value) and 0.5 <= value <= 100.0:
        owner._max_export_fallback_said = False
        return value
    if not getattr(owner, "_max_export_fallback_said", False):
        owner._max_export_fallback_said = True
        log(f"[Export] The export limit in the plugin's settings is blank or is not "
            f"a figure between 0.5 kW and 100 kW, so {DEFAULT_MAX_EXPORT_KW:g} kW is "
            f"used, the limit the settings start with. Enter the limit your network "
            f"operator allows in the settings to choose another.", level="WARNING")
    return DEFAULT_MAX_EXPORT_KW


def _write_private_text(path, text):
    """Write a small secret so that nobody else can ever read it.

    The file is made owner-only as it is created (mode 0600 in the open call,
    then set again in case the umask or an old file said otherwise), under a
    name of its own, and moved into place whole. open() followed by chmod left
    it readable by every account on the Mac for a moment, and writing over a
    file that already existed kept that file's wider mode. One write may take only
    part of the text (a disk that is nearly full), so it goes on until all of it is
    out, and a file cut short never takes the place of a good one. Raises OSError.
    """
    tmp = f"{path}.{os.getpid()}.new"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
            left = str(text).encode("utf-8")
            while left:
                written = os.write(fd, left)
                if not written:
                    raise OSError("nothing more could be written")
                left = left[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def analyse_pack_balance(avg_c, max_c, min_c, packs=4, outlier_c=2.0):
    """Infer how the battery packs differ, from the three aggregates the
    inverter actually publishes. Pure — the test seam.

    WHY THIS EXISTS: this inverter's Modbus exposes NO per-pack registers
    (probed register by register 13-08-2026 across the inverter and plant
    spaces — every battery figure is an average or a max/min across
    clusters). But max, min AND mean over N identical packs still bound the
    distribution: the other N-2 packs must average
        (mean*N - max - min) / (N - 2)
    so whichever end sits furthest from that middle is the odd one out. With
    four packs that is enough to say "one is running hot" — which the plant
    average alone can never show, because it is exactly what an average
    hides.

    Returns None when the inputs cannot support the inference, rather than a
    confident answer built on nothing:
      * any figure missing
      * fewer than 3 packs (nothing to be an outlier FROM)
      * a middle that falls outside [min, max] — arithmetically impossible,
        so the mean is not the mean of these packs and every conclusion
        drawn from it would be fiction

    verdict: "even" | "one_hot" | "one_cold". Only claims an outlier when
    that end is at least outlier_c away from the middle AND at least twice
    as far as the other end — one warm pack in a tight group is not news.
    """
    try:
        avg = float(avg_c); hi = float(max_c); lo = float(min_c)
        n = int(packs)
    except (TypeError, ValueError):
        return None
    if n < 3 or hi < lo:
        return None
    middle = (avg * n - hi - lo) / (n - 2)
    if middle < lo - 0.05 or middle > hi + 0.05:
        return None                      # the aggregates disagree — say nothing
    hot_gap = hi - middle
    cold_gap = middle - lo
    verdict = "even"
    if hot_gap >= outlier_c and hot_gap >= cold_gap * 2:
        verdict = "one_hot"
    elif cold_gap >= outlier_c and cold_gap >= hot_gap * 2:
        verdict = "one_cold"
    return {
        "spread_c":   round(hi - lo, 1),
        "middle_c":   round(middle, 1),
        "hot_gap_c":  round(hot_gap, 1),
        "cold_gap_c": round(cold_gap, 1),
        "verdict":    verdict,
        "packs":      n,
    }


def _parse_pv_string_labels(raw, count):
    """Parse the pvStringLabels pref into exactly `count` label dicts.

    Format: comma-separated names, each optionally carrying that string's kWp
    after a colon — "South:4.275, East:4.275, West:2.85, NE:2.85". Blank or
    short input pads with PV1..PVn, so the dashboards always get one label per
    reported string and an unnamed install reads PV1-PV4 rather than nothing.
    kWp is optional because the string→roof mapping is unknown until a clear
    day names the curves; a junk kWp becomes None, never a dropped label.
    Pure — the test seam."""
    out = []
    for part in str(raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            name, _, kwp_txt = part.partition(":")
            name = name.strip()
            try:
                kwp = float(kwp_txt.strip())
            except (TypeError, ValueError):
                kwp = None
        else:
            name, kwp = part, None
        out.append({"label": (name or f"PV{len(out) + 1}")[:20], "kwp": kwp})
    while len(out) < count:
        out.append({"label": f"PV{len(out) + 1}", "kwp": None})
    return out[:count]


ENERGY_VAR_INTERVAL  = 1800  # 30 minutes — write running totals to Indigo variables
ENERGY_VARS_RETRY_INTERVAL = 60  # a failed variables write is tried again this soon

# Storm-level hierarchy (mirrors storm_watch._LEVELS)
STORM_LEVELS = ["none", "yellow", "amber", "red"]

# Met Office region the second storm source reads (storm_watch.check_met_office_level).
# Set for this house; the Configure field "metOfficeRegion" overrides it, and a blank
# field turns the second source off.
MET_OFFICE_REGION_DEFAULT = "North East England"


def _storm_level_active(level):
    """True for a yellow, amber or red storm level; "none", "clear" and blank are not."""
    return str(level or "").lower() not in ("", "none", "clear")


def _zone_name(when_utc):
    """"GMT" or "BST" for a moment, for log lines (5.142.0: two said "BST" all year)."""
    try:
        return when_utc.astimezone(_london_tz()).tzname() or "UK time"
    except Exception:                                   # noqa: BLE001
        return "UK time"


def _spoken_c(value):
    """"4.4 degrees" for a log line, or "an unknown temperature"."""
    try:
        return f"{float(value):.1f} degrees"
    except (TypeError, ValueError):
        return "an unknown temperature"


def _flux_cheap_window_open(now_utc=None):
    """True while the Flux cheap window (02:00-05:00 London) is open."""
    try:
        return bool(_flux_strategy.in_window(
            now_utc or datetime.now(timezone.utc), _london_tz(),
            _flux_strategy.FLUX_CHEAP_START, _flux_strategy.FLUX_CHEAP_END))
    except Exception:                                    # noqa: BLE001
        return False


def _combine_storm_sources(ma, mo):
    """(level, reason) for the higher of MeteoAlarm and the Met Office.

    ma and mo are (level, reason) pairs from the two checks, or None when that
    source was not asked (no Met Office region). A level of None means that
    source could not be read: the other source decides, and when neither can be
    read the result stays None so the caller holds the previous level.
    """
    sources = [(name, pair) for name, pair in (("MeteoAlarm", ma), ("Met Office", mo))
               if pair is not None]
    readable = [(name, lvl, why) for name, (lvl, why) in sources if lvl is not None]
    if not readable:
        return None, " | ".join(why for _name, (_lvl, why) in sources)
    _name, level, reason = max(readable, key=lambda r: STORM_LEVELS.index(r[1]))
    return level, reason

# Storm reserve SOC — the minimum the battery is held at during a warning so the
# house can ride out a power cut. CliveS's decision (26-Jun-2026): a FLAT 50% for
# ALL levels (yellow/amber/red). The overnight resilience-buffer import tops the
# battery up to this floor ONLY when below it and ONLY on a flat-rate tariff —
# above 50% there is no storm-driven grid charging (a 50% reserve is enough
# resilience; charging higher from the grid wastes money and self-sufficiency).
# Both constants are deliberately equal — kept separate only so a future user
# could re-differentiate severity without restructuring.
STORM_SOC_YELLOW = 50.0
STORM_SOC_AMBER  = 50.0

# Consecutive failed MeteoAlarm polls tolerated while HOLDING a previous storm
# level before decaying to "none" (poll cadence ~2h → 12 ≈ 24h; any real Met
# Office warning has expired by then). A failed poll is "unknown", never
# all-clear — see _check_storm_watch.
STORM_POLL_FAIL_LIMIT = 12
# 5.152.4: checks in a row with MeteoAlarm unreadable (and the Met Office readable)
# before that is a Warning. Until then it is one ordinary line.
STORM_MA_WARN_AFTER = 6

# Storm export-suppression release point. The storm override holds export off so
# the battery banks kWh ahead of a possible power cut — but ONLY while it is still
# filling toward the reserve. At/above this SOC the reserve is effectively in, and
# continuing to suppress export banks nothing extra: it just rams the battery to
# 100% (charging takes priority over export in self-consumption), which then clips
# every watt of PV above the 4 kW DNO export cap. Releasing here lets Solar Overflow
# take over — it throttles the charge and pushes the surplus out at the full export
# cap, so the battery creeps up slowly with headroom to spare instead of slamming
# full and curtailing. Mirrors POWER_CUT_LOCKOUT_SOC_FLOOR, which solves the
# identical "near-full battery clips solar" problem for the post-cut lockout.
STORM_EXPORT_RELEASE_PCT = 85.0

# Power cut lockout: suppress export for this many hours after grid is restored
POWER_CUT_LOCKOUT_HOURS = 4.0
# During that window, hold the export ban ONLY while SOC is below this floor.
# Above it, let export resume so flood-prevention can shed surplus — otherwise a
# near-full battery (e.g. 92%) under good solar would hit 100% and clip generation
# we could have exported. Below the floor there is no flood risk, so the
# precaution holds.
POWER_CUT_LOCKOUT_SOC_FLOOR = 85.0

# v5.50.0 — second, STRICTLY-ADDITIONAL release condition for the lockout (see
# _solar_refill_releases_lockout). A flat SOC floor cannot tell a January night
# from a July morning: on 20-Jul-2026 a 109-SECOND grid blip at 05:25 armed the
# lockout at SOC 75.6%, and export stayed off until 07:36 while the battery
# climbed to the 85% floor. Those ~3.3 kWh were all exportable under the 4 kW DNO
# cap at the time, and banking them instead cost us the afternoon headroom that
# would otherwise have absorbed the above-cap peak — so the lockout converted
# exportable morning kWh into afternoon curtailment. The overnight optimiser had
# already computed the day's actual power-cut resilience minimum as 10%.
#
# Never release on the strength of a forecast below this SOC, however good the day
# looks — a nearly-empty battery is not a resilience reserve, and the whole point
# of the lockout is that the grid has just proved itself unreliable.
POWER_CUT_LOCKOUT_MIN_SOC_PCT = 50.0
# Today's remaining surplus must exceed the gap-to-floor by this factor before we
# trust it. remaining_solar_kwh is already bias-corrected (battery_manager applies
# snapshot.bias_factor), so this is belt-and-braces on a calibrated figure rather
# than a hedge against raw forecast optimism.
POWER_CUT_LOCKOUT_REFILL_MARGIN = 1.25


def _export_locked_out(within_window, soc_pct, soc_floor):
    """Pure decision: should export be suppressed by the post-power-cut lockout?

    Suppress while inside the post-restore window AND the battery is below the
    SOC floor. At/above the floor, allow export (flood-prevention protects the
    solar). An unknown SOC fails safe (suppress) — the lockout must never
    fail-open. Returns True = export suppressed.
    """
    if not within_window:
        return False
    if soc_pct is None:
        return True
    return soc_pct < soc_floor


PV_EXPECTED_MIN_W = 200


def _forecast_peak_w_for_window(hourly, start_local, end_local):
    """Peak FORECAST watts across the local hours a window touches.

    `hourly` is the raw {"YYYY-MM-DD HH:MM:SS": watts} p50 bucket dict. Returns
    None when the window's hours are simply not in the forecast - unknown is a
    third answer here and must not be mistaken for zero.

    Deliberately the RAW p50 rather than the bias-corrected figure: raw runs
    high on this site (overall factor 0.883), and over-stating the expectation
    makes the guard below LESS willing to excuse a zero, which is the safe
    direction for a check whose whole job is catching a shut-down MPPT.
    """
    if not hourly or start_local is None or end_local is None:
        return None
    try:
        first = start_local.replace(minute=0, second=0, microsecond=0)
        last  = end_local.replace(minute=0, second=0, microsecond=0)
    except AttributeError:
        return None

    peak, seen = 0.0, False
    for slot, watts in hourly.items():
        try:
            slot_dt = datetime.strptime(str(slot), "%Y-%m-%d %H:%M:%S")
        except (ValueError, TypeError):
            continue
        if first.tzinfo is not None:
            slot_dt = _london_localise(slot_dt) or slot_dt
        try:
            if not (first <= slot_dt <= last):
                continue
        except TypeError:
            continue
        seen = True
        try:
            peak = max(peak, float(watts))
        except (TypeError, ValueError):
            continue
    return peak if seen else None


def _solar_refill_releases_lockout(is_daytime, soc_pct, min_soc_pct, battery_kwh,
                                   floor_kwh, remaining_solar_kwh, home_to_dusk_kwh,
                                   margin=POWER_CUT_LOCKOUT_REFILL_MARGIN):
    """Pure decision: does today's own solar make the lockout reserve self-refilling?

    Returns True when the day's remaining generation (net of house load to dusk)
    comfortably covers the gap between where the battery is now and the lockout
    SOC floor. In that case holding export off banks NOTHING the sun wasn't going
    to deliver anyway — it just risks driving the battery to 100% and clipping
    every watt above the DNO export cap. This is a release-EARLY condition only:
    the caller ORs it with the flat SOC floor, so it can never hold export off for
    longer than the floor alone would.

    Deliberately expressed in kWh rather than as an SOC percentage: an SOC-space
    formulation like `projected_dusk_pct >= floor_pct * margin` is unsatisfiable
    whenever `floor_pct * margin > 100` (85 * 1.25 = 106), because the projection
    is capped at the battery's physical capacity.

    Fail-safe in the same direction as _export_locked_out — night, unknown SOC, or
    a battery below min_soc_pct all return False, which HOLDS the lockout.

    NOT used by the storm override, which solves the same clipping problem via
    STORM_EXPORT_RELEASE_PCT. That is deliberate: a storm forecast means the solar
    may not arrive at all, so releasing export because a forecast looks good is
    exactly the wrong call there. Do not "restore symmetry" between the two.
    """
    if not is_daytime or soc_pct is None:
        return False
    if soc_pct < min_soc_pct:
        return False
    needed = max(0.0, floor_kwh - battery_kwh)
    if needed <= 0.0:
        return True          # already at/above the floor — nothing left to bank
    surplus = max(0.0, remaining_solar_kwh - home_to_dusk_kwh)
    return surplus >= needed * margin


def _backup_runtime_hours(soc_pct, floor_pct, capacity_kwh, home_w):
    """Pure: hours the battery could carry the house at the load it is drawing now.

    Usable energy is everything above the inverter's discharge cutoff — below that
    it stops, so counting it would overstate the backup. Returns None when the
    answer is unknowable rather than guessing: no SOC reading, no house load, a
    zero or negative load (the meter dropping out mid-outage), or a nonsense
    capacity. A caller that gets None should say nothing about runtime.

    This is a snapshot at the CURRENT load, not a forecast — the house will draw
    differently over the next few hours, and on a bright day the panels keep the
    battery topped up. It is the same simple figure the dashboard shows, which
    matters: two places quoting the same number should compute it the same way.
    """
    if soc_pct is None or home_w is None:
        return None
    try:
        soc      = float(soc_pct)
        floor    = float(floor_pct)
        capacity = float(capacity_kwh)
        load_w   = float(home_w)
    except (TypeError, ValueError):
        return None
    if capacity <= 0.0 or load_w <= 0.0:
        return None
    usable_kwh = max(0.0, soc - floor) / 100.0 * capacity
    return usable_kwh / (load_w / 1000.0)


def _format_runtime(hours):
    """Pure: turn a backup-runtime figure into something readable on a phone.

    Minutes under the hour, one decimal up to half a day, whole hours to two
    days, then days. Capped at "10+ days" because past that the number is
    meaningless — the load will have changed many times over.
    """
    if hours is None:
        return None
    try:
        h = float(hours)
    except (TypeError, ValueError):
        return None
    if h <= 0.0:
        return None
    if h >= 240.0:
        return "10+ days"
    if h < 1.0:
        return f"{h * 60:.0f} minutes"
    if h < 12.0:
        return f"{h:.1f} hours"
    if h < 48.0:
        return f"{h:.0f} hours"
    return f"{h / 24:.1f} days"


def _flux_sale_after_cut(end, now, storm=False):
    """Pure: one sentence on what a power cut's hold does to today's Flux sale, or ""
    when that sale is over. Both are London times.

    The supervisor stands aside until the hold ends whatever the battery holds
    (_flux_other_owner) and for the stand-down after it, so what matters is where
    that falls. It stands aside for a storm warning too (`storm`), and nobody knows
    when that will be lifted.
    """
    end = end + timedelta(seconds=FLUX_PREEMPT_COOLDOWN_S)
    opens, closes = (now.replace(hour=wall.hour, minute=wall.minute, second=0, microsecond=0)
                     for wall in (_flux_strategy.FLUX_PEAK_START, _flux_strategy.FLUX_PEAK_END))
    if now >= closes:
        return ""
    if end >= closes:
        return (f"There will be no more Flux selling today, because its hours end at "
                f"{_clock_words(closes)}.")
    if storm:
        return "This evening's Flux sale has to wait for the storm warning to end as well."
    if end <= opens:
        return "This evening's Flux sale is not affected."
    return (f"This evening's Flux sale cannot start before {_clock_words(end)}, "
            f"however full the battery is.")


def _lockout_message(export_enabled, lockout_end_local, soc_floor_pct, outlook=None,
                     flux_sale="", min_soc_pct=None, storm_release_pct=None):
    """Pure: one plain sentence on what the export lockout is doing after a restore.

    Must name BOTH ways the lockout ends, or an early resume on the solar rule
    reads as a fault — which is exactly what happened on 26-Jul-2026, when export
    restarted at 74% after a message promising 85%. Returns None when there is
    nothing to say, so the caller can leave the paragraph out entirely.

    `outlook` is the answer to "will today's solar refill the reserve?" worked out
    at send time — a dict of {releases, surplus_kwh, needed_kwh, is_daytime} — or
    None when it could not be worked out. Given one, the message SAYS which way it
    has gone and shows the two figures, rather than leaving the reader to wonder
    which of the two rules will apply to them. It is still a forecast, so it is
    phrased as what the plugin thinks now and re-checks every minute — never as a
    promise. Without an outlook it falls back to naming both rules and no more.

    5.154.3: it did promise, though. On 22-12-2026 it said export "should restart
    within the minute" on 0.6 kWh spare against 0.6 needed, and the next check said
    no. Only spare solar can go sooner. `flux_sale` is the sentence on the Flux sale,
    which waits for the whole window (_flux_sale_after_cut), or "". It also said
    export "stands until the battery reaches 85%" of a battery at 92%, where nothing
    is held off, and called enough solar too little when the battery was under
    `min_soc_pct`, below which the solar rule never applies. With a storm warning in
    force the day's sun ends nothing (_apply_storm_override), only the battery's
    level does: `storm_release_pct`, or None with no warning.
    """
    if not export_enabled:
        return "Export is switched off in the plugin settings, so nothing is being held back."
    if not lockout_end_local:
        return None

    head = f"Export is held off until {lockout_end_local} as a precaution."
    sale = f" {flux_sale}" if flux_sale else ""
    if storm_release_pct is not None:
        level = max(soc_floor_pct, storm_release_pct)
        return (f"Until {lockout_end_local}, and for as long as the storm warning lasts, spare "
                f"solar is sold only while the battery is at {level:.0f}% or more.{sale}")
    if not outlook:
        return (f"{head} It restarts early if the battery reaches {soc_floor_pct:.0f}%, "
                f"or if today's solar can refill it to that on its own.{sale}")

    surplus = outlook.get("surplus_kwh")
    needed  = outlook.get("needed_kwh")
    figures = ""
    enough  = False
    if surplus is not None and needed is not None:
        figures = f" ({surplus:.1f} kWh spare against the {needed:.1f} kWh needed)"
        enough  = surplus >= needed
        if needed <= 0:             # at the floor or over it (_export_locked_out)
            return (f"With the battery at {soc_floor_pct:.0f}% or more, spare solar can still "
                    f"be sold. If it drops below that, export is held off until "
                    f"{lockout_end_local} as a precaution.{sale}")

    if outlook.get("releases"):
        return (f"{head} But today's solar should refill the battery to {soc_floor_pct:.0f}% "
                f"on its own{figures}, so selling spare solar may restart sooner. It "
                f"re-checks every minute.{sale}")
    if not outlook.get("is_daytime"):
        return (f"{head} There is no solar left today to refill the battery any sooner, "
                f"so that stands unless the battery reaches {soc_floor_pct:.0f}% "
                f"first.{sale}")
    if enough and min_soc_pct is not None:
        return (f"{head} Today's solar should refill the battery to {soc_floor_pct:.0f}% on "
                f"its own{figures}, but the plugin does not go by that until the battery "
                f"reaches {min_soc_pct:.0f}%. It re-checks every minute.{sale}")
    return (f"{head} Today's solar is not enough to refill the battery to "
            f"{soc_floor_pct:.0f}% yet{figures}, so that stands unless the battery gets "
            f"there first or the forecast improves. It re-checks every minute.{sale}")


# VPP state machine values
VPP_IDLE         = "idle"
VPP_ANNOUNCED    = "announced"
VPP_PRE_CHARGING = "pre_charging"
VPP_ACTIVE       = "active"

# Axle VPP SOC calculation constants (from SigenergySolar)
VPP_DISCHARGE_EFFICIENCY  = 0.97
BATTERY_CAPACITY_KWH      = 35.04

# Fallback export rate, pence per kWh, used only when no live or per-day rate is
# known (Octopus Outgoing flat 12p, live here since 26-Mar-2026). It was written
# out as a bare 12.0 in nine places, so a tariff change meant finding all nine.
# Defined once, in economics.py; battery_manager.py reads the same one.
from economics import DEFAULT_EXPORT_RATE_P  # noqa: E402


def _serialise_vpp_event(event):
    """Serialise an Axle VPP event dict to JSON-safe primitives.

    datetimes -> ISO-8601 strings; the `raw` API blob is dropped (not needed to
    resume a window). Returns None for a falsy event. Pure — unit-tested.
    """
    if not event:
        return None

    def _iso(v):
        return v.isoformat() if hasattr(v, "isoformat") else v

    return {
        "start_time":            _iso(event.get("start_time")),
        "end_time":              _iso(event.get("end_time")),
        "import_export":         event.get("import_export", "export"),
        "duration_hrs":          event.get("duration_hrs"),
        "forecast_dispatch_kwh": event.get("forecast_dispatch_kwh"),
        "estimated_revenue_p":   event.get("estimated_revenue_p"),
    }


def _deserialise_vpp_event(d):
    """Inverse of _serialise_vpp_event — ISO strings back to tz-aware UTC datetimes.

    Returns None when start/end are missing or unparseable, so a corrupt payload
    can never resurrect a dangling VPP state. Pure — unit-tested.
    """
    if not d:
        return None
    try:
        start = datetime.fromisoformat(d["start_time"])
        end   = datetime.fromisoformat(d["end_time"])
    except (KeyError, TypeError, ValueError):
        return None
    # The VPP state machine works in UTC end-to-end — normalise both ends.
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    start = start.astimezone(timezone.utc)
    end   = end.astimezone(timezone.utc)
    return {
        "start_time":            start,
        "end_time":              end,
        "import_export":         d.get("import_export", "export"),
        "duration_hrs":          d.get("duration_hrs")
                                 or (end - start).total_seconds() / 3600.0,
        "forecast_dispatch_kwh": d.get("forecast_dispatch_kwh"),
        "estimated_revenue_p":   d.get("estimated_revenue_p"),
    }


def _vpp_resume_decision(vpp_state, event, now, tail_minutes=2):
    """Decide how to handle a persisted VPP window found on restart.

    Returns:
        "idle"   — nothing to resume (state IDLE or no usable event)
        "ended"  — the window closed while the plugin was down; clean up hardware
        "resume" — the window is still open; restore the state machine

    Pure decision function (no side effects) so the restart contract is
    unit-tested without Indigo or hardware.
    """
    if vpp_state == VPP_IDLE or not event:
        return "idle"
    end_time = event.get("end_time")
    if end_time is None:
        return "idle"
    if now >= end_time + timedelta(minutes=tail_minutes):
        return "ended"
    return "resume"


def _vpp_export_anchor_after_midnight(old_start_kwh, pre_reset_total_kwh):
    """New vpp_export_start_kwh when the daily export counter resets mid-window.

    The window's export figure is (grid_export_daily_kwh - start anchor). The
    midnight rollover zeroes the counter, so a window spanning midnight would
    settle NEGATIVE — logged, written to the JSONL, pushed to the device states
    and the Pushover as e.g. "-3.90 kWh exported" (v5.57.0; latent since v5.28.0,
    never hit because Axle has only ever sent within-day windows).

    Re-basing the anchor to (old_start - pre_reset_total) keeps the delta exact:
    the export banked before midnight is (pre_reset_total - old_start), and the
    new day's counter T then yields T - (old_start - pre_reset_total)
    = (pre_reset_total - old_start) + T. Pure so the arithmetic is unit-tested.
    """
    return old_start_kwh - pre_reset_total_kwh


# ============================================================
# Plugin log file (daily rotation, 14-day retention)
# ============================================================

_plugin_log_fh   = None
_plugin_log_date = None

def _ensure_plugin_log(data_dir):
    """Open (or rotate) the daily plugin log file in data_dir/logs/."""
    global _plugin_log_fh, _plugin_log_date
    today = datetime.now().strftime("%Y-%m-%d")
    if _plugin_log_date == today and _plugin_log_fh is not None:
        return  # already open for today
    # Close previous file if open
    if _plugin_log_fh is not None:
        try:
            _plugin_log_fh.close()
        except Exception:
            pass
    # The plugin's own log file is a convenience, and nothing that goes wrong
    # with it may raise (review 06-12-2026): this is the first line of startup()
    # and the first stage of every tick, so a logs folder that could not be made
    # (a file of that name, a lost permission) stopped the plugin starting, or
    # stopped every control stage. Without the file, log() still writes to the
    # Indigo event log, and the tick tries the folder again in an hour.
    _plugin_log_fh = None
    try:
        log_dir  = os.path.join(data_dir, "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, f"{today}.log")
        _plugin_log_fh = open(log_path, "a", encoding="utf-8")  # noqa: SIM115
    except Exception as exc:                            # noqa: BLE001
        _plugin_log_fh = None
        try:
            indigo.server.log(
                f"[Log] The plugin's own log file could not be opened ({exc!r}); "
                f"lines go to the event log only until it can be",
                level=logging.WARNING)
        except Exception:                               # noqa: BLE001
            pass
        return
    _plugin_log_date = today
    # Purge log files older than 14 days
    cutoff = datetime.now() - timedelta(days=14)
    try:
        for fname in os.listdir(log_dir):
            if fname.endswith(".log") and len(fname) == 14:
                try:
                    fdate = datetime.strptime(fname[:10], "%Y-%m-%d")
                    if fdate < cutoff:
                        os.remove(os.path.join(log_dir, fname))
                except (ValueError, OSError):
                    pass
    except OSError:
        pass


import logging


_LOG_LEVELS = {
    "DEBUG":   logging.DEBUG,
    "INFO":    logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR":   logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


def _lvl(level):
    """Map a level NAME to a Python logging int.

    indigo.server.log(level=...) wants an int. A STRING is silently ignored
    and the line logs as plain Info, which hid every WARNING and ERROR raised
    through log() until this was corrected (21-07-2026).
    """
    if isinstance(level, int):
        return level
    return _LOG_LEVELS.get(str(level).upper(), logging.INFO)


def _write_plugin_log(ts, message, level):
    """Append one line to the plugin's own daily log file. Best-effort."""
    if _plugin_log_fh is None:
        return
    try:
        _plugin_log_fh.write(f"{ts} [{level:<7}] {message}\n")
        _plugin_log_fh.flush()
    except Exception:
        pass


def log(message, level="INFO"):
    """Custom log function — writes to Indigo event log and daily plugin log file."""
    ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    indigo.server.log(f"[{ts}] {message}", level=_lvl(level))
    _write_plugin_log(ts, message, level)


def vpp_log(message, level="INFO", event=False):
    """VPP narration: the plugin's OWN log file, and NOT the Indigo event log.

    There is a lot of it and there is going to be more - a line for every
    announcement, pre-charge step, mode change, ledger write and summary, once
    per event, for ever. CliveS asked for it out of the event log on 06-Sep-2026
    and he was right: the event log is the estate's dashboard, not this plugin's
    diary. Nothing is lost. Every line still lands in the plugin's own daily
    file, which is where you go when you want the narrative.

    FAULTS ARE THE EXCEPTION and still reach the event log, because that is the
    only place Log_Error_Watch.py can see them, and a VPP failure nothing
    surfaces is exactly the silence the ledger and API guards exist to end.
    Making that decision here, once, is the point of the wrapper - the
    alternative was 69 separate judgements at the call sites, which is 69
    chances to put a fault somewhere nobody reads.

    `event=True` forces one INFO line to the event log anyway. It exists for
    RECOVERY messages: their warning half went to the event log, so sending the
    all-clear only to the plugin's file would leave the event log's last word on
    the subject an error, which reads as still broken. Marking them this way -
    rather than calling log() directly - keeps the rule absolute, so the guard
    in test_plugin can demand that EVERY [VPP] line goes through here.
    """
    if event or _lvl(level) >= logging.WARNING:
        log(message, level)
        return
    _write_plugin_log(datetime.now().strftime("%H:%M:%S.%f")[:-3], message, level)


# Latch so a missing tz database is reported ONCE, not on every 60-second
# evaluate. A plain module global is unreliable inside plugin callbacks, so the
# house idiom is a mutable container.
_TZ_WARN_STATE = {"warned": False}


def _warn_no_tzdb():
    """Report — loudly, once — that Europe/London could not be resolved.

    Every local-time answer in this module is a decision input: tariff windows,
    the midnight rollover, dawn/dusk, the VPP daytime/dark mode choice. The old
    code met a missing tz database with `except: carry on in UTC`, which is an
    answer an hour wrong for the eight months of BST with nothing logged. Degrade
    visibly instead. In practice unreachable — zoneinfo is stdlib from 3.9, so
    this survives a Contents/Packages wipe that would take pytz with it.
    """
    if _TZ_WARN_STATE["warned"]:
        return
    _TZ_WARN_STATE["warned"] = True
    log("No Europe/London time zone available (neither zoneinfo nor pytz) - "
        "local times are falling back to UTC and will be an hour out during "
        "BST. Tariff windows, midnight rollover and VPP daytime/dark detection "
        "are all affected.", level="ERROR")


def _london_now():
    """Current time as an AWARE Europe/London datetime.

    The single entry point for "what is the local time now" in this module.
    """
    tz = _london_tz()
    if tz is None:
        _warn_no_tzdb()
        return datetime.now(timezone.utc)
    return datetime.now(timezone.utc).astimezone(tz)


def _london_wall_clock():
    """The time on a London clock now, as a NAIVE datetime, for labels.

    The half-hourly rows and the peak-solar time are labelled in local time and
    read back beside day boundaries that are London's (review 06-12-2026). They
    used datetime.now(), which is the host's zone: the same thing on this Mac,
    an hour or more out on a host set to anything else. With no time zone data
    the host's clock is all there is, so it is used and said (once).
    """
    tz = _london_tz()
    if tz is None:
        _warn_no_tzdb()
        return datetime.now()
    return datetime.now(timezone.utc).astimezone(tz).replace(tzinfo=None)


def _london_today():
    """Today's date in Europe/London."""
    return _london_now().date()


def _tou_band_now(tou, now_local=None):
    """Which band a time-of-use tariff is in right now: "cheap" | "peak" | "standard".

    Compared in LOCAL wall time, because that is what the windows are quoted in —
    octopus_api derives `cheap_start`/`cheap_end` from the published rates and
    stores them as local "HH:MM". Comparing a UTC clock against them would be an
    hour out for the eight months of BST, which is the mistake the Go window
    carried from v5.47.0 to v5.60.0.

    A window that wraps past midnight (Go's 00:30-05:30 does not, but iFlux's
    19:00-16:00 does) is handled by the wrap branch rather than a naive
    start <= t < end.
    """
    if not tou:
        return "standard"
    local = now_local or _london_now()
    hhmm  = local.strftime("%H:%M")

    def _inside(start, end):
        if not start or not end or start == end:
            return False
        return (start <= hhmm < end) if start < end else (hhmm >= start or hhmm < end)

    if _inside(tou.get("peak_start"), tou.get("peak_end")):
        return "peak"
    if _inside(tou.get("cheap_start"), tou.get("cheap_end")):
        return "cheap"
    return "standard"


# (tariff key, London date) pairs already announced, so the fixed-window fallback
# speaks once a day however often the manager rebuilds its tariff data.
_FIXED_WINDOW_NOTED = set()


def _note_fixed_window(tariff_key, window):
    """Say, once a day, that a fixed-band tariff is planning on its clock times
    because Octopus has not supplied rates since this plugin started."""
    mark = (tariff_key, _london_today().isoformat())
    if mark in _FIXED_WINDOW_NOTED:
        return
    _FIXED_WINDOW_NOTED.add(mark)
    log(f"[Octopus] No {tariff_key} rates have arrived yet, so planning on its fixed "
        f"{window['cheap_start']} to {window['cheap_end']} cheap window. The prices "
        f"follow when Octopus answers.")


def _tou_rate_now_p(tou, now_local=None):
    """The published price a time-of-use tariff charges right now, or None.

    None when that band has no published price — absent, not zero and not
    another band's price.
    """
    band = _tou_band_now(tou, now_local)
    return (tou or {}).get({"peak": "peak_p", "cheap": "cheap_p"}.get(band, "standard_p"))


def _local_time(dt, fmt="%H:%M"):
    """Format a UTC-aware datetime in Europe/London local time (BST/GMT).

    All datetimes from the Axle API and VPP state machine are UTC-aware.
    Displaying them without conversion shows UTC, which is 1 hour behind
    BST during British Summer Time (late March — late October).

    A naive datetime is formatted as-is: callers holding naive values treat them
    as already-local, and stamping a zone on one would invent information.
    """
    if _london_tz() is None:
        _warn_no_tzdb()
        return dt.strftime(fmt)
    return _to_london(dt).strftime(fmt)


def _local_today_str():
    """Return today's date (YYYY-MM-DD) in Europe/London, matching _check_midnight.

    The midnight rollover and the accumulator save both stamp today_date in
    Europe/London. The initialiser and the on-disk accumulator restore must use
    the SAME basis — a naive datetime.now() on a UTC-hosted server is the previous
    day for the first hour after local midnight in BST, which would make the loader
    reject (and silently drop) a fresh day's accumulators on a restart in that window.
    """
    return _london_today().strftime("%Y-%m-%d")


def _snapshot_in_window(rec, event, slack_mins=15):
    """True if a JSONL snapshot belongs to `event`'s window.

    Pure and defensive — used by the post-event summariser so one window's
    readings can never be attributed to another. The driver runs T-2min to
    end+2min, so the bound is the window plus a generous `slack_mins` either
    side: a legitimate lead/trail sample is always kept, while a snapshot from
    an entirely different day (11-Aug-2026: elapsed -1288 min) is rejected.

    An UNKNOWN elapsed or duration returns True — dropping a reading we cannot
    place would silently shrink the summary, which is the worse error.
    """
    try:
        elapsed = float(rec.get("event_elapsed_secs"))
    except (TypeError, ValueError):
        return True
    try:
        duration_hrs = float((event or {}).get("duration_hrs") or 0.0)
    except (TypeError, ValueError):
        duration_hrs = 0.0
    if duration_hrs <= 0:
        return True
    slack = slack_mins * 60.0
    return -slack <= elapsed <= duration_hrs * 3600.0 + slack


def _day_group_words(group):
    """("Tuesdays to Fridays", "of those days") / ("Mondays", "Mondays") for a log line."""
    names = [_WEEKDAY_NAMES[wd] + "s" for wd in group]
    if len(names) == 1:
        return names[0], names[0]
    return f"{names[0]} to {names[-1]}", "of those days"


def _clock_words(dt):
    """6pm, 6:30pm, midday, midnight: a time as a person says it."""
    if dt.hour == 12 and dt.minute == 0:
        return "midday"
    if dt.hour == 0 and dt.minute == 0:
        return "midnight"
    hour = dt.hour % 12 or 12
    suffix = "am" if dt.hour < 12 else "pm"
    return f"{hour}{suffix}" if dt.minute == 0 else f"{hour}:{dt.minute:02d}{suffix}"


def _session_day_words(start_local, now_utc):
    """today / tonight / tomorrow / on Saturday 20 September."""
    try:
        today = now_utc.astimezone(start_local.tzinfo).date() if start_local.tzinfo else now_utc.date()
        days = (start_local.date() - today).days
    except Exception:                                    # noqa: BLE001
        days = None
    if days == 0:
        return "tonight" if start_local.hour >= 17 else "today"
    if days == 1:
        return "tomorrow"
    return f"on {start_local.strftime('%A')} {start_local.day} {start_local.strftime('%B')}"


def _session_span_words(start_local, end_local):
    if end_local is None:
        return f"at {_clock_words(start_local)}"
    return f"from {_clock_words(start_local)} to {_clock_words(end_local)}"


def _duration_words(seconds):
    """83 seconds, 4 minutes, 1 hour and 20 minutes: a length of time as a person
    says it. "" when the figure is missing or makes no sense."""
    try:
        s = float(seconds)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(s) or s < 0:
        return ""
    # Rounded first, then sorted into seconds or minutes: 119.6 read
    # "120 seconds" when the test was made on the unrounded figure.
    n = int(round(s))
    if n < 120:
        return f"{n} second{'' if n == 1 else 's'}"
    minutes = int(round(s / 60.0))
    if minutes < 60:
        return f"{minutes} minutes"
    hours, mins = divmod(minutes, 60)
    text = f"{hours} hour{'' if hours == 1 else 's'}"
    if mins:
        text += f" and {mins} minute{'' if mins == 1 else 's'}"
    return text


# The inverter's own words for how it went off-grid, as a person would say them.
# One it does not know is quoted, so a mode added later shows and is not dropped.
_OFF_GRID_WORDS = {
    "Off-grid (auto)":   "the inverter switched over by itself",
    "Off-grid (manual)": "the inverter was switched over by hand",
}


def _off_grid_words(status):
    text = "" if status is None else str(status).strip()
    if not text:
        return ""
    return _OFF_GRID_WORDS.get(text, f'the inverter reports "{text}"')


def _power_cut_alert_text(kind, when_local, off_grid_status="", outage_seconds=None):
    """(title, first paragraph) of a power-cut alert.

    Review 06-12-2026, findings 27 and 41. The title was "Power cut" with an em
    dash and the first line carried a raw date and time to the second, the
    inverter's own mode name and a duration written "(duration 83s)". The title
    now carries the answer, the time is said as a person says it, and the
    length of the cut is in words.
    """
    at = _clock_words(when_local)
    if kind == "lost":
        how = _off_grid_words(off_grid_status)
        return ("Power cut: the house is running on the battery",
                f"The mains power went off at {at}. The house is now running on the "
                f"Sigenergy battery" + (f", and {how}." if how else "."))
    lasted = _duration_words(outage_seconds)
    return ("The mains power is back",
            f"The mains power came back at {at}"
            + (f", after a cut of {lasted}." if lasted else "."))


def _alarm_names_text(names, unread=(), silent=()):
    """The alarmNames state: "No alarms", or the names joined with "and".

    Sorted, so the same alarms in another order read the same. `unread` are
    the alarm registers that could not be read (5.151.0); they are said, so a
    quiet state is never taken for a full all-clear. `silent` are registers that
    read 0xFFFF ("not reported") and are all that could show an alarm still
    standing.
    """
    names = sorted(str(n) for n in (names or ()) if n)
    text = "No alarms" if not names else _join_and(names)
    text = text[0].upper() + text[1:]
    unread = [str(r) for r in (unread or ())]
    silent = [str(r) for r in (silent or ())]
    notes = []
    if unread:
        notes.append(f"could not read register {_join_and(unread)}" if len(unread) == 1
                     else f"could not read registers {_join_and(unread)}")
    if silent:
        notes.append(f"no reading from register {_join_and(silent)}" if len(silent) == 1
                     else f"no reading from registers {_join_and(silent)}")
    if notes:
        text += f" ({', '.join(notes)})"
    return text


# Pushover allows 250 characters in a title and 1024 in a body.
_ALARM_TITLE_MAX = 150
_ALARM_BODY_MAX  = 1000


def _alarm_list_words(names, limit=None):
    """Names joined with "and"; past `limit` plus one, the first few and "N more".

    One name over the limit is named rather than called "1 more".
    """
    names = [str(n) for n in names]
    if limit is not None and len(names) > limit + 1:
        return ", ".join(names[:limit]) + f" and {_count_words(len(names) - limit)} more"
    return _join_and(names)


def _alarm_cap(text, size):
    """Cut text to `size` characters, ending in "..." when it was cut."""
    return text if len(text) <= size else text[:size - 3].rstrip() + "..."


def _alarm_since_text(epoch):
    """The alarmSince state: London time to the second, or "" when unknown."""
    if epoch is None:
        return ""
    try:
        return datetime.fromtimestamp(float(epoch), _london_tz()).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _alarm_clock(epoch):
    return _clock_words(datetime.fromtimestamp(float(epoch), _london_tz()))


def _alarm_raised_text(fresh, standing, raised_at, unknown=False, urgent=False, went=()):
    """(title, body) of the push for alarms newly raised (5.151.0).

    `fresh` the names this push is about, `standing` every alarm now standing
    (so one already told is mentioned, not repeated as news), `raised_at` name
    -> epoch. The title carries the answer (the first two names and "N more");
    every figure is said as a person says it. `went` (5.151.0, second commit):
    held alarms that came and went before this message, as
    AlarmWatch.came_and_went() gives them, told in a paragraph of their own.
    The risk-of-fire paragraph goes first, so the body cap can never drop it.
    """
    fresh = [str(n) for n in fresh]
    n = len(fresh)
    title = _alarm_cap(("Inverter alarm: " if n == 1 else "Inverter alarms: ")
                       + _alarm_list_words(fresh, 2), _ALARM_TITLE_MAX)
    body = ""
    for limit in (None, 4):
        body = _alarm_raised_body(fresh, standing, raised_at, unknown, urgent, went, limit)
        if len(body) <= _ALARM_BODY_MAX:
            break
    return title, _alarm_cap(body, _ALARM_BODY_MAX)


def _alarm_raised_body(fresh, standing, raised_at, unknown, urgent, went, limit):
    n = len(fresh)
    what = "an alarm" if n == 1 else f"{_count_words(n)} alarms"
    times = [raised_at[x] for x in fresh if isinstance(raised_at.get(x), (int, float))]
    if times and min(times) == max(times):
        lead = f"At {_alarm_clock(times[0])} the Sigenergy system raised {what}: "
    elif times:
        lead = f"Since {_alarm_clock(min(times))} the Sigenergy system has raised {what}: "
    else:
        lead = f"The Sigenergy system has raised {what}: "
    first = lead + _alarm_list_words(fresh, limit) + "."
    older = [str(x) for x in standing if x not in fresh]
    if older:
        first += f" It was already reporting {_alarm_list_words(older, limit)}."
    went = list(went or ())
    paragraphs = []
    if urgent:
        fire = [x for x in list(fresh) + [str(w[0]) for w in went]
                if x in _sigen_alarms.URGENT_NAMES]
        who = _join_and(list(dict.fromkeys(fire))) if fire else "This"
        paragraphs.append(f"{who[:1].upper()}{who[1:]} can mean a risk of fire, "
                          f"so look at the system now.")
    paragraphs.append(first)
    if went:
        what_went = "an alarm" if len(went) == 1 else f"{_count_words(len(went))} alarms"
        sentences = _alarm_went_sentences(went)
        if limit is not None and len(sentences) > limit + 1:
            rest = len(sentences) - limit
            sentences = sentences[:limit] + [f"{_count_words(rest).capitalize()} more "
                                             f"also came and went."]
        paragraphs.append(f"Earlier, {_alarm_held_words(went)}, it also raised {what_went} "
                          f"that cleared again. " + " ".join(sentences))
    if unknown:
        paragraphs.append("An unknown alarm bit is one that Sigenergy's protocol document "
                          "does not name. The mySigen app should say what it is.")
    paragraphs.append("The plugin does not act on alarms and runs the battery as before. "
                      "The mySigen app shows what the inverter itself has done. Another "
                      "message follows once every alarm has been clear for ten minutes.")
    return "\n\n".join(paragraphs)


def _alarm_held_words(went):
    """Why held alarms were not told at the time."""
    return ("during quiet hours" if all(w[4] for w in went)
            else "while its messages could not be sent")


def _alarm_went_sentences(went):
    """One sentence per held alarm that came and went, with when."""
    out = []
    for name, raised, cleared, times, _quiet in went:
        name = str(name)
        name = name[:1].upper() + name[1:]
        start, end = _alarm_clock(raised), _alarm_clock(cleared)
        if times <= 1:
            out.append(f"{name} was raised and cleared at {start}." if start == end
                       else f"{name} was raised at {start} and cleared at {end}.")
        else:
            often = "twice" if times == 2 else f"{_count_words(times)} times"
            out.append(f"{name} came and went {often} at {start}." if start == end
                       else f"{name} came and went {often} between {start} and {end}.")
    return out


def _alarm_went_text(went, standing):
    """(title, body) of the push for held alarms that came and went (5.151.0).

    `went` as AlarmWatch.came_and_went() gives it, `standing` the alarms still
    reported now. Sent once quiet hours end or a failed send goes through, so
    an alarm that was raised and cleared while no message could go is still
    told, with when.
    """
    went  = list(went)
    names = [str(w[0]) for w in went]
    n     = len(went)
    if n == 1:
        title = _alarm_cap("An inverter alarm came and went: " + names[0], _ALARM_TITLE_MAX)
    else:
        title = _alarm_cap(f"{_count_words(n).capitalize()} inverter alarms came and went: "
                           + _alarm_list_words(names, 2), _ALARM_TITLE_MAX)
    what = "an alarm" if n == 1 else f"{_count_words(n)} alarms"
    who  = "it" if n == 1 else "they"
    held = _alarm_held_words(went)
    first = (f"{held[:1].upper()}{held[1:]} the Sigenergy system raised {what} that "
             f"cleared again before {who} could be told. "
             + " ".join(_alarm_went_sentences(went)))
    standing = [str(x) for x in (standing or ())]
    if standing:
        first += f" It is still reporting {_join_and(standing)}."
    else:
        first += " Every alarm has now cleared."
    paragraphs = [first]
    if any(x in _sigen_alarms.URGENT_NAMES for x in names):
        paragraphs.append(("This" if n == 1 else "One of these")
                          + " can mean a risk of fire, so look at the system now.")
    if any(_sigen_alarms.is_unknown_name(x) for x in names):
        paragraphs.append("An unknown alarm bit is one that Sigenergy's protocol document "
                          "does not name. The mySigen app should say what it is.")
    paragraphs.append("The plugin does not act on alarms and runs the battery as before. "
                      "The mySigen app shows what the inverter itself has done.")
    return title, "\n\n".join(paragraphs)


def _alarm_clear_text(clear_since, episode_start):
    """(title, body) of the all-clear push (5.151.0)."""
    title = "All inverter alarms have cleared"
    if clear_since is None:
        return title, "Every Sigenergy alarm has cleared."
    body = f"The last Sigenergy alarm cleared at {_alarm_clock(clear_since)}."
    if episode_start is not None and clear_since >= episode_start:
        lasted = _duration_words(clear_since - episode_start)
        body += (f" The first had been raised at {_alarm_clock(episode_start)}"
                 + (f", {lasted} earlier." if lasted else "."))
    return title, body


def _log_session_once(owner, kind, event_id, message, level="INFO"):
    """Write one log line about a Saving Session, once for that session. True if written.

    Review 06-12-2026 (findings 76 and 79). A session that is not yet marked as
    announced (its push did not go, or it is full just now) is looked at again
    on every poll, and its log line must not be written again each time. Kept in
    memory only: after a restart the line is said once more, which is harmless.
    """
    key  = f"{kind}:{event_id}"
    said = [str(x) for x in (owner.store.get("saving_sessions_logged") or [])]
    if key in said:
        return False
    owner.store["saving_sessions_logged"] = _remember_ids(said, [key])
    log(message, level=level)
    return True


def _no_pushover_key(owner):
    """True only when it is KNOWN that no Pushover user key is set anywhere.

    An object with no preferences to read (a part-built plugin) cannot tell, and
    that is not the same as "no key": False.
    """
    prefs = getattr(owner, "pluginPrefs", None)
    if prefs is None:
        return False
    try:
        return not (PUSHOVER_USER_TOKEN or prefs.get("pushoverUserToken", ""))
    except Exception:                                   # noqa: BLE001
        return False


def _say_no_pushover_key_once(owner):
    """One INFO line per run of the plugin: with no key, nothing is kept."""
    if owner.store.get("no_pushover_key_said"):
        return
    owner.store["no_pushover_key_said"] = True
    log("[Pushover] No Pushover user key is set, so messages that are written "
        "once only are not kept to be sent later. Their words are in this log.")


def _push_or_keep(owner, key, title, body, priority="0", **keep):
    """Send one Pushover; if it does not go, keep it to be tried again. True when sent.

    Review 06-12-2026, finding 77. For a message that can be written only once
    (a booking that has just been made, a credit already marked as told). The
    sender's own "already told" mark stops a duplicate; this stops the loss. See
    unsent_pushes.py. A function and not a method, so that every sender uses the
    same code whatever object it runs on.

    Audit of batch D. `keep` carries what lets a late message still be true
    when it is read: kind, day, until, late_title and late_body (see
    unsent_pushes.py). And with no Pushover user key set the message can never
    go, so it is not kept: it was retried every half hour for a day and then
    warned about.
    """
    if owner._send_pushover(title, body, priority=priority):
        return True
    if _no_pushover_key(owner):
        _say_no_pushover_key_once(owner)
        return False
    now = time.time()
    owner.store["unsent_pushes"] = _unsent_pushes.add(
        owner.store.get("unsent_pushes"), key, title, body, priority, now, **keep)
    # The first retry is a whole interval away, not on the next tick.
    owner.store["last_unsent_push_try"] = now
    log(f"[Pushover] \"{title}\" did not go, so it is kept and tried again every "
        f"half hour for a day.")
    try:
        owner._save_accumulators()      # so a restart does not lose it
    except Exception as exc:                            # noqa: BLE001
        log(f"[Pushover] The kept message could not be saved ({exc!r}); it is "
            f"still held in memory.", level="WARNING")
    return False


def _drop_kept_pushes(owner, matches, why):
    """Take kept messages out of the list because they are no longer true.

    `matches(entry)` picks them and `why` finishes the sentence "... is not sent
    late: <why>." One INFO line each. Returns how many were dropped. The caller
    saves: every caller is about to keep or send something and saves anyway.
    """
    kept, removed = _unsent_pushes.without(owner.store.get("unsent_pushes"), matches)
    if not removed:
        return 0
    owner.store["unsent_pushes"] = kept
    for item in removed:
        log(f"[Pushover] The kept message \"{item['title']}\" is not sent late: {why}.")
    return len(removed)


# Why a kept message whose moment has passed is not sent, by its kind. Each
# finishes the sentence "... is not sent late: <words>."
_STALE_PUSH_WORDS = {
    "booked":   "the free hours it is about are over",
    "reminder": "the free hours it is about are over",
    "hold":     "the day it is about has begun",
}
_STALE_PUSH_DEFAULT = "what it says has passed"


def _counted(n, noun):
    """one kept message, three kept messages: a count with its noun."""
    return f"{_count_words(n)} {noun}{'' if n == 1 else 's'}"


def _local_midnight_epoch(day):
    """The moment the London day `day` begins, as epoch seconds, or None when
    no time zone data can be read (the caller then sets no limit)."""
    start = _london_localise(datetime(day.year, day.month, day.day))
    return None if start is None else start.timestamp()


def _save_prefs_now(owner, what):
    """Write the plugin's preferences to disk now. True when it was done.

    Review 06-12-2026, findings 81, 88 and 90. A preference changed while the
    plugin runs reaches disk only at a clean stop, so a crash or a forced kill
    loses it: the debug and timestamp toggles went back, and the mark that says
    "bought at the day rate today, so no peak sale" was forgotten, letting Flux
    sell that energy at 4pm. savePluginPrefs() writes them at once. A failure is
    one WARNING and never an exception: nothing that calls this may be stopped
    by it, and the change is still in memory and saved at the next clean stop.
    """
    try:
        owner.savePluginPrefs()
        return True
    except Exception as exc:                            # noqa: BLE001
        log(f"[Prefs] {what} could not be written to disk straight away "
            f"({exc!r}). It is kept in memory and saved when the plugin next "
            f"stops cleanly.", level="WARNING")
        return False


def _write_var(owner, name, folder_id, value, only_if_changed=False):
    """Write one of the plugin's Indigo variables by name. True when written.

    False when the variable could not be found or made (_ensure_var has said
    why). Review 06-12-2026: the id _ensure_var remembers was never checked
    again, so a variable deleted in the Variables window, or deleted and made
    again under the same name, was never written until the plugin restarted.
    A write that fails now forgets the remembered id and tries once more, which
    finds the variable under its name or creates it. A second failure is raised
    for the caller to report in its own words.
    """
    for attempt in (1, 2):
        var_id = owner._ensure_var(name, folder_id)
        if not var_id:
            return False
        try:
            if only_if_changed and indigo.variables[var_id].value == value:
                return True
            indigo.variable.updateValue(var_id, value)
            return True
        except Exception:                                       # noqa: BLE001
            cache = getattr(owner, "_energy_var_ids", None)
            if isinstance(cache, dict):
                cache.pop(name, None)
            if attempt == 2:
                raise
    return False


def _who_holds_the_inverter(owner):
    """The words for whatever is driving the inverter now, "" when nothing is."""
    try:
        if owner._flux_owns_control():
            return "the Flux controller"
        if (owner.store.get("vpp_state", VPP_IDLE) or VPP_IDLE) not in (VPP_IDLE, VPP_ANNOUNCED):
            return "an Axle window"
    except Exception:                                           # noqa: BLE001
        pass
    return ""


def _note_tick_health(owner, seconds, now):
    """Hand one finished pass of the loop to the tick-health record. Never raises."""
    try:
        _tick_stages.for_plugin(owner).note_tick(
            seconds, now, _local_today_str(), _who_holds_the_inverter(owner))
    except Exception:                                           # noqa: BLE001
        pass


# The two stretches of the day when the Flux controller trades, as an outage
# report names them. London wall-clock times; the controller's own bounds live
# in flux_strategy and are not read here, so this still works without it.
MODBUS_OUTAGE_WINDOWS = ((dtime(2, 0), dtime(5, 0), "the 2am to 5am cheap window"),
                         (dtime(16, 0), dtime(19, 0), "the 4pm to 7pm peak"))


def _outage_windows_touched(start_epoch, end_epoch):
    """Which of MODBUS_OUTAGE_WINDOWS a stretch of time overlapped, as words.

    [] when it touched neither, and when London time cannot be worked out.
    """
    tz = _london_tz()
    if tz is None:
        return []
    try:
        start = datetime.fromtimestamp(float(start_epoch), tz)
        end   = datetime.fromtimestamp(float(end_epoch), tz)
    except (TypeError, ValueError, OverflowError, OSError):
        return []
    touched = []
    day = start.date()
    for _ in range(8):          # a week of days is every window there is
        for w_start, w_end, words in MODBUS_OUTAGE_WINDOWS:
            begins = _london_localise(datetime.combine(day, w_start))
            ends   = _london_localise(datetime.combine(day, w_end))
            if (begins is not None and ends is not None and start < ends
                    and end > begins and words not in touched):
                touched.append(words)
        if day >= end.date():
            break
        day += timedelta(days=1)
    return touched


def _modbus_recovery_line(fails, first_failure_at, now_epoch):
    """The log line for the first good inverter read after one or more failed.

    Review 06-12-2026 (finding 142): the line used to give only a count of
    failed attempts, and because the attempts back off to one a minute and then
    one every five, the count says little about how long the inverter was
    silent. It now gives the length, the two clock times, and whether the
    silence fell inside the cheap window or the peak, which is when it costs.
    """
    try:
        fails = int(fails)
    except (TypeError, ValueError):
        fails = 0
    attempts = _counted(fails, "failed attempt")
    length   = ""
    first    = _finite_or_none(first_failure_at, 3)
    if first is not None and now_epoch >= first:
        length = _duration_words(now_epoch - first)
    if not length:
        return (f"[Modbus] The inverter is answering again after {attempts}. "
                f"How long it was silent is not known.")
    line = (f"[Modbus] The inverter is answering again after {length} without a "
            f"reading ({attempts}).")
    tz = _london_tz()
    if tz is None:
        return line
    start = datetime.fromtimestamp(first, tz)
    end   = datetime.fromtimestamp(now_epoch, tz)
    if start.date() == end.date():
        span = f"from {_clock_words(start)} to {_clock_words(end)}"
    else:
        span = (f"from {_clock_words(start)} on {start.strftime('%A')} to "
                f"{_clock_words(end)} on {end.strftime('%A')}")
    touched = _outage_windows_touched(first, now_epoch)
    if touched:
        return f"{line} It was silent {span}, which overlapped {_join_and(touched)}."
    return (f"{line} It was silent {span}, outside both the 2am to 5am cheap window "
            f"and the 4pm to 7pm peak.")


UPDATE_CHECK_URL = ("https://api.github.com/repos/Highsteads/SigenEnergyManager/"
                    "releases/latest")


def _version_tuple(text):
    """(5, 150, 23) from "v5.150.23", () when it is not a version."""
    clean = str(text or "").strip().lstrip("vV").split(" ", 1)[0]
    try:
        return tuple(int(x) for x in clean.split(".")[:3])
    except (ValueError, AttributeError):
        return ()


def _update_check_worker(running_version, logger):
    """Ask GitHub for the newest release and say so when it is newer. Never raises.

    Runs on its own daemon thread (review 06-12-2026): the request used to run
    inside startup(), where a GitHub or DNS fault held the first tick back by ten
    seconds or more on every restart, the 2am and 4pm ones included. It touches
    no plugin state: it reads the version it was given and writes log lines.
    """
    import urllib.request
    try:
        req = urllib.request.Request(
            UPDATE_CHECK_URL,
            headers={"User-Agent": f"SigenEnergyManager/{running_version}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        if not isinstance(payload, dict):
            return
        latest_raw = str(payload.get("tag_name") or payload.get("name") or "").strip()
        latest, running = _version_tuple(latest_raw), _version_tuple(running_version)
        if not latest or not running:
            return
        if latest > running:
            page = payload.get("html_url") or "https://github.com/Highsteads/SigenEnergyManager/releases"
            log(f"[Update] A newer version of this plugin is on GitHub: {latest_raw}. "
                f"This one is {running_version}. See {page}")
        else:
            logger.debug(f"[Update] This plugin is up to date at {running_version}.")
    except Exception as exc:                                    # noqa: BLE001
        try:
            logger.debug(f"[Update] The check for a newer version did not finish: {exc!r}")
        except Exception:                                       # noqa: BLE001
            pass


def _note_export_started(owner, was_exporting):
    """Fire the exportStarted event when an export starts that was not running.

    The partner of _note_export_stopped (audit of batch D). The two manual
    actions, Force Grid Export and Force Daytime Export, set export_active and
    fired nothing, so the export they started was later stopped with an
    exportStopped that had no exportStarted before it. Called with the flag's
    value from BEFORE it was set, so forcing an export while one already runs
    fires nothing more.
    """
    if was_exporting:
        return
    try:
        owner._trigger_event("exportStarted")
    except AttributeError:
        pass


def _note_export_stopped(owner, was_exporting):
    """Fire the exportStopped event when an export that was running has ended.

    Review 06-12-2026, finding 87. exportStarted fires when an overnight export
    or an Axle VPP export starts, but exportStopped fired on one path only (the
    manager's "stop export" decision). An Axle window, a flood-prevention export
    that reached its target, an import or a pause taking over all cleared
    export_active and said nothing, so a pair of triggers that switch something
    on at the start and off at the stop left it on. Every path that clears the
    flag now calls this with the flag's value from BEFORE it was cleared.

    A function and not a method so that it is the same code on every path. An
    object with no trigger store (a part-built plugin) is passed over: firing a
    trigger must never get in the way of handing the inverter back.
    """
    if not was_exporting:
        return
    try:
        owner._trigger_event("exportStopped")
    except AttributeError:
        pass


def _vpp_shortfall_alert_text(event, current_soc, current_kwh, required_kwh,
                              shortfall, is_daytime, flux_armed, now_utc):
    """(title, body) of the heads-up sent when the battery is short for an Axle window.

    Review 06-12-2026, finding 47. This read "SOC 40% (14.0 kWh) against 18.2 kWh
    needed" with em-dashes round it, under a title that named a category. The
    title now says which window, and the body says what each figure is.
    """
    start = (event or {}).get("start_time")
    end   = (event or {}).get("end_time")
    which, when = "next", "The next Axle window"
    if (isinstance(start, datetime) and start.tzinfo is not None
            and _london_tz() is not None):
        local_start = _to_london(start)
        local_end   = (_to_london(end)
                       if isinstance(end, datetime) and end.tzinfo is not None else None)
        which = _clock_words(local_start)
        when  = (f"The Axle window {_session_span_words(local_start, local_end)} "
                 f"{_session_day_words(local_start, now_utc)}")
    if flux_armed:
        floor = "what is set aside for the Flux reserve and for later events"
    elif is_daytime:
        floor = "its health floor, and the sun refills it afterwards"
    else:
        floor = "the dawn reserve, which is kept back to last the night"
    title = f"The battery is short for the {which} Axle window"
    body  = (
        f"{when} needs {_plain_number(required_kwh, 1)} kWh in the battery and it "
        f"holds {_plain_number(current_kwh, 1)} kWh, which is "
        f"{_plain_number(current_soc, 0)}% full, so it is short by "
        f"{_plain_number(shortfall, 1)} kWh.\n\n"
        f"The window still goes ahead. Export stops when the battery is down to "
        f"{floor}. Nothing is bought from the grid to make up the difference."
    )
    return title, body


_STORM_ARTICLE = {"yellow": "a yellow", "amber": "an amber", "red": "a red"}


def _storm_feed_lost_message(owner, level):
    """Say that the reserve kept for `level` was released because the feeds went quiet.

    The mark moves only when the message went. Until then the level is kept in
    `storm_feed_lost_owed` (saved, so a restart does not lose it) and the next
    failed poll tries again, as every other storm message is. The caller holds
    the state lock.
    """
    if owner._send_pushover(
        "Storm feed lost: the battery reserve is released",
        f"The storm warning feeds have not answered for about a day, "
        f"so the battery reserve kept for the {level} warning has "
        f"been released. Check the Met Office yourself if storms are "
        f"still forecast.",
        priority="0",
    ):
        owner.store["storm_alerted_level"]  = "none"
        owner.store["storm_feed_lost_owed"] = ""
    elif owner.store.get("storm_feed_lost_owed") == str(level):
        return                                  # still owed: nothing new to save
    else:
        owner.store["storm_feed_lost_owed"] = str(level)
    owner._save_accumulators()


def _storm_alert_text(level, reason, loc_name, now_utc, reserve_pct):
    """(title, body) of a storm escalation alert, built from the warning records.

    Review 06-12-2026, findings 40 and 41. The body ended with the feeds' own
    text, joined with " | " and with MeteoAlarm's start time in UTC, and said
    "wind risk" whatever the hazard was. `reason` may carry the warnings as
    records (storm_watch.StormReason.warnings); the hazard and the local start
    time are read from those, and the reason text itself is never quoted. With
    no records the message simply says less.
    """
    records = [w for w in (getattr(reason, "warnings", None) or ())
               if isinstance(w, dict)]
    at_level = [w for w in records if w.get("level") == level] or records
    hazards = []
    for w in at_level:
        for word in (w.get("hazards") or ()):
            # One word per hazard: "wind" from one feed and "winds" from the other
            # read "a warning for wind and winds".
            word = _storm_hazard_word(word)
            if word not in hazards:
                hazards.append(word)
    starts = [w.get("start") for w in at_level
              if isinstance(w.get("start"), datetime) and w.get("start").tzinfo is not None]
    hazard = _join_and(hazards) if hazards else ""
    what   = (f"{_STORM_ARTICLE.get(level, 'a')} warning for {hazard}" if hazard
              else f"{_STORM_ARTICLE.get(level, 'a')} weather warning")
    when = ""
    # No time zone data means no local time to say: the start is left out, never
    # shown in UTC as though it were local.
    if starts and _london_tz() is not None:
        start = min(starts)
        local = _to_london(start)
        day   = _session_day_words(local, now_utc)
        if start > now_utc:
            when = f", starting at {_clock_words(local)} {day}"
        else:
            when = f", in force since {_clock_words(local)} {day}"
    risk = {"amber": " Power cuts are possible.",
            "red":   " Power cuts are likely."}.get(level, "")
    body = (f"There is {what} in {loc_name}{when}.{risk} The battery is being kept "
            f"at {reserve_pct:.0f}% or more in case of a power cut, with nothing "
            f"bought from the grid above that, and export waits until the battery "
            f"is nearly full.")
    colour = "RED" if level == "red" else str(level).capitalize()
    title  = (f"{colour} {hazard} warning" if hazard else f"{colour} weather warning")
    title += (": power cuts are likely" if level == "red"
              else f": battery kept at {reserve_pct:.0f}% or more")
    return title, body


POUND = "\u00a3"


def _ascii_plain(text):
    """Messages are ASCII except the pound sign (standing rule): swap the usual
    offenders and drop anything else.

    5.145.1: the pound sign is KEPT. Until then it was swapped for "GBP ", so
    every message that came through here read "GBP 1.74" while Pushover, Email+
    and the event log all carry the sign itself.
    """
    for bad, good in ((" \u2014 ", ", "), ("\u2014", ", "),
                      (" \u2013 ", " to "), ("\u2013", " to "), ("\u2019", "'"),
                      ("\u2018", "'"), ("\u201c", '"'), ("\u201d", '"'),
                      ("\u2026", "..."), ("\u00b0", " degrees")):
        text = text.replace(bad, good)
    return "".join(ch for ch in text if ord(ch) < 128 or ch == POUND)


def _dawn_state_value(kwh):
    """The socAtDawn state: the forecast in kWh, or blank when there is none."""
    value = _finite_or_none(kwh, 2)
    return "" if value is None else str(value)


def _dawn_viable_or_none(decision):
    """Whether the battery lasts until dawn: True, False, or None for no answer.

    5.145.2. The verdict is read off the dawn forecast, so a decision that made
    no forecast (a VPP or Saving Session export, a free hour, a stand-down)
    has no verdict either. Decision.dawn_viable defaults to True, and
    until now that default was published beside a blank socAtDawn as if it had
    been worked out.
    """
    if decision is None:
        return None
    if _finite_or_none(getattr(decision, "soc_at_dawn_kwh", None), 2) is None:
        return None
    return bool(decision.dawn_viable)


def _dawn_decision(decision, store):
    """The decision the dawn figures may be read from, or None while held.

    A paused manager, and one holding because the inverter has stopped
    answering, do not evaluate, so latest_decision is then an old answer and
    not a current one (see _hold_dawn_forecast).
    """
    if decision is None or store is None:
        return None
    if store.get("dawn_forecast_held"):
        return None
    return decision


def _dawn_viable_state_value(decision):
    """The dawnViable state: "True", "False", or blank when there is no answer."""
    verdict = _dawn_viable_or_none(decision)
    return "" if verdict is None else str(verdict)


def _dawn_viable_words(value):
    """The dawnViable state as the status dumps say it: yes, no, or not worked out."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    text = "" if value is None else str(value).strip()
    if not text:
        return "not worked out just now"
    if text.lower() == "true":
        return "yes"
    if text.lower() == "false":
        return "no"
    return f'"{text}"'


def _sunrise_words(kwh, viable):
    """The battery at the next sunrise as the two log reports say it, from the
    socAtDawn and dawnViable states."""
    kwh = "" if kwh is None else str(kwh).strip()
    if not kwh:
        return "Not worked out just now"
    return f"Battery about {kwh} kWh  |  Lasts until then: {_dawn_viable_words(viable)}"


def _finite_or_none(value, places):
    """A real, finite number rounded to `places`, or None.

    NaN and infinity are no reading at all. Published as the text "nan" they
    pass a "is it above zero" test and get repeated as a forecast.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, places) if math.isfinite(number) else None


def _pv_tracking_pct(ratio):
    """Solar so far against the forecast, as a whole percent for the device state.

    100 when there is no ratio yet (too early in the day to judge). A real 0.0
    is 0: the panels made nothing against a forecast that expected something,
    which is the one reading this state exists to show (review 06-12-2026, when
    `ratio or 1.0` turned it into a healthy 100).
    """
    number = _finite_or_none(ratio, 4)
    return 100 if number is None else int(round(100.0 * number))


def _whole_or_none(value):
    """A real, finite number as a whole number, or None."""
    number = _finite_or_none(value, 0)
    return None if number is None else int(number)


def _join_and(items):
    """a, b and c."""
    items = [str(i) for i in items]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _modes_words(modes):
    """The inverter's own mode names, quoted so they read as its words."""
    modes = [m for m in modes if m]
    if not modes:
        return "a mode it did not report"
    return _join_and([f'"{m}"' for m in modes])


def _driver_words(drivers):
    """Who held the inverter through a VPP window, in words."""
    names = {"self": "the plugin", "external": "something outside the plugin"}
    seen = sorted(str(d) for d in drivers if d)
    if not seen:
        return "a controller it did not report"
    return _join_and([names.get(d, f'"{d}"') for d in seen])


def _plain_number(value, places=2):
    """A figure as a person writes it: "4" not "4.00", "3.87" not "3.870"."""
    text = f"{float(value):.{places}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _count_words(n):
    """Small counts as a person says them: "two more details", not "2 more"."""
    words = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight",
             "nine", "ten", "eleven", "twelve")
    try:
        n = int(n)
    except (TypeError, ValueError):
        return str(n)
    return words[n] if 0 <= n < len(words) else str(n)


# How long the manager waits after startup for the first tariff before acting on
# a plan made with the tariff UNKNOWN (v5.109.1; the fallback was Tracker until
# 5.124.0). An unknown tariff runs self consumption and buys nothing.
TARIFF_WAIT_S = 300
# 5.147.5: how long after the first Flux step a "no Flux decision" is put down
# to the first price read not having happened yet, and so not logged.
FLUX_STARTUP_QUIET_S = 120


class _FluxRawDriver:
    """The exact surface flux_execution asks a raw driver for, and nothing else.

    A thin named adapter rather than handing the executor `self.modbus` directly,
    for three reasons:

      * `inverter_max_w` is a plugin PREFERENCE, not a register. The executor
        validates every power figure against it, so it has to come from somewhere,
        and reading it from the driver keeps the executor free of plugin state.
      * the driver's setters log and read-back-verify by default. The executor
        does its own read-back on every write, so this adapter turns the driver's
        read-back off (quiet=True on the charge limit, verify=False on the rest)
        and lets the executor be the one that decides what "confirmed" means. One
        verifier, not two. Until 5.139.2 only the charge limit did, so five
        registers were read twice and a release took ~23 s, over Indigo's ~22 s
        stop budget: every peak-time shutdown was killed in its final checks.
      * it is the seam the tests drive. Everything below here is a real Modbus
        transaction; everything above it can be exercised on a fake.

    Every method coerces to a real bool, because the executor tests `is True` and
    a driver that returns a truthy non-bool would be read as a failed write.
    """

    def __init__(self, modbus, prefs, on_backup_written=None):
        self._modbus = modbus
        self._prefs  = prefs
        # Told of every backup-reserve value that lands, so the verify pass can
        # tell a policy move from a register something else changed.
        self._on_backup_written = on_backup_written

    @property
    def inverter_max_w(self):
        return int(_as_float(self._prefs.get("inverterMaxKw"), 10.0) * 1000)

    # --- writes -------------------------------------------------------
    def set_charge_limit(self, watts):
        return bool(self._modbus.set_charge_limit(int(watts), quiet=True))

    def set_discharge_limit(self, watts):
        return bool(self._modbus.set_discharge_limit(int(watts), verify=False))

    def set_charge_cutoff(self, pct):
        return bool(self._modbus.set_charge_cutoff(float(pct), verify=False))

    def set_discharge_cutoff(self, pct):
        # THE FLOOR GOES ON THE BACKUP RESERVE (40046), NOT THE CUTOFF (40048).
        # Both stop a grid-tied discharge (hardware-verified 17-Sep-2026, forced
        # export included), but only 40048 still applies off-grid. There is no
        # hardware watchdog, so whatever floor Flux last wrote survives a lost
        # connection — on 40048 that would lock the house out of its own battery
        # in a power cut that followed; on 40046 the battery stays fully usable.
        # quiet: the executor reads it back itself, and in a peak sale the floor
        # moves every few minutes (5.131.1).
        ok = bool(self._modbus.set_backup_soc(float(pct), quiet=True, verify=False))
        if ok and self._on_backup_written is not None:
            self._on_backup_written(float(pct))
        return ok

    def set_remote_ems_mode(self, mode):
        return bool(self._modbus.set_remote_ems_mode(int(mode), verify=False))

    def enable_remote_ems(self):
        return bool(self._modbus.enable_remote_ems(verify=False))

    # --- reads --------------------------------------------------------
    def read_ems_mode(self):
        return self._modbus.read_ems_mode()

    def read_charge_limit(self):
        return self._modbus.read_charge_limit()

    def read_discharge_limit(self):
        return self._modbus.read_discharge_limit()

    def read_charge_cutoff(self):
        return self._modbus.read_charge_cutoff()

    def read_discharge_cutoff(self):
        return self._modbus.read_backup_soc()

    def read_remote_ems_enabled(self):
        """Register 40029 — is Remote EMS switched on at all.

        The executor checks this as well as the mode, and it is worth having:
        mode 0x03 written while Remote EMS is DISABLED reads back perfectly and
        does nothing, which is the shape of failure that looks like a working
        charge in every log line until the SOC does not move.
        """
        return self._modbus.read_remote_ems_enabled()


# ---------------------------------------------------------------------------
# Plugin methods that live in plugin_*.py mixin files (stage 1 of splitting this file,
# 04-Dec-2026). The mixins import nothing: their methods must keep looking names up in
# THIS module's globals, because the tests patch plugin.log, plugin.datetime and the
# rest here. _bind_to_plugin_globals rebuilds each function with this module's
# dictionary as its globals, which is what the code had before it was moved.
# ---------------------------------------------------------------------------
import types as _types


def _bind_to_plugin_globals(cls, g):
    """Return a NEW class, a copy of the mixin cls whose functions have globals g.

    The mixin itself is left alone, so importing plugin.py a second time in one process
    cannot re-point the first module's methods. Handles plain functions, staticmethod,
    classmethod and property. The code object is untouched, so line numbers, co_filename
    and a closure cell (super() or __class__) carry over; defaults, kwdefaults, name,
    qualname, doc, annotations and __dict__ are copied. __module__ is set to
    g["__name__"] so the method reports the module it behaves as part of.
    """
    def _rebind(f):
        if not isinstance(f, _types.FunctionType):
            return f
        nf = _types.FunctionType(f.__code__, g, f.__name__, f.__defaults__, f.__closure__)
        nf.__kwdefaults__  = f.__kwdefaults__
        nf.__qualname__    = f.__qualname__
        nf.__doc__         = f.__doc__
        nf.__dict__.update(f.__dict__)
        nf.__module__      = g["__name__"]
        nf.__annotations__ = f.__annotations__
        return nf

    ns = {}
    for name, attr in vars(cls).items():
        if name in ("__dict__", "__weakref__"):
            continue
        if isinstance(attr, _types.FunctionType):
            attr = _rebind(attr)
        elif isinstance(attr, staticmethod):
            attr = staticmethod(_rebind(attr.__func__))
        elif isinstance(attr, classmethod):
            attr = classmethod(_rebind(attr.__func__))
        elif isinstance(attr, property):
            attr = property(
                _rebind(attr.fget) if attr.fget else None,
                _rebind(attr.fset) if attr.fset else None,
                _rebind(attr.fdel) if attr.fdel else None,
                attr.__doc__)
        ns[name] = attr
    ns["__module__"] = g["__name__"]
    return type(cls.__name__, cls.__bases__, ns)


import plugin_flux as _plugin_flux   # noqa: E402  (the Flux controller methods)
FluxMixin = _bind_to_plugin_globals(_plugin_flux.FluxMixin, globals())
import plugin_vpp as _plugin_vpp     # noqa: E402  (the VPP and Axle methods)
VppMixin = _bind_to_plugin_globals(_plugin_vpp.VppMixin, globals())
import plugin_events as _plugin_events   # noqa: E402  (the Happy Hour, Saving Sessions and free-hour methods)
OctopusEventsMixin = _bind_to_plugin_globals(_plugin_events.OctopusEventsMixin, globals())
import plugin_resilience as _plugin_resilience   # noqa: E402  (the storm, power-cut, lockout and backup-reserve methods)
ResilienceMixin = _bind_to_plugin_globals(_plugin_resilience.ResilienceMixin, globals())
import plugin_dashboard as _plugin_dashboard   # noqa: E402  (the web dashboard and status-page methods)
DashboardMixin = _bind_to_plugin_globals(_plugin_dashboard.DashboardMixin, globals())
import plugin_menus as _plugin_menus   # noqa: E402  (the plugin menu items and action callbacks)
MenusActionsMixin = _bind_to_plugin_globals(_plugin_menus.MenusActionsMixin, globals())
import plugin_tariffs as _plugin_tariffs   # noqa: E402  (the tariff, price-band and Octopus rate methods)
TariffsMixin = _bind_to_plugin_globals(_plugin_tariffs.TariffsMixin, globals())
import plugin_accounting as _plugin_accounting   # noqa: E402  (the energy accounting, daily history, costs and saved-totals methods)
AccountingMixin = _bind_to_plugin_globals(_plugin_accounting.AccountingMixin, globals())
import plugin_import as _plugin_import   # noqa: E402  (the cheap-window import, cold warm-up, scheduled import and register check methods)
ImportControlMixin = _bind_to_plugin_globals(_plugin_import.ImportControlMixin, globals())
import plugin_profile as _plugin_profile   # noqa: E402  (the home consumption profile, away detection, PV tracking and forecast refresh methods)
ProfileMixin = _bind_to_plugin_globals(_plugin_profile.ProfileMixin, globals())
import plugin_devices as _plugin_devices   # noqa: E402  (the Indigo device state, variable, folder and trigger methods)
DevicesMixin = _bind_to_plugin_globals(_plugin_devices.DevicesMixin, globals())
import plugin_manager as _plugin_manager   # noqa: E402  (the battery decision engine: evaluation, decision, snapshots and bank-first metrics)
ManagerMixin = _bind_to_plugin_globals(_plugin_manager.ManagerMixin, globals())


class Plugin(FluxMixin, VppMixin, OctopusEventsMixin, ResilienceMixin, DashboardMixin, MenusActionsMixin, TariffsMixin, AccountingMixin, ImportControlMixin, ProfileMixin, DevicesMixin, ManagerMixin, indigo.PluginBase):

    # Serialises load-modify-save of free_hour_credits.json: the tick's daily check
    # and the end of a Happy Hour import can both write it.
    _free_hour_lock = threading.Lock()

    # What Octopus billed, as octopus_bills.json holds it; None until first wanted. A
    # change makes a new book and swaps it in, so a reader needs no lock to use one.
    # The lock is for the first read of the file, which a web request and the daily
    # worker can both want. Nothing that decides reads either.
    _bills_kept    = None
    _bills_lock    = threading.Lock()
    _bills_warned  = False          # the file cannot be opened, and the log has said so
    """SigenEnergyManager Indigo Plugin.

    Manages a Sigenergy solar/battery system with self-sufficiency as the
    primary goal. Only imports from grid if battery cannot reach next day's
    solar generation window at the configured minimum SOC. Exports to
    prevent 100% battery cap during peak solar generation.
    """

    # ================================================================
    # Plugin Lifecycle
    # ================================================================

    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs):
        super().__init__(plugin_id, plugin_display_name, plugin_version, plugin_prefs)

        self.timestamp_enabled = bool(plugin_prefs.get("timestampEnabled", True))
        if install_timestamp_filter:
            self._ts_filter = install_timestamp_filter(self, enabled=self.timestamp_enabled)
        else:
            self._ts_filter = None

        # Startup banner moved to showPluginInfo on demand (revised 25-May-2026 per Jay).

        self.debug = plugin_prefs.get("showDebugInfo", False)

        # Data directory for cache files
        self.data_dir = self._get_data_dir()
        # 5.149.0: what the house's own energy cost, for Appliance Monitor and
        # anything else that wants to price a stretch of time.
        self.house_cost = self._load_house_cost()

        # Initialise module instances (configured properly in startup())
        self.modbus   = None
        self.forecast  = None
        self.octopus  = None
        self.manager  = BatteryManager()
        # Export + gas MPAN/serial — populated by _init_modules
        self.export_mpan   = ""
        self.export_serial = ""
        self.gas_mprn      = ""
        self.gas_serial    = ""
        self.axle     = None

        # Indigo trigger registry — populated by triggerStartProcessing/Stop.
        # Maps trigger.id -> trigger object so _trigger_event can find triggers
        # whose pluginTypeId matches the event being fired.  Without this
        # registry, indigo.trigger.execute() has no trigger object to fire.
        self.event_triggers = {}

        # Latest data from each module
        self.latest_inverter_data = {}
        self.latest_forecast_data = {}
        self.latest_rates_data    = {}
        self.latest_decision      = None

        # Web dashboard server (started in startup, stopped in shutdown)
        self.web_dashboard        = None

        # Reentrant lock for self.store. Indigo's runConcurrentThread runs in a
        # background thread while action callbacks, menu items, deviceUpdated and
        # device-config submissions all run on the main thread.  Without a lock,
        # a composite read-modify-write on store (e.g. _act_on_decision flipping
        # flags while an action callback is also writing) can race.  RLock so the
        # tick can call _act_on_decision which can call _trigger_event etc.
        self._state_lock = threading.RLock()

        # Poll timers
        self.store                   = {}   # mutable state dict (replaces globals)
        self.store["last_modbus"]    = 0.0
        self.store["last_manager"]   = 0.0
        self.store["last_forecast"]   = 0.0
        self.store["last_octopus"]   = 0.0
        self.store["last_profile"]   = 0.0
        self.store["last_vpp"]            = 0.0
        self.store["last_acc_save"]       = 0.0
        self.store["last_cost_settle"]    = 0.0
        self.store["last_manager_action"] = ""
        self.store["last_overflow_cap_w"] = 0

        # Daily energy accumulators (kWh, reset at midnight)
        self.store["pv_daily_kwh"]              = 0.0
        self.store["grid_import_daily_kwh"]     = 0.0
        self.store["grid_export_daily_kwh"]     = 0.0
        self.store["home_daily_kwh"]            = 0.0
        self.store["peak_soc"]                  = 0.0
        self.store["min_soc"]                   = 100.0
        self.store["peak_pv_w"]                 = 0
        self.store["peak_pv_time"]              = ""
        self.store["today_date"]                = _local_today_str()
        # Lifetime total anchors for daily delta computation (set on first Modbus read)
        self.store["pv_lifetime_start_kwh"]     = None
        self.store["import_lifetime_start_kwh"] = None
        self.store["export_lifetime_start_kwh"] = None
        # v5.89.0: the six daily figures are DERIVED (daily_energy.py). The store
        # keys above and below are a read-only PROJECTION of that object, refreshed
        # on every Modbus observe and kept so its sixty-odd consumers need no change.
        # Nothing may write to them except _project_daily_energy.
        self.store["battery_charge_daily_kwh"]    = 0.0
        self.store["battery_discharge_daily_kwh"] = 0.0
        self.store["energy_balance_kwh"]          = 0.0
        self.store["energy_day_partial"]          = False
        self.store["energy_reconcile_warned"]     = ""
        self.store["energy_yesterday_projection"] = None
        self.daily_energy = DailyEnergy()
        # v5.90.0: intraday PV tracking + measured need (Stage 3 of the revamp).
        self.store["pv_track_date"]         = ""
        self.store["pv_track_actual_kwh"]   = 0.0
        self.store["pv_track_forecast_kwh"] = 0.0
        self.store["pv_track_last_epoch"]   = 0.0
        self.store["pv_track_last_pv_kwh"]  = None
        self.store["pv_track_clipped_min"]  = 0.0
        self.store["pv_track_factor"]       = 1.0
        self.store["pv_track_ratio"]        = None
        self.store["pv_track_last_hour"]    = None
        self.store["need_today_kwh"]        = None
        self.store["day_uplifts"]           = None   # [saturday, sunday] vs the Mon-Fri mean
        self.store["day_uplift_date"]       = ""

        # VPP state machine
        self.store["vpp_state"]            = VPP_IDLE
        self.store["vpp_active"]           = False
        self.store["vpp_event"]            = None
        self.store["vpp_pre_charge_soc"]   = 0.0
        self.store["vpp_export_start_kwh"]  = 0.0   # grid_export_daily_kwh at event start
        self.store["vpp_last_export_kwh"]   = 0.0   # export kWh during last completed event
        self.store["vpp_charge_stopped"]    = False # True once pre-charge import has ended
        self.store["vpp_10min_warning_sent"] = False # T-10min warning latched
        self.store["vpp_last_snapshot_at"]   = 0.0    # time.time() of last detailed snapshot log
        self.store["vpp_flux_carries"]       = False  # the Flux sale is exporting this window
        self.store["vpp_carry_short_since"]  = 0.0    # when the carrying sale fell short

        # Scheduled import state
        self.store["import_active"]          = False
        self.store["import_scheduled_time"]  = None
        self.store["import_target_soc"]      = 0.0

        # Export state (export limit is set once at startup; no dynamic tracking needed)
        self.store["export_active"]   = False

        # Storm watch state
        self.store["last_storm_watch"]    = 0.0    # time.time() of last poll
        self.store["last_energy_var"]     = 0.0    # time.time() of last variable write
        self.store["energy_vars_due"]      = False  # variables still to be written for this half hour
        self.store["last_energy_vars_try"] = 0.0    # time.time() of the last variables attempt
        self._energy_var_ids: dict        = {}     # cached variable IDs by name

        # Saving Sessions — Phase 1 (notify-only, no dispatch changes)
        self.store["last_saving_sessions"]      = 0.0   # time.time() of last poll
        self.store["saving_sessions_notified"]  = []    # event ids already Pushover'd
        self.store["saving_sessions_windows"]   = []    # joined windows, cached for the manager
        # EVERY announced session, joined or not, for DISPLAY only. The windows
        # cache above is what the manager drives from, so it is deliberately
        # filtered to joined turn-downs and happy hours — which makes it useless
        # for telling anyone that a session exists and has NOT been opted into,
        # the one case a human most needs to see. Nothing drives off this list.
        self.store["saving_sessions_upcoming"]  = []
        # Event codes Octopus PERMANENTLY refused to let us join (full, ineligible).
        # A transient failure is deliberately NOT recorded, so it retries next poll;
        # only a refusal retrying cannot fix earns a place here, which is what stops
        # an hourly re-attempt for the life of the plugin.
        self.store["saving_sessions_join_refused"] = []
        self.store["saving_sessions_not_our_region"] = []
        # Warn-once latch for the token-budget refusal, so a session we decline for
        # the whole week says so once rather than hourly. Not persisted on purpose:
        # it is chatter suppression, not state, and one repeat after a restart is a
        # fair price for not carrying another key.
        self.store["saving_sessions_budget_logged"] = ""
        # Happy Hour token balance, reported verbatim by the API. None means NOT
        # REPORTED, which is deliberately distinct from 0 — a missing balance must
        # never be shown as "you have none".
        self.store["happy_hour_tokens"]         = None
        self.store["saving_session_export_active"] = False
        self.store["happy_hour_import_active"]  = False
        # 5.130.0: the manager is running the Flux cheap window because Flux is not
        # (battery_manager 3.15). Not persisted: a restart mid-window re-drives it
        # from the next decision, and after the window there is nothing to resume.
        self.store["cheap_window_import_active"] = False
        self.store["happy_hour_anchor_kwh"]     = None   # grid-import counter at window entry
        self.store["happy_hour_battery_anchor_kwh"] = None   # battery charge counter at entry (5.136.0)
        self.store["happy_hour_battery_kwh"]    = None   # what the last free hour stored
        self.store["happy_hour_free_kwh"]       = 0.0    # free kWh banked in the last window
        # v5.112.0 booking. All three persisted (see _save_accumulators_locked).
        self.store["happy_hour_notes_sent"]     = []     # "kind:day[:codes]" keys, never prose
        self.store["happy_hour_book_refused"]   = []     # slot codes Octopus would not book
        self.store["happy_hour_booked_codes"]   = []     # slot codes THIS plugin booked (5.112.1)
        self.store["happy_hour_confirmed_codes"] = []    # ... that Octopus has since listed (5.152.2)
        self.store["happy_hour_dropped_codes"]  = []     # ... and no longer does (5.152.2)
        self.store["happy_hour_used"]           = {}     # {"day", "spans", "kwh"} for the result note
        self.store["happy_hour_book_warned"]    = ""     # warn-once day for "import is off"
        # Pushovers that did not go and cannot be written again (unsent_pushes.py).
        # Persisted (see _save_accumulators_locked).
        self.store["unsent_pushes"]             = []
        self.store["last_unsent_push_try"]      = 0.0

        # Half-hourly SQLite logging — delta anchors (reset each write)
        self.store["hh_anchor_pv_kwh"]     = None  # cumulative PV at last slot boundary
        self.store["hh_anchor_import_kwh"] = None  # cumulative import at last slot boundary
        self.store["hh_anchor_export_kwh"] = None  # cumulative export at last slot boundary
        self.store["hh_anchor_home_kwh"]   = None  # cumulative home at last slot boundary
        self.store["hh_anchor_soc_pct"]    = None  # SOC at start of current slot
        # 5.119.0: WHEN the anchor was taken, so a row is labelled with the period
        # its energy really covers rather than "the thirty minutes before now".
        self.store["hh_anchor_at"]         = None
        self.store["hh_anchor_epoch"]      = None  # time.time() when that anchor was taken
        self.store["storm_level"]         = "none" # current storm level
        # Defaults; _load_accumulators() restores the persisted values (accumulators.json
        # is the plugin's reliable cross-restart store — written every poll) so an
        # already-active warning does not re-send its Pushover on every plugin restart.
        self.store["storm_alerted_level"] = "none" # level at which alert was last sent
        self.store["storm_feed_lost_owed"] = ""    # level whose "feed lost" message has not gone yet
        self.store["storm_export_suppressed"] = False  # is export held off right now?

        # Power cut detection
        self.store["grid_status_prev"] = "On-grid"  # previous poll's gridStatus
        # Rolling log of grid-status transitions (most recent 100 entries).
        # Each entry is a human-readable string with timestamp + transition +
        # duration of the outage when it ends.  Surfaced via menuShowPowerCutLog
        # and the web dashboard /api/status.
        self.store["power_cut_events"]      = []
        self.store["power_cut_started_at"]  = None

        # Solar overflow state (daytime charge-cap export)
        self.store["solar_overflow_active"]      = False
        self.store["solar_overflow_charge_cap_w"] = 0
        # When the cap was last released (UTC datetime), for the manager's v3.10
        # re-engage dwell. None = not released this run, which the manager treats as
        # "not blocked" — a fresh start must never be locked out of exporting.
        self.store["solar_overflow_released_at"]  = None
        # Log-only 95% pacing counterfactual — never read by a control path.
        self.store["shadow_95_export_foregone_kwh"] = 0.0
        self.store["shadow_95_samples"]             = 0
        self.store["shadow_skip_reason"]            = ""

        # ── Bank-first export hold (v5.79.0) ────────────────────────────────
        # A one-way day latch: set only from a COMPLETE forecast, and only ever to
        # True. A forecast oscillating around the threshold can therefore tip the
        # day into "small" but can never tip it back out, which is the safe
        # direction — the cost of banking a day that turns out big is a few kWh of
        # export, the cost of releasing a day that turns out small is the whole
        # point of the feature.
        self.store["bank_first_small_latched"]  = False
        self.store["bank_first_first_class_kwh"]   = None
        self.store["bank_first_first_class_small"] = None
        self.store["bank_first_first_class_local"] = ""
        self.store["bank_first_promoted_local"]    = ""
        # v5.111.3: the forecast the latch IN FORCE was set from, and when. Not the
        # same as the first classification of the day — a day that starts big and is
        # demoted has a first classification that never governed anything.
        self.store["bank_first_latched_small_kwh"]   = None
        self.store["bank_first_latched_small_local"] = ""
        self.store["bank_first_latch_date"]     = ""
        # Daily measurement. Counted in manager ticks, which are one a minute.
        self.store["bank_first_blocked_samples"]   = 0
        self.store["bank_first_withheld_kwh"]      = 0.0
        self.store["bank_first_first_block_local"] = ""
        self.store["bank_first_released_local"]    = ""
        self.store["bank_first_logged_date"]       = ""
        self.store["bank_first_release_logged"]    = False
        # Measured, not forecast. clip_boundary_minutes is the only honest detector
        # of the cost this feature could impose: minutes in which export was pinned
        # at the DNO cap while the battery had stopped taking anything. An
        # "SOC >= 99.5" counter would read zero on exactly the days it exists to
        # catch, because a BMS taper stops the charge well before 100%.
        self.store["bank_first_minutes_soc_ge_95"]  = 0
        self.store["bank_first_minutes_soc_ge_99"]  = 0
        self.store["bank_first_clip_boundary_min"]  = 0
        self.store["bank_first_arm_minutes"]        = 0
        self.store["bank_first_first_arm_local"]    = ""
        self.store["bank_first_peak_surplus_kw"]    = 0.0

        # Set when a VPP hand-back write was not confirmed, so the 10s tick
        # re-asserts the safe baseline instead of waiting for the 60s manager
        # cycle (see _retry_vpp_handback). Deliberately NOT persisted: a restart
        # runs the stuck-mode recovery, which returns the inverter to
        # self-consumption anyway, so a stale True would be noise.
        self.store["vpp_handback_pending"] = False
        # Its companion (review 06-12-2026): a pause or sleep whose hand-back did
        # not land also owes the discharge floors and the charge ceiling. Paid once
        # behind the confirmed retry (_settle_handback_floors). Not persisted either.
        self.store["handback_floors_owed"] = False

        # --- Octopus Flux supervisor (draft) ---------------------------------
        # None of this is persisted, with one exception. The durable claim on the
        # hardware belongs to flux_execution's journal, which is the one record
        # that survives a restart; a second copy of ownership in the accumulators
        # file could only ever disagree with it. Everything here is this process's
        # own view. The exception (5.153.1) is flux_sale_paused_at: it claims
        # nothing, and without it a restart inside the peak sold again at 0.5 kWh.
        self.flux_executor            = None
        self.store["flux_decision"]      = None   # last FluxDecision object
        self.store["flux_sale_paused_at"] = None  # 5.150.6: peak sale last stopped as too small
        self.store["flux_applied_key"]   = None   # control_key of what is on the inverter
        self.store["flux_last_step"]     = 0.0    # when step() last ran
        self.store["flux_last_result"]   = ""     # applied / released / pending / supervisor
        self.store["flux_owner_reason"]  = ""     # who outranks us right now
        self.store["flux_preempted_at"]  = 0.0
        self.store["flux_manual_preempt_at"] = 0.0
        self.store["flux_clear_ticks"]   = 0
        self.store["flux_pending_since"] = 0.0
        self.store["flux_status"]        = "off"
        self.store["flux_notes_said"]    = None   # a flux_strategy.NotesSaid once it has logged

        # Ledger-freshness bookkeeping. last_ledger_check starts at 0.0 so the
        # first tick after a restart checks immediately rather than waiting out
        # a whole interval — a stale ledger discovered six hours late is six
        # hours of the silence this exists to end.
        self.store["last_ledger_check"]  = 0.0
        self.store["last_mail_scan"]     = 0.0
        # Windows already reported as diverging, so a re-scan does not re-warn.
        # Deliberately NOT persisted: a restart re-surfaces an unresolved
        # divergence once, which is the right way round for something that costs
        # money and has not been dealt with.
        self.store["settlement_warned"]  = set()
        self.store["mail_scan_problem"]  = ""
        self.store["vpp_ledger_stale"]   = ""
        self.store["vpp_ledger_logged"]  = 0.0

        # Flood prevention state (overnight pre-drain).
        # Persisted to pluginPrefs so a mid-pre-drain plugin restart doesn't leave
        # the inverter cutoff register raised but the store flag empty — which
        # would let _verify_ems_registers() reset the hardware floor and break
        # the in-progress drain. Rehydrated in startup() below.
        self.store["flood_prev_target_soc"] = None  # set when pre-drain export is active

        # Import charge-cutoff backstop (hardware ceiling while a grid import is
        # active — see _set_import_cutoff). Deliberately NOT rehydrated at startup:
        # a paid import does not survive a restart (the stuck-mode recovery returns
        # the inverter to self-consumption) and _init_modules parks 40047 at 100%.
        # A free Happy Hour import DOES survive one (5.125.0, _load_accumulators),
        # and runs on to the end of its window against the 100% cutoff.
        self.store["import_charge_cutoff_pct"] = None

        # Consumption profile (48 slots)
        self.store["consumption_profile"] = []
        # 5.118.0-5.121.0: {weekday: 48 fractions} for each SHAPED_WEEKDAYS day
        # that has enough measured days, and {weekday: days used} — see
        # _refresh_day_shapes.
        self.store["day_shapes"]     = {}
        self.store["day_shape_days"] = {}
        # Weekdays last announced in the log as having their own pattern.
        # Persisted, so a restart does not announce it again.
        self.store["day_shapes_announced"] = []

        # Long-lived home-load profile accumulators (persist across days; never reset at midnight)
        # Built from real homePowerWatts inverter readings, one reading per Modbus poll.
        # v5.104.0: these are now the FALLBACK and the long-run reference. The
        # figure the plugin plans against comes from home_profile_days below.
        self.store["home_profile_watts_sum"] = [0.0] * 48
        self.store["home_profile_count"]     = [0]   * 48

        # Rolling window: {"YYYY-MM-DD": {"sum": [48 floats], "count": [48 ints]}},
        # pruned to PROFILE_WINDOW_DAYS whenever a new day opens. Occupied days
        # only — see _accumulate_home_profile for why the away profile keeps the
        # lifetime accumulator instead.
        self.store["home_profile_days"]      = {}

        # Away-load profile — the same accumulators again, fed only on days the
        # house is empty, so the two never contaminate each other.
        self.store["away_profile_watts_sum"] = [0.0] * 48
        self.store["away_profile_count"]     = [0]   * 48
        # Last known away state.  False, not None: an unreadable variable must
        # read as OCCUPIED (see _is_away for why that is the safe direction).
        self.store["away_active"]            = False
        self.store["away_warned"]            = False
        # True once the house has read as empty at any poll of the local day;
        # the day's history record carries it, so an empty-house day is not
        # counted as an ordinary one when day uplifts and shapes are measured.
        self.store["away_seen_today"]        = False

        self._load_accumulators()
        self._load_home_profile()   # restore accumulated inverter profile from disk

    def startup(self):
        # EACH STEP FAILS BY ITSELF (review 06-12-2026). Most steps had no guard,
        # so one exception skipped everything after it: the flood-prevention
        # rehydrate, the web dashboard, the pause variable, the settings file.
        # A step that raises now logs one ERROR naming it and the rest carry on.
        step = _tick_stages.startup_step
        with step(self, "plugin log file"):
            _ensure_plugin_log(self.data_dir)
        log(f"{PLUGIN_NAME} v{self.pluginVersion} starting")

        # ── Pref migrations ──────────────────────────────────────────────────
        # v3.0: raise dawnSocTarget minimum to 15% so there is a real buffer
        # above the 10% health floor on poor solar days.  Direct file edits are
        # overwritten by Indigo on shutdown, so we correct the value here and
        # let Indigo persist it naturally.
        with step(self, "dawn target migration"):
            _dawn_target = _as_float(self.pluginPrefs.get("dawnSocTarget"), "10")
            if _dawn_target < 15.0:
                self.pluginPrefs["dawnSocTarget"] = "15"
                log(
                    f"[Migration] dawnSocTarget raised from {_dawn_target:.0f}% to 15% "
                    f"(minimum recommended to buffer above 10% health floor)"
                )
        # v5.104.0: the single `weekendKwh` override becomes one per weekend day.
        # Carried over here rather than left to the fallback in
        # _build_manager_snapshot, because the field is gone from PluginConfig.xml
        # and Indigo writes back only what the dialog holds — so the first time
        # the user opened Configure and saved, a stored override would have been
        # dropped and the fallback would have had nothing to read.
        # v5.105.0: `weekdayKwh` now means Tue-Fri, and Monday has its own field.
        # An existing weekday override is carried onto Monday so the upgrade does
        # not quietly hand Monday back to auto-calibration.
        with step(self, "daily use migration"):
            if not self.pluginPrefs.get("mondayKwh"):
                _wd = self.pluginPrefs.get("weekdayKwh")
                if _wd not in (None, "") and abs(_as_float(_wd, 22.0) - 22.0) > 1.0:
                    self.pluginPrefs["mondayKwh"] = str(_wd)
                    log(f"[Migration] weekdayKwh {_wd} carried over to mondayKwh - Monday is "
                        f"its own figure now, so set it apart in Configure if your Monday differs")

            if not self.pluginPrefs.get("saturdayKwh") and not self.pluginPrefs.get("sundayKwh"):
                _legacy = self.pluginPrefs.get("weekendKwh")
                # Only a real override is worth carrying. The stored default means the
                # user never touched it, auto-calibration owns the figure either way,
                # and copying it across would only produce a startup line telling
                # someone to reconsider a setting they have never set.
                if _legacy not in (None, "") and abs(_as_float(_legacy, 30.0) - 30.0) > 1.0:
                    self.pluginPrefs["saturdayKwh"] = str(_legacy)
                    self.pluginPrefs["sundayKwh"]   = str(_legacy)
                    log(f"[Migration] weekendKwh {_legacy} carried over to both "
                        f"saturdayKwh and sundayKwh - set them apart in Configure if "
                        f"your Saturday and Sunday differ (they usually do)")

        # (The v5.9 pollInterval 60/120 -> 10s migration was DELETED in v5.43:
        # it had no one-shot gate, so a user deliberately choosing the
        # still-offered 60s/120s ConfigUI options got silently reverted to 10s
        # on every restart, forever. Anyone on the pre-5.9 legacy default has
        # long since been migrated — ~30 versions have passed.)

        with step(self, "module set-up"):
            self._init_modules()
        with step(self, "half-hourly database"):
            self._init_timeseries_db()
        if self.forecast:
            # (The bias correction is loaded in _init_modules, review 02-10-2026.)
            # v5.106.0: reconstruct any accuracy record whose actual PV was lost to
            # the inverter's midnight counter reset (see _check_midnight_impl). The
            # settled total is in daily_history.json, so the pairing can be redone
            # exactly. One-shot in effect — a repaired record is never zero again.
            try:
                self.forecast.repair_zero_actuals(self._settled_pv_for_date)
            except Exception as exc:
                self.logger.warning(f"[Forecast] Accuracy repair skipped: {exc}")
        # Pre-populate latest_forecast_data from disk cache so the first manager
        # evaluation has forecast data available (disk cache was loaded in
        # OpenMeteoForecast.__init__; this propagates it into plugin.py's dict).
        with step(self, "first solar forecast"):
            self._refresh_forecast()
            self.store["last_forecast"] = time.time()

        # Rehydrate flood prevention target SOC from pluginPrefs.
        # If the plugin restarts mid-pre-drain, the inverter still has its
        # discharge cutoff register raised to this target — without rehydrating
        # we'd lose the flag and _verify_ems_registers() would lower the cutoff
        # back to the health floor mid-drain.
        # Clear any stale persisted import charge-cutoff: the backstop does not
        # survive a restart (register parked at 100% by _init_modules above) so a
        # leftover pref would make _verify_ems_registers expect the wrong value.
        with step(self, "import charge limit reset"):
            if self.pluginPrefs.get("importChargeCutoffPct", ""):
                self._set_import_cutoff(None)

        with step(self, "flood prevention rehydrate"):
            _flood_prev_str = self.pluginPrefs.get("floodPrevTargetSoc", "")
            if _flood_prev_str:
                try:
                    _flood_prev_val = float(_flood_prev_str)
                    if _flood_prev_val > 0:
                        self.store["flood_prev_target_soc"] = _flood_prev_val
                        self.store["export_active"]         = True
                        # 5.141.0: shutdown now lowers 40048, so the floor is put back
                        # by the first connected verify pass.
                        self.store["raised_floor_unconfirmed"] = True
                        log(
                            f"[Manager] Flood prevention rehydrated from prefs: "
                            f"target {_flood_prev_val:.0f}% - pre-drain still in progress"
                        )
                except (ValueError, TypeError):
                    pass

        # Resume an in-progress Axle VPP window if the plugin restarted mid-event.
        # The window was restored from accumulators.json by _load_accumulators;
        # this makes the time-based resume/cleanup decision now modbus is up.
        with step(self, "Axle window resume"):
            self._rehydrate_vpp_state()

        # Before the web page starts, so it never says there is no plan while a
        # good one, minutes old, is on disk (5.153.2).
        with step(self, "last plan ahead"):
            self._forward_plan_restore()

        # Review 06-12-2026: the devices are no longer seeded here. Indigo calls
        # deviceStartComm for every enabled device once startup() returns, on a
        # reload as well as for a new device, and that is where the state list
        # is refreshed first. A second pass here wrote every device twice and,
        # on the first start after a state was added, wrote keys the server had
        # not been told about yet.
        log(f"{PLUGIN_NAME} ready")

        try:
            self.web_dashboard = WebDashboard(
                self, port=WEB_DASHBOARD_PORT,
                bind_host=self._resolve_dashboard_bind(),
                auth_token=self._resolve_dashboard_token())
            self.web_dashboard.start()
            log(f"[Web] Dashboard at {self._dashboard_url(with_token=False)}")
        except Exception as exc:
            log(f"[Web] Dashboard failed to start: {exc}", level="ERROR")

        # Subscribe to variable changes so an external automation (or the
        # Indigo client UI) can toggle pause via the `sigen_manager_paused`
        # variable.  Creating the variable on startup means users discover the
        # control without having to read the docs.
        try:
            indigo.variables.subscribeToChanges()
            self._ensure_pause_variable()
        except Exception as exc:
            log(f"[Startup] Variable subscription failed: {exc}", level="ERROR")

        # Write the shared site_config.json so the companion optimiser script
        # always uses the same numbers as the plugin (no constant drift).
        with step(self, "site_config.json"):
            self._write_site_config()

        # 5.147.6: the bank-first ON/OFF line is no longer logged at start-up
        # (CliveS, 25-Nov-2026); it still is on a settings save. Only the
        # warning for a threshold above the clamp can speak here.
        with step(self, "bank-first setting check"):
            self._log_bank_first_setting(at_startup=True)
        with step(self, "tariff override check"):
            self._log_tariff_override_setting()
        # 5.147.7: the Saving Sessions, Happy Hour and Axle account "is ON"
        # lines are logged on a settings save only (CliveS, 25-Nov-2026). The
        # warnings stay: a forced tariff above, a Happy Hour mismatch here.
        with step(self, "Saving Sessions setting check"):
            self._log_saving_session_auto_join_setting(at_startup=True)

        # Auto-update check (best-effort, daily-cached, fully silent on failure).
        try:
            self._check_for_update()
        except Exception as exc:
            self.logger.debug(f"[Update] check error: {exc}")

    def _write_site_config(self):
        """Write a shared site_config.json that companion scripts can read.

        A script that kept its own copies of the site constants drifted from
        the plugin (FLOOD_PREV_FORECAST_MULT was 4.0 there and 3.0 here), so
        the plugin is the one source: every plugin start, and every PluginConfig
        save, writes this JSON to a stable path in the Python Scripts folder.
        That script was retired on 22-12-2026. winter_import_forecast.py reads
        the file now.
        """
        prefs = self.pluginPrefs
        try:
            capacity   = _as_float(prefs.get("batteryCapacityKwh"), "35.04")
        except (TypeError, ValueError):
            capacity = 35.04
        try:
            efficiency = _as_float(prefs.get("batteryEfficiency"), "94") / 100.0
        except (TypeError, ValueError):
            efficiency = 0.94
        try:
            inv_kw     = _as_float(prefs.get("inverterMaxKw"), "10.0")
        except (TypeError, ValueError):
            inv_kw     = 10.0
        export_kw = _max_export_kw(self)
        try:
            dawn_pct   = self._dawn_target_pct()
        except (TypeError, ValueError):
            dawn_pct   = 10.0
        try:
            winter_pct = _as_float(prefs.get("winterBufferPct"), "20")
        except (TypeError, ValueError):
            winter_pct = 20.0
        try:
            health_pct = _as_float(prefs.get("batteryHealthCutoff"), "1")
        except (TypeError, ValueError):
            health_pct = 1.0
        # Site coordinates — IndigoSecrets first, PluginConfig next, None last.
        # No built-in default: a fresh install must explicitly configure a
        # location (in IndigoSecrets.py or the PluginConfig fields). If neither
        # is set the forecast feature logs an ERROR and skips itself.  The
        # site_config publish below writes None into the JSON in that case.
        def _coord(secrets_value, prefs_key):
            if secrets_value is not None:
                try:
                    return float(secrets_value)
                except (TypeError, ValueError):
                    return None
            raw = (prefs.get(prefs_key) or "").strip()
            if not raw:
                return None
            try:
                return float(raw)
            except (TypeError, ValueError):
                return None
        site_lat = _coord(SITE_LATITUDE,  "siteLatitude")
        site_lon = _coord(SITE_LONGITUDE, "siteLongitude")

        # Export rate — best-effort lookup from latest_rates_data; default 12p.
        try:
            export_rate_p = float(self.latest_rates_data.get("export_rate_p", 0.0))
            if export_rate_p <= 0:
                export_rate_p = DEFAULT_EXPORT_RATE_P
        except (TypeError, ValueError):
            export_rate_p = DEFAULT_EXPORT_RATE_P

        # v5.15: publish the auto-calibrated consumption profile so the
        # optimiser script uses the SAME real-inverter-derived numbers the
        # plugin uses, instead of its older Octopus-grid-import-only file.
        # The Octopus profile under-counts true home consumption because it
        # only sees what the grid imports — everything covered by solar or
        # battery during the day is invisible to the smart meter.  For a
        # solar+battery house this dragged the script's daily total down
        # to ~11 kWh when actual usage is ~22 kWh, causing the script to
        # promise overnight exports the plugin then declined (confirmed
        # 12/13-May-2026 incident).
        profile_48 = self.store.get("consumption_profile", []) or []
        consumption_block = None
        if len(profile_48) == 48:
            # Aggregate half-hourly slots into hourly: hour H = slot 2H + slot 2H+1
            # v5.90.1: publish the SAME figures the manager uses. The profile sum is a
            # blend over all days; _need_scales() splits it into weekday and weekend
            # so the week still averages the profile. v5.90.0 published the raw sum
            # as the weekday and sum x uplift as the weekend, so the optimiser's
            # need figure sat 0.9 kWh above the plugin's own in the same message.
            # Review 06-12-2026: neither helper below may stop the file being
            # written. A failure falls back to the stock uplifts, or to the
            # blended profile, and says so.
            _mon_u = MONDAY_UPLIFT_DEFAULT
            _sat_u, _sun_u = SATURDAY_UPLIFT_DEFAULT, SUNDAY_UPLIFT_DEFAULT
            if hasattr(self, "store"):
                try:
                    _mon_u, _sat_u, _sun_u = self._measured_day_uplifts()
                except Exception as exc:                # noqa: BLE001
                    self.logger.warning(
                        f"[SiteConfig] Measured day uplifts unavailable ({exc!r}); "
                        f"the shared file carries the stock ones")
            _tf_scale, _mon_scale, _sat_scale, _sun_scale = _need_scales(
                _mon_u, _sat_u, _sun_u)
            _total = sum(profile_48)

            def _hourly(scale):
                return {
                    str(h): round((profile_48[2 * h] + profile_48[2 * h + 1]) * scale, 4)
                    for h in range(24)
                }

            def _blend(a, b, wa=1.0, wb=1.0):
                return {k: round((a[k] * wa + b[k] * wb) / (wa + wb), 4) for k in a}

            # The four real buckets are monday / tuefri / saturday / sunday.
            # `weekday` and `weekend` are the Mon-Fri and Sat-Sun blends of them.
            # winter_import_forecast.py reads those two by name, so keep them. As
            # BLENDS, not one of the buckets, they are unbiased over the week.
            hourly_tf  = _hourly(_tf_scale)
            hourly_mon = _hourly(_mon_scale)
            hourly_sat = _hourly(_sat_scale)
            hourly_sun = _hourly(_sun_scale)
            # 5.118.0/5.119.0: a weekday's own pattern once enough of that day
            # are measured, carrying the same day total as before.
            _days_48 = {}
            if hasattr(self, "store"):
                try:
                    _days_48 = self._day_profiles() or {}
                except Exception as exc:                # noqa: BLE001
                    self.logger.warning(
                        f"[SiteConfig] Per-day profiles unavailable ({exc!r}); "
                        f"the shared file carries the blended profile")
            if len(_days_48.get(1) or []) == 48:
                hourly_tf = {str(h): round(_days_48[1][2 * h] + _days_48[1][2 * h + 1], 4)
                             for h in range(24)}
            if len(_days_48.get(0) or []) == 48:
                hourly_mon = {str(h): round(_days_48[0][2 * h] + _days_48[0][2 * h + 1], 4)
                              for h in range(24)}
            if len(_days_48.get(5) or []) == 48:
                hourly_sat = {str(h): round(_days_48[5][2 * h] + _days_48[5][2 * h + 1], 4)
                              for h in range(24)}
            if len(_days_48.get(6) or []) == 48:
                hourly_sun = {str(h): round(_days_48[6][2 * h] + _days_48[6][2 * h + 1], 4)
                              for h in range(24)}
            hourly_wd  = _blend(hourly_mon, hourly_tf, 1.0, 4.0)   # Mon-Fri
            hourly_we  = _blend(hourly_sat, hourly_sun)            # Sat-Sun
            consumption_block = {
                "source":            "sigen_inverter_48slot",
                "daily_kwh_tuefri":   round(_total * _tf_scale,  2),
                "daily_kwh_monday":   round(_total * _mon_scale, 2),
                "daily_kwh_saturday": round(_total * _sat_scale, 2),
                "daily_kwh_sunday":   round(_total * _sun_scale, 2),
                "daily_kwh_weekday":  round(_total * (_mon_scale + 4 * _tf_scale) / 5.0, 2),
                "daily_kwh_weekend":  round(_total * (_sat_scale + _sun_scale) / 2.0, 2),
                "monday_multiplier":   round(_mon_u, 3),
                "saturday_multiplier": round(_sat_u, 3),
                "sunday_multiplier":   round(_sun_u, 3),
                "weekend_multiplier":  round((_sat_u + _sun_u) / 2.0, 3),
                "window_days":         PROFILE_WINDOW_DAYS,
                "uplift_window_days":  DAY_UPLIFT_WINDOW_DAYS,
                "hourly_kwh": {
                    "tuefri":   hourly_tf,
                    "monday":   hourly_mon,
                    "saturday": hourly_sat,
                    "sunday":   hourly_sun,
                    "weekday":  hourly_wd,
                    "weekend":  hourly_we,
                },
            }

        data = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "generated_by": f"SigenEnergyManager v{self.pluginVersion}",
            "battery": {
                "capacity_kwh":       capacity,
                "efficiency":         efficiency,
                "health_cutoff_pct":  health_pct,
            },
            "inverter": {
                "max_kw":         inv_kw,
                "max_export_kw":  export_kw,
            },
            "tariff": {
                "export_rate_p": export_rate_p,
            },
            "resilience": {
                "summer_pct":           dawn_pct,
                "winter_pct":           winter_pct,
                "power_cut_buffer_kwh": 3.5,
            },
            "flood_prevention": {
                "soc_threshold_pct": FLOOD_PREV_SOC_THRESHOLD_PCT,
                "target_pct":        FLOOD_PREV_TARGET_PCT,
                "forecast_mult":     FLOOD_PREV_FORECAST_MULT,
            },
            "site": {
                "latitude":  site_lat,
                "longitude": site_lon,
                "timezone":  "Europe/London",
            },
        }
        # Only include the consumption block when we have a real 48-slot
        # profile so script callers can distinguish "plugin published" from
        # "fall back to local file".
        if consumption_block is not None:
            data["consumption"] = consumption_block
        path = ("/Library/Application Support/Perceptive Automation/"
                "Python Scripts/sigen_site_config.json")
        try:
            # Atomic — the optimiser script reads this file and must never
            # see a half-written copy.
            _atomic_write_json(path, data)
            self.logger.debug(f"[SiteConfig] Wrote shared config to {path}")
        except (OSError, TypeError, ValueError) as exc:
            # TypeError / ValueError: a value json cannot write (review 06-12-2026).
            self.logger.warning(f"[SiteConfig] Cannot write {path}: {exc}")

    def variableUpdated(self, orig_var, new_var):
        """Indigo callback when any subscribed variable changes value.

        Picks up `sigen_manager_paused` toggles and mirrors them into
        self.store["manager_paused"].  Plain string compare; accepts the usual
        truthy strings ('true', '1', 'yes', 'on').
        """
        super().variableUpdated(orig_var, new_var)
        if new_var.name != "sigen_manager_paused":
            return
        with self._state_lock:
            new_value = str(new_var.value).strip().lower()
            paused = new_value in ("true", "1", "yes", "on", "paused")
            if self.store.get("manager_paused", False) != paused:
                self._set_manager_paused(
                    paused, f"sigen_manager_paused={new_var.value!r}"
                )

    def shutdown(self):
        log(f"{PLUGIN_NAME} shutting down")
        # INDIGO STOPS THE CONCURRENT THREAD BEFORE IT CALLS shutdown() (review
        # 02-10-2026, plugin_base._pre_shutdown), and from then on self.sleep()
        # raises StopThread whatever the duration. The Modbus driver sleeps
        # through self.sleep, so every write after the first died on its throttle
        # or verify pause: the Flux release and the return to Self Consumption
        # below wrote register 40029 and nothing else, leaving a forced charge or
        # export running with nothing to stop it. Plain sleeps from here on; each
        # is at most a second, well inside Indigo's shutdown budget.
        if self.modbus is not None:
            self.modbus._sleep = time.sleep
        # Save the day's totals FIRST (5.139.1). Indigo force-kills a plugin about
        # 22 s after asking it to stop, and a hand-back during the Flux peak takes
        # longer than that: every restart inside 16:00-19:00 from 26-10-2026 on was
        # killed mid-write, before the save at the end of this method ever ran. The
        # save is local and fast; it is repeated at the end for the last tick.
        try:
            self._save_accumulators()
        except Exception as exc:
            log(f"Accumulator save on shutdown failed: {exc!r}", level="WARNING")
        self._save_house_cost()
        # Give the inverter up BEFORE anything else stops. The executor's journal
        # survives this process, so a claim left standing is a claim the next
        # start has to reconcile against hardware it cannot see the history of —
        # and the set_self_consumption below would otherwise be a write made over
        # the top of a live claim.
        released = ""
        try:
            with self._state_lock:
                released = self._flux_release("the plugin is shutting down")
        except Exception as exc:
            log(f"[Flux] Release on shutdown failed: {exc!r}", level="WARNING")
        if self.web_dashboard:
            try:
                self.web_dashboard.stop()
                log("[Web] Dashboard stopped")
            except Exception as exc:
                log(f"[Web] Dashboard stop error: {exc}", level="ERROR")
        # The plugin's own log file is closed LAST (review 06-12-2026). It was
        # closed here, before the hand-back and the final save, so a hand-back
        # that failed on stop was in the Indigo event log and missing from the
        # file a later diagnosis would read.
        global _plugin_log_fh
        try:
            if self.modbus is not None:
                self._hand_back_for_stop(released)
            self._save_accumulators()
        finally:
            if _plugin_log_fh is not None:
                try:
                    _plugin_log_fh.close()
                except Exception:
                    pass
                _plugin_log_fh = None

    # Seconds allowed for the ONE reconnect attempt shutdown makes. Indigo kills the
    # plugin about 22 s after asking it to stop; a TCP connect plus its probe read
    # at this timeout costs at most about twice this.
    SHUTDOWN_CONNECT_TIMEOUT_S = 3

    def _hand_back_for_stop(self, released):
        """Leave the inverter at the plain baseline when the plugin stops (5.141.0).

        Return to self-consumption on shutdown — unless the Flux release has just
        done exactly that and read it back. Its confirmed hand-back writes mode 2,
        both cutoffs and both power limits to the policy baseline, so writing it
        all again only spent the seconds Indigo does not give us (5.139.1).

        Otherwise, as _disengage_to_safe_baseline does for sleep and pause: Self
        Consumption with both power limits cleared, the discharge cutoff (40048)
        back to the health floor, the charge cutoff (40047) back to 100%, and the
        backup reserve (40046) back to the policy floor when the plugin owns it.
        Before 5.141.0 only the mode and limits were reset, so stopping during a
        grid import or a flood or Axle drain left the inverter refusing to charge
        above the import target, or to discharge below the raised floor, until
        the plugin next started — indefinitely, if it was disabled.

        The floors are released only once Self Consumption is confirmed: lifting
        the charge cutoff over a charge that is still running would remove its
        only backstop. Store flags are NOT changed, so a restart mid-event still
        resumes it, and _verify_ems_registers raises the floor again
        (raised_floor_unconfirmed).

        A link marked down gets ONE quick reconnect attempt, past the back-off.
        Anything that could not be handed back is a WARNING naming it.
        """
        if released == "released":
            try:
                self.modbus.disconnect()
            except Exception:
                pass
            return
        if not self.modbus.connected:
            try:
                self.modbus.connect(timeout=self.SHUTDOWN_CONNECT_TIMEOUT_S, retries=0,
                                    ignore_backoff=True)
            except Exception as exc:
                log(f"[Shutdown] Reconnect to hand the inverter back failed: {exc!r}",
                    level="WARNING")
        if not self.modbus.connected:
            log("[Shutdown] Could not reach the inverter to hand it back. It may still be "
                "in a forced charge or export, or holding a raised charge or discharge "
                "limit - check the Sigen app.", level="WARNING")
            return
        not_done = []
        try:
            mode_ok = bool(self.modbus.set_self_consumption())
        except Exception as exc:
            log(f"[Shutdown] Self Consumption hand-back raised: {exc!r}", level="WARNING")
            mode_ok = False
        if mode_ok:
            health = _as_float(self.pluginPrefs.get("batteryHealthCutoff"), 1.0)
            health = round(max(0.0, min(100.0, health)), 1)
            try:
                if not self.modbus.set_discharge_cutoff(health):
                    not_done.append(f"the discharge floor ({health:.0f}%)")
            except Exception as exc:
                not_done.append(f"the discharge floor ({exc!r})")
            try:
                if not self.modbus.set_charge_cutoff(100.0):
                    not_done.append("the charge limit (100%)")
            except Exception as exc:
                not_done.append(f"the charge limit ({exc!r})")
            try:
                if self._owns_backup_reserve():
                    reserve = self._policy_discharge_floor_pct()
                    if not self._set_backup_reserve(reserve):
                        not_done.append(f"the backup reserve ({reserve:.0f}%)")
            except Exception as exc:
                not_done.append(f"the backup reserve ({exc!r})")
        else:
            not_done.append("Self Consumption mode and power limits (so the charge "
                            "limit and discharge floor were left in place as backstops)")
        if not_done:
            log("[Shutdown] The inverter was NOT fully handed back: "
                + "; ".join(not_done) + " - check the Sigen app.", level="WARNING")
        else:
            log("[Shutdown] Inverter handed back: Self Consumption, discharge floor at "
                "the health cutoff, charge limit 100%")
        try:
            self.modbus.disconnect()
        except Exception:
            pass

    # ────────────────────────────────────────────────────────────────────────
    # Mac sleep / wake
    # ────────────────────────────────────────────────────────────────────────
    # Defensive: an unattended Mac could sleep for hours. If the inverter is
    # in a forced mode (force-charge, night-export) when sleep happens, that
    # mode would persist until wake — overcharging or over-discharging the
    # battery. Return to self-consumption (the safe baseline) on sleep, then
    # let the manager re-evaluate normally on wake. Modbus reconnects lazily
    # on next poll cycle; we only need to restart the web dashboard.
    # How long the sleep latch holds the tick if no wake follows (5.142.0). A real
    # sleep stops this process, so a tick still running this long after
    # prepare_to_sleep means the sleep was cancelled.
    SLEEP_LATCH_MAX_S = 300.0

    def prepare_to_sleep(self):
        log("Mac going to sleep - returning inverter to self-consumption and stopping dashboard")
        # Latch FIRST, so no tick can start driving the inverter while we hand it
        # back (see _tick).
        self.store["mac_asleep_at"] = time.time()
        # Same reasoning as shutdown, and more urgent: a sleeping Mac stops
        # calling step() altogether, and nothing in the executor is a hardware
        # timer. A Flux mode left running into a four-hour sleep would run for
        # four hours.
        try:
            with self._state_lock:
                self._flux_release("the Mac is going to sleep")
        except Exception as exc:
            log(f"[Flux] Release before sleep failed: {exc!r}", level="WARNING")
        if self.web_dashboard:
            try:
                self.web_dashboard.stop()
            except Exception as exc:
                log(f"[Web] Dashboard stop error on sleep: {exc}", level="ERROR")
        # Return to the safe self-consumption baseline AND release any raised
        # discharge-cutoff floor / VPP engagement (see _disengage_to_safe_baseline),
        # so an unattended sleep can't strand the battery above a raised SOC and
        # force grid import. The manager re-evaluates and re-applies on wake.
        # 5.142.0: under the state lock, so it cannot interleave with a control
        # stage that was already running when the sleep notice came.
        with self._state_lock:
            self._disengage_to_safe_baseline("Sleep")
        if self.modbus and self.modbus.connected:
            try:
                self.modbus.disconnect()
            except Exception:
                pass
        self._save_accumulators()
        super().prepare_to_sleep()
    prepareToSleep = prepare_to_sleep

    def wake_up(self):
        log("Mac woke - restarting dashboard; modbus reconnects on next poll, manager re-evaluates within 60s")
        self.store["mac_asleep_at"] = None
        super().wake_up()
        # Stop any dashboard still held before making a new one (review
        # 06-12-2026). prepare_to_sleep stops it, but a wake with no sleep call
        # before it, or a stop that failed, left the old server holding the
        # port: the new bind then failed, and the old server was no longer
        # reachable to stop.
        _old = getattr(self, "web_dashboard", None)
        if _old is not None:
            try:
                _old.stop()
            except Exception as exc:
                log(f"[Web] Could not stop the old dashboard on wake: {exc}", level="WARNING")
        try:
            self.web_dashboard = WebDashboard(
                self, port=WEB_DASHBOARD_PORT,
                bind_host=self._resolve_dashboard_bind(),
                auth_token=self._resolve_dashboard_token())
            self.web_dashboard.start()
            log(f"[Web] Dashboard at {self._dashboard_url(with_token=False)}")
        except Exception as exc:
            log(f"[Web] Dashboard restart on wake failed: {exc}", level="ERROR")
        # Force a fresh modbus poll on the next tick (not wait the full
        # interval). This makes the system feel responsive after sleep.
        self.store["last_modbus"] = 0.0
        self.store["last_manager"] = 0.0
    wakeUp = wake_up

    # Columns /api/halfhourly sends, in order (5.146.0).
    HALFHOURLY_FIELDS = ("start", "end", "pv_kwh", "home_kwh", "import_kwh",
                         "export_kwh", "soc_start", "soc_end", "import_rate_p",
                         "battery_charge_kwh", "battery_discharge_kwh")

    # ================================================================
    # Export sync check (v5.19) — Sigenergy vs Octopus settled exports
    # ================================================================
    #
    # Octopus settles export half-hourly readings over ~24-48h, so we only
    # compare days that are at least settle_days (default 3) old. Results
    # are cached on self.store so repeated calls (dashboard polling, action
    # callbacks, etc.) don't hammer the Octopus API.
    EXPORT_SYNC_WINDOW_DAYS    = 7
    EXPORT_SYNC_SETTLE_DAYS    = 3
    COST_SETTLE_WINDOW_DAYS    = 14  # settle whole-house cost for the last N days — wide enough
                                     # that a day whose gas/import settles late (Octopus can lag
                                     # several days, esp. daily-read gas) is not permanently missed
    COST_SETTLE_MIN_SLOTS      = 46  # require a (near-)complete electricity day (48 half-hours)
    EXPORT_SYNC_TOLERANCE_PCT  = 5.0
    EXPORT_SYNC_MIN_DAY_KWH    = 0.5    # below this daily total the % is noise, skip drift check
    EXPORT_SYNC_CACHE_TTL      = 6 * 3600   # 6 h — re-check four times/day at most
    # A refresh started for a web request that fails outright leaves nothing in
    # the cache, so every request would start another. One is enough for this long.
    EXPORT_SYNC_REFRESH_GAP_S  = 300
    # A day recorded with no import price is priced from the agreement in force
    # on it (audit of batch E). Each day costs Octopus up to two requests, and the
    # pass runs at every price refresh: so few days a run, and a day that could
    # not be priced is asked about again only after this long.
    AGREEMENT_PRICE_DAYS_PER_RUN = 3
    AGREEMENT_PRICE_RETRY_S      = 6 * 3600

    def deviceStartComm(self, dev):
        dev.stateListOrDisplayStateIdChanged()
        dev = indigo.devices[dev.id]   # re-fetch: state list changed, local object is stale
        try:
            self._set_device_initial_state(dev)
        except Exception as e:
            self.logger.error(f"deviceStartComm error for {dev.name}: {e}")

    def deviceStopComm(self, dev):
        pass

    @staticmethod
    def didDeviceCommPropertyChange(oldDevice, newDevice):
        """Suppress unnecessary deviceStopComm/deviceStartComm cycles.

        Devices in this plugin are created and managed internally from Modbus
        polling, Open-Meteo forecast updates and snapshot writes; there are no
        user-editable pluginProps that justify a comm restart. Returning False
        prevents Indigo from cycling comm on every internal
        replacePluginPropsOnServer write.
        """
        return False

    def runConcurrentThread(self):
        """Main 10-second polling loop.

        A failure in any single tick task must not kill the whole polling loop —
        one bad modbus read / forecast parse / VPP poll should be logged and
        retried on the next tick, not take the manager offline until a plugin
        restart. StopThread still propagates so shutdown stays clean. (Since
        v5.45.0 the tick does not hold _state_lock itself — each stage locks
        only its merge section — so no lock is ever held across the retry.)
        """
        try:
            while True:
                now = time.time()
                # Each stage inside _tick is isolated (tick_stages.py), so this
                # guard is only the last line of defence, for the few lines of
                # the tick that sit outside a stage. Same rate limit as a stage:
                # the first traceback at once, then one every ten minutes.
                with _tick_stages.for_plugin(self).guard("tick", now):
                    self._tick(now)
                # How long the pass took, kept for the once-a-day line and for a
                # warning when a slow one held the controller back (finding 143).
                tick_took = time.time() - now
                _note_tick_health(self, tick_took, now)
                # Sleep the REMAINDER of the interval, not the interval on TOP of
                # the work. The tick was doing its work and then sleeping the full
                # interval, so the real period was always (work + interval) and the
                # advertised "5 seconds" never happened: measured 43 s before the
                # v1.13 read tiering and 12 s after, against a 5 s setting.
                # Per-task interval checks inside _tick gate everything else, so
                # waking earlier costs nothing but a few float comparisons — and a
                # long interval is unaffected, because there the work is short and
                # the sleep is still nearly the whole interval.
                self.sleep(self._tick_sleep_seconds(
                    getattr(self, "modbus_poll_s", MODBUS_POLL_INTERVAL),
                    tick_took))
        except self.StopThread:
            pass

    # ================================================================
    # Main Poll Tick
    # ================================================================

    @staticmethod
    def _tick_sleep_seconds(poll_s, tick_took, base=10.0, floor=0.2):
        """Seconds to sleep after a tick that took `tick_took` to run.

        The remainder of the interval, so a poll starts every `poll_s` — or as
        soon as the last one finishes when the read is slower than that, which
        it is here (the Modbus read is 8 throttled transactions, ~7 s). The
        floor is belt-and-braces: work can only exceed the budget when it was
        genuinely slow, so a hot loop is not reachable, but 0.2 s costs nothing
        and removes the class of bug entirely.
        """
        return max(floor, min(poll_s, base) - max(0.0, tick_took))

    @staticmethod
    def _accum_interval_h(elapsed_s, poll_s):
        """Hours to attribute to one accounting pass, from MEASURED elapsed time.

        The fallback watt-integrators used the CONFIGURED poll interval, which
        is not how often a pass actually happens — 43 s of real cycle against a
        5 s setting meant they under-counted eightfold whenever the inverter's
        own daily registers were unavailable and the fallback ran. Clamped so a
        reconnect after a long outage cannot dump one huge slab into a daily
        total, and floored at zero so a clock step backwards cannot subtract.
        """
        return min(max(elapsed_s, 0.0), max(60.0, poll_s * 3.0)) / 3600.0

    def _tick(self, now):
        """Called every 10 seconds. Dispatches all timed tasks.

        v5.45.0 LOCKING MODEL: the tick no longer holds _state_lock for its
        whole duration (it used to stall every action callback and dashboard
        request behind a ~16-20s Modbus cycle or a slow HTTP fetch). Instead:
          - network stages (_poll_modbus, _refresh_forecast,
            _refresh_octopus_rates, _poll_vpp, _check_storm_watch,
            _settle_whole_house_costs) run their I/O UNLOCKED and take the
            lock only to merge results into the store;
          - control stages (_evaluate_manager incl. verify+act,
            _check_midnight, _check_scheduled_import) are SELF-LOCKING and run
            entirely under the lock — hardware decisions must stay serialised
            with the locked action callbacks;
          - the last_* stamps below are scalar dict ops with the tick as the
            only regular writer — safe without the lock.
        Contract pinned by test_concurrency.py.
        """
        # 5.142.0: going to sleep stops the tick. prepare_to_sleep hands the
        # inverter back, but nothing stopped this loop, and the next poll
        # reconnects by itself, so Flux or the manager could take the inverter
        # again in the seconds before the Mac actually slept, and hold it for the
        # whole sleep. The latch is cleared by wake_up, and expires on its own
        # if the ticks carry on for SLEEP_LATCH_MAX_S (the sleep never happened).
        asleep_at = self.store.get("mac_asleep_at")
        if asleep_at:
            if now - asleep_at < self.SLEEP_LATCH_MAX_S:
                return
            self.store["mac_asleep_at"] = None
            log("[Sleep] The Mac did not go to sleep after all - resuming control")
        # EACH STAGE RUNS BY ITSELF (review 06-12-2026, tick_stages.py). One try
        # used to cover the whole tick, so a stage that raised skipped every stage
        # after it, on this tick and on each one that followed. `stage(...)`
        # passes StopThread through, logs any other exception with a rate-limited
        # traceback, backs the failed stage off (stamp and interval given) and
        # lets the next stage run. It changes nothing while a stage is working:
        # the order, the intervals and the stamps below are as they were.
        stage = _tick_stages.for_plugin(self).guard

        # Date rotation only needs checking every ~hour (Phase 4C).  Skipping
        # the per-tick filesystem stat avoids 8,640 redundant calls/day.
        # Stamped BEFORE the call, so a log folder that cannot be opened is
        # tried again in an hour and not on every tick.
        with stage("log file", now, "last_log_check", 3600.0):
            if now - self.store.get("last_log_check", 0.0) >= 3600.0:
                self.store["last_log_check"] = now
                _ensure_plugin_log(self.data_dir)

        # 1. Modbus poll. Stamp BEFORE the call: the outage back-off inside
        # _apply_modbus_result pushes last_modbus into the future, and
        # stamping afterwards would clobber it (which is exactly what made
        # the v5.43.0 back-off silently ineffective — caught in the v5.45.0
        # locking review, pinned by test_outage_backoff_survives_the_tick).
        with stage("inverter poll", now, "last_modbus",
                   lambda: getattr(self, "modbus_poll_s", MODBUS_POLL_INTERVAL)):
            if now - self.store["last_modbus"] >= getattr(self, "modbus_poll_s", MODBUS_POLL_INTERVAL):
                self.store["last_modbus"] = now
                self._poll_modbus()

        # 2. Solar forecast (before manager so decision always has fresh data)
        with stage("solar forecast", now, "last_forecast", FORECAST_FETCH_INTERVAL):
            if now - self.store["last_forecast"] >= FORECAST_FETCH_INTERVAL:
                self._refresh_forecast()
                self.store["last_forecast"] = now

        # 2b. Octopus Flux supervisor (draft, off by default). Runs on EVERY tick
        # and BEFORE the manager, deliberately:
        #   * before, so that within one tick Flux has already claimed or let go
        #     by the time the manager looks at the inverter — the manager must
        #     never act on registers a claim is about to change, and must never
        #     have its own act pass fight a live claim;
        #   * every tick rather than on the manager's 60 s cadence, because
        #     letting go has to be prompt. Taking control is rate-limited inside
        #     the supervisor's own stand-down rules; giving it up is not.
        # Costs nothing when the feature is off: one preference read and a return.
        # 5.147.0: BEFORE the supervisor, so that at 02:00 the warm-up has let go
        # by the time Flux plans and claims on the same tick.
        with stage("cold-night warm-up", now):
            self._cold_warmup_tick()
        with stage("Flux supervisor", now):
            self._flux_supervisor_tick()
        with stage("carried Axle window watch", now):
            self._vpp_watch_carried_window()
        with stage("overnight charge cutoff", now):
            self._stop_overnight_charge_at_cutoff()

        # 3. Battery manager evaluation (every 60s — matches Modbus poll frequency)
        with stage("battery manager", now, "last_manager", MANAGER_EVAL_INTERVAL):
            if now - self.store["last_manager"] >= MANAGER_EVAL_INTERVAL:
                self._evaluate_manager()
                self.store["last_manager"] = now

        # 3b. The plan ahead (5.152.0). Reads what the supervisor reads and
        # commands nothing. Stamped before the call, so a plan that cannot be
        # made is tried again after a wait and not on every tick. 5.153.1: the
        # wait is FORWARD_PLAN_RETRY while no fresh plan is on show. The stage is
        # given the same wait, so a pass that RAISES is backed off by it too: with
        # 300 there and 30 here, a raising pass came round again on every tick.
        with stage("plan ahead", now, "last_forward_plan", self._forward_plan_wait):
            if now - self.store.get("last_forward_plan", 0.0) >= self._forward_plan_wait():
                self.store["last_forward_plan"] = now
                self._forward_plan_refresh()

        # 4. Octopus rates — on a worker (review 02-10-2026). Inline, a run of
        #    Octopus timeouts (15 s each) held the whole tick: no Modbus poll and
        #    no Flux supervision from 18:55:41 to 18:58:51 on 1 Oct, inside a
        #    paid Axle window. The menu and action refreshes already run this
        #    on Indigo's own thread, so a second thread is nothing new for it.
        with stage("Octopus rates", now, "last_octopus", OCTOPUS_RATES_INTERVAL):
            _retry_at = self.store.get("octopus_retry_at")
            if ((now - self.store["last_octopus"] >= OCTOPUS_RATES_INTERVAL
                 or (_retry_at is not None and now >= _retry_at))
                    and self._start_octopus_refresh()):
                self.store["last_octopus"] = now
                # octopus_retry_at is the worker's alone: it rewrites it after every
                # read. A clear here could land after the worker had set the next try.

        # 5. Consumption profile (daily)
        with stage("consumption profile", now, "last_profile", OCTOPUS_PROFILE_INTERVAL):
            if now - self.store["last_profile"] >= OCTOPUS_PROFILE_INTERVAL:
                self._refresh_consumption_profile()
                self.store["last_profile"] = now

        # 5b. Whole-house cost settle (every 6h — backfill settled gas/import/cost)
        with stage("whole-house cost settle", now, "last_cost_settle", COST_SETTLE_INTERVAL):
            if now - self.store.get("last_cost_settle", 0.0) >= COST_SETTLE_INTERVAL:
                self._settle_whole_house_costs()
                self.store["last_cost_settle"] = now

        # 6. VPP polling (adaptive)
        with stage("Axle VPP poll", now, "last_vpp", self._vpp_poll_interval):
            vpp_interval = self._vpp_poll_interval()
            if now - self.store["last_vpp"] >= vpp_interval:
                self._poll_vpp()
                self.store["last_vpp"] = now

        # 7. Accumulator save
        with stage("saved totals", now, "last_acc_save", ACCUMULATOR_SAVE_INTERVAL):
            if now - self.store["last_acc_save"] >= ACCUMULATOR_SAVE_INTERVAL:
                self._save_accumulators()
                self.store["last_acc_save"] = now

        # 7b. House energy cost totals (5.149.0): published every minute, saved
        # every five.
        with stage("house energy cost publish", now, "last_house_cost_pub",
                   HOUSE_COST_PUBLISH_INTERVAL):
            if now - self.store.get("last_house_cost_pub", 0.0) >= HOUSE_COST_PUBLISH_INTERVAL:
                self.store["last_house_cost_pub"] = now
                self._publish_house_cost()
        with stage("house energy cost save", now, "last_house_cost_save",
                   HOUSE_COST_SAVE_INTERVAL):
            if now - self.store.get("last_house_cost_save", 0.0) >= HOUSE_COST_SAVE_INTERVAL:
                self.store["last_house_cost_save"] = now
                self._save_house_cost()

        # 8. Daily midnight tasks
        with stage("midnight task", now):
            self._check_midnight()

        # 9. Check scheduled import
        with stage("scheduled import", now):
            self._check_scheduled_import()

        # 10. Storm watch (every 2 hours) - on a worker, as the Octopus rates
        #     are (06-12-2026). It reads two web feeds one after the other, and
        #     inline a slow one held the whole tick: no Modbus poll and no Flux
        #     supervision for half a minute or more, at a time set by when the
        #     plugin started, so it could land in the 4pm sale or an Axle window.
        with stage("storm watch", now, "last_storm_watch", STORM_WATCH_INTERVAL):
            if (now - self.store["last_storm_watch"] >= STORM_WATCH_INTERVAL
                    and self._start_storm_watch()):
                self.store["last_storm_watch"] = now

        # 10b. Saving Sessions — notify on newly-announced events, and refresh the
        # joined-window cache. Hourly normally; every 10 min once a known session is
        # within SAVING_SESSIONS_SOON_HOURS, because OPTING IN is a thing the owner
        # does in the Octopus app minutes before the window and we would otherwise
        # not see it until after the session had started.
        with stage("Saving Sessions", now, "last_saving_sessions",
                   self._saving_sessions_interval):
            if now - self.store["last_saving_sessions"] >= self._saving_sessions_interval():
                self._check_saving_sessions()
                self.store["last_saving_sessions"] = now

        # 10c. Free-hour credits (v5.116.0): has Octopus paid back the electricity
        # used in a booked free hour? Network I/O unlocked, like 10b.
        with stage("free-hour credits", now, "last_free_hour_check", FREE_HOUR_CHECK_INTERVAL):
            if now - self.store.get("last_free_hour_check", 0.0) >= FREE_HOUR_CHECK_INTERVAL:
                self._check_free_hour_credits()
                self.store["last_free_hour_check"] = now

        # 10c-ii. What Octopus billed, for /api/bills. For show only, so all of it is
        # done on a worker: this pass looks at the clock and no more.
        with stage("Octopus bills", now, "last_bills_check", BILLS_CHECK_INTERVAL):
            last_check = self.store.setdefault(
                "last_bills_check", now - BILLS_CHECK_INTERVAL + BILLS_START_WAIT)
            if now - last_check >= BILLS_CHECK_INTERVAL and self._start_bills_read():
                self.store["last_bills_check"] = now

        # 10d. A Pushover that did not go (quiet hours, the Pushover plugin off)
        # and cannot be written again is tried again here (review 06-12-2026,
        # finding 77). Nothing to do, and nothing read, while the list is empty.
        with stage("unsent Pushover retry", now, "last_unsent_push_try",
                   UNSENT_PUSH_RETRY_INTERVAL):
            if (self.store.get("unsent_pushes")
                    and now - self.store.get("last_unsent_push_try", 0.0)
                    >= UNSENT_PUSH_RETRY_INTERVAL):
                self.store["last_unsent_push_try"] = now
                self._retry_unsent_pushes(now)

        # 11. Write energy summary to Indigo variables + SQLite (every 30 min).
        # The half-hourly row has its own guard inside the stage, so a failed
        # row still lets the stamp be set and the variables (11b) be written.
        with stage("energy summary", now, "last_energy_var", ENERGY_VAR_INTERVAL):
            if now - self.store["last_energy_var"] >= ENERGY_VAR_INTERVAL:
                with stage("half-hourly record", now):
                    # True = the half-hourly anchors moved. They are saved at
                    # once (review 06-12-2026, finding 9): a kill before the
                    # next five-minute save would otherwise leave the OLD
                    # anchors on disk beside a row already written from them.
                    if self._log_halfhourly_to_db() is True:
                        self._save_accumulators()
                # Stamped HERE, before the variables are written (audit of batch
                # B, 06-12-2026). The stamp came after them, so a variables
                # write that raised left it unset: the stage back-off then ran
                # this block again a minute later and wrote a one-minute row,
                # about 29 short rows in each half hour.
                self.store["last_energy_var"] = now
                self.store["energy_vars_due"] = True
        # 11b. The variables, as a stage of their own. A failed write is logged
        # by the stage guard and tried again a minute later, and no half-hourly
        # row is written on the way.
        with stage("energy summary variables", now, "last_energy_vars_try",
                   ENERGY_VARS_RETRY_INTERVAL):
            if (self.store.get("energy_vars_due")
                    and now - self.store.get("last_energy_vars_try", 0.0)
                    >= ENERGY_VARS_RETRY_INTERVAL):
                self.store["last_energy_vars_try"] = now
                self._write_energy_summary_variables()
                self.store["energy_vars_due"] = False

        # 12. Unconfirmed VPP hand-back — re-assert on the 10s tick (v5.64).
        # 5.142.0: a CONTROL stage, so it runs under the lock like the others; it
        # wrote Modbus and store flags unlocked, beside a locked action callback.
        with stage("Axle hand-back retry", now):
            with self._state_lock:
                self._retry_vpp_handback()

        # 12a. Axle settlement mail (v5.95.0). Runs BEFORE the freshness check
        # below, so an import found here clears the staleness warning on the same
        # pass rather than leaving the log contradicting itself for six hours.
        with stage("Axle mail scan", now, "last_mail_scan", AXLE_MAIL_SCAN_INTERVAL):
            if now - self.store.get("last_mail_scan", 0.0) >= AXLE_MAIL_SCAN_INTERVAL:
                try:
                    self._scan_axle_mail()
                except self.StopThread:
                    raise    # the plugin is stopping: not a failed scan
                except Exception as exc:
                    vpp_log(f"[VPP] Axle mail scan failed: {exc}", "WARNING")
                self.store["last_mail_scan"] = now

        # 12a-ii. Axle account read (v5.103.0). AFTER the mail scan, so on a
        # tick where both run the account's own figures are the last word -
        # they are Axle's authentic rows, where the mail gives a row we built
        # from prose. Both are window-keyed, so the order only decides which
        # wins a tie, and it should be this one.
        with stage("Axle account read", now, "last_account_poll", AXLE_ACCOUNT_POLL_INTERVAL):
            if now - self.store.get("last_account_poll", 0.0) >= AXLE_ACCOUNT_POLL_INTERVAL:
                try:
                    self._poll_axle_account()
                except self.StopThread:
                    raise    # the plugin is stopping: not a failed read
                except Exception as exc:
                    vpp_log(f"[VPP] Axle account read failed: {exc}", "WARNING")
                self.store["last_account_poll"] = now

        # 12b. Earnings-ledger freshness (v5.92.0). Local file work only.
        with stage("Axle ledger check", now, "last_ledger_check", VPP_LEDGER_CHECK_INTERVAL):
            if now - self.store.get("last_ledger_check", 0.0) >= VPP_LEDGER_CHECK_INTERVAL:
                self._check_ledger_freshness()
                self.store["last_ledger_check"] = now

        # 13. Happy Hour overrun backstop — independent of the primary end path.
        # Under the lock for the same reason as step 12 (5.142.0).
        with stage("Happy Hour overrun backstop", now):
            with self._state_lock:
                self._check_happy_hour_overrun()

    # ================================================================
    # Modbus Polling
    # ================================================================

    def _poll_modbus(self):
        """Read all inverter registers and update sigenergyInverter device states.

        v5.45.0: the throttled read cycle (~16-20s) runs WITHOUT _state_lock —
        only the merge of the result takes it. A locked callback commanding a
        write mid-cycle interleaves safely (the modbus client serialises each
        transaction internally).
        """
        client = self.modbus
        if not client:
            return

        data = client.read_all()        # NETWORK — unlocked
        with self._state_lock:
            if data is None and client is not self.modbus:
                # v5.112.3: a prefs save replaced the driver while this cycle
                # ran on the old one, so the failure is the plugin's own
                # disconnect, not the inverter's. Counting it logged "Inverter
                # poll failed" at WARNING and advanced the failure count toward
                # the back-off (22-09-2026 21:54); the new driver polls on the
                # next tick.
                self.logger.debug("[Modbus] Discarded a read from the replaced "
                                  "driver - preferences were saved mid-cycle")
                return
            self._apply_modbus_result(data)
        # 5.151.0: the named alarms, OUTSIDE the state lock because a push may be
        # sent (no network call under the lock). Only this thread touches the
        # alarm record. Wrapped whole: an advisory reading must never cost the
        # poll, and it changes nothing the battery is driven by.
        if data is not None:
            self._alarm_stage(data)

    def _apply_modbus_result(self, data):
        """Merge a read_all() result into store/devices. Caller holds the lock."""
        if data is None:
            # Track consecutive failures: one WARNING at the transition (the
            # modbus layer's per-cycle lines cover detail), then widen the
            # effective poll gap so a long outage doesn't re-run a failed
            # cycle every few seconds (60s after 3 fails, 300s after 10).
            fails = self.store.get("modbus_consecutive_failures", 0) + 1
            self.store["modbus_consecutive_failures"] = fails
            if fails == 1:
                # When the silence began, so the recovery line can say how long
                # it lasted (finding 142).
                self.store["modbus_first_failure_at"] = time.time()
                log("[Modbus] The inverter did not answer. The last good reading is "
                    "kept, and it is asked again less often while it stays silent.",
                    level="WARNING")
            if fails >= 10:
                backoff = 300
            elif fails >= 3:
                backoff = 60
            else:
                backoff = 0
            if backoff:
                self.store["last_modbus"] = (
                    time.time() + backoff
                    - getattr(self, "modbus_poll_s", MODBUS_POLL_INTERVAL))
            self._update_inverter_device_offline()
            return

        if self.store.get("modbus_consecutive_failures", 0) > 0:
            log(_modbus_recovery_line(self.store["modbus_consecutive_failures"],
                                      self.store.get("modbus_first_failure_at"),
                                      time.time()))
        self.store["modbus_consecutive_failures"] = 0
        self.store["modbus_first_failure_at"]     = None
        data["_read_at"] = time.time()   # staleness stamp for _evaluate_manager
        self.latest_inverter_data = data
        self._house_cost_step(data)

        # Detect grid-status transitions in either direction so the power-cut
        # log captures both the start and end of every outage.  Key the edges on a
        # GENUINE off-grid status (register 30009 = 1/2 → "Off-grid …") and on an
        # in-progress-outage flag, NOT on "any value that isn't On-grid": a transient
        # unmapped read ("Unknown (N)") must not fire a false outage notification, and
        # an Unknown→On-grid blip must not fire a false "restored".
        new_grid_status  = data.get("gridStatus", "On-grid")
        in_outage        = self.store.get("power_cut_started_at") is not None
        is_off_grid      = new_grid_status.startswith("Off-grid")
        now_utc          = datetime.now(timezone.utc)
        if is_off_grid and not in_outage:
            # Outage started
            self.store["power_cut_started_at"] = now_utc
            event_str = (
                f"{now_utc.strftime('%Y-%m-%d %H:%M')} UTC - grid LOST "
                f"({new_grid_status})"
            )
            self.store["power_cut_events"].append(event_str)
            # Cap log at 100 entries to bound memory
            if len(self.store["power_cut_events"]) > 100:
                self.store["power_cut_events"] = self.store["power_cut_events"][-100:]
            log(f"[PowerCut] Grid lost - entering {new_grid_status} mode",
                level="WARNING")
            self._save_accumulators()   # crash-safe copy — a restart mid-outage must not re-alert
            self._send_power_cut_notification("lost", detail=new_grid_status)
        elif in_outage and new_grid_status == "On-grid":
            # Outage ended (we were genuinely off-grid and the grid is now back)
            started = self.store.get("power_cut_started_at")
            duration_str = ""
            seconds = None      # unknown stays unknown: the alert then says no length
            if started:
                seconds = (now_utc - started).total_seconds()
                if seconds < 120:
                    duration_str = f" (duration {seconds:.0f}s)"
                elif seconds < 3600:
                    duration_str = f" (duration {seconds/60:.1f} min)"
                else:
                    duration_str = f" (duration {seconds/3600:.1f} h)"
            event_str = (
                f"{now_utc.strftime('%Y-%m-%d %H:%M')} UTC - grid RESTORED"
                f"{duration_str}"
            )
            self.store["power_cut_events"].append(event_str)
            if len(self.store["power_cut_events"]) > 100:
                self.store["power_cut_events"] = self.store["power_cut_events"][-100:]
            self.store["power_cut_started_at"]  = None
            self.store["power_restored_time"]   = now_utc
            # Only arm the export lockout if export is actually enabled — otherwise
            # there is nothing to lock out and _resolve_export_lockout would fire a
            # phantom 'lockout cleared' on its next pass.
            export_pref = bool(self.pluginPrefs.get("exportEnabled", False))
            if export_pref:
                self.store["power_cut_lockout_active"] = True
                self.pluginPrefs["powerRestoredTime"]  = now_utc.isoformat()
                self._save_accumulators()   # crash-safe copy — prefs alone only persist on graceful shutdown
                # Name BOTH release rules. Since v5.50.0 the lockout also lifts
                # when the day's own solar can refill the reserve unaided, so a
                # message quoting only the SOC floor makes an early resume look
                # like a fault (live: 26-Jul-2026, export resumed at 74%).
                log(
                    f"[PowerCut] Grid restored after outage - export locked for "
                    f"{POWER_CUT_LOCKOUT_HOURS:.0f} hours as precaution (export resumes "
                    f"early if SOC reaches {self._power_cut_lockout_soc_floor():.0f}%, or "
                    f"if today's solar can refill that reserve on its own"
                    f"{'; the Flux sale waits for all of it' if self._flux_enabled() else ''})",
                    level="WARNING",
                )
                # Record what the solar rule thinks RIGHT NOW, with its figures.
                # On 26-Jul-2026 export sat suppressed for 20 minutes after the
                # restore and nothing in the log said what was being judged, so
                # the only honest answer afterwards was "we cannot tell". One
                # line here makes the next one answerable.
                outlook = self._solar_refill_outlook(
                    _as_float(data.get("batterySoc"), None))
                if outlook:
                    log(f"[PowerCut] Solar-refill outlook at restore: "
                        f"{'RELEASES' if outlook['releases'] else 'holds'} - "
                        f"{outlook['surplus_kwh']:.1f} kWh spare vs "
                        f"{outlook['needed_kwh']:.1f} kWh needed, "
                        f"daytime={outlook['is_daytime']}")
                self._trigger_event("powerCutLockoutStarted")
            else:
                log("[PowerCut] Grid restored after outage (export disabled - "
                    "no export lockout needed)", level="WARNING")
                self._save_accumulators()   # clear the persisted outage marker (export branch saved above)
            self._send_power_cut_notification("restored", detail=duration_str,
                                              outage_seconds=seconds)
        self.store["grid_status_prev"] = new_grid_status

        # Update daily energy accumulators
        self._observe_energy_counters(data)

        # Accumulate home load into persistent half-hourly profile
        self._refresh_away_state()
        self._accumulate_home_profile(max(0.0, float(data.get("homePowerWatts", 0))))

        # Update device states
        self._update_inverter_device(data)

    # ================================================================
    # Storm Watch
    # ================================================================

    def _resolve_pushover_user(self):
        """Return the Pushover user/group key, preferring IndigoSecrets.py over PluginConfig.

        Returns "" and logs an ERROR (once per call) if neither source is set.
        Callers should treat "" as "skip alert".
        """
        token = PUSHOVER_USER_TOKEN or self.pluginPrefs.get("pushoverUserToken", "")
        if not token:
            log(
                "[Pushover] No user/group key configured. Set PUSHOVER_USER_TOKEN in "
                "IndigoSecrets.py or fill in 'Pushover user/group key' under Plugins -> "
                "Sigenergy Manager -> Configure. Alert skipped.",
                level="ERROR",
            )
        return token

    def _is_in_quiet_hours(self):
        """True if the current local time falls within the configured Pushover
        quiet-hours window.  Window may straddle midnight (e.g. 22:00 → 07:00).
        Blank/invalid config returns False so alerts always send."""
        start_str = (self.pluginPrefs.get("pushoverQuietStart") or "").strip()
        end_str   = (self.pluginPrefs.get("pushoverQuietEnd")   or "").strip()
        if not start_str or not end_str:
            return False
        try:
            sh, sm = [int(x) for x in start_str.split(":")]
            eh, em = [int(x) for x in end_str.split(":")]
        except (ValueError, AttributeError):
            return False
        now       = _london_now()
        now_min   = now.hour * 60 + now.minute
        start_min = sh * 60 + sm
        end_min   = eh * 60 + em
        if start_min <= end_min:
            return start_min <= now_min < end_min
        # straddles midnight
        return now_min >= start_min or now_min < end_min

    def _send_pushover(self, title, message, priority="0"):
        """Send a Pushover notification. True only when it was handed to Pushover.

        Honours the configured sound (pluginPrefs.pushoverSound, default
        'vibrate') and quiet-hours window.  HIGH-priority alerts (priority>=1)
        always send regardless of quiet hours so storm amber/red and VPP
        release failures are never silenced.

        Review 06-12-2026 (findings 22, 40, 76 and 77). Every message is made
        ASCII here (the pound sign is kept) and a body over Pushover's 1024
        characters is cut at the end of a sentence, with the full text written
        to the event log. The return value says whether the message went:
        False for no user key, quiet hours, a Pushover plugin that is off, or
        an error, so a caller can keep its "already told" mark for a message
        that was really sent.
        """
        title = _ascii_plain("" if title is None else str(title))
        body, was_cut = _cap_pushover_body(_ascii_plain("" if message is None else str(message)))
        user = self._resolve_pushover_user()
        if not user:
            return False
        try:
            priority_int = int(priority)
        except (TypeError, ValueError):
            priority_int = 0
        if priority_int < 1 and self._is_in_quiet_hours():
            log(f"[Pushover] suppressed (quiet hours): {title}")
            return False
        sound = self.pluginPrefs.get("pushoverSound", "vibrate") or "vibrate"
        try:
            pushover = indigo.server.getPlugin("io.thechad.indigoplugin.pushover")
            if pushover and pushover.isEnabled():
                pushover.executeAction("send", props={
                    "msgTitle":    title,
                    "msgBody":     body,
                    "msgUser":     user,
                    "msgPriority": str(priority),
                    "msgSound":    sound,
                })
                log(f"[Pushover] sent: {title}")
                if was_cut:
                    full = " ".join(_ascii_plain(str(message)).split())
                    log(f"[Pushover] The message \"{title}\" was too long for one "
                        f"Pushover and was cut short. In full: {full}")
                return True
            log("[Pushover] The Pushover plugin is not running, so the alert "
                f"\"{title}\" was not sent.", level="ERROR")
        except Exception as exc:
            log(f"[Pushover] send failed: {exc}", level="ERROR")
        return False



    # ================================================================
    # Data directory backup (weekly, Monday midnight)
    # ================================================================

    def _backup_data_dir(self, date_str):
        """Write a tar.gz of the small JSON / SQLite files in the data dir.

        Cheap protection against accumulator / SoH / daily_history corruption.
        Backups go to a sibling 'data_backup/' folder; only the 8 most recent
        are kept (~2 months of weekly snapshots).
        """
        import tarfile
        files_to_backup = [
            "accumulators.json",
            "daily_history.json",
            "home_load_profile.json",
            "soh_history.json",
            "forecast_accuracy.json",
            "energy_timeseries.db",
            "openmeteo_combined_cache.json",
        ]
        backup_dir = os.path.join(self.data_dir, "data_backup")
        try:
            os.makedirs(backup_dir, exist_ok=True)
        except OSError as exc:
            self.logger.warning(f"[Backup] Cannot create backup dir: {exc}")
            return

        tar_name = f"sigen_data_{date_str}.tar.gz"
        tar_path = os.path.join(backup_dir, tar_name)
        added = 0
        try:
            with tarfile.open(tar_path, "w:gz") as tar:
                for fname in files_to_backup:
                    fpath = os.path.join(self.data_dir, fname)
                    if os.path.exists(fpath):
                        tar.add(fpath, arcname=fname)
                        added += 1
            size_kb = os.path.getsize(tar_path) / 1024.0
            log(f"[Backup] Wrote {tar_name} ({added} files, {size_kb:.1f} KB)")
        except OSError as exc:
            self.logger.warning(f"[Backup] Failed: {exc}")
            return

        # Retention: keep the 8 most recent tarballs.  Sort by filename which
        # embeds an ISO date, so lexicographic sort = chronological.
        try:
            existing = sorted(
                fn for fn in os.listdir(backup_dir)
                if fn.startswith("sigen_data_") and fn.endswith(".tar.gz")
            )
            for fn in existing[:-8]:
                try:
                    os.remove(os.path.join(backup_dir, fn))
                    self.logger.debug(f"[Backup] Pruned old backup {fn}")
                except OSError:
                    pass
        except OSError:
            pass

    # ================================================================
    # Auto-update notifier (GitHub releases)
    # ================================================================

    def _check_for_update(self):
        """Ask GitHub, at most once a day, whether a newer version is out.

        Returns at once: the request runs on a daemon thread, which is returned
        (None when a check was made in the last 24 hours). The time of the check
        is kept in pluginPrefs so a restart does not ask again within the day,
        whether or not GitHub answered.
        """
        last_check_str = self.pluginPrefs.get("lastUpdateCheck", "")
        try:
            last_check = datetime.fromisoformat(last_check_str)
        except (ValueError, TypeError):
            last_check = datetime.min
        if 0 <= (datetime.now() - last_check).total_seconds() < 86400:
            return   # already checked within the last 24 hours

        # Review 06-12-2026: stamped BEFORE the request, and the request made on
        # a thread of its own. The stamp used to be written only after a good
        # answer, so while GitHub could not be reached every restart waited out
        # the ten-second timeout again before its first tick.
        self.pluginPrefs["lastUpdateCheck"] = datetime.now().isoformat()
        worker = threading.Thread(target=_update_check_worker,
                                  args=(str(self.pluginVersion), self.logger),
                                  name="SigenUpdateCheck", daemon=True)
        worker.start()
        return worker

    # ================================================================
    # Trigger Events
    # ================================================================

    def triggerStartProcessing(self, trigger):
        """Indigo lifecycle: called when a trigger configured against this
        plugin is enabled.  Store the trigger object so _trigger_event() can
        fire it later via indigo.trigger.execute().
        """
        self.event_triggers[trigger.id] = trigger
        if self.debug:
            log(f"[Trigger] Registered: id={trigger.id} type={trigger.pluginTypeId}")

    def triggerStopProcessing(self, trigger):
        """Indigo lifecycle: called when a trigger is disabled or deleted."""
        self.event_triggers.pop(trigger.id, None)
        if self.debug:
            log(f"[Trigger] Unregistered: id={trigger.id} type={trigger.pluginTypeId}")

    # ================================================================
    # Device State Updates
    # ================================================================

    def _pack_count(self):
        """How many battery modules the stack holds.

        ASK THE HARDWARE FIRST: register 31024 is the PACK/BCU count in the
        official protocol, so the inverter simply tells us (4 here). That
        beats the old arithmetic, which divided capacity by an assumed
        8.76 kWh module — right for a SigenStor, a guess for anything else.
        Order: explicit pref -> the register -> the division -> 0.

        Returns 0 when it cannot be worked out, and the pack-balance
        inference then simply doesn't run, which is the right answer for a
        system whose shape we do not know."""
        prefs = getattr(self, "pluginPrefs", None) or {}
        override = _as_int(prefs.get("batteryPackCount"), 0)
        if override > 0:
            return override
        reported = _as_int((getattr(self, "latest_inverter_data", None) or {}).get("packCount"), 0)
        if 0 < reported <= 16:          # the protocol's own sanity bound
            return reported
        module = _as_float(prefs.get("batteryModuleKwh"), 8.76)
        if module <= 0:
            return 0
        n = int(round(BATTERY_CAPACITY_KWH / module))
        # Only trust a clean division — a capacity that is not a whole number
        # of modules means the module size is wrong for this stack.
        if n < 1 or abs(n * module - BATTERY_CAPACITY_KWH) > 0.5:
            return 0
        return n

    # ================================================================
    # Action dialog pre-population (Indigo getActionConfigUiValues)
    # ================================================================

    def getActionConfigUiValues(self, plugin_props, type_id, dev_id):
        """Pre-fill action dialogs with live values where useful.

        For Force Grid Import: defaults the target SOC to current SOC + 20%
        (clamped to 95%), so the slider opens at a sensible "top-up by ~20%"
        position rather than a static 80%.

        For Force Grid Export: defaults the kW field to the configured DNO
        export limit (4 kW by default) rather than a hardcoded 4.0.

        Any user-saved values in plugin_props take precedence — we only
        write a key when the user hasn't already set it.
        """
        values = indigo.Dict(plugin_props) if plugin_props else indigo.Dict()
        errors = indigo.Dict()
        try:
            inv = self.latest_inverter_data or {}
            soc = float(inv.get("batterySoc", 0.0))
            if type_id == "forceGridImport":
                if not values.get("targetSocPct"):
                    suggested = int(min(95, max(20, round(soc + 20))))
                    values["targetSocPct"] = str(suggested)
                if not values.get("powerKw"):
                    values["powerKw"] = str(
                        _as_float(self.pluginPrefs.get("inverterMaxKw"), "10.0")
                    )
            elif type_id == "forceExport":
                # powerKw is the discharge HEADROOM (grid export is DNO-capped) —
                # default it to the inverter max so the dialog opens at full export.
                if not values.get("powerKw"):
                    values["powerKw"] = str(
                        _as_float(self.pluginPrefs.get("inverterMaxKw"), "10.0")
                    )
        except Exception as exc:
            self.logger.debug(f"getActionConfigUiValues fallback: {exc}")
        return (values, errors)

    def _grid_outage_active(self):
        """True only during a FRESH, VERIFIED grid outage. Two sources must agree.

        `power_cut_started_at` is set by _apply_modbus_result on a genuine
        `Off-grid` status from register 30009 — deliberately not on "any value
        that is not On-grid", so an unmapped `Unknown (N)` read cannot fire it.
        That flag alone is not enough here: it survives a poll loop that has died,
        and this answer lowers a safety floor. So the LIVE reading must still say
        off-grid, and it must be recent enough to be a reading rather than a
        memory.
        """
        if self.store.get("power_cut_started_at") is None:
            return False
        data = self.latest_inverter_data or {}
        if not str(data.get("gridStatus", "")).startswith("Off-grid"):
            return False
        read_at = float(data.get("_read_at") or 0.0)
        if not read_at:
            return False
        poll_s = getattr(self, "modbus_poll_s", MODBUS_POLL_INTERVAL)
        return (time.time() - read_at) <= (3 * poll_s + 60)

    # Tier names by rank, cheapest first, for a day with that many distinct prices.
    _TIER_LABELS = {1: ("Standard",), 2: ("Off-peak", "Standard"),
                    3: ("Off-peak", "Day", "Peak")}

    # ---- banded (time-of-use) pricing, both sides -----------------------
    # Paired Flux bills BOTH directions by band, so a day's import is only priced
    # right when each kWh is valued at the band it was bought in. Until v5.110.0
    # only the export side was weighted; import went on being valued at whatever
    # band happened to be in force when the page was loaded, so the same morning's
    # import cost 14.6p at 03:00, 24.4p at noon and 34.1p during the peak.
    _BAND_SIDES = {
        "import": ("flux_import_slots", "grid_import_kwh", "import_valid_from"),
        "export": ("flux_export_slots", "grid_export_kwh", "export_valid_from"),
        # 5.148.0: the house's own use, weighed by the IMPORT prices. Not a
        # third agreement: it answers "what would this day have cost with no
        # solar and no battery", where every kWh is bought when it is used.
        "home":   ("flux_import_slots", "home_kwh",        "import_valid_from"),
    }
    # Which agreement each of those is billed under.
    _BAND_AGREEMENT = {"import": "import", "export": "export", "home": "import"}

    # Past days priced per price refresh: each needs one request to Octopus
    # for that day's published prices, so they are done a few at a time.
    GRID_ONLY_BACKFILL_FETCHES = 10

    # The daily-history field that carries each side's rate (5.129.2).
    _RATE_FIELDS = {"import": ("rate_today_p", "import_rate_basis"),
                    "export": ("export_rate_p", "export_rate_basis")}

    _FLUX_SIDE_NAMES = {"flux_import_slots": "import", "flux_export_slots": "export"}

    def _wear_p_per_kwh(self):
        """Battery wear in pence per kWh cycled. One owner: the Flux planner and the
        manager's day-rate peak top-up price a stored kWh with the same figure."""
        default = (_flux_strategy.DEFAULT_WEAR_P_PER_KWH if FLUX_AVAILABLE else 5.0)
        return _as_float(self.pluginPrefs.get("fluxWearPencePerKwh"), default)

    # ================================================================
    # Plugin Preferences Callback
    # ================================================================

    def validatePrefsConfigUi(self, values_dict):
        """Refuse, at save time, the numbers the planner cannot work with.

        The dawn target is held to 15-100% here so the owner sees the rule in the
        dialog: a saved 10-14% used to be raised to 15 by a start-up migration on
        the next restart, with nothing said. The field's own default is 15."""
        errors = indigo.Dict()
        raw = str(values_dict.get("dawnSocTarget", "")).strip()
        if raw:
            try:
                if float(raw) < 15.0:
                    errors["dawnSocTarget"] = (
                        "Minimum 15% - keeps a real buffer above the battery "
                        "health floor on poor solar days.")
                elif not (float(raw) <= 100.0):     # written so that "nan" fails
                    errors["dawnSocTarget"] = "Enter a number (percent, 15-100)."
            except ValueError:
                errors["dawnSocTarget"] = "Enter a number (percent, 15-100)."
        # Cheap sanity checks on the most damaging numeric fields — a typo here
        # otherwise only surfaces later as a silent _as_float/_as_int fallback.
        raw = str(values_dict.get("modbusPort", "")).strip()
        if raw:
            try:
                if not (1 <= int(raw) <= 65535):
                    errors["modbusPort"] = "Enter a TCP port between 1 and 65535 (Sigenergy default is 502)."
            except ValueError:
                errors["modbusPort"] = "Enter a whole number (Sigenergy default is 502)."
        raw = str(values_dict.get("inverterMaxKw", "")).strip()
        if raw:
            try:
                if not (0.5 <= float(raw) <= 100.0):
                    errors["inverterMaxKw"] = "Enter the inverter rating in kW (0.5-100, e.g. 10.0)."
            except ValueError:
                errors["inverterMaxKw"] = "Enter a number (kW, e.g. 10.0)."
        raw = str(values_dict.get("batteryCapacityKwh", "")).strip()
        if raw:
            try:
                if not (1.0 <= float(raw) <= 1000.0):
                    errors["batteryCapacityKwh"] = "Enter the battery capacity in kWh (1-1000, e.g. 35.04)."
            except ValueError:
                errors["batteryCapacityKwh"] = "Enter a number (kWh, e.g. 35.04)."
        # Review 06-12-2026: the rest of the numbers the planner divides by or
        # compares against. Same rule as above: blank passes (the reader has a
        # default), a number out of range or text that is not a number does not.
        # `not (low <= x <= high)` so that "nan" fails as well.
        for field_id, low, high, message in PREF_RANGE_CHECKS:
            value = values_dict.get(field_id, "")
            raw   = "" if value is None else str(value).strip()
            if raw:
                try:
                    if not (low <= float(raw) <= high):
                        errors[field_id] = message
                except ValueError:
                    errors[field_id] = message
        # The DNO export limit: never more than the inverter can deliver. The
        # ceiling is the rating typed in this same dialog, or 100 kW when that is
        # blank or is itself being refused above.
        # Review 06-12-2026: not while the box is hidden. It shows only when
        # "Enable grid export" is ticked, and an error on a box that cannot be
        # seen is a dialog that will not save and does not say why. A dialog
        # that sends no exportEnabled at all is checked as before.
        value = values_dict.get("maxExportKw", "")
        raw   = "" if value is None else str(value).strip()
        if "exportEnabled" in values_dict and not _as_bool(values_dict["exportEnabled"]):
            raw = ""
        if raw:
            top, whose = 100.0, ""
            try:
                rating = float(str(values_dict.get("inverterMaxKw", "") or "").strip())
                if 0.5 <= rating <= 100.0:
                    top, whose = rating, " (the inverter rating)"
            except ValueError:
                pass
            try:
                if not (0.5 <= float(raw) <= top):
                    errors["maxExportKw"] = (
                        f"Enter the DNO export limit in kW, between 0.5 and "
                        f"{top:g}{whose}, e.g. 4.0.")
            except ValueError:
                errors["maxExportKw"] = "Enter a number (kW, e.g. 4.0)."
        # 5.150.0: the Sunday routine. Blank hours, blank energy or 0 switch one off.
        # Review 06-12-2026: not when the Flux modules failed to import. That
        # import is guarded so a broken half can never stop the plugin, and a
        # check that needs it must not then stop every save of this dialog.
        for _name, hours_key, kwh_key, _dh, _dk in WEEKLY_ROUTINE_PREFS:
            if _flux_strategy is None:
                break
            try:
                _flux_strategy.routine_from_settings(
                    WEEKLY_ROUTINE_WEEKDAY, values_dict.get(hours_key, ""),
                    values_dict.get(kwh_key, ""))
            except ValueError as exc:
                text = str(exc)
                field_id = kwh_key if text.startswith("the energy") else hours_key
                errors[field_id] = text[0].upper() + text[1:] + "."
            except (TypeError, AttributeError):
                errors[hours_key] = "Enter the hours as 9:00-12:00, or leave it blank."
        if errors:
            return (False, values_dict, errors)
        return (True, values_dict)

    def closedPrefsConfigUi(self, values_dict, user_cancelled):
        if user_cancelled:
            return
        self.debug = values_dict.get("showDebugInfo", False)
        log("[Prefs] Plugin preferences updated - reinitialising modules")
        # Under _state_lock: _init_modules disconnects and REPLACES self.modbus
        # while the background tick may be mid-read on the old client. The RLock
        # means the dialog close simply waits for the current tick to finish.
        with self._state_lock:
            self._init_modules(from_prefs_save=True)
            # Re-publish the shared site config so the optimiser script picks up
            # any tariff / battery / inverter changes immediately rather than
            # waiting for the next plugin restart.
            self._write_site_config()
        self._log_bank_first_setting()
        self._log_tariff_override_setting()
        self._log_saving_session_auto_join_setting()
        self._restart_dashboard_if_changed()
        # Force the next tick to poll Octopus rather than waiting out the remaining
        # hour. Ticking "opt in automatically" at 18:55 for a 19:00 session has to
        # act now, and a settings save is exactly when the owner expects it to.
        self.store["last_saving_sessions"] = 0.0
        # Same reasoning for the Axle account read: ticking the box is the moment
        # the owner expects it to look, and waiting out the rest of a six-hour
        # window would leave a feature that appears to do nothing for most of an
        # evening. Costs one extra read of a page we already read six-hourly.
        self.store["last_account_poll"] = 0.0
        self._log_axle_account_setting()

    # ================================================================
    # Initialisation Helpers
    # ================================================================

    def _init_modules(self, from_prefs_save=False):
        """Initialise all module instances from current preferences."""
        prefs = self.pluginPrefs

        # Resolve credentials: IndigoSecrets.py wins over PluginConfig
        api_key    = OCTOPUS_API_KEY or prefs.get("octopusApiKey", "")
        account_id = OCTOPUS_ACCOUNT or prefs.get("octopusAccount", "")
        mpan       = OCTOPUS_MPAN    or prefs.get("octopusMpan", "")
        serial     = OCTOPUS_SERIAL  or prefs.get("octopusSerial", "")
        region     = prefs.get("octopusRegion", "F")
        # Export MPAN/serial (Octopus Outgoing) — used by v5.19 export-sync check.
        # Optional: if blank, the export-sync feature is silently disabled.
        self.export_mpan   = OCTOPUS_EXPORT_MPAN   or prefs.get("octopusExportMpan", "")
        self.export_serial = OCTOPUS_EXPORT_SERIAL or prefs.get("octopusExportSerial", "")
        self.gas_mprn      = OCTOPUS_GAS_MPRN       or prefs.get("octopusGasMprn", "")
        self.gas_serial    = OCTOPUS_GAS_SERIAL     or prefs.get("octopusGasSerial", "")
        # Gas m3->kWh calorific factor (override on the bill's exact figure).
        try:
            gas_kwh_per_m3 = float(prefs.get("gasKwhPerM3", "") or 0.0)
        except (TypeError, ValueError):
            gas_kwh_per_m3 = 0.0
        if gas_kwh_per_m3 <= 0:
            gas_kwh_per_m3 = GAS_KWH_PER_M3

        axle_key   = AXLE_API_KEY or prefs.get("axleApiKey", "")

        # Solar forecast (Open-Meteo — all 4 arrays, no API key needed).
        # Initialised before Modbus so that downstream callers (startup, etc.)
        # always have a forecast object available even if the Modbus IP is not
        # yet configured.
        # Site coordinates: IndigoSecrets.py first (LATITUDE / LONGITUDE),
        # then PluginConfig (siteLatitude / siteLongitude), then None — there
        # is NO built-in default.  If both are unset the forecast feature is
        # skipped with a clear ERROR.  Array specs remain in source for v5 —
        # a per-array UI is on the v6 roadmap.
        # Uses the module-level _as_float (handles a None fallback correctly).
        site_lat = SITE_LATITUDE  if SITE_LATITUDE  is not None else _as_float(prefs.get("siteLatitude"),  None)
        site_lon = SITE_LONGITUDE if SITE_LONGITUDE is not None else _as_float(prefs.get("siteLongitude"), None)
        # Optional per-array JSON override.  Strict shape check — every entry
        # must declare all 5 required keys (name, tilt, azimuth, kwp, shade)
        # with the right types.  Bad JSON falls back to the module default
        # ARRAYS and is logged at ERROR level so the user notices.
        arrays_override = None
        arrays_raw = (prefs.get("siteArraysJson") or "").strip()
        if arrays_raw:
            try:
                parsed = json.loads(arrays_raw)
                if not isinstance(parsed, list) or not parsed:
                    raise ValueError("expected a non-empty JSON list")
                cleaned = []
                for i, entry in enumerate(parsed):
                    if not isinstance(entry, dict):
                        raise ValueError(f"array #{i+1} is not an object")
                    for key in ("name", "tilt", "azimuth", "kwp", "shade"):
                        if key not in entry:
                            raise ValueError(f"array #{i+1} missing '{key}'")
                    cleaned.append({
                        "name":    str(entry["name"]),
                        "tilt":    float(entry["tilt"]),
                        "azimuth": float(entry["azimuth"]),
                        "kwp":     float(entry["kwp"]),
                        "shade":   float(entry["shade"]),
                    })
                arrays_override = cleaned
                log(f"[Config] Loaded {len(cleaned)} PV array(s) from PluginConfig "
                    f"siteArraysJson override.")
            except (ValueError, TypeError) as exc:
                log(
                    f"[Config] siteArraysJson parse failed ({exc}) - falling back "
                    f"to built-in default ARRAYS. Fix the JSON in PluginConfig.",
                    level="ERROR",
                )
        if site_lat is None or site_lon is None:
            log(
                "[Config] No site coordinates configured. Set LATITUDE / "
                "LONGITUDE in IndigoSecrets.py OR fill in siteLatitude / "
                "siteLongitude under Plugins > Sigenergy Manager > Configure. "
                "Solar forecast feature is disabled until both are set.",
                level="ERROR",
            )
            self.forecast = None
        else:
            # What shades each array, measured from this house's own string
            # output (solar_shade.py). A missing or unreadable grid is not a
            # fault to stop on: the forecast runs as it did before 5.153.0.
            shade_mask, shade_why = load_shade_mask()
            if shade_mask is None:
                log(f"[OpenMeteo] No shade grid: {shade_why}. The solar forecast "
                    f"assumes an open sky.", level="WARNING")
            self.forecast = OpenMeteoForecast(
                data_dir=self.data_dir,
                logger=self.logger,
                latitude=site_lat,
                longitude=site_lon,
                arrays=arrays_override,
                blend_models=BLEND_MODELS,
                shade_mask=shade_mask,
            )
            # The bias correction belongs to the object, so it is loaded wherever
            # the object is built (review 02-10-2026). Only startup() loaded it, so
            # a Configure save rebuilt the forecast with every band at 1.0 and the
            # manager planned on the raw model figure until the next midnight.
            try:
                self.forecast.load_correction_factor()
            except Exception as exc:                    # noqa: BLE001
                log(f"[OpenMeteo] Could not load the bias correction: {exc}",
                    level="WARNING")

        # Octopus
        self.octopus = OctopusAPI(
            api_key=api_key,
            account_id=account_id,
            mpan=mpan,
            serial=serial,
            region=region,
            data_dir=self.data_dir,
            logger=self.logger,
            gas_mprn=self.gas_mprn,
            gas_serial=self.gas_serial,
            export_mpan=self.export_mpan,
            export_serial=self.export_serial,
            gas_kwh_per_m3=gas_kwh_per_m3,
            gas_unit=(self.pluginPrefs.get("gasMeterUnit") or "m3"),
            tariff_override=(self.pluginPrefs.get("tariffOverride") or ""),
        )

        # Axle VPP. Pass our own logger — AxleAPI's private fallback logger has no
        # handler, so its errors go nowhere (a revoked token hid for six weeks).
        self.axle = AxleAPI(api_token=axle_key, logger=self.logger) if axle_key else None

        # Inverter IP: IndigoSecrets.py wins over PluginConfig.  If neither is set,
        # log an ERROR and skip Modbus init only — the rest of the plugin can
        # still run for development/diagnostic use.
        inv_ip     = SIGENERGY_IP or prefs.get("inverterIp", "")
        if not inv_ip:
            log(
                "[Config] No inverter IP configured. Set SIGENERGY_IP in IndigoSecrets.py "
                "or fill in 'Inverter IP address' under Plugins -> Sigenergy Manager -> "
                "Configure. Modbus connection will not start until this is set.",
                level="ERROR",
            )
            log(
                f"[Init] Modbus=NOT CONFIGURED, "
                f"Octopus={'OK' if api_key else 'not configured'}, "
                f"Solar=Open-Meteo (4 arrays), "
                f"Axle={'OK' if axle_key else 'disabled'}"
            )
            return
        inv_port   = _as_int(prefs.get("modbusPort"), 502)
        # Modbus poll interval — read from pluginPrefs (v5.9), clamped to a
        # safe range. Sigenergy spec allows ~1s; 5s gives plenty of headroom.
        try:
            self.modbus_poll_s = max(5, min(600, int(prefs.get("pollInterval",
                                                               MODBUS_POLL_INTERVAL))))
        except (TypeError, ValueError):
            self.modbus_poll_s = MODBUS_POLL_INTERVAL
        log(f"[Init] Modbus poll interval: {self.modbus_poll_s}s")
        plant_addr = _as_int(prefs.get("plantAddress"), 247)
        inv_addr   = _as_int(prefs.get("inverterSlaveId"), 1)

        # Modbus
        if self.modbus:
            self.modbus.disconnect()
        # Pass self.sleep so the Modbus 1-second throttle between reads can be
        # interrupted by StopThread during plugin shutdown. Without this,
        # read_all() can block the plugin thread for ~16s and Indigo hard-kills
        # the plugin if it doesn't respond to StopThread within ~10s.
        self.modbus = SigenergyModbus(
            ip=inv_ip, port=inv_port,
            plant_address=plant_addr, inverter_address=inv_addr,
            logger=self.logger,
            sleep_func=self.sleep,
            # v5.65.0: the modbus layer now holds the rated power itself, so a mode
            # method can no longer reset the limits to a hardcoded 10000 W — right
            # on this 10 kW inverter, a silent discharge cap on any other. Re-set
            # on every prefs save (closedPrefsConfigUi) so a corrected pref takes
            # effect without a restart.
            inverter_max_w=int(_as_float(prefs.get("inverterMaxKw"), 10.0) * 1000),
        )
        # An executor built against the PREVIOUS driver is now holding a dead
        # socket. Re-bind it to the new one before anything else can use it — a
        # preference change mid-claim would otherwise strand the claim on a
        # disconnected driver, and every write and read-back through it would
        # fail while the claim itself stayed outstanding.
        self._flux_rebind_driver()

        # Startup Modbus initialisations — connect once for all startup writes.
        # HOLD_ESS_MAX_DISCHARGE (40034) persists across mode changes on the inverter.
        # A previous force_discharge() call may have left a low limit that caps battery
        # output even in self-consumption mode. Always reset to full inverter capacity.
        #
        # SKIPPED ENTIRELY WHILE A FLUX CLAIM IS OUTSTANDING. These three writes
        # are the legacy "clear anything stale" pass, and after a crash they are
        # exactly wrong: a Flux charge left the inverter in mode 3 with a charge
        # cutoff at, say, 80%, and that cutoff is the only thing stopping it
        # charging to 100% unattended. Lifting it to 100% and both limits to
        # maximum — before the journal has even been read — removes the backstop
        # from a mode that is still running. Reconciliation happens first, on the
        # first tick; these writes resume on the next restart, by which time
        # there is no claim to protect.
        if self._flux_recovery_pending():
            # The behaviour is the same either way: the executor re-checks the
            # inverter after every start, because no saved flag proves what the
            # hardware is doing. Only the LEVEL differs (5.112.2). A journal that
            # itself says nothing was held is the ordinary state of an armed Flux
            # plugin between windows, so it is an INFO line; the WARNING is kept
            # for a journal that says a claim was live, or cannot be read. It had
            # been a WARNING on every restart — 15 of them 20-22 Sep-2026.
            if self._flux_journal_says_clear():
                log("[Flux] The Flux journal from the last run says nothing was held; "
                    "the usual startup reset is left to the supervisor, which "
                    "re-checks the inverter on its first tick.")
            else:
                log("[Flux] A claim journal is outstanding, so the usual startup reset "
                    "of the charge and discharge limits has been SKIPPED - lifting the "
                    "charge cutoff now would remove the backstop from a mode that may "
                    "still be running. The supervisor reconciles on the first tick.",
                    level="WARNING")
            self.modbus.connect()
        elif from_prefs_save and self._inverter_in_use():
            # 5.142.0: a settings save in the middle of a VPP window, a free Happy
            # Hour, a grid import or a drain must not run the start-up "clear
            # anything stale" pass: it dropped a bank-window charge cap, lifted an
            # import backstop and un-pinned a free hour's zero discharge, for the
            # minute until the verify pass put them back. Nothing is stale here.
            log("[Init] Settings saved while the inverter is in use - the start-up "
                "reset of its limits is skipped")
            self.modbus.connect()
        elif self.modbus.connect():
            inverter_max_w = int(_as_float(prefs.get("inverterMaxKw"), 10.0) * 1000)
            self.modbus.set_discharge_limit(inverter_max_w)   # clear any stale discharge cap
            self.modbus.set_charge_limit(inverter_max_w)      # clear any stale charge cap
            self.modbus.set_charge_cutoff(100.0)              # ensure unrestricted charging
            if prefs.get("exportEnabled", False):
                dno_startup_w = int(_max_export_kw(self) * 1000)
                self.modbus.set_export_limit(dno_startup_w)

        log(
            f"[Init] Modbus={inv_ip}:{inv_port}, "
            f"Octopus={'OK' if api_key else 'not configured'}, "
            f"Solar=Open-Meteo (4 arrays), "
            f"Axle={'OK' if axle_key else 'disabled'}"
        )

    def _inverter_in_use(self):
        """True while something this plugin started is driving or holding the
        inverter (5.142.0), so a settings save leaves its limits alone."""
        store = getattr(self, "store", None) or {}
        return bool(store.get("import_active") or store.get("export_active")
                    or store.get("happy_hour_import_active")
                    or store.get("cheap_window_import_active")
                    or store.get("cold_warmup_active")
                    or store.get("saving_session_export_active")
                    or store.get("solar_overflow_active")
                    or store.get("flood_prev_target_soc")
                    or store.get("vpp_state", VPP_IDLE) not in (VPP_IDLE, VPP_ANNOUNCED))

    def _get_data_dir(self):
        """Return plugin data directory path (create if needed).

        v5.111.4: the install path is CHECKED before anything is created. It used
        to be joined and made unconditionally, so anything other than a real path
        produced a real directory named after it — and `makedirs` is perfectly happy
        to do that.

        Found 20-Sep-2026 inside the live bundle: a tree at
        `Contents/Server Plugin/MagicMock/mock.getInstallFolderPath()/<object id>/
        Preferences/Plugins/com.clives.indigoplugin.sigenergy-energy-manager`, four
        deep, one per test run, dated 12-Sep and still there eight days later. A
        suite had built a Plugin for real against a mocked `indigo`, this method ran,
        and the stringified mock became a folder inside the plugin people install.
        No test reaches `__init__` today, which is why it stopped happening rather
        than because anything prevented it.

        Failing here is strictly better than succeeding into a wrong directory: a
        plugin whose data directory is nonsense loses its accumulators, its logs and
        its VPP ledger silently, and the only sign is that yesterday never happened.
        """
        data_dir = indigo.server.getInstallFolderPath()
        if not isinstance(data_dir, str) or not data_dir.strip():
            raise RuntimeError(
                "indigo.server.getInstallFolderPath() returned "
                f"{type(data_dir).__name__} {data_dir!r}, not a path. Refusing to "
                "create a data directory from it."
            )
        data_dir = os.path.join(data_dir, "Preferences", "Plugins",
                                "com.clives.indigoplugin.sigenergy-energy-manager")
        if not os.path.exists(data_dir):
            os.makedirs(data_dir)
        return data_dir
