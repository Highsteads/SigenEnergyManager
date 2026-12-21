#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    openmeteo_forecast.py
# Description: Open-Meteo solar forecast client - models all 4 PV arrays directly
#              using hourly Global Tilted Irradiance (GTI) data. No API key needed.
#              Free tier: 10,000 calls/day. 4 arrays x ~48 calls/day = well within limit.
#              Exposes the same public interface as SolcastForecast so plugin.py
#              needs only a simple constructor swap.
# Author:      CliveS & Claude Opus 4.8; v1.9, v1.10, v1.11, v1.12 Claude Opus 5.5
# Date:        05-09-2026 14:00; v1.9 22-09-2026; v1.10 02-10-2026; v1.11 30-10-2026;
#              v1.12 01-11-2026
# Version:     1.15 (21-12-2026, Claude Fable 5.2: the forecast knows what shades
#              each array. solar_shade.py holds a grid per array, measured from
#              the inverter's own per-string output, of how much direct sun gets
#              through from each patch of sky; the blocked share of the beam comes
#              off each hour's irradiance before it becomes kWh, for the default
#              model and for every blend model. Records and caches made with the
#              grid are marked, and only records on the scale in use set a
#              scale, so shaded and open-sky figures are never mixed.)
# Previous:    1.14 (10-12-2026, Claude Fable 5.2: each hourly figure is filed under
#              the hour it is FOR. Open-Meteo labels a radiation figure with the
#              END of its hour, and gives a whole reply the UTC offset in force
#              when it was asked; the buckets were keyed by the label, one hour
#              late. solar_shape.py holds the rule and the evidence. The forecast
#              now says which keys it uses ("hourKeys"), a disk cache on the old
#              keys is not served, the base hours are kept for the hourly record,
#              and time-of-day factors are learnt and reported but not applied.)
# Previous:    1.13 (01-11-2026: an hour Open-Meteo returns as null is left OUT, in
#              every array, instead of being read as zero sun, so the planner's
#              covers() sees it as unknown.)
# Previous:    1.12 (01-11-2026: a forecast assembled from cached arrays carries the
#              age of its OLDEST array, not the time of the attempt, so a day-long
#              outage can no longer pass the planner's 3-hour freshness check; when
#              every array came from the failure fallback the status says so.)
# Previous:    1.11 (the corrected figures come from a blend of three weather models,
#              each scaled on its own record: see forecast_blend.py for why. The raw
#              figures, the bias bands and openmeteo_accuracy_records.json carry on
#              exactly as they were, and are what runs whenever the blend cannot.
#              raw x biasFactorToday still equals the corrected figure, hour by hour,
#              so nothing that reads the forecast had to change. The forecast for
#              tomorrow as it stood that evening is now scored against the day.)
#              prior 1.10 (review 02-10-2026: a failed fetch falls back to the in-memory
#              forecast only inside STALE_FALLBACK_TTL and only if it is for today,
#              else the "No data" empty forecast — an 85-hour-old forecast was being
#              served as "OK"; a cache from yesterday is no longer served after
#              midnight; morning baselines are kept per date so a fetch just after
#              midnight no longer erases yesterday's before it is recorded.)
#              prior 1.9 (six days fetched, not three, and the days after tomorrow kept as
#              `_hourly_p50_ahead` / `aheadDayKwh` — SigenEnergyManager 5.112.0 books
#              Octopus Weekend Happy Hours when the slots open on a THURSDAY, and a
#              three-day fetch could not see the Sunday it was deciding about.
#              Nothing that reads today or tomorrow changes.)
#              prior 1.8 (the optimiser file path is injectable and an EMPTY forecast never
#              overwrites it. The path was a hardcoded absolute constant, so the plugin's
#              own test suite, run on the Indigo Mac, clobbered the LIVE
#              Python Scripts/openmeteo_forecast.json with zero slots on every run —
#              the 20:00 optimiser message would have read "0 kWh of solar" for up to
#              30 minutes after each suite run. Tests now pass a tmp path; the writer
#              refuses an empty hourly set whoever calls it.)
#              prior 1.7 (remainingTodayKwh bias-corrected + current hour pro-rated)
# 1.7 — remainingTodayKwh was summed straight off the RAW hourly p50 buckets while
#       the headline forecast it sits beside (correctedTodayKwh) is bias-corrected,
#       so the two figures were on different scales — 19-Jul-2026 the Energy page
#       read 38.3 kWh today, forecast 53, remaining 25.3 (raw sum 57.7 x 0.915 =
#       52.8). It also counted the WHOLE current hour as still to come, overstating
#       the figure by up to a full peak hour (~7 kWh at midday). Both fixed in one
#       new helper, `_remaining_today_kwh`, now the single owner of the calculation
#       for both the fetch path and the enrichment path. currentHourWatts /
#       nextHourWatts stay RAW — they're instantaneous-shape diagnostics, not day
#       totals, and the optimiser reads the corrected shape from the hourly file.
# 1.6 — zoneinfo tz fallback, per-array cache day-shift guard, instance arrays.
# 1.5 — HTTP 5xx (502/503/504) from Open-Meteo now logged at WARNING (transient
#       server-side gateway blip; falls back to cached/partial forecast) instead
#       of a red ERROR. 4xx still ERROR. Fixes recurring "HTTP 502" ERROR spam.
# 1.4 — one-shot retry on transient network errors (Timeout, ConnectionError,
#       ChunkedEncodingError — the latter covering the SSL UNEXPECTED_EOF
#       hiccups Open-Meteo throws occasionally). All transient network errors
#       now log at WARNING, not ERROR — they're expected, the cache fallback
#       and 3-of-4 array path already handle them gracefully. ERROR is
#       reserved for HTTP non-200, malformed JSON, and genuinely unexpected
#       exceptions. No behaviour change when retry succeeds (silent except
#       for one WARNING on the first failed attempt).
# 1.3 — magnitude-conditional bias correction (replaces v1.2's "no correction").
#       Analysis of 31 days showed err% vs forecast_kwh r = -0.462: the model
#       under-forecasts on moderate-forecast days (25-45 kWh, factor ~1.2-1.34)
#       and over-forecasts on high-forecast clear days (>55 kWh, factor ~0.88).
#       A single flat factor cancels these out (v1.2's experiment); a per-band
#       table follows the shape and projects MAPE 19.8% -> ~14-16%. Bands
#       computed via median(actual/forecast) of records within ±7.5 kWh of each
#       centre (17.5/30/40/50/65); bands with fewer than 3 samples inherit the
#       global sum-ratio factor. Hourly outputs scale uniformly by that day's
#       daily-total band factor — the correction is calibrated against daily
#       totals, not hourly slots.
# 1.2.1 — fix NameError in _write_optimiser_file debug log left over from the
#         v1.2 rename (`corrected_tmrw` → `tomorrow_kwh`). The error fired on
#         every forecast refresh in the plugin log but didn't affect the
#         output file itself.
# 1.2 — bias factor NO LONGER APPLIED to forecast totals. 31 days of records
#       showed the raw forecast had lower mean error (-2.5%) and lower MAPE
#       (18.7%) than any bias-corrected variant tried (MAPE 21.9-22.3%). Factor
#       still computed and stored on `biasFactor` for diagnostic display.
#       SUPERSEDED by v1.3 — the v1.2 analysis used a single flat factor; a
#       magnitude-conditional table beats both raw and flat.
# 1.1 — bias correction switched from arithmetic-mean-of-ratios to ratio-of-sums
#       (kWh-weighted). Removes an upward statistical bias that pushed the May
#       2026 factor to 1.163 vs the correct 1.150. See test_openmeteo_forecast.

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone

try:
    import requests
    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False

# Europe/London comes from the ONE shared implementation (london_time.py).
# This module used to carry a module-level LONDON_TZ behind a PYTZ_AVAILABLE
# gate, and all four of its call sites degraded silently when that gate was
# False: three left the datetime NAIVE and the fourth fell back to a crude
# "+1 hour", which is simply wrong for the four winter months. Open-Meteo
# returns LOCAL wall-clock times, so every one of those is a dawn or a slot
# key landing in the wrong hour.
#
# This was the piece deliberately left out of the v5.55.3 sweep, because its
# dawn parse asks for `is_dst=False` to resolve the October fallback hour and
# zoneinfo spells that `fold=1` rather than a keyword — swapping the constant
# without that mapping would have broken the once-a-year path. The mapping now
# lives in `london_localise(prefer_dst=)` and is pinned by tests.
from forecast_blend import (
    MIN_BLEND_MODELS, blend_day, calibration_factors, complete_day_totals,
    day_ahead_summary, merge_records,
)
from london_time import london_localise, london_now
import solar_shade as _solar_shade
import solar_shape as _solar_shape
from solar_shape import apply_factors, hour_factors, hour_start_key, tracking_days


# ============================================================
# Site configuration — coordinates are NOT defaulted here.
# The plugin passes latitude / longitude into the constructor below,
# resolved from IndigoSecrets.py (LATITUDE / LONGITUDE) first, then
# PluginConfig (siteLatitude / siteLongitude).  If neither is set the
# plugin skips forecast init entirely with an ERROR log — this module
# is never instantiated with None coordinates.
# ============================================================

LATITUDE  = None
LONGITUDE = None

# Four PV arrays — specs from original solar quotation (Alps Electrical, 2025)
# azimuth: 0=South, 90=West, -90=East, 180=North  (Open-Meteo convention)
# tilt:    degrees from horizontal (0=flat, 90=vertical)
# kwp:     peak power of the array (kW)
# shade:   shading correction factor from system design survey (dimensionless, 0-1)
ARRAYS = [
    {"name": "South",     "tilt": 34, "azimuth": -13,  "kwp": 4.275, "shade": 0.86},
    {"name": "West",      "tilt": 32, "azimuth":  77,  "kwp": 2.850, "shade": 0.85},
    {"name": "East",      "tilt": 32, "azimuth": -103, "kwp": 4.275, "shade": 0.87},
    {"name": "NorthEast", "tilt": 39, "azimuth": -118, "kwp": 2.850, "shade": 0.84},
]

# ============================================================
# System constants
# ============================================================

INVERTER_CAP_KW = 10.0   # Sigenergy 10 kW inverter limit

# Plausibility ceiling for a single GTI sample (W/m²). The solar constant is
# ~1367 W/m²; cloud-edge enhancement can push ground-level readings a little
# above clear-sky, so 1500 gives headroom while rejecting garbage-large values.
GTI_MAX_WM2 = 1500.0

# Performance ratio: accounts for inverter efficiency (~97%), wiring losses (~2%),
# temperature derating (~3%), soiling (~2%). Shading is separate via shade factor above.
PERFORMANCE_RATIO = 0.90

# Open-Meteo API
OPENMETEO_URL   = "https://api.open-meteo.com/v1/forecast"
PREVIOUS_RUNS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
# Today plus five. The Weekend Happy Hour booking check decides on a Thursday
# (when Octopus open the slots) about the Sunday three days on, and re-checks
# every hour until the slot; six days lets a slot released as early as Tuesday
# still be judged. The extra days cost nothing extra — still one call per array.
FORECAST_DAYS   = 6
REQUEST_TIMEOUT = 10    # seconds per array call (Open-Meteo answers <1s;
                        # 30s made a blackholed network stall a tick ~4 min)
# Ceiling for serving DISK CACHE as a fetch-failure fallback. Beyond this the
# cache is too stale to act on — better to report the failure than fabricate
# a confident 'OK' forecast from day-old data.
STALE_FALLBACK_TTL = 24 * 3600
# Morning baselines kept, one per local date (review 02-10-2026). Yesterday's
# must outlive the first complete fetch of today, which can land before the
# plugin's midnight task records it; a few days covers a late or missed run.
BASELINE_DAYS_KEPT = 4
CACHE_TTL       = 1800  # 30 minutes — well within 10,000 call/day free tier
RETRY_ATTEMPTS  = 2     # total attempts per array call (1 initial + 1 retry)
RETRY_BACKOFF_S = 2     # seconds between attempts on transient network errors

# The model blend (v1.11).
BLEND_MIN_RAW_KWH    = 0.5        # below this a scale between raw and blend means nothing
MODEL_FALLBACK_TTL   = 6 * 3600   # a failed model fetch may reuse a cache this old
SEED_DAYS            = 60         # days of archived forecasts fetched to start a scale
SEED_RETRY_S         = 3600       # a failed seed is tried again after this
DAY_AHEAD_HOUR       = 18         # the first fetch from this hour is tomorrow's graded figure

# v1.15: what a fetch asks Open-Meteo for. The direct and diffuse figures are
# only needed, and only asked for, while a shade grid is in use.
FIELD_GTI = "global_tilted_irradiance"
FIELD_DNI = "direct_normal_irradiance"
FIELD_DHI = "diffuse_radiation"

# v1.14: marks a forecast whose buckets are keyed by the START of the hour each
# figure is for (solar_shape.hour_start_key). Its absence marks the old keys.
HOUR_KEYS_START      = "start"

