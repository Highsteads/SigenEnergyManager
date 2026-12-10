#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_profile.py
# Description: The home consumption profile, away detection and PV tracking methods of the Plugin class, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

"""The home consumption profile, away detection and PV tracking methods of the Plugin class, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 10 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, indigo, datetime,
the constants, the helper modules) is a global of plugin.py, and the tests replace
those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about two
hundred times. So plugin.py calls _bind_to_plugin_globals(ProfileMixin, globals())
right after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_profile.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class ProfileMixin:
    # ------------------------------------------------------------------
    # v5.90.0 — intraday PV tracking + measured need (Stage 3 of the revamp,
    # docs/daily-energy-revamp.md). The manager evaluated every 60 s already;
    # what was missing was anything MEASURED about today in its inputs.
    # ------------------------------------------------------------------

    def _pv_unclipped(self, data):
        """True when the inverter is free to take all the PV — the only time a
        shortfall against the forecast says anything about the WEATHER.

        At the export cap, or on a full battery that is no longer charging, the
        inverter is turning PV away and the measured figure under-reads potential.
        Learning from those minutes would talk the plugin out of exporting on the
        very days it most needs to (a low ratio -> less remaining solar -> the
        physics gate releases -> the battery charges -> it clips again).
        """
        data = data or {}
        try:
            export_w = max(0.0, -float(data.get("gridPowerWatts", 0) or 0))
            soc      = float(data.get("batterySoc", 0.0) or 0.0)
            batt_w   = float(data.get("batteryPowerWatts", 0) or 0)
        except (TypeError, ValueError):
            return True
        max_export_w = _max_export_kw(self) * 1000.0
        if max_export_w > 0 and export_w >= PV_TRACKING_EXPORT_CAP_FRACTION * max_export_w:
            return False
        if soc >= 99.0 and batt_w <= 100.0:
            return False
        return True

    def _forecast_kwh_between(self, t0, t1):
        """Bias-corrected forecast energy for the interval [t0, t1] (epoch seconds),
        integrated bucket by bucket from today's hourly p50 in local time.

        Robust to a forecast refresh mid-day: each minute takes whatever bucket
        is current for it, rather than differencing two cumulative sums that a
        refresh would move under us.
        """
        fc     = self.latest_forecast_data or {}
        hourly = fc.get("_hourly_p50_today") or {}
        if not hourly or t1 <= t0:
            return 0.0
        try:
            factor = float(fc.get("biasFactorToday") or fc.get("biasFactor", 1.0) or 1.0)
        except (TypeError, ValueError):
            factor = 1.0
        a = _to_london(datetime.fromtimestamp(float(t0), tz=timezone.utc)).replace(tzinfo=None)
        b = _to_london(datetime.fromtimestamp(float(t1), tz=timezone.utc)).replace(tzinfo=None)
        total_wh = 0.0
        for key, wh in hourly.items():
            try:
                start = datetime.strptime(str(key), "%Y-%m-%d %H:%M:%S")
                wh    = float(wh)
            except (TypeError, ValueError):
                continue
            end     = start + timedelta(hours=1)
            overlap = (min(b, end) - max(a, start)).total_seconds()
            if overlap > 0:
                total_wh += wh * overlap / 3600.0
        return total_wh / 1000.0 * factor

    def _update_pv_tracking(self):
        """Advance the two accumulators the tracking factor is made from — measured
        PV and the forecast for the SAME minutes — counting only minutes when the
        inverter could take all the PV. Called once per manager evaluate (60 s).
        Resets at local midnight; persisted so a restart keeps the morning.
        """
        today = _local_today_str()
        if self.store.get("pv_track_date") != today:
            for key, value in (("pv_track_actual_kwh", 0.0), ("pv_track_forecast_kwh", 0.0),
                               ("pv_track_clipped_min", 0.0), ("pv_track_last_epoch", 0.0),
                               ("pv_track_last_pv_kwh", None), ("pv_track_factor", 1.0),
                               ("pv_track_ratio", None), ("pv_track_last_hour", None)):
                self.store[key] = value
            self.store["pv_track_date"] = today
        if self.store.get("pv_track_hour_keys") != "start":
            # 5.152.0: today's sums so far were made on the old hour keys, which
            # ran an hour late, so the forecast half is short of the morning it
            # covers and the ratio would read high until midnight. Start again
            # from here: no ratio for a while is better than a wrong one.
            for key, value in (("pv_track_actual_kwh", 0.0), ("pv_track_forecast_kwh", 0.0),
                               ("pv_track_clipped_min", 0.0), ("pv_track_last_epoch", 0.0),
                               ("pv_track_last_pv_kwh", None), ("pv_track_factor", 1.0),
                               ("pv_track_ratio", None)):
                self.store[key] = value
            self.store["pv_track_hour_keys"] = "start"
        now     = time.time()
        pv_now  = self._day_kwh("pv_daily_kwh")       # None while not read today
        partial = bool(self.store.get("energy_day_partial", False)) or pv_now is None
        de      = getattr(self, "daily_energy", None)
        if de is not None:
            try:
                partial = partial or de.today()["sources"].get("pv") in ("late", "absent")
            except Exception:
                pass
        last_t  = float(self.store.get("pv_track_last_epoch") or 0.0)
        last_pv = self.store.get("pv_track_last_pv_kwh")
        if pv_now is not None and last_t > 0.0 and now > last_t and last_pv is not None:
            d_pv = float(pv_now) - float(last_pv)
            if d_pv < 0.0:                       # projection re-anchored: count from here
                d_pv = 0.0
            d_fc = self._forecast_kwh_between(last_t, now)
            if self._pv_unclipped(self.latest_inverter_data):
                self.store["pv_track_actual_kwh"]   = (
                    float(self.store.get("pv_track_actual_kwh") or 0.0) + d_pv)
                self.store["pv_track_forecast_kwh"] = (
                    float(self.store.get("pv_track_forecast_kwh") or 0.0) + d_fc)
            else:
                self.store["pv_track_clipped_min"] = (
                    float(self.store.get("pv_track_clipped_min") or 0.0) + (now - last_t) / 60.0)
        self.store["pv_track_last_epoch"]  = now
        self.store["pv_track_last_pv_kwh"] = pv_now
        if partial:
            factor, ratio = 1.0, None
        else:
            factor, ratio = _pv_tracking_factor(self.store.get("pv_track_actual_kwh", 0.0),
                                                self.store.get("pv_track_forecast_kwh", 0.0))
        self.store["pv_track_factor"] = factor
        self.store["pv_track_ratio"]  = ratio
        self._record_pv_tracking_hour(today)

    def _base_forecast_for_hour(self, today, hour):
        """Raw forecast kWh for one local hour of today, before the time-of-day
        factors, or None: no forecast, one on the old hour keys, or no such hour."""
        fc = self.latest_forecast_data or {}
        if hour < 0 or fc.get("hourKeys") != "start" or fc.get("forecastDate") != today:
            return None
        base = fc.get("_hourly_base_today")
        if not isinstance(base, dict) or not base:
            return None
        key = f"{today} {hour:02d}:00:00"
        if key not in base:
            return None                                 # not known is not "no sun"
        try:
            return round(float(base[key]) / 1000.0, 3)
        except (TypeError, ValueError):
            return None

    def _record_pv_tracking_hour(self, today):
        """One line per local hour into intraday_pv_tracking.json — the data the
        damping constants will be tuned from. Best-effort; never raises."""
        try:
            hour = _london_now().hour
        except Exception:
            return
        if self.store.get("pv_track_last_hour") == hour:
            return
        self.store["pv_track_last_hour"] = hour
        try:
            path = os.path.join(self.data_dir, "intraday_pv_tracking.json")
            rows = []
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as fh:
                    rows = json.load(fh) or []
            rows.append({
                "date":         today,
                "hour":         hour,
                "actual_kwh":   round(float(self.store.get("pv_track_actual_kwh") or 0.0), 3),
                "forecast_kwh": round(float(self.store.get("pv_track_forecast_kwh") or 0.0), 3),
                "ratio":        self.store.get("pv_track_ratio"),
                "factor":       self.store.get("pv_track_factor"),
                "clipped_min":  round(float(self.store.get("pv_track_clipped_min") or 0.0), 1),
                "pv_today_kwh": self._day_kwh("pv_daily_kwh"),
                # 5.152.0: the forecast for the hour that has just ended, before
                # the time-of-day factors, which are learnt against it
                # (solar_shape.tracking_days). None when it is not known.
                "fc_base_kwh":  self._base_forecast_for_hour(today, hour - 1),
            })
            _atomic_write_json(path, rows[-PV_TRACKING_RECORD_ROWS:])
        except Exception as exc:
            self.logger.debug(f"[Tracking] recorder skipped: {exc}")

    def _measured_day_uplifts(self):
        """(monday, saturday, sunday) uplifts against the Tue-Fri mean of daily house use.

        Measured from daily_history.json over DAY_UPLIFT_WINDOW_DAYS and cached
        per local day.

        **Tue-Fri is the reference and is deliberately not one of the returned
        ratios.** Measuring each special day against a mean it is itself part of
        makes the ratios move each other — pull Monday out and every other
        figure shifts, for no reason to do with that day. Against a clean base
        the three are independent.

        v5.105.0 added Monday. Over the 90 days to 13-Sep-2026 it ran 22.09 kWh
        against a Tue-Fri mean of 20.76, and that 1.3 kWh sat inside a single
        weekday figure. It is a real effect rather than a thin sample: the ratio
        measures 1.061 / 1.064 / 1.065 / 1.070 over 63 / 90 / 120 / all days.
        v5.104.0 split Saturday from Sunday for the same reason.

        Each day falls back to its own default with too little history, and each
        is clamped to [0.9, 1.5] independently — a quiet Sunday must not be able
        to drag Saturday's figure with it, which is exactly what the single
        blended weekend uplift did. Days flagged partial (a missed midnight
        boundary) are left out.
        """
        today = _local_today_str()
        if (self.store.get("day_uplift_date") == today
                and self.store.get("day_uplifts")):
            return tuple(self.store["day_uplifts"])

        mon_u = MONDAY_UPLIFT_DEFAULT
        sat_u = SATURDAY_UPLIFT_DEFAULT
        sun_u = SUNDAY_UPLIFT_DEFAULT
        base, mon, sat, sun = [], [], [], []
        try:
            path = os.path.join(self.data_dir, "daily_history.json")
            with open(path, "r", encoding="utf-8") as fh:
                records = json.load(fh) or []
            cutoff = (datetime.strptime(today, "%Y-%m-%d")
                      - timedelta(days=DAY_UPLIFT_WINDOW_DAYS)).strftime("%Y-%m-%d")
            for r in records:
                d = str(r.get("date") or "")
                # An away day is not an ordinary Monday or Saturday: day_shape's
                # contract is whole days with the house occupied.
                if d < cutoff or d >= today or r.get("energy_partial") or r.get("away"):
                    continue
                try:
                    h = float(r.get("home_kwh") or 0.0)
                except (TypeError, ValueError):
                    continue
                if h < 2.0:
                    continue
                try:
                    dow = datetime.strptime(d, "%Y-%m-%d").weekday()
                except ValueError:
                    continue
                if dow == 0:
                    mon.append(h)
                elif dow == 5:
                    sat.append(h)
                elif dow == 6:
                    sun.append(h)
                else:
                    base.append(h)

            if len(base) >= DAY_UPLIFT_MIN_BASE_DAYS:
                m_base = sum(base) / len(base)
                if m_base > 0.0:
                    for samples, name in ((mon, "mon"), (sat, "sat"), (sun, "sun")):
                        if len(samples) >= DAY_UPLIFT_MIN_DAYS:
                            u = max(0.9, min(1.5, (sum(samples) / len(samples)) / m_base))
                            if name == "mon":
                                mon_u = u
                            elif name == "sat":
                                sat_u = u
                            else:
                                sun_u = u
        except Exception as exc:
            self.logger.debug(f"[Profile] day uplifts not measured: {exc}")

        mon_u, sat_u, sun_u = round(mon_u, 3), round(sat_u, 3), round(sun_u, 3)
        if list(self.store.get("day_uplifts") or []) != [mon_u, sat_u, sun_u]:
            if base and (mon or sat or sun):
                m_base = sum(base) / len(base)
                log(f"[Profile] Day uplifts measured over {DAY_UPLIFT_WINDOW_DAYS} days - "
                    f"Tue-Fri mean {m_base:.1f} kWh from {len(base)} days, "
                    f"Monday x{mon_u:.2f} ({len(mon)} days), "
                    f"Saturday x{sat_u:.2f} ({len(sat)} days), "
                    f"Sunday x{sun_u:.2f} ({len(sun)} days)")
            else:
                log(f"[Profile] Day uplifts are the defaults - Monday x{mon_u:.2f}, "
                    f"Saturday x{sat_u:.2f}, Sunday x{sun_u:.2f} (not enough history yet)")
        self.store["day_uplifts"]     = [mon_u, sat_u, sun_u]
        self.store["day_uplift_date"] = today
        return mon_u, sat_u, sun_u

    def _home_today_measured_kwh(self):
        """Today's measured house use, or None when nothing has been observed today."""
        de = getattr(self, "daily_energy", None)
        if de is None or de.today_date != _local_today_str() or not de.latest:
            return None
        # None, too, while the house figure has had no reading since midnight:
        # its 0.0 in the store is a place-holder (batch H, point 9).
        return self._day_kwh("home_daily_kwh")

    # ================================================================
    # Is there a forecast? (review 06-12-2026)
    # ================================================================

    # What stands in for a solar forecast that is not there: the mean measured PV
    # of the last RECENT_PV_WINDOW_DAYS settled days, when at least
    # RECENT_PV_MIN_DAYS of them are on record. A mean of one day is not a mean.
    RECENT_PV_WINDOW_DAYS = 7
    RECENT_PV_MIN_DAYS    = 4
    RECENT_PV_RETRY_S     = 1800     # how long a "not known" answer is kept
    # How long an answer worked out before yesterday's record was written is kept.
    # The first evaluation of a day can come seconds before the midnight task
    # writes the day just ended, and that answer used to stand until the next
    # midnight with yesterday left out of it.
    RECENT_PV_YESTERDAY_RETRY_S = 120

    def _forecast_validity(self):
        """(forecast_date, valid) for the forecast held now.

        Not valid when it carries no date (the empty forecast a failed fetch
        leaves, or none fetched yet), when its status says "No data" or "Partial"
        (a partial fetch reads low), or when it has no hourly figures for its own
        day or the day after. The manager must not read any of those as a
        forecast of zero sun: an unknown forecast is no information.
        """
        fc      = self.latest_forecast_data or {}
        fc_date = str(fc.get("forecastDate") or "")
        status  = str(fc.get("forecastStatus") or "")
        try:
            today_ok    = any(str(k).startswith(fc_date)
                              for k in (fc.get("_hourly_p50_today") or {}))
            tomorrow_ok = bool(fc.get("_hourly_p50_tomorrow"))
        except TypeError:
            today_ok = tomorrow_ok = False
        valid = (bool(fc_date) and "No data" not in status and "Partial" not in status
                 and today_ok and tomorrow_ok)
        return fc_date, valid

    def _partial_forecast_arrays(self):
        """(arrays answered, arrays in all) when the forecast held is a partial
        fetch, else (None, None). A partial total reads low; scaled up to every
        array it is still an estimate, which the import check sets beside the
        weekly mean."""
        fc = self.latest_forecast_data or {}
        if "Partial" not in str(fc.get("forecastStatus") or ""):
            return None, None
        try:
            ok, total = int(fc.get("arrays_ok")), int(fc.get("arrays_total"))
        except (TypeError, ValueError):
            return None, None
        if ok < 0 or total <= ok:
            return None, None
        return ok, total

    def _recent_pv_mean_kwh(self):
        """Mean measured PV per day over the last week (kWh), or None when unknown.

        Read from daily_history.json: settled days only, never one flagged partial,
        and a day written twice counts once. A real answer is kept for the local
        day; "not known" is asked again after RECENT_PV_RETRY_S, so an outage with
        no history does not re-read the file on every evaluation. An answer read
        before yesterday's record existed is asked again every
        RECENT_PV_YESTERDAY_RETRY_S until that record is there (review 06-12-2026).
        """
        today = _local_today_str()
        if self.store.get("recent_pv_mean_date") == today:
            cached = self.store.get("recent_pv_mean_kwh")
            age_s  = time.time() - float(self.store.get("recent_pv_mean_at") or 0.0)
            if not self.store.get("recent_pv_mean_has_yesterday"):
                keep_s = self.RECENT_PV_YESTERDAY_RETRY_S
            elif cached is None:
                keep_s = self.RECENT_PV_RETRY_S
            else:
                keep_s = None                  # a settled answer stands for the day
            if keep_s is None or age_s < keep_s:
                return cached
        mean          = None
        has_yesterday = False
        try:
            path = os.path.join(self.data_dir, "daily_history.json")
            with open(path, "r", encoding="utf-8") as fh:
                records = json.load(fh) or []
            cutoff = (datetime.strptime(today, "%Y-%m-%d")
                      - timedelta(days=self.RECENT_PV_WINDOW_DAYS)).strftime("%Y-%m-%d")
            yesterday = (datetime.strptime(today, "%Y-%m-%d")
                         - timedelta(days=1)).strftime("%Y-%m-%d")
            by_day = {}
            for r in records:
                d = str(r.get("date") or "")
                # Yesterday's record being THERE settles the answer, whether or
                # not it counts: a partial day never will, and must not be waited
                # for all day.
                has_yesterday = has_yesterday or d == yesterday
                if not (cutoff <= d < today) or r.get("energy_partial"):
                    continue
                try:
                    pv = float(r.get("pv_kwh"))
                except (TypeError, ValueError):
                    continue
                if math.isfinite(pv) and pv >= 0.0:
                    by_day[d] = pv
            if len(by_day) >= self.RECENT_PV_MIN_DAYS:
                mean = round(sum(by_day.values()) / len(by_day), 2)
        except Exception as exc:
            self.logger.debug(f"[Solar] recent PV mean not measured: {exc}")
        self.store["recent_pv_mean_date"] = today
        self.store["recent_pv_mean_kwh"]  = mean
        self.store["recent_pv_mean_at"]   = time.time()
        self.store["recent_pv_mean_has_yesterday"] = has_yesterday
        return mean

    # ================================================================
    # Solar Forecast Refresh
    # ================================================================

    @staticmethod
    def _forecast_is_whole(data):
        """False for a forecast with no data, or one built from only some of the
        solar arrays ("Partial 3/4"): its day total is short by the arrays whose
        fetch failed, so it is not the figure to record for the day."""
        if not isinstance(data, dict):
            return False
        status = str(data.get("forecastStatus", ""))
        if "No data" in status or status.startswith("Partial"):
            return False
        try:
            ok, total = data.get("arrays_ok"), data.get("arrays_total")
            if ok is not None and total is not None and float(ok) < float(total):
                return False
        except (TypeError, ValueError):
            pass
        return True

    def _refresh_forecast(self, force=False):
        """Fetch updated solar forecast from Open-Meteo."""
        if not self.forecast:
            return

        data = self.forecast.fetch_forecast(force=force)
        self.latest_forecast_data = data
        # 5.142.0: remember each day's own forecast total, keyed by the day it is
        # FOR. The midnight record used to read latest_forecast_data, and a fetch
        # landing after midnight but before the (up to 10-minute late) midnight
        # task put the NEW day's forecast into the day that had just ended.
        try:
            _fc_date = str((data or {}).get("forecastDate") or "")
            # A forecast built from only some of the arrays is not that day's
            # forecast: its total is low by the arrays that failed. It is not
            # kept, so a whole one fetched earlier in the day stands.
            if _fc_date and self._forecast_is_whole(data):
                _by_date = dict(self.store.get("forecast_kwh_by_date") or {})
                _by_date[_fc_date] = float(data.get("todayKwh", 0.0) or 0.0)
                for _old in sorted(_by_date)[:-3]:
                    del _by_date[_old]
                self.store["forecast_kwh_by_date"] = _by_date
        except (TypeError, ValueError):
            pass

        self._update_forecast_device(data)

        status   = data.get("forecastStatus", "")
        # A SUCCESS stamp, separate from store["last_forecast"], which records
        # when the task last RAN. A forecast that has been failing for six hours
        # reads as fresh on the attempt stamp, and the Flux planner buys on the
        # strength of this forecast — so it asks this one.
        #
        # It stamps the GENERATION that came back, not the poll: the buckets must
        # be present AND carry today's local date. A cached payload from
        # yesterday satisfies "not empty" perfectly well, and dating it today is
        # how a stale forecast would look current for ever.
        try:
            _today_key = _london_today().strftime("%Y-%m-%d")
            _buckets   = (data or {}).get("_hourly_p50_today") or {}
            _dated_today = any(str(k).startswith(_today_key) for k in _buckets)
        except Exception:                                   # noqa: BLE001
            _dated_today = False
        if data and "No data" not in status and _dated_today:
            generated_at = getattr(self.forecast, "_cached_time", None)
            if (type(generated_at) in (int, float) and math.isfinite(generated_at)
                    and 0 < generated_at <= time.time()):
                self.store["forecast_ok_at"] = generated_at
        tmrw_kwh = data.get("correctedTomorrowKwh", 0.0)

        if "No data" in status:
            log(f"[Solar] WARNING: forecast unavailable ({status}) - night export condition 3 will block", level="WARNING")
        elif tmrw_kwh == 0.0:
            log(f"[Solar] WARNING: tomorrow forecast is 0.0 kWh (status: {status!r}) - night export condition 3 will block", level="WARNING")
        elif self.debug:
            log(
                f"[Solar] Today: {data.get('correctedTodayKwh', 0):.1f} kWh "
                f"(raw {data.get('todayKwh', 0):.1f}, bias {data.get('biasFactor', 1):.3f}), "
                f"Tomorrow: {tmrw_kwh:.1f} kWh"
            )

    def _is_away(self):
        """True when the configured Indigo variable says the house is empty.

        FAILS TOWARDS OCCUPIED, deliberately.  The two errors are not
        symmetrical: believing the house is empty when it is not under-imports
        and leaves the battery short on a winter evening, while believing it is
        occupied when it is empty merely buys a little more than needed and the
        SOC guard caps that anyway.  So a missing variable, a missing config, a
        junk value or an exception all return False rather than propagating an
        unknown.  Same reasoning as the absent-state rule applied to a device.
        """
        prefs = getattr(self, "pluginPrefs", None) or {}
        if not prefs.get("awayEnabled", False):
            return False
        name = str(prefs.get("awayVariable") or AWAY_VARIABLE_DEFAULT).strip()
        if not name:
            return False
        try:
            if name not in indigo.variables:
                # Warn ONCE.  This runs every Modbus poll, so an unconditional
                # warning would be ~1400 identical lines a day.
                if not self.store.get("away_warned"):
                    self.store["away_warned"] = True
                    log(f"[Away] Variable '{name}' does not exist - treating the "
                        f"house as occupied. Set the correct name in Configure, "
                        f"or untick Away mode.", level="WARNING")
                return False
            self.store["away_warned"] = False
            return str(indigo.variables[name].value).strip().lower() in AWAY_TRUTHY
        except Exception as exc:                                   # noqa: BLE001
            if not self.store.get("away_warned"):
                self.store["away_warned"] = True
                log(f"[Away] Could not read variable '{name}' "
                    f"({type(exc).__name__}: {exc}) - treating the house as occupied.",
                    level="WARNING")
            return False

    def _refresh_away_state(self):
        """Re-read the away flag, and on a change swap which profile is live.

        Called from the Modbus merge, i.e. once per poll, immediately before the
        reading is accumulated — so a reading is never filed against the wrong
        profile across a transition.
        """
        now_away = self._is_away()
        was_away = bool(self.store.get("away_active", False))
        if now_away:
            self.store["away_seen_today"] = True      # any part of the day counts
        if now_away != was_away:
            self.store["away_active"] = now_away
            counts   = self.store["away_profile_count" if now_away else "home_profile_count"]
            real     = sum(1 for c in counts if c >= (AWAY_PROFILE_MIN_READINGS
                                                      if now_away else HOME_PROFILE_MIN_READINGS))
            log(f"[Away] House is now {'EMPTY' if now_away else 'OCCUPIED'} - "
                f"switching to the {'away' if now_away else 'occupied'} consumption "
                f"profile ({real}/48 slots from real data)")
            # Rebuild immediately: the manager may evaluate before the next
            # scheduled refresh, and it must not plan tonight against the
            # profile for the house it is no longer in.
            self._refresh_consumption_profile()
        return now_away

    def _accumulate_home_profile(self, home_watts):
        """Accumulate one inverter home-load reading into the 48-slot half-hourly profile.

        Called every Modbus poll (~60s).  Readings are averaged per 30-min slot over
        many days, giving a robust consumption profile that reflects actual house load
        rather than the Octopus import meter (which shows only ~0.7 kWh/day on a
        near self-sufficient system instead of the real ~12-15 kWh/day load).
        """
        # The London clock (06-12-2026): the profile's half-hours and day
        # buckets are read back against London days, whatever zone the host is in.
        now  = _london_wall_clock()
        slot = now.hour * 2 + (1 if now.minute >= 30 else 0)
        slot = max(0, min(47, slot))
        # v5.78.0: file the reading against whichever house this is. The away
        # state is refreshed immediately before this call, so a transition
        # cannot land a full-house reading in the empty-house profile.
        prefix = "away" if self.store.get("away_active") else "home"
        self.store[f"{prefix}_profile_watts_sum"][slot] += home_watts
        self.store[f"{prefix}_profile_count"][slot]     += 1

        # v5.104.0: the same reading again, filed under its own day, so the
        # planning profile can be a rolling window instead of a mean that never
        # forgets anything.
        #
        # Occupied days ONLY. The away profile deliberately banks rare data —
        # this house was empty for six weeks in the whole of 2025 — so a window
        # would throw away the last trip long before the next one, and with a
        # minimum of PROFILE_MIN_WINDOW_DAYS it could never engage for a
        # fortnight away. An empty house has no drift to track; that is the
        # whole thing a window is for.
        if prefix == "away":
            return
        days = self.store.setdefault("home_profile_days", {})
        key  = now.strftime("%Y-%m-%d")
        day  = days.get(key)
        if day is None:
            day = {"sum": [0.0] * 48, "count": [0] * 48}
            days[key] = day
            self._prune_profile_days()
        day["sum"][slot]   += home_watts
        day["count"][slot] += 1

    def _prune_profile_days(self):
        """Drop day buckets that have fallen out of the rolling window.

        Pruned BY DATE, not by keeping the newest N buckets. A week-long outage
        should leave a week-shaped hole that expires on schedule, not reach an
        extra week further back to make the count up — stale readings are the
        one thing the window exists to shed. The cost is that an outage briefly
        unbalances the day-of-week mix the 9-week span is chosen to keep even.
        Called when a new day opens, so once a day rather than every poll.
        """
        days = self.store.setdefault("home_profile_days", {})
        if not days:
            return
        cutoff = (_london_wall_clock()
                  - timedelta(days=PROFILE_WINDOW_DAYS)).strftime("%Y-%m-%d")
        stale  = [d for d in days if d < cutoff]
        for d in stale:
            del days[d]
        if stale:
            self.logger.debug(
                f"[Profile] Rolling window dropped {len(stale)} day(s) older than "
                f"{cutoff}; {len(days)} day(s) retained"
            )

    def _windowed_profile_totals(self):
        """(watts_sum[48], reading_count[48], day_count[48]) over the rolling window.

        day_count is what decides whether a slot is trustworthy, NOT the reading
        count: at a 10 s poll one day alone puts ~147 readings in every slot, so
        a reading-count threshold would let a single day's data speak for the
        whole window. See the note on HOME_PROFILE_MIN_READINGS.
        """
        sums   = [0.0] * 48
        counts = [0]   * 48
        days   = [0]   * 48
        for bucket in self.store.get("home_profile_days", {}).values():
            b_sum, b_cnt = bucket.get("sum") or [], bucket.get("count") or []
            if len(b_sum) != 48 or len(b_cnt) != 48:
                continue
            for i in range(48):
                if b_cnt[i]:
                    sums[i]   += b_sum[i]
                    counts[i] += b_cnt[i]
                    days[i]   += 1
        return sums, counts, days

    def _refresh_consumption_profile(self, force=False):
        # v5.45.0: reads the profile accumulators + writes the store — locked
        # (no network; the accumulators are fed by the locked modbus merge).
        # 5.118.0: the day shapes are measured first and OUTSIDE the lock — they
        # read two files and touch nothing the modbus merge writes.
        self._refresh_day_shapes()
        with self._state_lock:
            return self._refresh_consumption_profile_impl(force=force)

    def _refresh_day_shapes(self):
        """Measure when in the day each SHAPED_WEEKDAYS day's load falls.

        store["day_shapes"] is {weekday: 48 fractions summing to 1} for each day
        with at least DAY_SHAPE_MIN_DAYS usable examples; a day without enough is
        absent and uses the blended curve. Only days daily_history.json accepts as
        whole (the rule the day uplifts already apply) are used, and only inside
        DAY_UPLIFT_WINDOW_DAYS. See day_shape.py for why the half-hourly records
        and not the rolling window. Logs once when a day gains or loses its own
        pattern, not on every refresh.
        """
        try:
            today  = _london_wall_clock().date()        # London's, as the records are
            cutoff = today - timedelta(days=DAY_UPLIFT_WINDOW_DAYS)
            with open(os.path.join(self.data_dir, "daily_history.json"),
                      "r", encoding="utf-8") as fh:
                records = json.load(fh) or []
            dates = set()
            for r in records:
                try:
                    d = date.fromisoformat(str(r.get("date") or ""))
                    h = float(r.get("home_kwh") or 0.0)
                except (TypeError, ValueError):
                    continue
                if cutoff <= d < today and d.weekday() in SHAPED_WEEKDAYS \
                        and not r.get("energy_partial") and not r.get("away") \
                        and h >= 2.0:
                    dates.add(d)
            db_path = os.path.join(self.data_dir, "energy_timeseries.db")
            rows = []
            if dates and os.path.exists(db_path):
                con = sqlite3.connect(db_path, timeout=5.0)
                try:
                    # From the evening before the window: the first day's opening
                    # row is read at its true start, which lies in that evening.
                    rows = con.execute(
                        "SELECT slot_start, slot_end, home_kwh FROM halfhourly "
                        "WHERE slot_end >= ? AND slot_start < ?",
                        ((cutoff - timedelta(days=1)).isoformat() + "T22:00:00",
                         today.isoformat())).fetchall()
                finally:
                    con.close()
            shapes, used = {}, {}
            for group in DAY_SHAPE_GROUPS:
                shape, n = _day_shape.day_shape(rows, dates, group, _london_tz(),
                                                DAY_SHAPE_MIN_DAYS)
                for wd in group:
                    used[wd] = n
                    if shape:
                        shapes[wd] = [round(f, 6) for f in shape]
        except Exception as exc:                                    # noqa: BLE001
            self.logger.warning(f"[Profile] Could not measure the day patterns: {exc}")
            return
        self.store["day_shapes"]     = shapes
        self.store["day_shape_days"] = used
        announced = set(self.store.get("day_shapes_announced") or [])
        changed   = False
        for group in DAY_SHAPE_GROUPS:
            wd = group[0]
            if all((d in shapes) == (d in announced) for d in group):
                continue
            changed = True
            if wd in shapes:
                announced.update(group)
            else:
                announced.difference_update(group)
            name, noun = _day_group_words(group)
            if wd in shapes:
                peak = max(range(24), key=lambda h: shapes[wd][2 * h] + shapes[wd][2 * h + 1])
                share = shapes[wd][2 * peak] + shapes[wd][2 * peak + 1]
                log(f"[Profile] {name} now have their own daily pattern, measured from "
                    f"{used[wd]} {noun}. The busiest hour starts at "
                    f"{_clock_words(datetime(2000, 1, 1, peak))}, with {share * 100:.0f}% of the day's "
                    f"electricity, against {100 / 24:.0f}% if it were spread evenly")
            else:
                log(f"[Profile] {name} use the everyday pattern again: only "
                    f"{used[wd]} whole {noun} recorded, {DAY_SHAPE_MIN_DAYS} needed")
        if changed:
            self.store["day_shapes_announced"] = sorted(announced)
            try:
                self._save_accumulators()
            except Exception as exc:                                # noqa: BLE001
                # The five-minute save carries it; at worst a restart repeats the line.
                self.logger.debug(f"[Profile] day-pattern note not saved yet: {exc}")

    def _weekly_routine(self):
        """The Sunday habits the Flux planner and the booking allow for. 5.150.0.

        A tuple of flux_strategy.RoutineLoad, () while the house is empty (the
        habits belong to people at home, as the day shapes do). A setting that
        cannot be read is left out with one warning per value, not once a tick.
        """
        if self.store.get("away_active") or _flux_strategy is None:
            return ()
        warned = self.store.setdefault("routine_warned", [])
        out = []
        for name, hours_key, kwh_key, d_hours, d_kwh in WEEKLY_ROUTINE_PREFS:
            span = self.pluginPrefs.get(hours_key, d_hours)
            kwh  = self.pluginPrefs.get(kwh_key, d_kwh)
            try:
                habit = _flux_strategy.routine_from_settings(
                    WEEKLY_ROUTINE_WEEKDAY, span, kwh, name)
            except (ValueError, TypeError, AttributeError) as exc:
                key = f"{hours_key}={span}|{kwh_key}={kwh}"
                if key not in warned:
                    warned.append(key)
                    log(f"[Profile] The Sunday setting for {name} is not used: {exc}. "
                        f"Correct it in Configure.", level="WARNING")
                continue
            if habit is not None:
                out.append(habit)
        return tuple(out)

    def _day_profiles(self, levels=None):
        """{weekday: 48 kWh figures} for the days with their own pattern, or {}.

        The shapes come from _refresh_day_shapes; each day's level is the figure
        the manager already plans that day with (profile total x the measured
        scale for that day), unless `levels` supplies one. {} while the house is
        empty — an uplift and a shape both model people at home — and while the
        base profile is too thin to trust, the same 5 kWh floor
        _build_manager_snapshot applies.
        """
        shapes  = self.store.get("day_shapes") or {}
        profile = self.store.get("consumption_profile", []) or []
        if not shapes or len(profile) != 48 or self.store.get("away_active"):
            return {}
        live_daily = sum(profile)
        if live_daily < 5.0:
            return {}
        scales = None
        out = {}
        for wd, shape in shapes.items():
            if len(shape) != 48:
                continue
            level = (levels or {}).get(wd)
            if level is None:
                if scales is None:
                    scales = _need_scales(*self._measured_day_uplifts())
                level = live_daily * scales[_NEED_SCALE_INDEX.get(wd, 0)]
            try:
                level = float(level)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(level) or level <= 0.0:
                continue
            out[wd] = _day_shape.scaled(shape, level)
        return out

    def _refresh_consumption_profile_impl(self, force=False):
        """Rebuild 48-slot consumption profile from accumulated inverter readings.

        Each slot (0=00:00, 1=00:30 … 47=23:30) holds the average homePowerWatts
        seen during that half-hour across all polling days.  Slots with fewer than
        HOME_PROFILE_MIN_READINGS readings fall back to the OctopusAPI default
        (UK typical ~12 kWh/day shape) so the first day still works correctly.

        Profile values are kWh per half-hourly slot (watts × 0.5 h / 1000).
        """
        try:
            # v5.78.0: two profiles, one live. The fallback differs too — an
            # empty house must fall back to the flat away seed, never to the
            # UK-typical occupied shape, or the first days of a trip plan
            # against an evening peak that is not going to happen.
            away = bool(self.store.get("away_active"))
            if away:
                default   = _away_seed_profile(
                    _as_float(self.pluginPrefs.get("awayDailyKwh"), AWAY_DAILY_KWH_DEFAULT))
                watts_sum = self.store["away_profile_watts_sum"]
                counts    = self.store["away_profile_count"]
                min_reads = AWAY_PROFILE_MIN_READINGS
            else:
                default   = OctopusAPI._default_consumption_profile()
                watts_sum = self.store["home_profile_watts_sum"]
                counts    = self.store["home_profile_count"]
                min_reads = HOME_PROFILE_MIN_READINGS
            # v5.104.0: three sources per slot, in order — the rolling window
            # first, the lifetime accumulator second, the default shape last.
            # The lifetime figure is kept as the middle rung on purpose: it is
            # what makes the upgrade seamless. Until the window has
            # PROFILE_MIN_WINDOW_DAYS of its own the old number serves, so the
            # plan does not jump on the day this ships and does not swing to
            # whatever the last 24 hours happened to look like.
            if away:
                win_sum, win_cnt, win_days = [0.0] * 48, [0] * 48, [0] * 48
            else:
                win_sum, win_cnt, win_days = self._windowed_profile_totals()

            profile     = []
            window_slots = 0
            real_slots   = 0
            for i in range(48):
                if win_days[i] >= PROFILE_MIN_WINDOW_DAYS and win_cnt[i] > 0:
                    profile.append(round((win_sum[i] / win_cnt[i]) * 0.5 / 1000.0, 4))
                    window_slots += 1
                    real_slots   += 1
                elif counts[i] >= min_reads:
                    profile.append(round((watts_sum[i] / counts[i]) * 0.5 / 1000.0, 4))
                    real_slots += 1
                else:
                    profile.append(default[i])

            self.store["consumption_profile"] = profile
            # Freshness for consumers that plan against it (the Flux supervisor
            # refuses a profile older than a week — it is rebuilt daily, so an old
            # one means the rebuild has been failing).
            self.store["profile_built_at"] = time.time()
            daily_kwh    = sum(profile)
            retained_days = len(self.store.get("home_profile_days", {}))
            if away:
                source = "the away accumulator (no window - an empty house has no drift to track)"
            elif window_slots == 48:
                source = f"the rolling {PROFILE_WINDOW_DAYS}-day window ({retained_days} days held)"
            elif window_slots:
                source = (f"{window_slots}/48 slots from the rolling window "
                          f"({retained_days} days held), the rest from the lifetime mean")
            else:
                source = (f"the lifetime mean - the window has {retained_days} day(s), "
                          f"and needs {PROFILE_MIN_WINDOW_DAYS} before it is trusted")
            log(
                f"[Profile] {'Away' if away else 'Occupied'} consumption profile "
                f"updated from inverter data - daily: {daily_kwh:.1f} kWh  "
                f"({real_slots}/48 slots from real data, "
                f"{48 - real_slots} using default) - {source}"
            )
            # v5.15: republish sigen_site_config.json so the optimiser
            # script picks up the freshly-calibrated profile on its next run.
            # Wrapped in its own try so a write failure here doesn't mask
            # the profile-refresh success.
            try:
                self._write_site_config()
            except Exception as exc:
                self.logger.warning(
                    f"[Profile] Could not republish site_config after refresh: {exc}"
                )
        except Exception as e:
            log(f"[Profile] Refresh error: {e}", level="ERROR")

    def _save_home_profile(self):
        """Persist home-load profile accumulators to disk (home_load_profile.json).

        Written every 5 minutes (via _save_accumulators) and on plugin shutdown.
        The file survives across restarts and day-rollover; it is never deleted.
        """
        path = os.path.join(self.data_dir, "home_load_profile.json")
        data = {
            "watts_sum": self.store["home_profile_watts_sum"],
            "count":     self.store["home_profile_count"],
            # v5.78.0. New keys, so a file written by <=5.77.3 simply lacks them
            # and the away accumulators start empty — no migration needed.
            "away_watts_sum": self.store["away_profile_watts_sum"],
            "away_count":     self.store["away_profile_count"],
            # v5.104.0. A new key, so a file written by <= 5.103.x simply lacks
            # it, the window starts empty and the lifetime mean above carries
            # the plan until it fills — no migration, no discontinuity.
            # Sums are rounded to 1 dp purely to keep the file readable; they
            # run to millions of watt-readings and the last decimal is noise.
            "days": {
                d: {"sum": [round(v, 1) for v in b["sum"]], "count": list(b["count"])}
                for d, b in self.store.get("home_profile_days", {}).items()
            },
            "saved_at":  datetime.now().isoformat(),
        }
        try:
            # Atomic — written every 5 minutes; a crash mid-write must not
            # truncate the profile and silently reset it to defaults.
            _atomic_write_json(path, data)
        except Exception as e:
            self.logger.warning(f"Cannot save home profile: {e}")

    def _load_home_profile(self):
        """Restore home-load profile accumulators from disk on startup.

        If no file exists (fresh install) the in-memory defaults of all-zeros
        remain, and the first HOME_PROFILE_MIN_READINGS days fall back to the
        OctopusAPI default shape.
        """
        path = os.path.join(self.data_dir, "home_load_profile.json")
        if not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            watts_sum = data.get("watts_sum", [])
            counts    = data.get("count", [])
            away_sum  = data.get("away_watts_sum", [])
            away_cnt  = data.get("away_count", [])
            days      = data.get("days") or {}
            restored  = {}
            for d, b in days.items():
                try:
                    b_sum = [float(v) for v in (b.get("sum") or [])]
                    b_cnt = [int(v)   for v in (b.get("count") or [])]
                except (TypeError, ValueError):
                    continue
                if len(b_sum) == 48 and len(b_cnt) == 48:
                    restored[str(d)] = {"sum": b_sum, "count": b_cnt}
            self.store["home_profile_days"] = restored
            if restored:
                self._prune_profile_days()
            if len(away_sum) == 48 and len(away_cnt) == 48:
                self.store["away_profile_watts_sum"] = [float(v) for v in away_sum]
                self.store["away_profile_count"]     = [int(v)   for v in away_cnt]
            if len(watts_sum) == 48 and len(counts) == 48:
                self.store["home_profile_watts_sum"] = [float(v) for v in watts_sum]
                self.store["home_profile_count"]     = [int(v)   for v in counts]
                # Seed the away flag BEFORE the rebuild, or a restart during a
                # trip comes back up on the occupied profile until the next poll.
                self.store["away_active"] = self._is_away()
                # Immediately build consumption_profile from restored data
                self._refresh_consumption_profile()
                real_slots = sum(1 for c in counts if c >= HOME_PROFILE_MIN_READINGS)
                away_real  = sum(1 for c in away_cnt if c >= AWAY_PROFILE_MIN_READINGS)
                self.logger.info(
                    f"Home load profile restored - {real_slots}/48 slots from real "
                    f"data ({away_real}/48 away), rolling window holds "
                    f"{len(self.store['home_profile_days'])}/{PROFILE_WINDOW_DAYS} days"
                    + ("  [house is currently EMPTY]" if self.store["away_active"] else "")
                )
        except Exception as e:
            self.logger.warning(f"Cannot load home profile: {e}")