# Dawn detection: first hourly slot whose output exceeds this threshold (Wh).
# 500 Wh/h ~ 500 W average sustained; below this = pre-dawn / post-dusk.
PV_GENERATION_THRESHOLD_WH = 500

# Bias correction
# For Open-Meteo the factor should settle near 1.0 (all 4 arrays modelled correctly).
# Retained so small PR / shade inaccuracies self-calibrate over time.
BIAS_CORRECTION_MAX          = 1.5   # tighter than Solcast (was 3.0 for 2-array workaround)
BIAS_CORRECTION_MIN          = 0.5
MIN_CALIBRATION_FORECAST_KWH = 10.0  # ignore days where forecast < 10 kWh (overcast outliers)

# Magnitude-conditional bias bands (v1.3).
# Each centre defines a daily-forecast-kWh bucket; the correction factor at
# any raw forecast value is linearly interpolated between adjacent centres.
# Centres derived from the May 2026 analysis: error shape is non-uniform —
# under-forecast at moderate predictions, accurate at extremes, over-forecast
# on bright days. A flat factor (v1.2) cancels these out; a per-band table
# follows the shape.
BIAS_BAND_CENTRES_KWH = (17.5, 30.0, 40.0, 50.0, 65.0)
BIAS_BAND_HALF_WIDTH  = 7.5    # ±7.5 kWh window of records that define a band
MIN_BAND_SAMPLES      = 3       # below this, band inherits the global factor

# Path of the optimiser input file (read by openmeteo_battery_optimiser.py).
OPTIMISER_FORECAST_FILE = (
    "/Library/Application Support/Perceptive Automation/"
    "Python Scripts/openmeteo_forecast.json"
)


def open_sky_today_kwh(forecast):
    """Today's raw forecast with nothing in the sun's way, from a forecast dict.

    v1.15. The bank-first threshold (battery_manager.SOLAR_OVERFLOW_BANK_FIRST_MAX_KWH)
    and the day's forecast kept in daily_history.json were measured on open-sky
    raw kWh. With a shade grid `todayKwh` is the shaded raw figure, about a tenth
    lower from spring to autumn, so those readers come through here and stay on
    the scale they were calibrated on. A forecast made before v1.15 has no
    open-sky figure and none is needed: its `todayKwh` is one.
    """
    forecast = forecast or {}
    for key in ("openSkyTodayKwh", "todayKwh"):
        try:
            value = forecast.get(key)
            if value is not None and not isinstance(value, bool):
                return float(value)
        except (TypeError, ValueError):
            continue
    return 0.0


class OpenMeteoForecast:
    """Open-Meteo solar forecast client.

    Models all 4 PV arrays individually using hourly GTI (Global Tilted Irradiance)
    data from the Open-Meteo free weather API. No API key required.

    GTI → kWh conversion per array per hour:
        P_ac (kWh) = GTI (W/m²) / 1000 × kWp × PR × shade_factor

    Results from all 4 arrays are summed per hour and capped at the 10 kW inverter
    limit. Bias correction is retained so the system self-calibrates if PR or shade
    factors need fine-tuning (factor will converge to 1.0 if the model is accurate).

    v1.11: with blend_models set, the corrected figures come from a blend of
    calibrated models instead, and the bias bands are the fall-back. See
    forecast_blend.py.

    Public interface is identical to SolcastForecast so plugin.py needs only a
    constructor swap (no API key / site ID params).

    Also writes openmeteo_forecast.json to the Python Scripts folder on every refresh
    so the battery optimiser script receives up-to-date Open-Meteo data.
    """

    # v1.15: an open sky until __init__ is handed a shade grid that fits.
    _shade     = None
    _shade_tag = 0

    def __init__(self, data_dir, logger=None, latitude=None, longitude=None, arrays=None,
                 optimiser_file=None, blend_models=(), shade_mask=None):
        """Initialise the Open-Meteo forecast client.

        Args:
            data_dir:  Directory for cache and accuracy record files
                       (Preferences/Plugins/.../com.clives.indigoplugin.sigenergy-energy-manager/).
            logger:    Optional logger instance.
            latitude:  Site latitude in degrees N.  Required — there is NO
                       built-in default.  Callers must resolve from
                       IndigoSecrets.py / PluginConfig before instantiating.
            longitude: Site longitude in degrees E (negative for W). Required.
            arrays:    List of array config dicts (see ARRAYS in this module for
                       the expected shape: name/tilt/azimuth/kwp/shade).  None
                       falls back to the module ARRAYS for back-compat — a
                       future plugin release will expose per-array config in
                       PluginConfig.xml.
            optimiser_file: where the optimiser's openmeteo_forecast.json goes.
                       None = OPTIMISER_FORECAST_FILE (the live Python Scripts
                       folder). Tests MUST pass a temp path — v1.8, after the
                       suite clobbered the live file with zero slots.
            blend_models: Open-Meteo model names to calibrate and blend (v1.11).
                       Empty = the bias bands alone. The plugin passes BLEND_MODELS;
                       the default stays empty so a test that mocks _fetch_array
                       cannot reach the network through the extra fetch.
            shade_mask: a solar_shade.ShadeMask (v1.15), or None for an open sky.
                       The plugin passes the grid bundled beside this module. It
                       is used only if it fits every array's tilt and azimuth.
        """
        self.optimiser_file = optimiser_file or OPTIMISER_FORECAST_FILE
        if latitude is None or longitude is None:
            raise ValueError(
                "OpenMeteoForecast requires explicit latitude and longitude; "
                "set LATITUDE / LONGITUDE in IndigoSecrets.py or siteLatitude / "
                "siteLongitude in PluginConfig."
            )
        self.data_dir = data_dir
        self.logger   = logger or logging.getLogger("SigenEnergyManager.OpenMeteo")
        self.latitude  = float(latitude)
        self.longitude = float(longitude)
        self.arrays    = ARRAYS if arrays is None else list(arrays)

        # The shade grid (v1.15). _shade_tag marks every record and cache made
        # with it: 0 is the open-sky scale.
        self._shade     = None
        self._shade_tag = 0
        if shade_mask is not None and _solar_shade.APPLY_SHADE_MASK:
            problems = shade_mask.problems(self.arrays)
            if problems:
                # Not a fault: the grid in the bundle is one house's, and any
                # other set of arrays lands here by design.
                self.logger.info(
                    "[OpenMeteo] The shade grid is not being used, because "
                    + "; ".join(problems) + ". The forecast assumes an open sky.")
            else:
                self._shade     = shade_mask
                self._shade_tag = int(shade_mask.version)
                self.logger.info(
                    f"[OpenMeteo] Shade grid in use for {len(self.arrays)} arrays "
                    f"(measured {shade_mask.data_from} to {shade_mask.data_to})")

        # In-memory cache: last successfully combined forecast dict
        self._cached_forecast = None
        self._cached_time     = 0.0

        # Per-cycle network short-circuit (reset in _fetch_all_arrays)
        self._network_down_this_cycle = False

        # Bias correction state. The morning baseline is captured on the FIRST
        # complete fetch of each local day (a genuine day-ahead forecast), keyed
        # by its date and persisted so a restart doesn't drop the day's record.
        # review 02-10-2026: one baseline PER DATE, not a single slot — see
        # BASELINE_DAYS_KEPT.
        self._morning_baselines = {}   # {"YYYY-MM-DD": forecast kWh}
        self._baseline_shade    = {}   # {"YYYY-MM-DD": shade tag the baseline was made on}
        self._correction_factor    = 1.0  # overall kWh-weighted scalar (display only)
        self._correction_bands     = [(c, 1.0) for c in BIAS_BAND_CENTRES_KWH]

        # Model blend state (v1.11)
        self.blend_models    = tuple(blend_models or ())
        self._model_records  = self._load_json_list(self._model_records_path())
        self._day_ahead      = self._load_day_ahead()   # {"YYYY-MM-DD": captured figures}
        self._seed_tried_at  = 0.0
        self._blend_was_on   = None

        # Pre-warm in-memory cache from disk so restarts don't lose data
        self._load_combined_cache()
        self._load_morning_baseline()

    # ================================================================
    # Public API
    # ================================================================

    def fetch_forecast(self, force=False):
        """Fetch and return combined forecast from all 4 arrays.

        Respects 30-minute cache unless force=True.

        Returns dict with keys:
            todayKwh, tomorrowKwh, correctedTodayKwh, correctedTomorrowKwh,
            biasFactor (overall scalar — display only),
            biasFactorToday, biasFactorTomorrow (per-day effective factors),
            biasBands (list of [centre_kwh, factor] pairs in ascending order),
            currentHourWatts, nextHourWatts, remainingTodayKwh,
            forecastStatus, lastUpdate,
            _hourly_p50_today  ({"YYYY-MM-DD HH:00:00": wh_int})
            _hourly_p50_tomorrow (same format, for tomorrow's date)
            _hourly_p50_ahead (same format, every day AFTER tomorrow — v1.9)
            aheadDayKwh ({"YYYY-MM-DD": raw kWh} for those days — v1.9)
            _dawn_times ({"YYYY-MM-DD": tz-aware datetime of first PV > threshold})
        """
        if not REQUESTS_AVAILABLE:
            self.logger.error("[OpenMeteo] requests not available - cannot fetch forecast")
            return self._empty_forecast("requests not installed")

        now       = time.time()
        cache_age = now - self._cached_time

        if (not force and cache_age < CACHE_TTL and self._cached_forecast
                and self._cache_is_for_today(self._cached_forecast)):
            self.logger.debug(
                f"[OpenMeteo] Using cached forecast (age {cache_age:.0f}s / TTL {CACHE_TTL}s)"
            )
            return self._enrich_forecast(self._cached_forecast)

        # Fetch all 4 arrays
        try:
            combined = self._fetch_all_arrays()
        except Exception as e:
            self.logger.error(f"[OpenMeteo] Fetch failed: {e}")
            if self._cache_usable_as_fallback():
                self.logger.warning("[OpenMeteo] Returning stale cached forecast")
                return self._enrich_forecast(self._cached_forecast)
            return self._empty_forecast(f"Fetch error: {e}")

        if combined is None:
            self.logger.error("[OpenMeteo] All array fetches failed")
            if self._cache_usable_as_fallback():
                return self._enrich_forecast(self._cached_forecast)
            return self._empty_forecast("All array fetches failed")

        arrays_ok    = combined.get("arrays_ok", 0)
        arrays_total = combined.get("arrays_total", arrays_ok)
        is_partial   = arrays_ok < arrays_total

        if is_partial:
            # A partial fetch (one or more arrays missing) produces a falsely-low
            # daily total. A low tomorrow_solar inflates the battery manager's
            # import_kwh and triggers unnecessary grid import — the exact opposite
            # of the self-sufficiency goal. So a partial result must NEVER be
            # stamped "OK", and must NEVER clobber a complete cached forecast.
            prev          = self._cached_forecast
            prev_complete = (bool(prev)
                             and prev.get("arrays_ok", 0) >= prev.get("arrays_total", 1)
                             and self._cache_usable_as_fallback())
            if prev_complete:
                self.logger.warning(
                    f"[OpenMeteo] Partial fetch ({arrays_ok}/{arrays_total} arrays) - "
                    f"keeping the previous complete forecast rather than overwriting "
                    f"with a low total."
                )
                return self._enrich_forecast(prev)

            # No complete forecast to fall back on — serve the partial but flag it
            # clearly (status carries 'Partial N/M') so consumers can detect the
            # degraded total, and do NOT persist it so the next full fetch wins.
            combined["forecastStatus"] = f"Partial {arrays_ok}/{arrays_total}"
            combined["lastUpdate"]     = datetime.now().strftime("%H:%M:%S")
            self.logger.warning(
                f"[OpenMeteo] Partial fetch ({arrays_ok}/{arrays_total} arrays) and no "
                f"complete cache - serving degraded forecast (status "
                f"'{combined['forecastStatus']}'); not caching."
            )
            return self._enrich_forecast(combined)

        combined["forecastStatus"] = "OK"
        combined["lastUpdate"]     = datetime.now().strftime("%H:%M:%S")
        # v1.12: stamp the forecast with the age of its OLDEST array. Every array
        # failing to download used to come back from the disk fallback (up to
        # STALE_FALLBACK_TTL old) stamped 'OK' and `now`, which plugin.py copies
        # into forecast_ok_at, so the Flux planner's 3-hour freshness limit never
        # tripped during an outage.
        data_at = getattr(self, "_cycle_data_at", None)
        data_at = min(now, data_at) if data_at else now
        if (getattr(self, "_cycle_fallback_count", 0) >= arrays_total
                and arrays_total > 0):
            combined["forecastStatus"] = "OK (cached - downloads failing)"
            self.logger.warning(
                f"[OpenMeteo] Every array download failed - serving the cached "
                f"forecast from {(now - data_at) / 3600.0:.1f}h ago, dated as such")

        self._save_cache(combined, cached_time=data_at)
        self._cached_forecast = combined
        self._cached_time     = data_at
        self._capture_day_ahead(combined)

        # First complete fetch of each LOCAL day = that day's "morning" baseline
        # for bias calibration (paired with the day's actual PV at the following
        # midnight). The baseline used to be captured AT midnight from the ~23:30
        # cache — a near-zero-lead hindcast of the day just ended, never the
        # day-ahead forecast the calibration is supposed to grade (v5.43 fix).
        #
        # review 02-10-2026: keyed by date. The single slot was overwritten by the
        # first complete fetch after midnight, which the tick runs BEFORE the
        # midnight task records yesterday — so record_accuracy(yesterday) found
        # today's date, skipped at DEBUG, and the bias bands lost the day.
        today_str = self._now_local().strftime("%Y-%m-%d")
        if today_str not in self._morning_baselines:
            self._morning_baselines[today_str] = float(combined.get("todayKwh", 0.0) or 0.0)
            self._baseline_shade[today_str]    = self._tag_of(combined, "shadeMask")
            for old in sorted(self._morning_baselines)[:-BASELINE_DAYS_KEPT]:
                del self._morning_baselines[old]
                self._baseline_shade.pop(old, None)
            self._save_morning_baseline()
            self.logger.debug(
                f"[OpenMeteo] Morning baseline captured for {today_str}: "
                f"{self._morning_baselines[today_str]:.1f} kWh"
            )

        # Write forecast file for the battery optimiser script
        self._write_optimiser_file(combined)

        return self._enrich_forecast(combined)

    def _cache_is_for_today(self, cache):
        """True when a combined forecast's "today" is today's LOCAL date.

        Reads forecastDate, falling back to the first today-bucket for a cache
        written before that key existed. No date at all is not today.
        """
        day = str((cache or {}).get("forecastDate") or "")
        if not day:
            keys = sorted(((cache or {}).get("_hourly_p50_today") or {}).keys())
            day = str(keys[0])[:10] if keys else ""
        return bool(day) and day == self._now_local().strftime("%Y-%m-%d")

    def _cache_usable_as_fallback(self):
        """May the in-memory forecast stand in for a failed fetch?

        review 02-10-2026: the combined fallbacks served `_cached_forecast` with
        no age limit and no day check, still stamped "OK" — an 85-hour-old
        forecast was served as current while every array failed. Same ceiling
        as the per-array path: STALE_FALLBACK_TTL and the v5.43 day-shift guard.
        Beyond it the caller returns the empty forecast, whose "No data" status
        plugin.py already treats as unavailable (warns, blocks night export
        condition 3, does not stamp forecast_ok_at).
        """
        if not self._cached_forecast:
            return False
        age = time.time() - self._cached_time
        if not 0 <= age < STALE_FALLBACK_TTL:
            self.logger.warning(
                f"[OpenMeteo] Cached forecast is {age / 3600:.1f}h old - too stale "
                f"to stand in for a failed fetch")
            return False
        if not self._cache_is_for_today(self._cached_forecast):
            self.logger.warning(
                "[OpenMeteo] Cached forecast is for another day - not serving it "
                "in place of a failed fetch")
            return False
        return True

    def _morning_baseline_path(self):
        return os.path.join(self.data_dir, "morning_baseline.json")

    def _save_morning_baseline(self):
        """Persist the baselines so a restart doesn't drop a day's record."""
        try:
            saved = {"baselines": dict(self._morning_baselines)}
            shade = {d: t for d, t in self._baseline_shade.items()
                     if t and d in self._morning_baselines}
            if shade:                       # v1.15: absent means every one is open-sky
                saved["shade"] = shade
            self._atomic_write_json(self._morning_baseline_path(), saved)
        except Exception as e:
            self.logger.debug(f"[OpenMeteo] Baseline save failed: {e}")

    def _load_morning_baseline(self):
        try:
            with open(self._morning_baseline_path(), encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data.get("baselines"), dict):
                raw = data["baselines"]
            elif data.get("date"):
                # The single-slot file written before review 02-10-2026.
                raw = {data["date"]: data.get("forecast_kwh", 0.0)}
            else:
                raw = {}
            baselines = {}
            for day, kwh in raw.items():
                try:
                    baselines[str(day)] = float(kwh)
                except (TypeError, ValueError):
                    continue
            for old in sorted(baselines)[:-BASELINE_DAYS_KEPT]:
                del baselines[old]
            self._morning_baselines = baselines
            shade = data.get("shade") if isinstance(data.get("shade"), dict) else {}
            self._baseline_shade = {d: self._tag_of(shade, d) for d in baselines}
        except FileNotFoundError:
            pass
        except Exception as e:
            self.logger.debug(f"[OpenMeteo] Baseline load failed: {e}")

    def record_accuracy(self, actual_pv_kwh, date_str=None):
        """Record today's forecast vs actual PV for bias correction.

        Call this at midnight after the daily energy accumulator is finalised.

        Args:
            actual_pv_kwh: Actual PV generation today (kWh from Modbus accumulators).
            date_str:      Date string "YYYY-MM-DD" for the day being recorded.
                           Pass yesterday's date from _check_midnight to avoid
                           the off-by-one that occurs when datetime.now() has
                           already rolled over to the new day.
        """
        if date_str is None:
            date_str = london_now().strftime("%Y-%m-%d")       # London's day, not the host's

        self._record_model_day(actual_pv_kwh, date_str)

        # The baseline must belong to the day being recorded — none for that date
        # means the day's capture was missed (restart before the first fetch, etc.)
        # and pairing actual PV with another day's forecast would poison the
        # bias bands. Skip rather than record garbage.
        morning_kwh = self._morning_baselines.get(date_str, 0.0)
        if morning_kwh <= 0.0:
            self.logger.debug(
                f"[OpenMeteo] No morning baseline for {date_str} (have "
                f"{sorted(self._morning_baselines) or 'none'}) - skipping accuracy "
                f"record for this day"
            )
            return

        today_str = date_str
        month_str = today_str[:7]

        record = {
            "date":         today_str,
            "month":        month_str,
            "forecast_kwh": round(morning_kwh, 2),
            "actual_kwh":   round(actual_pv_kwh, 2),
            "factor":       round(actual_pv_kwh / morning_kwh, 4),
        }
        # v1.15: the scale the forecast was on. Left off an open-sky record, so
        # the file reads as it always has until a grid is in use.
        if self._baseline_shade.get(date_str):
            record["shade"] = self._baseline_shade[date_str]

        records = self._load_accuracy_records()
        records.append(record)
        if len(records) > 365:
            records = records[-365:]
        self._save_accuracy_records(records)

        self.logger.info(
            f"[OpenMeteo] Accuracy: forecast={morning_kwh:.1f} kWh, "
            f"actual={actual_pv_kwh:.1f} kWh, factor={record['factor']:.3f}"
        )

        self._correction_factor = self._compute_correction_factor(records)
        self._correction_bands  = self._compute_correction_bands(records)
        self._log_bands("Updated")

        # Consumed — only this date's baseline; today's (if already captured)
        # stays for its own midnight. A second call for the same day now skips.
        self._morning_baselines.pop(date_str, None)
        self._baseline_shade.pop(date_str, None)
        self._save_morning_baseline()

    def repair_zero_actuals(self, lookup):
        """Replace `actual_kwh == 0` records with the settled total, where one exists.

        v5.106.0. Until this release the midnight task paired the morning baseline
        with `store["pv_daily_kwh"]`, the live mirror of the inverter's own daily
        accumulator — which the inverter had already reset. The record therefore
        read 0.0 kWh on any day whose first post-midnight poll landed first, which
        was nearly all of them: 9 of the 10 days to 14-Sep-2026, and 9 of the
        147 records in the live file.

        Those zeros were never included in a band: `_compute_correction_bands`
        requires `0.1 < factor`. The damage is subtler and worse — the calibration
        window is the last 60 RECORDS, so a run of zeros pushes real samples out of
        it. On 15-Sep-2026 the 40 kWh band held twelve samples, every one dated
        17-Jul to 31-Aug, so it returned x1.05 while September measured 0.888. The
        correction was scaling a falling forecast UP.

        Repairing in place rather than discarding keeps the window's shape: the
        days happened and their forecasts were graded, only the actual was lost.

        Args:
            lookup: callable(date_str) -> actual PV kWh for that day, or None when
                    the day cannot be settled. Anything <= 0 is treated as None —
                    a zero is what we are here to remove, so it can never be the
                    repair.

        Returns:
            int — how many records were repaired (0 when there was nothing to do).
        """
        records = self._load_accuracy_records()
        if not records:
            return 0

        repaired = 0
        for rec in records:
            if float(rec.get("actual_kwh") or 0.0) > 0.0:
                continue
            forecast = float(rec.get("forecast_kwh") or 0.0)
            if forecast <= 0.0:
                continue          # nothing to divide by — leave it alone
            try:
                actual = lookup(rec.get("date"))
            except Exception as exc:
                self.logger.debug(
                    f"[OpenMeteo] Repair lookup failed for {rec.get('date')}: {exc}")
                continue
            if actual is None or float(actual) <= 0.0:
                continue
            rec["actual_kwh"] = round(float(actual), 2)
            rec["factor"]     = round(float(actual) / forecast, 4)
            rec["repaired"]   = True     # auditable — says the pair was reconstructed
            repaired += 1

        if not repaired:
            return 0

        self._save_accuracy_records(records)
        self._correction_factor = self._compute_correction_factor(records)
        self._correction_bands  = self._compute_correction_bands(records)
        self.logger.info(
            f"[OpenMeteo] Repaired {repaired} accuracy record(s) that had lost their "
            "actual PV total to the midnight counter reset - bias bands recomputed")
        self._log_bands("Repaired")
        return repaired

    def load_correction_factor(self):
        """Load and compute correction factor + bands from saved accuracy records.

        Call on plugin startup so bias correction is active immediately.
        """
        records = self._load_accuracy_records()
        self._correction_factor = self._compute_correction_factor(records)
        self._correction_bands  = self._compute_correction_bands(records)
        # v1.15: only records made on the scale in use count (see _on_this_scale).
        usable = len(self._on_this_scale(records))
        of_all = "" if usable == len(records) else f" of {len(records)}"
        self.logger.info(
            f"[OpenMeteo] Loaded bias correction from {usable}{of_all} records: "
            f"overall {self._correction_factor:.3f}"
        )
        self._log_bands("Loaded")

    def _log_bands(self, prefix):
        """Log the band table at INFO level — one row per band."""
        line = ", ".join(
            f"{int(c):>3} kWh: {f:.3f}" for c, f in self._correction_bands
        )
        self.logger.info(f"[OpenMeteo] {prefix} bias bands: {line}")

    def get_accuracy_summary(self, window_days=7):
        """Return a dict summarising forecast accuracy over the last N days.

        Useful for surfacing on the dashboard or in a self-test report.
        Returns:
            {"days": int, "mape_pct": float, "mean_factor": float,
             "over_count": int, "under_count": int}
            All values may be 0 if no records exist yet.
        """
        records = self._load_accuracy_records()[-window_days:]
        if not records:
            return {
                "days": 0, "mape_pct": 0.0, "mean_factor": 1.0,
                "over_count": 0, "under_count": 0,
            }
        deltas = []
        factors = []
        over = under = 0
        for r in records:
            f_kwh = float(r.get("forecast_kwh") or 0.0)
            a_kwh = float(r.get("actual_kwh")   or 0.0)
            if f_kwh > 0.1:
                deltas.append(abs(a_kwh - f_kwh) / f_kwh)
                factors.append(a_kwh / f_kwh)
                if a_kwh > f_kwh:
                    under += 1   # forecast under-predicted
                elif a_kwh < f_kwh:
                    over += 1    # forecast over-predicted
        mape = (sum(deltas) / len(deltas) * 100.0) if deltas else 0.0
        mean_factor = (sum(factors) / len(factors)) if factors else 1.0
        return {
            "days":        len(records),
            "mape_pct":    round(mape, 1),
            "mean_factor": round(mean_factor, 3),
            "over_count":  over,
            "under_count": under,
        }

    # ================================================================
    # Shade (v1.15) - the sums are in solar_shade.py
    # ================================================================

    @staticmethod
    def _tag_of(holder, key="shade"):
        """The shade tag a record, cache or forecast carries; 0 when it has none."""
        try:
            return int((holder or {}).get(key) or 0)
        except (TypeError, ValueError, AttributeError):
            return 0

    def _on_this_scale(self, records):
        """The records made on the scale the forecast is on now.

        A day's forecast made with the shade grid is smaller than the same day's
        made without, so a scale worked out from one must never be applied to the
        other. Turning the grid on or off simply changes which records count.
        """
        return [r for r in (records or []) if self._tag_of(r) == self._shade_tag]

    def _hourly_fields(self, suffix=""):
        """The `hourly` request value: the direct and diffuse figures only with a grid."""
        fields = (FIELD_GTI, FIELD_DNI, FIELD_DHI) if self._shade else (FIELD_GTI,)
        return ",".join(f + suffix for f in fields)

    def _reply_clock(self, reply):
        """The UTC offset of a reply's hour labels, as a timedelta, or None.

        The reply's own statement first; failing that the offset its hours are
        keyed on (solar_shape.reply_offset).
        """
        stated = reply.get("utc_offset_seconds") if isinstance(reply, dict) else None
        if stated is not None and not isinstance(stated, bool):
            try:
                return timedelta(seconds=int(stated))
            except (TypeError, ValueError, OverflowError):
                pass
        return _solar_shape.reply_offset(time.time())

    @staticmethod
    def _is_a_figure(value):
        """True for a finite number (never a bool, None, text, NaN or infinity)."""
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        return value == value and abs(value) != float("inf")

    def _shaded(self, array_cfg, times, gti, dni, dhi, clock):
        """One array's GTI series with the shaded share of the beam taken off.

        Same length as `gti`, None kept as None. Without a grid the series comes
        back untouched. With one, a failure here is raised, not swallowed: every
        caller treats a raised fetch as a failed fetch, and a series quietly left
        unshaded would be a forecast on two scales, carrying the shaded mark.
        So a reply without the beam or the diffuse series, or with one of the
        wrong length, is refused whole, and a sunny hour whose beam or diffuse
        figure is missing becomes a gap (None), as a missing GTI figure is.
        """
        if not self._shade:
            return list(gti)
        if clock is None:
            raise ValueError("no clock offset for the reply, so the sun cannot be placed")
        if len(dni) != len(gti) or len(dhi) != len(gti):
            raise ValueError(
                f"the reply has {len(gti)} hours of light on the array but {len(dni)} of "
                f"direct beam and {len(dhi)} of diffuse light, so it cannot be shaded")
        out = []
        for i, value in enumerate(gti):
            if value is None:
                out.append(None)
                continue
            if float(value) > 0.0 and not (self._is_a_figure(dni[i])
                                           and self._is_a_figure(dhi[i])):
                out.append(None)
                continue
            # The same reading of the label as the hour keys use. A label that
            # cannot be read has no key either, so its hour is dropped downstream.
            end = _solar_shade.hour_end_utc(_solar_shape._parse_label(times[i]), clock)
            if end is None:
                out.append(value)
                continue
            blocked = self._shade.blocked(array_cfg, end, self.latitude, self.longitude)
            out.append(_solar_shade.shaded_irradiance(
                value, dni[i], dhi[i], blocked, array_cfg["tilt"]))
        return out

    # ================================================================
    # API Calls — 4 separate requests, one per array
    # ================================================================

    def _fetch_all_arrays(self):
        """Fetch GTI from Open-Meteo for all 4 arrays and combine.

        Makes 4 sequential HTTP calls (one per array). Each returns hourly GTI
        in W/m² for the requested tilt/azimuth in Europe/London local time.

        Conversion per array per hour:
            kWh = (GTI_wm2 / 1000) * kWp * PR * shade_factor

        Returns combined dict or None if all calls failed.
        """
        now_local = self._now_local()
        today     = now_local.date()
        tomorrow  = today + timedelta(days=1)
        self._network_down_this_cycle = False   # per-cycle short-circuit flag

        # Accumulate combined kWh per local-time hour key before inverter cap
        # key format: "YYYY-MM-DD HH:00:00"
        hourly_raw  = {}
        hourly_open = {}   # v1.15: the same hours with nothing in the sun's way
        hour_arrays = {}   # v1.13: how many arrays supplied each hour
        arrays_ok   = 0
        # v1.12: the generation time of the OLDEST array used, and how many came
        # from the failure fallback rather than a download or the fresh cache.
        self._cycle_data_at        = None
        self._cycle_fallback_count = 0

        for array_cfg in self.arrays:
            self._last_array_data_at  = None
            self._last_array_fallback = False
            gti_data = self._fetch_array(array_cfg)
            if gti_data is None:
                self.logger.warning(
                    f"[OpenMeteo] {array_cfg['name']} array fetch failed - skipping"
                )
                continue

            arrays_ok += 1
            data_at = getattr(self, "_last_array_data_at", None)
            if data_at:
                self._cycle_data_at = (data_at if self._cycle_data_at is None
                                       else min(self._cycle_data_at, data_at))
            if getattr(self, "_last_array_fallback", False):
                self._cycle_fallback_count += 1
            factor = array_cfg["kwp"] * PERFORMANCE_RATIO * array_cfg["shade"]

            # v1.14: a figure is the mean of the hour ENDING at its label, and the
            # label is in the one offset the reply was stamped with when it was
            # fetched. hour_start_key() gives the hour the figure is for.
            labels_at = data_at or time.time()
            for row in gti_data:
                time_str, gti_wm2 = row[0], row[1]
                key = hour_start_key(time_str, labels_at)
                if key is None:
                    continue
                kwh = (gti_wm2 / 1000.0) * factor
                hourly_raw[key] = hourly_raw.get(key, 0.0) + kwh
                # A row made with a shade grid carries the open-sky figure third.
                open_wm2 = row[2] if len(row) > 2 else gti_wm2
                hourly_open[key] = hourly_open.get(key, 0.0) + (open_wm2 / 1000.0) * factor
                hour_arrays[key] = hour_arrays.get(key, 0) + 1

        if arrays_ok == 0:
            return None

        # v1.13: an hour some array left out (a null) would otherwise be the sum
        # of the others alone — a low figure that looks real. Drop it everywhere.
        for key in [k for k, n in hour_arrays.items() if n < arrays_ok]:
            del hourly_raw[key]

        if arrays_ok < len(self.arrays):
            self.logger.warning(
                f"[OpenMeteo] Only {arrays_ok}/{len(self.arrays)} arrays fetched"
            )

        # Which days the blend covers is settled after the raw buckets exist.
        arrays_complete = (arrays_ok == len(self.arrays))

        # Apply inverter cap and split into today / tomorrow buckets
        hourly_today    = {}
        hourly_tomorrow = {}
        hourly_ahead    = {}
        ahead_totals    = {}
        today_total     = 0.0
        open_today      = 0.0
        tomorrow_total  = 0.0
        dawn_times      = {}

        for key in sorted(hourly_raw.keys()):
            raw_kwh    = hourly_raw[key]
            # Bound below as well as above — a negative sentinel that slipped
            # through must not deflate the daily totals.
            capped_kwh = min(max(raw_kwh, 0.0), INVERTER_CAP_KW)
            wh_int     = int(capped_kwh * 1000)

            try:
                dt_naive  = datetime.strptime(key, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue

            slot_date = dt_naive.date()

            if slot_date == today:
                hourly_today[key] = wh_int
                today_total      += capped_kwh
                open_today       += min(max(hourly_open.get(key, raw_kwh), 0.0),
                                        INVERTER_CAP_KW)
            elif slot_date == tomorrow:
                hourly_tomorrow[key] = wh_int
                tomorrow_total      += capped_kwh
            elif slot_date > tomorrow:
                # v1.9: kept for the Weekend Happy Hour booking check, which
                # decides on a Thursday about a Sunday. RAW like the other two
                # buckets; the reader applies the correction it wants.
                hourly_ahead[key] = wh_int
                day_key = slot_date.strftime("%Y-%m-%d")
                ahead_totals[day_key] = ahead_totals.get(day_key, 0.0) + capped_kwh

            # Dawn tracking: first slot above threshold for each date
            if wh_int >= PV_GENERATION_THRESHOLD_WH:
                date_str = slot_date.strftime("%Y-%m-%d")
                if date_str not in dawn_times:
                    # prefer_dst=False resolves the autumn fallback ambiguity
                    # (01:00-02:00 local exists twice on the last Sunday in
                    # October). A dawn is never in that hour, but without an
                    # answer pytz raises AmbiguousTimeError and takes the whole
                    # forecast parse down once a year.
                    dt_aware = london_localise(dt_naive)
                    if dt_aware is None:
                        self._warn_no_tz()
                        continue          # a naive dawn compares wrongly later
                    dawn_times[date_str] = dt_aware

        # v1.11: the blend rewrites the buckets so raw x factor gives its hourly
        # shape, while their sum stays the raw total. Only a complete raw fetch is
        # blended: a partial one must keep reading as degraded.
        blend = None
        if arrays_complete:
            blend = self._build_blend(today.strftime("%Y-%m-%d"),
                                      tomorrow.strftime("%Y-%m-%d"))
        blend_today    = self._apply_blend(hourly_today, today_total,
                                           (blend or {}).get("today"))
        blend_tomorrow = self._apply_blend(hourly_tomorrow, tomorrow_total,
                                           (blend or {}).get("tomorrow"))

        # v1.14: this house's own time-of-day factors (solar_shape.py). They are
        # learnt and reported every day, and APPLIED only while
        # solar_shape.APPLY_LEARNT_FACTORS is set (it is not: the replay of the
        # charge and sale decisions found no gain from them). Applied, energy
        # moves between the hours of a day; each day's total, and so raw x
        # biasFactor, stays exactly as it was. The buckets as they stood before
        # the factors are kept for today, because the factors must be learnt
        # against a forecast they have not already changed.
        hourly_base_today = dict(hourly_today)
        shape, shape_days = self._shape_factors(today.strftime("%Y-%m-%d"))
        shape_applied = bool(shape) and bool(_solar_shape.APPLY_LEARNT_FACTORS)
        if shape_applied:
            hourly_today    = apply_factors(hourly_today, shape)
            hourly_tomorrow = apply_factors(hourly_tomorrow, shape)
            hourly_ahead    = self._shape_each_day(hourly_ahead, shape)

        # Remaining today: bias-corrected, with the current hour pro-rated.
        # _enrich_forecast recomputes this against the current clock on every
        # serve path, but both call sites go through the one helper — keeping a
        # second inline implementation here is exactly how the two drifted onto
        # different scales before v1.7.
        now_hour_naive = now_local.replace(minute=0, second=0,
                                           microsecond=0, tzinfo=None)
        remaining_today_kwh = self._remaining_today_kwh(
            hourly_today,
            blend_today or self._apply_band_correction(today_total),
            now=now_local,
        )

        # Current and next hour watts
        cur_key = now_hour_naive.strftime("%Y-%m-%d %H:%M:%S")
        nxt_key = (now_hour_naive + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")

        return {
            # The local day these totals are FOR. Between local midnight and the
            # first fetch of the new day, latest_forecast_data still describes
            # YESTERDAY, and a reader with no date on it cannot tell. _fetch_array
            # already carries a day-shift guard for the same hazard.
            "forecastDate":         self._now_local().strftime("%Y-%m-%d"),
            "todayKwh":             round(today_total, 1),
            # v1.15: today with nothing in the sun's way. The same as todayKwh
            # without a shade grid. Read through open_sky_today_kwh().
            "openSkyTodayKwh":      round(open_today, 1),
            "tomorrowKwh":          round(tomorrow_total, 1),
            "remainingTodayKwh":    round(remaining_today_kwh, 1),
            "currentHourWatts":     hourly_today.get(cur_key, 0),
            "nextHourWatts":        hourly_today.get(nxt_key, 0),
            "arrays_ok":            arrays_ok,
            "arrays_total":         len(self.arrays),
            "_hourly_p50_today":    hourly_today,
            "_hourly_p50_tomorrow": hourly_tomorrow,
            "_hourly_p50_ahead":    hourly_ahead,
            "_hourly_base_today":   hourly_base_today,
            # v1.14: the buckets are keyed by the START of the hour each figure is
            # for. A cache without this was written on the old keys, an hour late.
            "hourKeys":             HOUR_KEYS_START,
            # v1.15: the shade grid these figures were made with; 0 is an open sky.
            "shadeMask":            self._shade_tag,
            "shapeFactors":         {str(h): f for h, f in sorted(shape.items())},
            "shapeDays":            shape_days,
            "shapeApplied":         shape_applied,
            "aheadDayKwh":          {d: round(v, 1) for d, v in sorted(ahead_totals.items())},
            "_dawn_times":          dawn_times,
            "blendFactorToday":     blend_today,
            "blendFactorTomorrow":  blend_tomorrow,
            "blendModels":          (blend or {}).get("models", []),
            "modelDayKwh":          (blend or {}).get("model_day_kwh", {}),
        }

    # ================================================================
    # Time of day (v1.14) - the sums are in solar_shape.py
    # ================================================================

    def _tracking_path(self):
        return os.path.join(self.data_dir, "intraday_pv_tracking.json")

    def _shape_factors(self, today_str):
        """({utc hour: factor}, days used) for today, learnt once a local day.

        Read from the hourly record plugin_profile keeps beside this module's own
        files. Anything wrong with that file means no correction, never a guess.
        """
        held = getattr(self, "_shape_cache", None)
        if held and held[0] == today_str:
            return held[1], held[2]
        factors, used = {}, 0
        try:
            factors, used = hour_factors(
                tracking_days(self._load_json_list(self._tracking_path())), today_str)
        except Exception as e:                              # noqa: BLE001
            self.logger.warning(f"[OpenMeteo] Time-of-day correction skipped: {e}")
        was = getattr(self, "_shape_cache", None)
        self._shape_cache = (today_str, factors, used)
        if _solar_shape.APPLY_LEARNT_FACTORS:
            if factors and not (was and was[1]):
                self.logger.info(
                    f"[OpenMeteo] Time-of-day factors in use, learnt from {used} days")
            elif was and was[1] and not factors:
                self.logger.warning(
                    f"[OpenMeteo] Time-of-day factors not in use ({used} usable days)")
        return factors, used

    @staticmethod
    def _shape_each_day(bucket, factors):
        """apply_factors() to a bucket that holds several days, one day at a time."""
        by_day = {}
        for key, wh in bucket.items():
            by_day.setdefault(str(key)[:10], {})[key] = wh
        out = {}
        for day in sorted(by_day):
            out.update(apply_factors(by_day[day], factors))
        return out

    def get_shape_summary(self):
        """(factors, days used) as last worked out, for the menu item."""
        held = getattr(self, "_shape_cache", None)
        if not held:
            return self._shape_factors(self._now_local().strftime("%Y-%m-%d"))
        return held[1], held[2]

    # ================================================================
    # Model blend (v1.11) - the sums are in forecast_blend.py
    # ================================================================

    def _build_blend(self, today_str, tomorrow_str):
        """Fetch the blend's models and combine them for today and tomorrow.

        Returns {"today", "tomorrow", "models", "model_day_kwh"}, or None when the
        blend cannot run, in which case the bias bands stand in as they always have.
        """
        if not self.blend_models:
            return None
        try:
            hourly = self._fetch_model_hourly()
            if hourly is None:
                self._note_blend(False, "a model fetch failed")
                return None
            factors = calibration_factors(self._on_this_scale(self._model_records),
                                          self.blend_models)
            if len(factors) < len(self.blend_models):
                self._seed_model_records()
                factors = calibration_factors(self._on_this_scale(self._model_records),
                                              self.blend_models)
            today    = blend_day(hourly, today_str, factors)
            tomorrow = blend_day(hourly, tomorrow_str, factors)
            if not today and not tomorrow:
                self._note_blend(False, f"only {len(factors)} model(s) calibrated")
            else:
                self._note_blend(True, ", ".join(
                    f"{m} x{f:.3f}" for m, f in sorted(factors.items())))
            return {
                "today":         today,
                "tomorrow":      tomorrow,
                "models":        sorted(factors),
                "model_day_kwh": {
                    day: {m: round(k, 2)
                          for m, k in complete_day_totals(hourly, day).items()}
                    for day in (today_str, tomorrow_str)
                },
            }
        except Exception as e:                              # noqa: BLE001
            # The blend is an improvement, never a dependency.
            self.logger.warning(f"[OpenMeteo] Blend skipped: {e}")
            return None

    def _note_blend(self, is_on, detail):
        """Log a change of source once, not on every refresh."""
        if is_on == self._blend_was_on:
            return
        self._blend_was_on = is_on
        if is_on:
            self.logger.info(f"[OpenMeteo] Forecast blend in use: {detail}")
        else:
            self.logger.warning(
                f"[OpenMeteo] Forecast blend not in use ({detail}) - using the bias bands")

    @staticmethod
    def _apply_blend(bucket, raw_total, day):
        """Rewrite a raw bucket to the blend's shape and return the day's factor.

        After this, bucket x factor is the blended hour and the bucket's sum is
        still raw_total, which keeps the rule in the repo notes: raw figures and
        corrected ones are related by biasFactorToday and by nothing else.
        None means the bucket was left alone.
        """
        if not day or raw_total < BLEND_MIN_RAW_KWH or day["total"] <= 0:
            return None
        factor = day["total"] / raw_total
        # Every hour of the blend is written, including one the raw series
        # lacks (the default model sent no figure for it, so the fetch dropped
        # the hour). Written only where the bucket already had the hour, the
        # bucket came up short by that hour's blended yield: its sum x factor
        # no longer gave the blend's total, and remaining-today and the hourly
        # PV integrals under-read by up to a midday hour.
        for key, kwh in day["hourly"].items():
            bucket[key] = int(round(kwh / factor * 1000))
        return factor

    def _check_reply_offset(self, data):
        """Warn, once a day, when a reply's own clock offset is not the one its
        hours are keyed on.

        hour_start_key() takes the offset from the time of the fetch, because that
        is what Open-Meteo was measured to stamp on a whole reply. The reply says
        the offset itself (`utc_offset_seconds`). If the two ever differ, every
        hourly figure would sit an hour out and nothing else would say so. Never
        raises and changes nothing: it is a tripwire for the measured behaviour.
        """
        try:
            stated = data.get("utc_offset_seconds") if isinstance(data, dict) else None
            if stated is None or isinstance(stated, bool):
                return
            expected = _solar_shape.reply_offset(time.time())
            if expected is None or int(stated) == int(expected.total_seconds()):
                return
            today = self._now_local().strftime("%Y-%m-%d")
            if getattr(self, "_offset_warned_on", None) == today:
                return
            self._offset_warned_on = today
            self.logger.warning(
                f"[OpenMeteo] The forecast reply gives its clock as {int(stated) // 60} "
                f"minutes ahead of UTC, and its hours were keyed on "
                f"{int(expected.total_seconds()) // 60}. The hourly solar forecast may "
                f"sit an hour out until this is looked at; the day totals are not affected.")
        except Exception:                                    # noqa: BLE001
            return

    def _add_model_rows(self, totals, array_cfg, times, values, fetched_at=None):
        """Add one array's GTI series to a {local key: kWh or None} dict, capped.

        v1.14: keyed by the hour each figure is for (see solar_shape.py), worked
        out from when the series was fetched.
        """
        scale = array_cfg["kwp"] * PERFORMANCE_RATIO * array_cfg["shade"]
        labels_at = fetched_at or time.time()
        for time_str, gti in zip(times, values):
            key = hour_start_key(time_str, labels_at)
            if key is None:
                continue
            if gti is None or (key in totals and totals[key] is None):
                totals[key] = None
                continue
            kwh = min(max(float(gti), 0.0), GTI_MAX_WM2) / 1000.0 * scale
            totals[key] = min(totals.get(key, 0.0) + kwh, INVERTER_CAP_KW)

    def _fetch_model_hourly(self):
        """{model: {local key: kWh or None}} across all arrays, or None on failure."""
        hourly = {m: {} for m in self.blend_models}
        for array_cfg in self.arrays:
            data = self._fetch_model_array(array_cfg)
            if data is None:
                return None
            for model in self.blend_models:
                self._add_model_rows(hourly[model], array_cfg,
                                     data.get("time", []), data.get(model, []),
                                     fetched_at=getattr(self, "_last_model_data_at", None))
        return hourly

    def _fetch_model_array(self, array_cfg):
        """Fetch every blend model's GTI for one array in a single call.

        Returns {"time": [...], model: [W/m2 or None, ...]}. None marks a gap and
        is kept: the Met Office series stops after about two and a half days.
        """
        path     = os.path.join(self.data_dir, f"openmeteo_models_{array_cfg['name']}.json")
        fallback = None
        # v1.14: when the series handed back was fetched, which decides the hour
        # each of its labels is for. The fallback's own time until a download lands.
        self._last_model_data_at = None
        cached   = self._load_json_dict(path)
        if cached and self._tag_of(cached) != self._shade_tag:
            cached = None                # made on the other scale (v1.15)
        if cached:
            age   = time.time() - float(cached.get("cached_time", 0))
            data  = cached.get("data") or {}
            times = data.get("time") or []
            today = self._now_local().strftime("%Y-%m-%d")
            if times and str(times[0])[:10] >= today:
                if age < MODEL_FALLBACK_TTL:
                    self._last_model_data_at = float(cached.get("cached_time", 0) or 0) or None
                if age < CACHE_TTL:
                    return data
                if age < MODEL_FALLBACK_TTL:
                    fallback = data
        if self._network_down_this_cycle:
            return fallback

        params = {
            "latitude":      self.latitude,
            "longitude":     self.longitude,
            "hourly":        self._hourly_fields(),
            "tilt":          array_cfg["tilt"],
            "azimuth":       array_cfg["azimuth"],
            "timezone":      "Europe/London",
            "forecast_days": FORECAST_DAYS,
            "timeformat":    "iso8601",
            "models":        ",".join(self.blend_models),
        }
        try:
            response = requests.get(OPENMETEO_URL, params=params, timeout=REQUEST_TIMEOUT)
            if response.status_code != 200:
                self.logger.warning(
                    f"[OpenMeteo] {array_cfg['name']} models: HTTP {response.status_code}")
                return fallback
            reply = response.json()
            self._check_reply_offset(reply)
            hourly = reply.get("hourly", {})
        except Exception as e:                              # noqa: BLE001
            self.logger.warning(f"[OpenMeteo] {array_cfg['name']} models: {e}")
            return fallback

        data  = {"time": hourly.get("time", [])}
        clock = self._reply_clock(reply)
        for model in self.blend_models:
            series = hourly.get(f"{FIELD_GTI}_{model}", [])
            if len(series) != len(data["time"]):
                self.logger.warning(
                    f"[OpenMeteo] {array_cfg['name']}: {model} missing from the reply")
                return fallback
            try:
                data[model] = self._shaded(
                    array_cfg, data["time"], series,
                    hourly.get(f"{FIELD_DNI}_{model}") or [],
                    hourly.get(f"{FIELD_DHI}_{model}") or [], clock)
            except Exception as e:                          # noqa: BLE001
                self.logger.warning(
                    f"[OpenMeteo] {array_cfg['name']}: {model} could not be shaded ({e})")
                return fallback
        if not data["time"]:
            return fallback
        self._last_model_data_at = time.time()
        try:
            cache = {"cached_time": self._last_model_data_at, "data": data}
            if self._shade_tag:
                cache["shade"] = self._shade_tag
            self._atomic_write_json(path, cache)
        except Exception as e:                              # noqa: BLE001
            self.logger.debug(f"[OpenMeteo] Cannot write model cache: {e}")
        return data

    def _seed_model_records(self):
        """Start each model's scale from Open-Meteo's archive of past forecasts.

        Without this ECMWF would sit out for MIN_CAL_DAYS after install. Actual
        generation comes from the accuracy records, so only days already graded
        are seeded. A live record always outranks a seeded one.
        """
        if time.time() - self._seed_tried_at < SEED_RETRY_S:
            return
        self._seed_tried_at = time.time()
        actuals = {r.get("date"): r.get("actual_kwh")
                   for r in self._load_accuracy_records()[-SEED_DAYS:]
                   if float(r.get("actual_kwh") or 0.0) > 0.0}
        if not actuals:
            return
        hourly = {m: {} for m in self.blend_models}
        for array_cfg in self.arrays:
            data = self._fetch_model_history(array_cfg, min(actuals), max(actuals))
            if data is None:
                self.logger.warning("[OpenMeteo] Blend seed failed - retrying in an hour")
                return
            fetched_at = time.time()        # the archive is never cached: its labels are now's
            for model in self.blend_models:
                self._add_model_rows(hourly[model], array_cfg,
                                     data.get("time", []), data.get(model, []),
                                     fetched_at=fetched_at)
        rows = []
        for day in sorted(actuals):
            models = complete_day_totals(hourly, day)
            if models:
                row = {"date": day, "actual_kwh": actuals[day], "source": "seed",
                       "models": {m: round(k, 2) for m, k in models.items()}}
                if self._shade_tag:
                    row["shade"] = self._shade_tag
                rows.append(row)
        # v1.15: a live record made on the other scale keeps its place, its
        # actual and its headline, and takes the archive's model figures on this
        # scale. Left alone it would block the seeded row for its day (a live
        # record outranks a seed) and then be left out of the scaling, so the
        # models would wait weeks for a scale after the grid changed.
        fresh = {r["date"]: r for r in rows}
        for i, held in enumerate(self._model_records):
            row = fresh.get(str(held.get("date")))
            if (row and held.get("source") == "live"
                    and self._tag_of(held) != self._shade_tag):
                moved = dict(held, models=row["models"])
                moved.pop("shade", None)
                if self._shade_tag:
                    moved["shade"] = self._shade_tag
                self._model_records[i] = moved
        self._model_records = merge_records(self._model_records, rows)
        self._save_model_records()
        self.logger.info(f"[OpenMeteo] Blend seeded from {len(rows)} archived days")
        if self._shade_tag:
            # The models now have scales, so the fallback factors have something
            # to stand on (see _stand_in_factor).
            self._refresh_fallback_factors()
            self._log_bands("Blend-seeded")

    def _fetch_model_history(self, array_cfg, start, end):
        """Day-ahead forecasts as issued, for one array between two dates."""
        suffix   = "_previous_day1"
        variable = FIELD_GTI + suffix
        params = {
            "latitude":   self.latitude,
            "longitude":  self.longitude,
            "hourly":     self._hourly_fields(suffix),
            "tilt":       array_cfg["tilt"],
            "azimuth":    array_cfg["azimuth"],
            "timezone":   "Europe/London",
            "start_date": start,
            "end_date":   end,
            "models":     ",".join(self.blend_models),
        }
        try:
            response = requests.get(PREVIOUS_RUNS_URL, params=params, timeout=30)
            if response.status_code != 200:
                self.logger.warning(
                    f"[OpenMeteo] Blend seed: HTTP {response.status_code}")
                return None
            reply = response.json()
            self._check_reply_offset(reply)
            hourly = reply.get("hourly", {})
        except Exception as e:                              # noqa: BLE001
            self.logger.warning(f"[OpenMeteo] Blend seed: {e}")
            return None
        data  = {"time": hourly.get("time", [])}
        clock = self._reply_clock(reply)
        for model in self.blend_models:
            try:
                data[model] = self._shaded(
                    array_cfg, data["time"], hourly.get(f"{variable}_{model}", []),
                    hourly.get(f"{FIELD_DNI}{suffix}_{model}") or [],
                    hourly.get(f"{FIELD_DHI}{suffix}_{model}") or [], clock)
            except Exception as e:                          # noqa: BLE001
                self.logger.warning(
                    f"[OpenMeteo] Blend seed: {model} could not be shaded ({e})")
                return None
        return data

    def _capture_day_ahead(self, combined):
        """Keep tomorrow's figures as they stand this evening, to grade at midnight.

        The first fetch from DAY_AHEAD_HOUR is the forecast the evening's decisions
        see. Until now only today's figure was ever graded, so nothing measured the
        number that plans tomorrow.
        """
        if not self.blend_models:
            return
        now = self._now_local()
        tomorrow = (now.date() + timedelta(days=1)).strftime("%Y-%m-%d")
        # v1.15: a figure already held for tomorrow stands only if it was made on
        # the scale this one would be. The evening the shade grid arrives, the
        # version before it has already captured tomorrow on the open-sky scale;
        # kept, that day would be graded as an open-sky record and never count
        # towards the new scales, because a day is captured only once.
        held = self._day_ahead.get(tomorrow)
        if now.hour < DAY_AHEAD_HOUR or (
                held is not None
                and self._tag_of(held) == self._tag_of(combined, "shadeMask")):
            return
        raw = float(combined.get("tomorrowKwh", 0.0) or 0.0)
        factor = self._day_factor(combined, "blendFactorTomorrow", raw)
        self._day_ahead[tomorrow] = {
            "headline_kwh": round(raw * factor, 2),
            "models":       (combined.get("modelDayKwh") or {}).get(tomorrow, {}),
        }
        if self._tag_of(combined, "shadeMask"):
            self._day_ahead[tomorrow]["shade"] = self._tag_of(combined, "shadeMask")
        for old in sorted(self._day_ahead)[:-BASELINE_DAYS_KEPT]:
            del self._day_ahead[old]
        self._save_day_ahead()

    def _record_model_day(self, actual_pv_kwh, date_str):
        """Grade the evening-before figures for a finished day."""
        held = self._day_ahead.pop(date_str, None)
        if held is None or float(actual_pv_kwh or 0.0) <= 0.0:
            return
        self._save_day_ahead()
        row = {
            "date":         date_str,
            "actual_kwh":   round(float(actual_pv_kwh), 2),
            "headline_kwh": held.get("headline_kwh"),
            "models":       held.get("models") or {},
            "source":       "live",
        }
        if self._tag_of(held):
            row["shade"] = self._tag_of(held)       # the scale the models were on
        self._model_records = merge_records(self._model_records, [row])
        self._save_model_records()
        self.logger.info(
            f"[OpenMeteo] Day-ahead: forecast={float(held.get('headline_kwh') or 0):.1f} kWh, "
            f"actual={float(actual_pv_kwh):.1f} kWh"
        )

    def get_day_ahead_summary(self, window_days=7):
        """Accuracy of the evening-before figure for tomorrow."""
        return day_ahead_summary(self._model_records, window_days)

    def _fetch_array(self, array_cfg):
        """Fetch hourly GTI for one array from the Open-Meteo API.

        Checks per-array disk cache first; fetches from API if stale.

        Args:
            array_cfg: dict with name, tilt, azimuth (other fields not needed here).

        Returns:
            List of (time_str, gti_wm2) tuples in local time order, or None on failure.
        """
        # Disk cache check
        fallback_data = None   # served on fetch failure if fresh enough (see below)
        fallback_at   = None   # v1.12: when that fallback was fetched
        self._last_array_data_at  = None    # v1.12: when the data returned was fetched
        self._last_array_fallback = False   # v1.12: True when it is the failure fallback
        cached = self._load_array_cache(array_cfg["name"])
        if cached and self._tag_of(cached) != self._shade_tag:
            cached = None                # made on the other scale (v1.15)
        if cached:
            age  = time.time() - cached.get("cached_time", 0)
            data = cached.get("data", [])
            # Day-shift guard (mirrors the combined cache): a cache written just before
            # midnight has its first bucket dated yesterday, yet a 20-min-old cache
            # loaded at 00:10 passes the age check — serving it as today's irradiance
            # would feed the wrong day. Skip if the first bucket predates today (local).
            fresh_day = True
            if data:
                try:
                    first_date  = str(data[0][0])[:10]
                    local_today = self._now_local().date().strftime("%Y-%m-%d")
                    fresh_day   = first_date >= local_today
                except Exception:
                    fresh_day = True
            if age < CACHE_TTL and fresh_day:
                self.logger.debug(
                    f"[OpenMeteo] {array_cfg['name']}: disk cache (age {age:.0f}s)"
                )
                self._last_array_data_at = float(cached.get("cached_time", 0) or 0)
                return data
            # Pre-compute what a fetch-failure fallback may serve: the same
            # fresh-day guard plus a 24h age ceiling. Previously every failure
            # path returned the cache unconditionally, so a multi-day outage
            # fabricated tomorrowKwh=0.0 stamped 'OK' (v5.43 fix).
            if age < STALE_FALLBACK_TTL and fresh_day:
                fallback_data = data
                fallback_at   = float(cached.get("cached_time", 0) or 0)

        # A blackholed network fails each array serially (attempts x timeout);
        # once one array exhausts its attempts on network errors, skip the live
        # fetch for the remaining arrays this cycle and go straight to fallback.
        if self._network_down_this_cycle:
            self.logger.debug(
                f"[OpenMeteo] {array_cfg['name']}: network down this cycle - "
                f"skipping live fetch")
            return self._served_fallback(fallback_data, fallback_at)

        params = {
            "latitude":   self.latitude,
            "longitude":  self.longitude,
            "hourly":     self._hourly_fields(),
            "tilt":       array_cfg["tilt"],
            "azimuth":    array_cfg["azimuth"],
            "timezone":   "Europe/London",
            "forecast_days": FORECAST_DAYS,
            "timeformat": "iso8601",
        }

        # Transient network errors (TLS hiccups, connection resets, DNS blips,
        # read timeouts) are common against cloud APIs — one retry with a brief
        # backoff masks the vast majority. Anything still failing after the
        # retry falls through to cache, same as before.
        response  = None
        for attempt in range(1, RETRY_ATTEMPTS + 1):
            try:
                response = requests.get(
                    OPENMETEO_URL,
                    params=params,
                    timeout=REQUEST_TIMEOUT,
                )
                break
            except (requests.exceptions.Timeout,
                    requests.exceptions.ConnectionError,
                    requests.exceptions.ChunkedEncodingError) as e:
                if attempt < RETRY_ATTEMPTS:
                    self.logger.warning(
                        f"[OpenMeteo] {array_cfg['name']}: transient network "
                        f"error (attempt {attempt}/{RETRY_ATTEMPTS}) - "
                        f"{type(e).__name__}: {e}; retrying in "
                        f"{RETRY_BACKOFF_S}s"
                    )
                    time.sleep(RETRY_BACKOFF_S)
                else:
                    self.logger.warning(
                        f"[OpenMeteo] {array_cfg['name']}: transient network "
                        f"error after {RETRY_ATTEMPTS} attempts - "
                        f"{type(e).__name__}: {e}"
                    )
                    self._network_down_this_cycle = True
            except Exception as e:
                # Unexpected — log at ERROR and don't retry
                self.logger.error(
                    f"[OpenMeteo] Error fetching {array_cfg['name']}: {e}"
                )
                break

        if response is None:
            # All attempts failed — fall back to cache if we have one
            return self._served_fallback(fallback_data, fallback_at)

        try:
            if response.status_code != 200:
                if response.status_code >= 500:
                    # Transient server-side blip (502/503/504 — Open-Meteo's
                    # nginx gateway). Not ours to fix; fall back to the cached/
                    # partial forecast and log at WARNING, not an alarming red
                    # ERROR. The 3-of-4 fallback / cache keeps the manager running.
                    self.logger.warning(
                        f"[OpenMeteo] {array_cfg['name']}: HTTP "
                        f"{response.status_code} (server-side, transient) - "
                        f"using cached/partial forecast"
                    )
                else:
                    self.logger.error(
                        f"[OpenMeteo] HTTP {response.status_code} for "
                        f"{array_cfg['name']}: {response.text[:200]}"
                    )
                return self._served_fallback(fallback_data, fallback_at)

            try:
                data = response.json()
            except ValueError as e:
                self.logger.error(
                    f"[OpenMeteo] Malformed JSON for {array_cfg['name']}: {e}"
                )
                return self._served_fallback(fallback_data, fallback_at)
            self._check_reply_offset(data)
            hourly = data.get("hourly", {})
            times  = hourly.get("time", [])
            gti    = hourly.get(FIELD_GTI, [])

            if not times or not gti or len(times) != len(gti):
                self.logger.error(
                    f"[OpenMeteo] Unexpected response for {array_cfg['name']}: "
                    f"{len(times)} times, {len(gti)} GTI values"
                )
                return self._served_fallback(fallback_data, fallback_at)

            # v1.15: the shaded share of the direct beam comes off first. The
            # open-sky figure is kept beside it (a third item in each row), for
            # the one reader whose threshold was measured on open-sky kWh.
            gti_open = gti
            gti = self._shaded(array_cfg, times, gti,
                               hourly.get(FIELD_DNI) or [], hourly.get(FIELD_DHI) or [],
                               self._reply_clock(data))

            result  = []
            clamped = 0
            for i in range(len(times)):
                # v1.13: a null hour is UNKNOWN, not zero sun. Read as 0.0 it
                # counted as published darkness, so HourlyPvForecast.covers()
                # said yes to hours nobody had forecast (the far end of the range,
                # which the Happy Hour booking check reads).
                if gti[i] is None:
                    continue
                v = float(gti[i])
                # Plausibility clamp: negative sentinels deflate daily totals
                # (and create negative hourly slots); garbage-large samples
                # inflate them to physically impossible values — either way
                # stamped 'OK' and cached. Bound each sample to [0, GTI_MAX_WM2].
                cv = min(max(0.0, v), GTI_MAX_WM2)
                if cv != v:
                    clamped += 1
                if self._shade:
                    result.append((times[i], cv,
                                   min(max(0.0, float(gti_open[i])), GTI_MAX_WM2)))
                else:
                    result.append((times[i], cv))
            if clamped:
                self.logger.debug(
                    f"[OpenMeteo] {array_cfg['name']}: clamped {clamped} "
                    f"implausible GTI samples to [0, {GTI_MAX_WM2:.0f}] W/m2"
                )

            self._save_array_cache(array_cfg["name"], result)
            self.logger.debug(
                f"[OpenMeteo] {array_cfg['name']}: fetched {len(result)} hours"
            )
            self._last_array_data_at = time.time()
            return result

        except Exception as e:
            self.logger.error(
                f"[OpenMeteo] Error parsing response for {array_cfg['name']}: {e}"
            )
            return self._served_fallback(fallback_data, fallback_at)

    # ================================================================
    # Enrichment & Empty Result
    # ================================================================

    def _served_fallback(self, fallback_data, fallback_at):
        """Return the failure fallback, recording that it is one and how old (v1.12)."""
        if fallback_data is not None:
            self._last_array_data_at  = fallback_at
            self._last_array_fallback = True
        return fallback_data

    def _enrich_forecast(self, combined):
        """Add corrected forecast totals to the combined dict.

        v1.3 (22-May-2026): magnitude-conditional bias correction is applied.
        For each day, `_apply_band_correction(raw_kwh)` linearly interpolates
        a factor from `self._correction_bands` and multiplies the raw total.

        v1.7 (19-Jul-2026): `remainingTodayKwh` takes the same per-day factor and
        pro-rates the current hour — see `_remaining_today_kwh`.

        `biasFactor` keeps its v1.2 meaning — the overall kWh-weighted scalar
        across all records — so dashboard displays don't shift unexpectedly.
        Per-day effective factors are exposed as `biasFactorToday` and
        `biasFactorTomorrow` for diagnostics; the full band table is on
        `biasBands` so the dashboard can render the correction curve.
        """
        enriched     = dict(combined)
        raw_today    = combined.get("todayKwh", 0.0)
        raw_tomorrow = combined.get("tomorrowKwh", 0.0)

        factor_today    = self._day_factor(combined, "blendFactorToday", raw_today)
        factor_tomorrow = self._day_factor(combined, "blendFactorTomorrow", raw_tomorrow)

        enriched["biasFactor"]           = round(self._correction_factor, 3)
        enriched["biasFactorToday"]      = round(factor_today, 3)
        enriched["biasFactorTomorrow"]   = round(factor_tomorrow, 3)
        enriched["biasBands"]            = [
            [round(c, 1), round(f, 4)] for c, f in self._correction_bands
        ]
        enriched["correctedTodayKwh"]    = round(raw_today    * factor_today,    1)
        enriched["correctedTomorrowKwh"] = round(raw_tomorrow * factor_tomorrow, 1)

        # remainingTodayKwh / currentHourWatts / nextHourWatts are baked in at
        # fetch time, but every cache-served and stale-fallback return passes
        # through here — recompute them against the current clock from the
        # hourly buckets so every serve path is time-correct. Note remaining
        # takes factor_today: it sits next to correctedTodayKwh on the dashboard
        # and must be on the same scale (v1.7).
        hourly_today = combined.get("_hourly_p50_today") or {}
        if hourly_today:
            now_hour = self._now_local().replace(minute=0, second=0,
                                                 microsecond=0, tzinfo=None)
            cur_key = now_hour.strftime("%Y-%m-%d %H:%M:%S")
            nxt_key = (now_hour + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
            enriched["remainingTodayKwh"] = self._remaining_today_kwh(
                hourly_today, factor_today
            )
            # currentHourWatts / nextHourWatts stay RAW — they describe the
            # model's instantaneous shape (and are labelled as W averages), not
            # day totals, so they are not comparable to correctedTodayKwh and
            # don't take the band factor. The optimiser gets the corrected shape
            # from _write_optimiser_file instead.
            enriched["currentHourWatts"]  = hourly_today.get(cur_key, 0)
            enriched["nextHourWatts"]     = hourly_today.get(nxt_key, 0)
        return enriched

    def _day_factor(self, combined, blend_key, raw_kwh):
        """The day's multiplier: the blend's where it ran, else the bias bands."""
        return combined.get(blend_key) or self._apply_band_correction(raw_kwh)

    def _empty_forecast(self, reason=""):
        """Return a zeroed forecast dict when no data is available."""
        self.logger.warning(f"[OpenMeteo] Empty forecast: {reason}")
        return {
            "forecastDate":         "",   # unknown: must not classify a day
            "todayKwh":             0.0,
            "tomorrowKwh":          0.0,
            "correctedTodayKwh":    0.0,
            "correctedTomorrowKwh": 0.0,
            "biasFactor":           1.0,
            "biasFactorToday":      1.0,
            "biasFactorTomorrow":   1.0,
            "biasBands":            [[round(c, 1), 1.0]
                                     for c in BIAS_BAND_CENTRES_KWH],
            "remainingTodayKwh":    0.0,
            "currentHourWatts":     0,
            "nextHourWatts":        0,
            "forecastStatus":       f"No data: {reason}",
            "lastUpdate":           datetime.now().strftime("%H:%M:%S"),
            "_hourly_p50_today":    {},
            "_hourly_p50_tomorrow": {},
            "_hourly_p50_ahead":    {},
            "aheadDayKwh":          {},
            "_dawn_times":          {},
        }

    # ================================================================
    # Bias Correction
    # ================================================================

    def _compute_correction_factor(self, records):
        """Compute seasonal bias correction factor from accuracy records.

        Algorithm:
        1. Try same calendar month (prefer seasonal match, need >= 3 valid records)
        2. Fall back to last 30 valid records
        3. factor = sum(actual) / sum(forecast)  (kWh-weighted, unbiased)
        4. Clamped to [BIAS_CORRECTION_MIN, BIAS_CORRECTION_MAX]
        5. Returns 1.0 if fewer than 3 records available

        Days where forecast < MIN_CALIBRATION_FORECAST_KWH are excluded
        (overcast days where accuracy is not meaningful for calibration).
        Days with extreme per-day ratios (outside [0.1, 2 × BIAS_CORRECTION_MAX])
        are excluded too — a 95 %-overshoot day shouldn't define a season.

        21-May-2026: switched from arithmetic-mean-of-ratios (`mean(actual/fc)`) to
        ratio-of-sums (`sum(actual)/sum(fc)`). The old formula was statistically
        biased upward because per-day ratios are bounded below by 0 but unbounded
        above; under-forecast days (ratio > 1) skew the mean further than
        over-forecast days (ratio < 1). For May 2026 the old formula produced
        1.163 while the kWh-weighted true factor was 1.150.
        """
        records = self._on_this_scale(records)
        if not records:
            return self._stand_in_factor()

        current_month = london_now().strftime("%Y-%m")         # London's month, not the host's

        same_month = [
            r for r in records
            if r.get("month", "").endswith("-" + current_month.split("-")[1])
            and r.get("forecast_kwh", 0) >= MIN_CALIBRATION_FORECAST_KWH
            and 0.1 < r.get("factor", 0) < BIAS_CORRECTION_MAX * 2
        ]

        if len(same_month) >= 3:
            return self._clamped_sum_ratio(same_month)

        valid = [
            r for r in records[-30:]
            if r.get("forecast_kwh", 0) >= MIN_CALIBRATION_FORECAST_KWH
            and 0.1 < r.get("factor", 0) < BIAS_CORRECTION_MAX * 2
        ]

        if len(valid) < 3:
            return self._stand_in_factor()

        return self._clamped_sum_ratio(valid)

    def _stand_in_factor(self):
        """What the fallback factors are when the accuracy records cannot say.

        1.0, as always, on the open-sky scale. With a shade grid (v1.15) the
        accuracy records made before it are on the other scale and do not count,
        so for weeks there would be nothing: every band 1.0, and raw x 1.0 read
        as a corrected figure by the days after tomorrow and whenever the blend
        cannot run. The models' own scales are known from the first fetch (the
        archive seed), so their mean stands in until three graded days say
        better. Clamped like any other factor.
        """
        if not self._shade_tag or not self.blend_models:
            return 1.0
        try:
            factors = calibration_factors(self._on_this_scale(self._model_records),
                                          self.blend_models)
        except Exception:                                   # noqa: BLE001
            return 1.0
        if len(factors) < MIN_BLEND_MODELS:
            return 1.0
        mean = sum(factors.values()) / len(factors)
        # The models' scales arrive clamped to the same bounds, so this clamp
        # changes nothing today. It is here so that stays true if theirs move.
        return round(max(BIAS_CORRECTION_MIN, min(BIAS_CORRECTION_MAX, mean)), 4)

    def _refresh_fallback_factors(self):
        """Work the overall factor and the bands out again from the saved records."""
        records = self._load_accuracy_records()
        self._correction_factor = self._compute_correction_factor(records)
        self._correction_bands  = self._compute_correction_bands(records)

    @staticmethod
    def _clamped_sum_ratio(records):
        """Return sum(actual)/sum(forecast) clamped to the bias bounds.

        Falls back to 1.0 if the records have zero total forecast (shouldn't
        happen because MIN_CALIBRATION_FORECAST_KWH excludes near-zero days).
        """
        # Defensive .get (the rest of the module reads these records with .get) so a
        # malformed record can't KeyError out of the whole bias-correction pass.
        sum_actual   = sum(float(r.get("actual_kwh")   or 0.0) for r in records)
        sum_forecast = sum(float(r.get("forecast_kwh") or 0.0) for r in records)
        if sum_forecast <= 0:
            return 1.0
        raw = sum_actual / sum_forecast
        return round(max(BIAS_CORRECTION_MIN, min(BIAS_CORRECTION_MAX, raw)), 4)

    def _compute_correction_bands(self, records):
        """Return per-band correction factors as list of (centre_kwh, factor) tuples.

        For each centre in BIAS_BAND_CENTRES_KWH:
          1. Filter records whose raw forecast falls within ±BIAS_BAND_HALF_WIDTH
             of the centre, are above MIN_CALIBRATION_FORECAST_KWH, and have a
             per-day ratio inside [0.1, 2 × BIAS_CORRECTION_MAX].
          2. If ≥ MIN_BAND_SAMPLES survive, factor = median(actual/forecast).
             Median (not mean / sum-ratio) is more robust given small per-band
             sample counts (n=4–12 typical for a 60-day window).
          3. Otherwise inherit the global kWh-weighted factor across the same
             window — better than 1.0 when we know the overall direction.
          4. Clamp every band to [BIAS_CORRECTION_MIN, BIAS_CORRECTION_MAX].

        Returns a list in ascending centre order so `_apply_band_correction`
        can linearly interpolate.
        """
        records = self._on_this_scale(records)
        window = records[-60:] if records else []
        valid_all = [
            r for r in window
            if r.get("forecast_kwh", 0) >= MIN_CALIBRATION_FORECAST_KWH
            and 0.1 < r.get("factor", 0) < BIAS_CORRECTION_MAX * 2
        ]
        global_factor = (
            self._clamped_sum_ratio(valid_all) if len(valid_all) >= MIN_BAND_SAMPLES
            else self._stand_in_factor()
        )

        bands = []
        for centre in BIAS_BAND_CENTRES_KWH:
            lo = centre - BIAS_BAND_HALF_WIDTH
            hi = centre + BIAS_BAND_HALF_WIDTH
            band_records = [
                r for r in valid_all
                if lo <= r["forecast_kwh"] < hi
            ]
            if len(band_records) >= MIN_BAND_SAMPLES:
                ratios = sorted(r["actual_kwh"] / r["forecast_kwh"]
                                for r in band_records)
                mid = len(ratios) // 2
                raw_factor = (
                    ratios[mid] if len(ratios) % 2
                    else (ratios[mid - 1] + ratios[mid]) / 2.0
                )
            else:
                raw_factor = global_factor

            clamped = max(BIAS_CORRECTION_MIN,
                          min(BIAS_CORRECTION_MAX, raw_factor))
            bands.append((float(centre), round(clamped, 4)))

        return bands

    def _apply_band_correction(self, raw_kwh):
        """Linearly interpolate the correction factor for a given raw forecast kWh.

        Below the first band centre returns the first factor; above the last
        returns the last; between centres linearly interpolates.
        """
        bands = self._correction_bands
        if not bands or raw_kwh <= 0:
            return 1.0
        if raw_kwh <= bands[0][0]:
            return bands[0][1]
        if raw_kwh >= bands[-1][0]:
            return bands[-1][1]
        for (c_lo, f_lo), (c_hi, f_hi) in zip(bands, bands[1:]):
            if c_lo <= raw_kwh <= c_hi:
                span = c_hi - c_lo
                if span <= 0:
                    return f_lo
                w = (raw_kwh - c_lo) / span
                return f_lo + w * (f_hi - f_lo)
        return 1.0   # unreachable but defensive

    # ================================================================
    # Optimiser forecast file writer
    # ================================================================

    def _write_optimiser_file(self, combined):
        """Write openmeteo_forecast.json for the battery optimiser script.

        The optimiser reads {"hourly": {"YYYY-MM-DDTHH:MM:SSZ": {"kwh": float}}, ...}
        with UTC timestamp keys. Our internal dict uses local (BST/GMT) keys so
        this method converts them using pytz (falls back to UTC+1 if pytz absent).

        v1.3 (22-May-2026): magnitude-conditional bias correction applied.
          1. Compute raw daily totals per local-time day from the hourly buckets.
          2. Apply `_apply_band_correction(raw_daily)` to each day separately —
             today and tomorrow can land in different bands.
          3. Scale every hourly slot in that day's bucket by its day's factor,
             so the optimiser sees a shape-preserving correction (peaks scale,
             zero hours stay zero) rather than a uniform daily shift.
        Hourly slots are calibrated against daily totals, not against individual
        hours — that's why the per-day factor is applied uniformly within a day
        rather than re-binning each hourly value against the band table.
        """
        try:
            now_utc = datetime.now(timezone.utc)

            today_slots    = []   # (utc_key, raw_kwh)
            tomorrow_slots = []
            raw_today_kwh    = 0.0
            raw_tomorrow_kwh = 0.0

            for bucket_name, slot_list in (
                ("_hourly_p50_today",    today_slots),
                ("_hourly_p50_tomorrow", tomorrow_slots),
            ):
                bucket   = combined.get(bucket_name, {})
                # Which day a slot belongs to is decided by the bucket it came
                # from — the buckets are already split by local date upstream.
                is_today = (bucket_name == "_hourly_p50_today")
                for local_key, wh_int in bucket.items():
                    utc_key = self._local_key_to_utc(local_key)
                    if utc_key is None:
                        continue
                    kwh = wh_int / 1000.0
                    slot_list.append((utc_key, kwh))
                    if is_today:
                        raw_today_kwh += kwh
                    else:
                        raw_tomorrow_kwh += kwh

            factor_today    = self._day_factor(combined, "blendFactorToday", raw_today_kwh)
            factor_tomorrow = self._day_factor(combined, "blendFactorTomorrow", raw_tomorrow_kwh)

            hourly_out = {}
            for utc_key, kwh in today_slots:
                hourly_out[utc_key] = {"kwh": round(kwh * factor_today, 3)}
            for utc_key, kwh in tomorrow_slots:
                hourly_out[utc_key] = {"kwh": round(kwh * factor_tomorrow, 3)}

            today_kwh    = raw_today_kwh    * factor_today
            tomorrow_kwh = raw_tomorrow_kwh * factor_tomorrow

            # v1.8: never overwrite a good file with nothing. An empty hourly set is
            # not a forecast of zero sun, it is a forecast that has not arrived —
            # and the script reading this file plans the night on it.
            if not hourly_out:
                self.logger.warning(
                    "[OpenMeteo] No hourly buckets to publish - optimiser file left as it was")
                return

            cached_time = self._cached_time or time.time()
            cache_age   = round((time.time() - cached_time) / 3600.0, 2)

            forecast_doc = {
                "generated_at":         now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "source":               "open_meteo",
                "cache_age_hours":      cache_age,
                "arrays":               [a["name"] for a in self.arrays],
                "bias_factor":          self._correction_factor,
                "bias_factor_today":    round(factor_today,    4),
                "bias_factor_tomorrow": round(factor_tomorrow, 4),
                "bias_bands":           [[round(c, 1), round(f, 4)]
                                         for c, f in self._correction_bands],
                "raw_today_kwh":        round(raw_today_kwh,    2),
                "raw_tomorrow_kwh":     round(raw_tomorrow_kwh, 2),
                "today_kwh":            round(today_kwh,        2),
                "tomorrow_kwh":         round(tomorrow_kwh,     2),
                "hourly":               hourly_out,
            }

            # Atomic write — an external scheduled script reads this file, so a
            # concurrent read (or crash mid-write) must never see truncated JSON.
            self._atomic_write_json(self.optimiser_file, forecast_doc, indent=2)

            self.logger.debug(
                f"[OpenMeteo] Wrote optimiser file: {len(hourly_out)} slots, "
                f"today {today_kwh:.1f} kWh (raw {raw_today_kwh:.1f}, x{factor_today:.3f}), "
                f"tomorrow {tomorrow_kwh:.1f} kWh (raw {raw_tomorrow_kwh:.1f}, x{factor_tomorrow:.3f})"
            )

        except Exception as e:
            self.logger.error(f"[OpenMeteo] Failed to write optimiser file: {e}")

    def _local_key_to_utc(self, local_key):
        """Convert internal local-time key "YYYY-MM-DD HH:00:00" to UTC ISO string.

        Open-Meteo returns times in Europe/London timezone. This converts them
        correctly across BST (UTC+1) and GMT (UTC+0) transitions.

        Returns "YYYY-MM-DDTHH:MM:SSZ" or None on parse failure.
        """
        try:
            dt_naive = datetime.strptime(local_key, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None

        try:
            # The old zoneinfo branch here used a bare replace(tzinfo=...), i.e.
            # fold=0, while its pytz branch used is_dst=False, i.e. fold=1 — so
            # the ambiguous October hour converted differently depending on which
            # library was installed. It also ended in a crude "-1 hour", which is
            # right for BST and wrong for the four months of GMT.
            dt_local = london_localise(dt_naive)
            if dt_local is None:
                self._warn_no_tz()
                return None
            return dt_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            return None

    # ================================================================
    # Disk Cache
    # ================================================================

    @staticmethod
    def _atomic_write_json(path, obj, indent=None):
        """Write JSON via temp file + fsync + os.replace (atomic on APFS) so a
        concurrent reader or a crash mid-write never sees truncated JSON."""
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def _array_cache_path(self, array_name):
        return os.path.join(self.data_dir, f"openmeteo_cache_{array_name}.json")

    def _combined_cache_path(self):
        return os.path.join(self.data_dir, "openmeteo_combined_cache.json")

    def _accuracy_path(self):
        return os.path.join(self.data_dir, "openmeteo_accuracy_records.json")

    def _model_records_path(self):
        return os.path.join(self.data_dir, "openmeteo_model_records.json")

    def _day_ahead_path(self):
        return os.path.join(self.data_dir, "openmeteo_day_ahead.json")

    def _load_json_dict(self, path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except FileNotFoundError:
            return None
        except Exception as e:                              # noqa: BLE001
            self.logger.debug(f"[OpenMeteo] Cannot read {path}: {e}")
            return None

    def _load_json_list(self, path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except FileNotFoundError:
            return []
        except Exception as e:                              # noqa: BLE001
            self.logger.debug(f"[OpenMeteo] Cannot read {path}: {e}")
            return []

    def _load_day_ahead(self):
        return self._load_json_dict(self._day_ahead_path()) or {}

    def _save_day_ahead(self):
        try:
            self._atomic_write_json(self._day_ahead_path(), self._day_ahead)
        except Exception as e:                              # noqa: BLE001
            self.logger.debug(f"[OpenMeteo] Cannot write day-ahead figures: {e}")

    def _save_model_records(self):
        try:
            self._atomic_write_json(self._model_records_path(), self._model_records)
        except Exception as e:                              # noqa: BLE001
            self.logger.warning(f"[OpenMeteo] Cannot write model records: {e}")

    def _load_array_cache(self, array_name):
        path = self._array_cache_path(array_name)
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception as e:
            self.logger.debug(f"[OpenMeteo] Cannot read array cache {array_name}: {e}")
        return None

    def _save_array_cache(self, array_name, data):
        path = self._array_cache_path(array_name)
        try:
            cache = {"cached_time": time.time(), "data": data}
            if self._shade_tag:
                cache["shade"] = self._shade_tag
            self._atomic_write_json(path, cache)
        except Exception as e:
            self.logger.warning(f"[OpenMeteo] Cannot write array cache {array_name}: {e}")

    def _load_accuracy_records(self):
        path = self._accuracy_path()
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception as e:
            self.logger.debug(f"[OpenMeteo] Cannot read accuracy records: {e}")
        return []

    def _save_accuracy_records(self, records):
        path = self._accuracy_path()
        try:
            self._atomic_write_json(path, records, indent=2)
        except Exception as e:
            self.logger.error(f"[OpenMeteo] Cannot write accuracy records: {e}")

    def _load_combined_cache(self):
        """Pre-warm in-memory cache from disk on plugin startup.

        Prevents a forecast data gap for up to 30 minutes after restart.
        Reconstructs _dawn_times from hourly data since datetime objects
        cannot be JSON-serialised and are stripped by _save_cache().
        """
        path = self._combined_cache_path()
        if not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)

            # v1.14: a cache written before the hour keys were corrected holds
            # every hour one hour late. It is not served; the first fetch replaces it.
            if data.get("hourKeys") != HOUR_KEYS_START:
                self.logger.info(
                    "[OpenMeteo] Disk cache is on the old hour keys - skipping "
                    "pre-warm; first fetch will refresh.")
                return

            # v1.15: a cache made on the other scale (with a shade grid when there
            # is none now, or the reverse) is not served either.
            if self._tag_of(data, "shadeMask") != self._shade_tag:
                self.logger.info(
                    "[OpenMeteo] Disk cache was made on the other shade scale - "
                    "skipping pre-warm; first fetch will refresh.")
                return

            # Day-shift guard: a cache written just before midnight has its "today"
            # buckets dated yesterday, yet a 20-min-old cache loaded at 00:10 passes
            # the age check below. Serving those as today's forecast would feed the
            # manager the wrong day's solar. If the cached today-bucket date no longer
            # matches today's LOCAL date, skip the pre-warm — the first tick's fetch
            # repopulates fresh data within the poll interval.
            _today_keys = sorted(data.get("_hourly_p50_today", {}).keys())
            if _today_keys:
                _cached_today = _today_keys[0][:10]
                _local_today  = self._now_local().date().strftime("%Y-%m-%d")
                if _cached_today != _local_today:
                    self.logger.warning(
                        f"[OpenMeteo] Disk cache is for {_cached_today}, not today "
                        f"({_local_today}) - skipping pre-warm; first fetch will refresh."
                    )
                    return

            cached_time = data.pop("_cached_time", 0.0)
            self._cached_forecast = data
            self._cached_time     = cached_time

            # Reconstruct dawn_times from hourly buckets
            dawn_times = {}
            for kwh_dict in (
                data.get("_hourly_p50_today", {}),
                data.get("_hourly_p50_tomorrow", {}),
            ):
                for key in sorted(kwh_dict.keys()):
                    if kwh_dict[key] >= PV_GENERATION_THRESHOLD_WH:
                        try:
                            dt_naive = datetime.strptime(key, "%Y-%m-%d %H:%M:%S")
                            dt       = london_localise(dt_naive)
                            if dt is None:
                                self._warn_no_tz()
                                continue
                            date_str = dt_naive.strftime("%Y-%m-%d")
                            if date_str not in dawn_times:
                                dawn_times[date_str] = dt
                        except Exception:
                            continue

            self._cached_forecast["_dawn_times"] = dawn_times

            age_h = (time.time() - cached_time) / 3600.0
            stale_h = (CACHE_TTL / 3600.0) * 6   # warn if older than 3 hours
            if age_h > stale_h:
                self.logger.warning(
                    f"[OpenMeteo] Stale disk cache (age {age_h:.1f}h) - data may be outdated"
                )
            else:
                self.logger.info(
                    f"[OpenMeteo] Pre-warmed from disk cache (age {age_h:.1f}h)"
                )
        except Exception as e:
            self.logger.warning(f"[OpenMeteo] Cannot load combined cache: {e}")

    def _save_cache(self, combined, cached_time=None):
        """Persist combined forecast to disk (strips non-serialisable _dawn_times).

        cached_time (v1.12): when the data was generated, so a reload does not
        date a forecast built from old arrays as new. Defaults to now.
        """
        path = self._combined_cache_path()
        try:
            saveable = {k: v for k, v in combined.items() if not k.startswith("_dawn")}
            saveable["_cached_time"] = cached_time if cached_time else time.time()
            self._atomic_write_json(path, saveable, indent=2)
        except Exception as e:
            self.logger.debug(f"[OpenMeteo] Cannot write combined cache: {e}")

    # ================================================================
    # Timezone Helper
    # ================================================================

    def _now_local(self):
        """Return current datetime in Europe/London timezone.

        The old fallback was a bare `datetime.now()` — the server clock, which
        on a UTC-hosted machine is an hour behind local for eight months of the
        year, with nothing logged. Every caller here is deciding which forecast
        slot is "now", so that error moves the whole remaining-today figure by a
        bucket. If the zone cannot be resolved we say so and use UTC knowingly,
        rather than a local clock we cannot vouch for.
        """
        now = london_now()
        if now is None:
            self._warn_no_tz()
            return datetime.now(timezone.utc)
        return now

    def _warn_no_tz(self):
        """Report a missing tz database once per instance, not per slot."""
        if getattr(self, "_tz_warned", False):
            return
        self._tz_warned = True
        self.logger.error(
            "[OpenMeteo] No Europe/London time zone available (neither zoneinfo "
            "nor pytz) - Open-Meteo returns LOCAL times, so dawn detection and "
            "the hourly slot keys cannot be trusted."
        )

    # ================================================================
    # Remaining-Today Helper
    # ================================================================

    def _remaining_today_kwh(self, hourly_today, factor=1.0, now=None):
        """kWh forecast from *now* to end of day — bias-corrected and pro-rated.

        Two things this owns, both of which were wrong when the calculation was
        inlined at two separate call sites (fixed in v1.7):

        1. `factor` is the day's band-correction multiplier, so the result lands
           on the SAME scale as correctedTodayKwh. The raw buckets alone put
           "Remaining" and "forecast" on different scales in the same sentence.
        2. The current hour contributes only its UNELAPSED fraction. Counting the
           whole bucket treated energy already generated as still to come — up to
           a full peak hour (~7 kWh at midday on this array).

        Args:
            hourly_today: {"YYYY-MM-DD HH:MM:SS": wh_int} for today, local time.
            factor:       band-correction multiplier for today's raw daily total.
            now:          override for the current local time (tests). Naive or
                          aware — tz is stripped to match the naive bucket keys.

        Returns:
            float kWh, rounded to 1 dp. 0.0 for empty/absent buckets.
        """
        if not hourly_today:
            return 0.0

        now_local = (now or self._now_local()).replace(tzinfo=None)
        now_hour  = now_local.replace(minute=0, second=0, microsecond=0)
        cur_key   = now_hour.strftime("%Y-%m-%d %H:%M:%S")

        # Fraction of the current hour still ahead of us (1.0 on the hour).
        elapsed_frac   = (now_local - now_hour).total_seconds() / 3600.0
        remaining_frac = min(1.0, max(0.0, 1.0 - elapsed_frac))

        total_kwh = 0.0
        for key, wh in hourly_today.items():
            try:
                slot = datetime.strptime(key, "%Y-%m-%d %H:%M:%S")
            except (ValueError, TypeError):
                continue                      # malformed key — skip, don't abort
            if slot > now_hour:
                total_kwh += wh / 1000.0
            elif key == cur_key:
                total_kwh += (wh / 1000.0) * remaining_frac

        return round(total_kwh * factor, 1)
