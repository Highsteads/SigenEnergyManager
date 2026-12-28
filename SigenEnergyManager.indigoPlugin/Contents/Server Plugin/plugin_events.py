#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_events.py
# Description: The Octopus Happy Hour, Saving Sessions and free-hour methods of the Plugin class, moved out of plugin.py unchanged.
# Author:      CliveS & Claude Sonnet 5.5; Claude Opus 5.6 (5.157.2)
# Date:        28-12-2026
# Version:     1.0

"""The Octopus Happy Hour, Saving Sessions and free-hour methods of the Plugin class, moved out of plugin.py unchanged.

This file is a PURE MOVE (stage 3 of splitting plugin.py): every method below was
cut from class Plugin verbatim, in order, and nothing in it was edited.

It imports nothing, on purpose. Every name these methods use (log, indigo, datetime,
the constants, the helper modules) is a global of plugin.py, and the tests replace
those globals (plugin.log, plugin._local_today_str, plugin.datetime, ...) about two
hundred times. So plugin.py calls _bind_to_plugin_globals(OctopusEventsMixin, globals())
right after importing this class: that rebuilds each function with plugin.py's module
dictionary as its globals, so a patched name is seen here exactly as it was before the
move. Without that call these methods would look names up in THIS module and fail.

Because the names resolve in plugin.py, ruff.toml ignores F821 for this file by name
(plugin_events.py), not for plugin_*.py; each new mixin file is added there by hand.
Do not add imports here, and do not run this file on its own.
"""


class OctopusEventsMixin:
    def _happy_hour_alert_body(self, when, duration_h, event):
        """What to say about a Weekend Happy Hour, given what the reader can do about it.

        A Happy Hour is an hour of FREE electricity, earned by successful turn-downs and
        then BOOKED on the Octopus site — Octopus offers four slots per Sunday and only
        the one actually booked comes back joined. Three facts decide the message, and
        all three come from the API rather than from us:

          token_balance   how many tokens the account holds (reported VERBATIM — the
                          accrual rule is not derivable, see octopus_api)
          capacity        whether the slot can still be booked at all
          joined          whether THIS slot is the one already booked

        The rule this exists to enforce: never tell someone to act on something they
        cannot act on. On 03-Sep-2026 four pushes went out saying "opt in to earn" for
        four slots against a balance that could not pay for one — advice that cost the
        reader four interruptions and bought nothing.
        """
        tokens   = self.store.get("happy_hour_tokens")
        need     = self._happy_hour_tokens_required()
        capacity = event.get("capacity")
        joined   = bool(event.get("joined"))

        body = (f"Octopus Weekend Happy Hour: {when}"
                + (f" ({duration_h:.1f}h)" if duration_h else "")
                + " - free electricity for the hour."
                + self._happy_hour_expiry_note())

        if joined:
            enabled = _as_bool(self.pluginPrefs.get("happyHourImport"), False)
            return body + ("  BOOKED. The battery will grid-charge through it."
                           if enabled else
                           "  BOOKED - but Happy Hour import is switched off, so the "
                           "battery will not charge for it. Tick it in the plugin config.")

        if capacity and capacity != "AVAILABLE":
            return body + f"  This slot is {capacity.replace('_', ' ').lower()}."

        # Not booked, and bookable as far as capacity goes. What is left is the token
        # count — and this is REPORTED, never used as a verdict.
        #
        # MEASURED 03-Sep-2026: the API said tokenBalance=1 while the Octopus app showed
        # CliveS 0, and the schema describes the field plainly as "the account's Weekend
        # Happy Hours token balance". A documented field can still disagree with the
        # vendor's own UI, and it is the UI that decides what the account may actually
        # do. So the plugin ATTRIBUTES the number rather than asserting it, and never
        # says "you cannot book this" — a wrong refusal would talk him out of a free
        # hour he was entitled to, which is a far worse failure than a redundant nudge.
        if tokens is None:
            return body + "  Book it in the Octopus app if you have the tokens."
        if need and tokens < need:
            return (body + f"  Octopus's API reports {tokens} of the {need} tokens a "
                    "booking needs - check the app, which is the authority, and book it "
                    "there if it lets you. Each successful Power Down earns towards one.")
        return (body + f"  Octopus's API reports {tokens} tokens - book it in the app "
                "and the battery will charge itself free for that hour.")

    @staticmethod
    def happy_hour_slots_left(from_day,
                              scheme_end=None,
                              max_per_weekend=None):
        """How many Happy Hours could still be USED, counting from `from_day` on.

        v5.107.0. Pure and static so it can be tested without a plugin, an Indigo
        or a clock. Counts weekend DAYS in [from_day, scheme_end), groups them into
        distinct weekends, and allows `max_per_weekend` in each.

        A Saturday and the Sunday after it are ONE weekend for this purpose, and the
        grouping is by the Saturday's date because that says so plainly. (An ISO
        week number would in fact give the same answer — ISO weeks run Monday to
        Sunday, so a Saturday and the next day always share one. A comment here
        previously claimed otherwise; a mutation swapping the two proved it wrong,
        which is the sort of thing mutation testing is actually for.)
        """
        end   = scheme_end or HAPPY_HOUR_SCHEME_END
        per   = HAPPY_HOUR_MAX_PER_WEEKEND if max_per_weekend is None else max_per_weekend
        # Belt and braces: the `while day < end` below already yields 0 for a
        # from_day at or past the end, so this is a cheap exit and not a
        # separate rule. A mutation relaxing it to `>` changes nothing.
        if from_day >= end or per <= 0:
            return 0
        weekends = set()
        day = from_day
        while day < end:
            if day.weekday() >= 5:                       # Saturday or Sunday
                # Name the weekend by its Saturday, so Sat and the next Sun agree.
                weekends.add(day - timedelta(days=day.weekday() - 5))
            day += timedelta(days=1)
        return len(weekends) * per

    def _session_inside_flux_peak(self, start_at, end_at):
        """True when a session sits wholly inside the 4pm-7pm Flux peak, on a day
        the Flux strategy is armed. v5.112.0.

        That is when joining costs NOTHING: the Flux controller exports at the
        4 kW limit through the peak anyway (measured on the meter 17-20 Sep-2026,
        2.00 kWh every half hour on days with no session at all), so a session
        inside it adds its points and a token and takes no extra energy. Outside
        the peak the export is energy the house would otherwise have used.
        """
        if _flux_strategy is None or not start_at or not end_at or not self._flux_armed():
            return False
        tz = _london_tz()
        if tz is None:
            return False
        try:
            last = end_at - timedelta(seconds=1)
            return bool(_flux_strategy.in_window(start_at, tz, _flux_strategy.FLUX_PEAK_START,
                                                 _flux_strategy.FLUX_PEAK_END)
                        and _flux_strategy.in_window(last, tz, _flux_strategy.FLUX_PEAK_START,
                                                     _flux_strategy.FLUX_PEAK_END))
        except Exception:                                           # noqa: BLE001
            return False

    def _session_join_verdict(self, event, session_start_local, now_local=None):
        """(worth_joining, reason) for a Power Down. The ONE owner of the question.

        v5.112.0. Inside the Flux peak a session is always worth joining — it
        costs nothing there — and that holds after the Happy Hour scheme ends too,
        when its points are still free. Everywhere else the token verdict decides,
        exactly as before. Both the auto-join and the announcement ask this, so
        the push can never say one thing while the join does another.
        """
        if self._session_inside_flux_peak(event.get("start_at"), event.get("end_at")):
            return True, ""
        if self._flux_armed():
            # 5.126.0: outside the peak nothing is exported for a session on Flux,
            # so joining costs nothing: the battery runs the house either way.
            # CliveS: "we should still join them".
            return True, ""
        return self._happy_hour_token_verdict(session_start_local, now_local=now_local)

    def _happy_hour_token_verdict(self, session_start_local, now_local=None):
        """(worth_joining, reason) for a session starting on `session_start_local`.

        v5.107.0, and the reason CliveS asked for it, 15-09-2026:

            "I intend to leave the free hour slots until we have a low solar day as
             topping up when solar is good defeats the object, it takes 2 tokens for
             1 happy hour and these need to be used by 1 november so can you make
             sure i do not have a saving session if the number of tokens would be
             too many to use before the 1 november"

        A token that cannot become an hour he will use is not a benefit, and the
        session that earns it spends battery and exports units at a net loss. So the
        guard is on JOINING: refuse before committing the account, because the join
        is one-way.

        Three ways a token can be worthless, checked in order of certainty:

        1. The scheme has ended. Nothing to weigh.
        2. This session settles too late to reach a remaining weekend. Octopus take
           about three working days to score a session and bookings open late in the
           week, so a session in the last days of October earns nothing usable.
        3. He already holds enough tokens for every hour he expects to use.

        (3) is the one that needs his judgement rather than arithmetic. The slot
        COUNT is derivable — seven weekends at two hours each is fourteen — but he
        has said he will only spend an hour on a low-solar weekend day, and how many
        of those there will be between now and November is weather, not a rule. So
        `happyHourUsableHours` lets him state the realistic figure, and the derived
        maximum is the default, which makes this leg inert until he sets one. It is
        capped at the derived maximum either way: he cannot use more hours than
        exist, whatever he types.
        """
        today  = now_local or _london_wall_clock().date()
        need   = self._happy_hour_tokens_required()
        tokens = self.store.get("happy_hour_tokens")

        if today >= HAPPY_HOUR_SCHEME_END:
            return False, ("the Weekend Happy Hour scheme ended on "
                           f"{HAPPY_HOUR_SCHEME_END.strftime('%-d %B %Y')}, so a token "
                           "earned now buys nothing")

        credited = session_start_local + timedelta(days=HAPPY_HOUR_SETTLEMENT_DAYS)
        if self.happy_hour_slots_left(credited) <= 0:
            return False, (f"Octopus take about {HAPPY_HOUR_SETTLEMENT_DAYS} days to score "
                           "a session, so this one's token would arrive too late to book "
                           "a weekend hour before the scheme ends")

        # A token cost of 0 means the accrual rule is switched off; there is then no
        # arithmetic to do and no grounds to refuse.
        if need <= 0 or tokens is None:
            return True, ""

        derived = self.happy_hour_slots_left(today)
        stated  = _as_float(self.pluginPrefs.get("happyHourUsableHours"), 0.0)
        budget  = int(min(derived, stated)) if stated > 0 else derived
        if tokens >= budget * need:
            hours_held = int(tokens // need)
            return False, (f"you already hold {tokens} token{'' if tokens == 1 else 's'} "
                           f"({hours_held} free hour{'' if hours_held == 1 else 's'}) and "
                           f"only {budget} hour{'' if budget == 1 else 's'} can still be "
                           "used before the scheme ends, so another one would be wasted")
        return True, ""

    @staticmethod
    def _happy_hour_expiry_note(today=None):
        """" Use them by X or lose them", while that is still true and not before.

        v5.106.1. Octopus's own Weekend Happy Hours page (read 15-Sep-2026) says the
        scheme runs "until 1st November" and that you must "use them all by 1st
        November, or they'll disappear". A banked hour is not banked indefinitely, and
        a token earned in late October may have nowhere to go — which is worth knowing
        when the whole point of running a Power Down is the hour it pays for.

        Dated deliberately, so it stops saying itself once the date has passed rather
        than nagging for ever about a promotion that has ended. THE DATE IS A VENDOR
        PROMOTION AND WILL ROT: re-read the page rather than trusting the date, which
        is HAPPY_HOUR_SCHEME_END. Octopus extended it to 14 February 2027 on 28-10-2026
        (the 1 November date above is the old one).
        """
        end = HAPPY_HOUR_SCHEME_END
        now = today or _london_wall_clock().date()
        if now >= end:
            return ""       # the scheme has ended, or been extended and nobody looked
        days = (end - now).days
        return (f"  Use it by {end.day} {end:%B} or it is lost"
                + (f" - {days} day{'' if days == 1 else 's'} left." if days <= 45 else "."))

    def _happy_hour_tokens_required(self):
        """How many tokens booking a Happy Hour costs.

        NOT available from the API and NOT derivable from the account history — measured
        03-Sep-2026, 24 successful turn-downs and one booking leave a balance of 1, which
        fits no simple arithmetic. So this is Octopus's published figure, held as a pref
        so a change on their side is one field to edit rather than a release. 0 disables
        the "not enough tokens" wording entirely.
        """
        try:
            return max(0, int(self.pluginPrefs.get("happyHourTokensRequired", 2)))
        except (TypeError, ValueError):
            return 2

    def _auto_join_saving_sessions(self, data, now_utc):
        """Opt in to announced TURN_DOWN sessions, if the owner asked us to.

        Gated on the `savingSessionAutoJoin` checkbox and OFF by default, like every
        other feature here that reaches outside the house. Joining is a commitment
        made on the owner's behalf against their energy account, and it is ONE-WAY:
        the Kraken schema has joinSavingSessionsEvent and no counterpart to leave
        (introspected 10-Sep-2026). It is defensible only because failing a session
        carries no penalty — this account has 11 fails against 24 successes and lost
        nothing by them.

        TURN_DOWN only, and that is the same guard the export branch and the window
        cache already carry. A TURN_UP session wants MORE consumption, so opting in
        commits to something the battery cannot help with; a WEEKEND_HAPPY_HOUR is
        not an opt-in at all but a BOOKING that spends a scarce token, and spending
        one automatically is not a decision to take out of the owner's hands. Both
        arrive in this same feed. An absent or unrecognised direction is never joined.

        Mutates `data` in place on success so the alert below and the window cache
        both see the new state immediately. That writes through to the API layer's
        30-minute cache, which is deliberate: the account really did change, and a
        cached "not joined" would otherwise outlive the fact.
        """
        if not _as_bool(self.pluginPrefs.get("savingSessionAutoJoin"), False):
            return
        if not self.octopus:
            return

        refused = {str(x) for x in (self.store.get("saving_sessions_join_refused") or [])}
        newly_refused = []      # in the order they were refused (finding 80)
        joined_any = False

        for event in data.get("events") or []:
            code     = event.get("code")
            start_at = event.get("start_at")
            if not code or start_at is None:
                continue
            if event.get("joined"):
                continue                      # already in — nothing to do
            if not self._saving_session_for_us(event):
                continue                      # not open to our region; say nothing
            if event.get("direction") != SAVING_SESSION_TURN_DOWN:
                continue                      # see the docstring: turn-downs only
            if start_at <= now_utc:
                continue                      # started or past; joining earns nothing
            if str(code) in refused:
                continue                      # Octopus already said no, permanently
            # A full event cannot be joined, and trying earns a refusal that would
            # then be remembered as permanent. Skip it and say so instead.
            #
            # NOT REMEMBERED AS REFUSED (review 06-12-2026, finding 79). The code
            # did the very thing the comment above warns of: it added a full
            # session to the permanent list, so one that had places again an hour
            # later was never tried. Full is how it is now, not for good. The
            # warning is said once for each session through a list of its own.
            if event.get("capacity") == "FULL":
                _log_session_once(
                    self, "full-join", code,
                    f"[SavingSessions] {code} is full, so it cannot be joined just "
                    f"now. It is tried again if places come free.", level="WARNING")
                continue

            # v5.107.0: would the token this earns ever be usable? A Power Down is
            # run for the Weekend Happy Hour it pays towards, and an hour that
            # cannot be spent before the scheme ends is worth nothing — while the
            # session itself spends battery and sells units at a net loss. Checked
            # BEFORE the join because the join is one-way.
            #
            # Deliberately NOT added to `refused`: that set is for permanent
            # refusals by Octopus, and this verdict changes as tokens are spent and
            # as the calendar moves. Re-asked every poll instead.
            _tz    = _london_tz()
            _start = (start_at.astimezone(_tz) if _tz else start_at).date()
            # `now_utc` is the caller's clock, already passed in. Reading date.today()
            # here instead would make every test of this guard depend on the real
            # calendar and start failing of its own accord when the scheme ends.
            _today = (now_utc.astimezone(_tz) if _tz else now_utc).date()
            _worth, _why = self._session_join_verdict(event, _start, _today)
            if not _worth:
                if self.store.get("saving_sessions_budget_logged") != str(code):
                    self.store["saving_sessions_budget_logged"] = str(code)
                    log(f"[SavingSessions] Not joining {code} - {_why}.")
                continue

            try:
                result = self.octopus.join_saving_session_event(code)
            except Exception as exc:                                # noqa: BLE001
                log(f"[SavingSessions] joining {code} raised: {exc}", level="WARNING")
                continue

            if result.get("ok"):
                event["joined"] = True
                joined_any = True
                if not result.get("already"):
                    tz    = _london_tz()
                    start = start_at.astimezone(tz) if tz else start_at
                    log(f"[SavingSessions] Opted in to {code} "
                        f"({start.strftime('%a %d %b, %H:%M')}, "
                        f"about {_points_to_pence(event.get('reward_per_kwh_points', 0)):.0f}p/kWh "
                        f"bonus) automatically.")
            elif result.get("permanent"):
                refused.add(str(code))
                newly_refused.append(str(code))
                if "region" in str(result.get("reason", "")).lower():
                    # Octopus says it is not for us, although the event's own region
                    # list said it was. Remember it so nothing announces it, and say
                    # once that the two disagree — the region numbering may be wrong.
                    not_ours = [str(x) for x in (self.store.get("saving_sessions_not_our_region") or [])]
                    if str(code) not in not_ours:
                        self.store["saving_sessions_not_our_region"] = (not_ours + [str(code)])[-200:]
                    log(f"[SavingSessions] {code} is not open to this account's region, "
                        f"although its region list suggested it was - check the Octopus "
                        f"region setting: {result.get('reason')}", level="WARNING")
                else:
                    log(f"[SavingSessions] Could not opt in to {code} and will not try "
                        f"again: {result.get('reason')}", level="WARNING")
            else:
                # Transient — a network blip, a rate limit, an expired token. NOT
                # recorded, so the next poll tries again.
                log(f"[SavingSessions] Opting in to {code} failed, will retry: "
                    f"{result.get('reason')}", level="WARNING")

        if newly_refused:
            # Kept in order, so the cap drops the oldest (finding 80): trimming a
            # set dropped ids in hash order, and a recent one could go.
            self.store["saving_sessions_join_refused"] = _remember_ids(
                self.store.get("saving_sessions_join_refused"), newly_refused)
            self._save_accumulators()
        if (joined_any and not self._flux_armed()
                and not _as_bool(self.pluginPrefs.get("savingSessionExport"), False)):
            # Worth one line: opted in is not the same as being driven, and the two
            # are separate checkboxes on purpose. Without this the owner can be
            # joined to a session nothing will act on and have no way to know.
            log("[SavingSessions] Opted in, but 'drive the battery' is switched off, "
                "so the export will not be driven for it.", level="WARNING")

    # ---- Weekend Happy Hour booking (v5.112.0) ---------------------------

    def _happy_hour_slots_by_day(self, data, now_utc):
        """{local date: [(event, Slot), ...]} for Happy Hour slots still to come.

        Only slots for this account's region, not yet ended, and before the
        scheme's end. The event dict is carried beside its Slot so a booking can
        flip `joined` on the very dict the window cache is built from.
        """
        tz = _london_tz()
        out = {}
        if tz is None or _hh_booking is None:
            return out
        for e in data.get("events") or []:
            if e.get("direction") != SAVING_SESSION_HAPPY_HOUR:
                continue
            start, end = e.get("start_at"), e.get("end_at")
            if not start or not end or end <= now_utc:
                continue
            if not self._saving_session_for_us(e):
                continue
            day = start.astimezone(tz).date()
            if day >= HAPPY_HOUR_SCHEME_END:
                continue
            out.setdefault(day, []).append((e, _hh_booking.Slot(
                event_id=str(e.get("id")), code=str(e.get("code") or ""),
                start=start, end=end, capacity=e.get("capacity"),
                booked=bool(e.get("joined")))))
        return out

    def _happy_hour_weekend_booked(self, data, day, tz):
        """Hours booked on the OTHER day of `day`'s weekend (5.139.1).

        Octopus allow two Happy Hours a weekend, and from 1 November 2026 a
        weekend can carry Saturday slots as well as Sunday ones. Counted from the
        whole events list, ended slots included, so a Saturday already used still
        counts against the Sunday after it. A weekday has no partner: 0.
        """
        if day.weekday() == 5:
            partner = day + timedelta(days=1)
        elif day.weekday() == 6:
            partner = day - timedelta(days=1)
        else:
            return 0
        n = 0
        for e in data.get("events") or []:
            if e.get("direction") != SAVING_SESSION_HAPPY_HOUR or not e.get("joined"):
                continue
            start = e.get("start_at")
            if not start or not self._saving_session_for_us(e):
                continue
            if start.astimezone(tz).date() == partner:
                n += 1
        return n

    def _happy_hour_used_on(self, data, day, now_utc, tz):
        """Booked hours of `day` that have already ended.

        _happy_hour_slots_by_day leaves ended slots out, being no longer a choice,
        but they still count against the two a day and two a weekend.
        """
        n = 0
        for e in data.get("events") or []:
            if e.get("direction") != SAVING_SESSION_HAPPY_HOUR or not e.get("joined"):
                continue
            start, end = e.get("start_at"), e.get("end_at")
            if not start or not end or end > now_utc or not self._saving_session_for_us(e):
                continue
            if start.astimezone(tz).date() == day:
                n += 1
        return n

    def _auto_book_happy_hours(self, data, now_utc):
        """Book Weekend Happy Hour slots, if the owner asked us to. v5.112.0.

        CliveS, 22-Sep-2026, on the plan put to him: two hours on any Sunday the
        battery can really use them, every token spent before the offer ends, and
        the plugin to do the booking. The judgement lives in happy_hour_booking
        (pure, tested); this is the plumbing around it.

        Runs on every Saving Sessions poll — hourly, and every ten minutes once a
        slot is near — so a Sunday held back on Thursday's forecast is looked at
        again as the forecast firms up. Slots have limited places, so a booking
        is made on the first poll that decides it, not saved for later.

        Called BEFORE the window cache is built, and it flips `joined` on the
        event it books, so the planner and the manager see the booking at once.
        Nothing here ever cancels: whether a cancellation refunds the tokens is
        not known.
        """
        if _hh_booking is None or _flux_strategy is None or not self.octopus:
            return
        if not _as_bool(self.pluginPrefs.get("happyHourAutoBook"), False):
            return
        if not _as_bool(self.pluginPrefs.get("happyHourImport"), False):
            if self.store.get("happy_hour_book_warned") != str(_london_today()):
                self.store["happy_hour_book_warned"] = str(_london_today())
                log("[HappyHour] Automatic booking is on, but charging the battery "
                    "during a Happy Hour is off, so a booked hour would bank nothing. "
                    "Nothing is booked until both are ticked.", level="WARNING")
            return

        by_day = self._happy_hour_slots_by_day(data, now_utc)
        if not by_day:
            return
        tz       = _london_tz()
        today    = now_utc.astimezone(tz).date()
        need     = self._happy_hour_tokens_required()
        tokens   = data.get("token_balance")
        per_hour = min(_as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0),
                       HAPPY_HOUR_FAIR_USE_KWH)
        refused  = {str(x) for x in (self.store.get("happy_hour_book_refused") or [])}
        newly_refused = []      # in the order they were refused (finding 80)
        site  = self._flux_site()
        pv    = self._flux_pv_forecast(include_ahead=True)
        house = None
        try:
            house = _flux_strategy.HalfHourProfile(
                self.store.get("consumption_profile", []), tz,
                day_slots=self._day_profiles() or None,
                routine=self._weekly_routine())
        except (ValueError, TypeError):
            house = None
        soc = (self.latest_inverter_data or {}).get("batterySoc")

        # Days on which the owner moved or cancelled a slot: read from the whole
        # reply, so the day stays theirs after the dropped hour has passed.
        dropped = {str(x) for x in (self.store.get("happy_hour_dropped_codes") or [])}
        changed = {e["start_at"].astimezone(tz).date()
                   for e in data.get("events") or []
                   if e.get("start_at") and str(e.get("code") or "") in dropped}
        for day in sorted(by_day):
            pairs = by_day[day]
            if day in changed:
                self.logger.debug(f"[HappyHour] {day}: changed in the Octopus app, "
                                  f"left as it is")
                continue
            start_kwh = None
            if day == today and isinstance(soc, (int, float)):
                # Decided on the day: the overnight charge has already happened,
                # so the real battery is the starting point, not the plan's.
                start_kwh = site.capacity_kwh * float(soc) / 100.0
            try:
                plan = _hh_booking.plan_day(
                    day=day, slots=[s for _e, s in pairs], tokens=tokens,
                    tokens_per_hour=need, now=now_utc, tz=tz, site=site,
                    house=house, pv=pv, per_hour_kwh=per_hour,
                    scheme_end=HAPPY_HOUR_SCHEME_END, refused=refused,
                    start_kwh=start_kwh,
                    weekend_booked=self._happy_hour_weekend_booked(data, day, tz),
                    used_today=self._happy_hour_used_on(data, day, now_utc, tz))
            except Exception as exc:                                # noqa: BLE001
                log(f"[HappyHour] Could not work out a booking for {day:%a %d %b}: "
                    f"{exc}", level="WARNING")
                continue

            self.logger.debug(f"[HappyHour] {day}: {plan.outcome}, "
                              f"book={[s.code for s in plan.book]}, "
                              f"useful={plan.useful_kwh}, tokens={tokens}")
            if plan.outcome == _hh_booking.BOOK:
                done = []
                for slot in plan.book:
                    try:
                        result = self.octopus.book_happy_hour_event(
                            slot.code, event_id=slot.event_id)
                    except Exception as exc:                        # noqa: BLE001
                        log(f"[HappyHour] Booking {slot.code} raised: {exc}",
                            level="WARNING")
                        break
                    if result.get("ok"):
                        done.append(slot)
                        for event, s in pairs:
                            if s is slot:
                                event["joined"] = True
                        codes = [str(x) for x in
                                 (self.store.get("happy_hour_booked_codes") or [])]
                        if slot.code not in codes:
                            self.store["happy_hour_booked_codes"] = (codes + [slot.code])[-200:]
                            self._save_accumulators()
                        log(f"[HappyHour] Booked {slot.code}: "
                            f"{_hh_booking.span_words([slot], tz)} on {day:%A %d %B}"
                            + (" (already booked)" if result.get("already") else ""))
                    elif result.get("permanent"):
                        refused.add(slot.code)
                        newly_refused.append(slot.code)
                        log(f"[HappyHour] Octopus would not book {slot.code}, so another "
                            f"slot will be tried: {result.get('reason')}", level="WARNING")
                    else:
                        log(f"[HappyHour] Booking {slot.code} failed, will retry within "
                            f"the hour: {result.get('reason')}", level="WARNING")
                        break
                if done:
                    booked_plan = _replace(plan, book=tuple(done))
                    title, body = _hh_booking.booked_message(
                        booked_plan, tz, today, HAPPY_HOUR_SCHEME_END)
                    key = f"booked:{day}:{','.join(sorted(s.code for s in done))}"
                    # Kept if it cannot go now (audit of batch D): worth sending
                    # until the last booked hour ends, and on a later day than
                    # it was written it names the day, never "tomorrow".
                    self._send_happy_hour_note(
                        key, title, body, kind="booked", day=day,
                        until=max(s.end for s in
                                  tuple(booked_plan.booked) + tuple(done)).timestamp(),
                        late=_hh_booking.booked_message(
                            booked_plan, tz, None, HAPPY_HOUR_SCHEME_END))
                    if day == today:
                        # The booking message already says it is today; a morning
                        # reminder on top would repeat it.
                        self._mark_happy_hour_note_sent(f"morning:{day}")
                    if isinstance(tokens, int):
                        tokens = max(0, tokens - need * len(done))
                        self.store["happy_hour_tokens"] = tokens
            elif plan.outcome in (_hh_booking.HOLD_BRIGHT, _hh_booking.HOLD_NO_FORECAST):
                title, body = _hh_booking.hold_message(plan, tz, today,
                                                       HAPPY_HOUR_SCHEME_END)
                if plan.booked:
                    # Not adding to a day already booked is not news: the booking
                    # message said what will happen. Once in the log, no push — a
                    # push here read as the booking being undone (24-Sep-2026).
                    if self._mark_happy_hour_note_sent(f"hold:{day}:{plan.outcome}:booked"):
                        log(f"[HappyHour] {title}. {_ascii_plain(body)}")
                else:
                    # A hold note is news only until the day itself begins.
                    self._send_happy_hour_note(
                        f"hold:{day}:{plan.outcome}", title, body, kind="hold", day=day,
                        until=_local_midnight_epoch(day),
                        late=_hh_booking.hold_message(plan, tz, None,
                                                      HAPPY_HOUR_SCHEME_END))
            elif plan.outcome == _hh_booking.NOTHING_BOOKABLE and plan.hours_held > \
                    2 * plan.sundays_after:
                # Tokens that cannot wait for a later Sunday and nowhere to put
                # them: say so once, in the log, where it can be looked at.
                if self._mark_happy_hour_note_sent(f"stuck:{day}"):
                    log(f"[HappyHour] Every slot on {day:%A %d %B} is full or refused, "
                        f"and {plan.hours_held} free hour"
                        f"{'' if plan.hours_held == 1 else 's'} cannot all wait for a "
                        f"later Sunday.", level="WARNING")

        if newly_refused:
            self.store["happy_hour_book_refused"] = _remember_ids(
                self.store.get("happy_hour_book_refused"), newly_refused)
            self._save_accumulators()

    def _apply_local_happy_hour_bookings(self, data):
        """Settle which Happy Hour slots this plugin booked still count as booked.

        The booking mutation answers with the booked event, so a code in
        `happy_hour_booked_codes` outranks a feed that has not caught up.

        5.152.2: not for ever. A slot the owner moves or cancels must go, or the
        battery charges through it at the normal price. A plugin slot Octopus
        does not list is dropped when
          * Octopus listed it before (`happy_hour_confirmed_codes`), the reply
            does carry this account's joined events, and the hour has not begun;
          * or Octopus lists, on the same day, a slot the plugin did not book.
        An hour under way is never taken back. A dropped slot stays dropped
        (`happy_hour_dropped_codes`) until Octopus lists it again.
        """
        events = [e for e in (data or {}).get("events") or []
                  if e.get("direction") == SAVING_SESSION_HAPPY_HOUR]
        for e in (data or {}).get("events") or []:
            # Octopus's own answer, kept before it is overridden. setdefault,
            # because the reply is cached between polls.
            e.setdefault("listed", bool(e.get("joined")))
        codes = {str(x) for x in (self.store.get("happy_hour_booked_codes") or [])}
        if not codes:
            return
        before_c = [str(x) for x in (self.store.get("happy_hour_confirmed_codes") or [])]
        before_d = [str(x) for x in (self.store.get("happy_hour_dropped_codes") or [])]
        confirmed, dropped = list(before_c), list(before_d)
        # A reply with no joined event at all says nothing about any one slot.
        answered = bool(data.get("history")) or any(
            e.get("listed") for e in data.get("events") or [])
        tz  = _london_tz()
        now = datetime.now(timezone.utc)

        def _day(e):
            start = e.get("start_at")
            if not start:
                return None
            return start.astimezone(tz).date() if tz else start.date()

        owners = {_day(e) for e in events
                  if e["listed"] and str(e.get("code") or "") not in codes}
        for e in events:
            code = str(e.get("code") or "")
            if code not in codes:
                continue
            if e["listed"]:
                e["joined"] = True
                if code not in confirmed:
                    confirmed.append(code)
                if code in dropped:
                    dropped.remove(code)
                continue
            start = e.get("start_at")
            if code in dropped:
                drop = True
            elif start and start <= now:
                drop = False
            elif code in confirmed:
                drop = answered
            else:
                drop = _day(e) in owners
            e["joined"] = not drop
            if drop and code not in dropped:
                dropped.append(code)
                log(f"[HappyHour] Octopus no longer lists {code}, so it is not treated "
                    f"as booked and nothing more is booked that day.")
        if confirmed != before_c or dropped != before_d:
            self.store["happy_hour_confirmed_codes"] = confirmed[-200:]
            self.store["happy_hour_dropped_codes"]   = dropped[-200:]
            self._save_accumulators()

    def _save_booked_free_hours(self, data, now_utc):
        """Write the booked Happy Hours to booked_free_hours.json (5.152.1).

        The morning and evening report scripts read it. A "Booked" line in the log
        says only what was asked for at the time, not a slot moved since.
        """
        cutoff = now_utc - timedelta(days=1)      # today's finished hours stay in
        slots = [{"code": str(e.get("code") or ""),
                  "start": e["start_at"].isoformat(), "end": e["end_at"].isoformat()}
                 for e in (data or {}).get("events") or []
                 if e.get("direction") == SAVING_SESSION_HAPPY_HOUR and e.get("joined")
                 and e.get("start_at") and e.get("end_at") and e["end_at"] > cutoff]
        # When the data was fetched, not when this ran: a failed fetch hands back
        # the last good reply, and the reader must be able to see its age.
        fetched = (data or {}).get("fetched_at")
        checked = (datetime.fromtimestamp(fetched, timezone.utc)
                   if isinstance(fetched, (int, float)) else now_utc)
        _atomic_write_json(os.path.join(self.data_dir, "booked_free_hours.json"),
                           {"version": 1, "checkedAt": checked.isoformat(),
                            "slots": slots})

    def _mark_happy_hour_note_sent(self, key):
        """Record a note key. True if it was new. Keys are structured (kind, day,
        codes), never the message text, which carries figures that change hourly."""
        sent = [str(x) for x in (self.store.get("happy_hour_notes_sent") or [])]
        if key in sent:
            return False
        self.store["happy_hour_notes_sent"] = (sent + [key])[-200:]
        self._save_accumulators()
        return True

    def _send_happy_hour_note(self, key, title, body, kind="", day=None,
                              until=None, late=None):
        """One Pushover per key, ever. The log carries the same words.

        Review 06-12-2026 (finding 77): the key is still marked first, which is
        what stops a restart sending the note twice, but a push that does not
        go (quiet hours, Pushover switched off) is now kept and tried again.
        It was lost for good: most of these notes are written once only.

        Audit of batch D: a kept note was resent word for word, so "booked for
        tomorrow" could arrive on the day itself. `kind` and `day` say what the
        note is and which day it is about, `until` is the moment after which it
        is not worth sending, and `late` is (title, body) with the day named,
        for a note that goes on a later day than it was written. A booking or a
        new hold note also takes any older hold note for that day out of the
        list: what it said is no longer the plan.
        """
        if not self._mark_happy_hour_note_sent(key):
            return
        body = _ascii_plain(body)
        log(f"[HappyHour] {title}. {body}")
        full_key = f"happyhour:{key}"
        day_text = "" if day is None else str(day)
        if kind in ("booked", "hold") and day_text:
            _drop_kept_pushes(
                self, lambda item: (item.get("kind") == "hold"
                                    and item.get("day") == day_text
                                    and item["key"] != full_key),
                "the plan for that day has changed since it was written")
        keep = {"kind": kind, "day": day_text, "until": until}
        if late:
            keep["late_title"] = _ascii_plain(late[0])
            keep["late_body"]  = _ascii_plain(late[1])
        _push_or_keep(self, full_key, _ascii_plain(title), body, priority="0", **keep)

    def _retry_unsent_pushes(self, now=None):
        """Try again every Pushover that did not go the first time (finding 77).

        Run from the tick every half hour while the list holds anything. A
        normal-priority message is left alone in quiet hours, with no log line:
        it goes on the first pass after they end. A message a day old is
        dropped, once, with a WARNING that carries its words.

        Audit of batch D. A message whose moment has passed (a reminder for
        free hours that are over, a hold note for a day that has begun) is
        dropped with one INFO line and never sent as though it were current. A
        message that goes on a later day than it was written goes in its late
        wording and says when it was written. With no Pushover user key the
        whole list is let go: nothing in it can ever be sent. And the pass
        stops at the first message that fails outside quiet hours, because the
        cause (the Pushover plugin switched off) is the same for the rest: it
        was one ERROR for each of up to twenty messages every half hour.
        """
        queue = _unsent_pushes.clean(self.store.get("unsent_pushes"))
        if not queue:
            if self.store.get("unsent_pushes"):
                self.store["unsent_pushes"] = []
            return
        now = time.time() if now is None else now
        if _no_pushover_key(self):
            self.store["unsent_pushes"] = []
            log(f"[Pushover] No Pushover user key is set, so "
                f"{_counted(len(queue), 'kept message')} cannot be sent and "
                f"{'has' if len(queue) == 1 else 'have'} been let go. "
                f"{'Its' if len(queue) == 1 else 'Their'} words are in this log "
                f"from when {'it was' if len(queue) == 1 else 'they were'} written.")
            self._save_accumulators()
            return
        live, expired = _unsent_pushes.split(queue, now)
        for item in expired:
            log(f"[Pushover] \"{item['title']}\" could not be sent in a day of "
                f"trying and has been dropped. It said: "
                f"{' '.join(item['body'].split())}", level="WARNING")
        quiet = self._is_in_quiet_hours()
        tz    = _london_tz()
        still = []
        for index, item in enumerate(live):
            if _unsent_pushes.stale(item, now):
                log(f"[Pushover] The kept message \"{item['title']}\" is not sent "
                    f"late: {_STALE_PUSH_WORDS.get(item.get('kind'), _STALE_PUSH_DEFAULT)}.")
                continue
            if quiet and not _unsent_pushes.is_high_priority(item):
                still.append(item)
                continue
            title, body = _unsent_pushes.words_for(item, now, tz, _clock_words)
            if not self._send_pushover(title, body, priority=item["priority"]):
                # The rest would fail for the same reason: leave them untried.
                still.extend(live[index:])
                log(f"[Pushover] A kept message still cannot be sent, so "
                    f"{_counted(len(still), 'message')} "
                    f"{'waits' if len(still) == 1 else 'wait'} for the next try in "
                    f"half an hour.")
                break
        if still != queue:
            self.store["unsent_pushes"] = still
            self._save_accumulators()

    def _happy_hour_morning_note(self, data, now_utc):
        """The morning reminder on a day with booked free hours. v5.112.0.

        From 8am, once per day, and only while the battery will actually charge in
        the hour — the message says it will. Sent whoever booked the slots.
        """
        if _hh_booking is None:
            return
        if not _as_bool(self.pluginPrefs.get("happyHourImport"), False):
            return
        tz = _london_tz()
        if tz is None:
            return
        local = now_utc.astimezone(tz)
        if local.hour < 8:
            return
        today = local.date()
        slots = [s for _e, s in self._happy_hour_slots_by_day(data, now_utc).get(today, [])
                 if s.booked and s.start > now_utc]
        if not slots:
            return
        if f"morning:{today}" in (self.store.get("happy_hour_notes_sent") or []):
            return
        title, body = _hh_booking.reminder_message(slots, tz)
        # A reminder is worth sending only until the last of the hours ends.
        self._send_happy_hour_note(f"morning:{today}", title, body, kind="reminder",
                                   day=today,
                                   until=max(s.end for s in slots).timestamp())

    def _happy_hour_credit_rate_p(self, slots):
        """The import price published for the day's free hours, for the result
        note: the same price the credit ledger records as rate_p (5.145.1).

        None when any hour has no price, or the hours were priced differently,
        and the note then leaves the money out rather than guess. Until 5.145.1
        the note used the cheapest band of the day instead, so the 3pm message
        and the ledger valued one free hour two ways.
        """
        rates = set()
        for slot in slots or []:
            try:
                p = self._import_rate_at(slot.start)
            except Exception:                                       # noqa: BLE001
                p = None
            if p is None:
                return None
            rates.add(round(float(p), 2))
        return rates.pop() if len(rates) == 1 else None

    def _happy_hour_result_note(self, banked_kwh, now_utc=None, battery_kwh=None):
        """Say what the day's free hours banked, once the last of them has ended.

        The free-kWh figure accumulates across the day's windows (two booked hours
        need not be next to each other), and the note waits until no booked hour
        is left today, so a day's free power gets one message, not one per slot.

        5.136.0: battery_kwh, what the battery stored, accumulates the same way.
        One window without it makes the day's figure unknown, so the note then
        says nothing about the battery rather than under-count it.
        """
        if _hh_booking is None:
            return
        tz = _london_tz()
        if tz is None:
            return
        now   = now_utc or datetime.now(timezone.utc)
        today = str(now.astimezone(tz).date())
        used  = self.store.get("happy_hour_used") or {}
        if used.get("day") != today:
            used = {"day": today, "spans": [], "kwh": 0.0}
        if banked_kwh is not None:
            used["kwh"] = round(float(used.get("kwh") or 0.0) + float(banked_kwh), 2)
            if battery_kwh is None or used.get("battery_unknown"):
                used["battery_unknown"] = True
                used.pop("battery_kwh", None)
            else:
                used["battery_kwh"] = round(float(used.get("battery_kwh") or 0.0)
                                            + float(battery_kwh), 2)
        self.store["happy_hour_used"] = used
        for w in self.store.get("saving_sessions_windows") or []:
            if w.get("direction") != SAVING_SESSION_HAPPY_HOUR:
                continue
            try:
                start = datetime.fromisoformat(str(w["start"]))
            except (KeyError, TypeError, ValueError):
                continue
            if start > now and str(start.astimezone(tz).date()) == today:
                return          # another booked hour today; say it all afterwards
        slots = []
        for a, b in used.get("spans") or []:
            try:
                slots.append(_hh_booking.Slot(event_id="", code="",
                                              start=datetime.fromisoformat(a),
                                              end=datetime.fromisoformat(b)))
            except (TypeError, ValueError):
                continue
        title, body = _hh_booking.result_message(
            used.get("kwh") if banked_kwh is not None else None,
            slots, tz, self._happy_hour_credit_rate_p(slots),
            battery_kwh=used.get("battery_kwh") if banked_kwh is not None else None)
        self._send_happy_hour_note(f"result:{today}", title, body, kind="result",
                                   day=today)

    def _saving_session_for_us(self, event):
        """False only when we KNOW this session is not open to this account's region.

        CliveS, 17-Sep-2026: "if it does not concern us then we don't need to be
        told." Octopus run sessions for a subset of regions and the feed carries all
        of them; on 17-Sep a 6pm session for regions 8-12 produced a "NOT OPTED IN,
        join it" push, a warning, and an amber Dashboards chip for something this
        account could not join. Known when the event lists its regions and ours is
        not among them, or when Octopus has already refused a join on region grounds.
        Unknown (no region list, region not configured) counts as ours, so a feed
        change can never silence a real session.
        """
        code = str(event.get("code") or "")
        if code and code in {str(x) for x in (self.store.get("saving_sessions_not_our_region") or [])}:
            return False
        regions = event.get("target_regions")
        ours = getattr(self.octopus, "saving_session_region_id", None) if self.octopus else None
        if not regions or ours is None:
            return True
        return ours in regions

    # ── Free-hour credits (v5.116.0) ─────────────────────────────────────────
    # CliveS, 26-Sep-2026: check the Octopus account every day that the money for
    # electricity used in a booked free hour has been paid back, and keep showing
    # it until it has. The judgement lives in free_hour_credits.py; this is only
    # the wiring — the file, the Octopus calls and the Pushover.

    def _free_hour_ledger_path(self):
        return os.path.join(self.data_dir, "free_hour_credits.json")

    def _load_free_hour_ledger(self):
        path = self._free_hour_ledger_path()
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("claims"), dict):
                if _fh_credits.upgrade(data):
                    log("[FreeHour] Brought the free-hour record up to date")
                    self._save_free_hour_ledger(data)
                data.setdefault("assigned_credit_keys", [])
                data.setdefault("settled_hours", {})
                return data
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            log(f"[FreeHour] could not read {path}: {exc} - starting a new record",
                level="WARNING")
        return _fh_credits.new_ledger()

    def _save_free_hour_ledger(self, ledger):
        try:
            _atomic_write_json(self._free_hour_ledger_path(), ledger)
        except OSError as exc:
            log(f"[FreeHour] could not save the free-hour record: {exc}", level="WARNING")

    def _write_free_credits_to_history(self):
        """Put each day's free-hour credit on its daily_history row, so that every
        net and saving counts it and it outlives the claim. For show only."""
        if _fh_credits is None:
            return 0
        with self._free_hour_lock:
            totals, touched = _fh_credits.credit_pence_by_day(self._load_free_hour_ledger())
        if not touched:
            return 0

        def _apply(records):
            changed = 0
            for rec in records:
                if not isinstance(rec, dict) or rec.get("date") not in touched:
                    continue
                pence = totals.get(rec["date"])
                want = round(pence / 100.0, 2) if pence else None
                if rec.get("free_credit_gbp") == want:
                    continue
                if want is None:
                    rec.pop("free_credit_gbp", None)
                else:
                    rec["free_credit_gbp"] = want
                changed += 1
            return changed

        try:
            return _update_daily_history(os.path.join(self.data_dir, "daily_history.json"),
                                         _apply, write=_atomic_write_json) or 0
        except Exception as exc:                        # noqa: BLE001
            log(f"[FreeHour] could not put the credits on the daily record: {exc}",
                level="WARNING")
            return 0

    # ── What Octopus billed ──────────────────────────────────────────────────
    # bills.py reads the statements; this is only the wiring: the file, the daily
    # call on a thread of its own, and one line in the log when it cannot be read.
    # Nothing here is read by anything that decides, and nothing waits for it.

    def _bills_path(self):
        return os.path.join(self.data_dir, BILLS_FILE)

    def _bills_book(self):
        """Every bill seen so far. Read from the file once, then from memory. None while
        the file is there and cannot be opened: then nothing may be written over it."""
        if self._bills_kept is not None:
            return self._bills_kept
        with self._bills_lock:
            if self._bills_kept is None:
                self._bills_kept = self._load_bills()
            return self._bills_kept

    def _load_bills(self):
        """The file's record, a new one if there is none, or None if it is to be tried again.

        Only a file that was read and is no record is put aside. A fault in opening it (too
        many files open, a disk that is slow to wake) says nothing about what it holds, and
        it may hold bills older than Octopus still lists.
        """
        path = self._bills_path()
        try:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    book = _bills.open_book(json.load(fh))
            except FileNotFoundError:
                book = _bills.new_book()
            except ValueError as exc:
                aside, number = f"{path}.unreadable", 1
                while os.path.lexists(aside):           # an earlier one is not written over
                    number += 1
                    aside = f"{path}.unreadable-{number}"
                os.rename(path, aside)
                log(f"[Bills] The record of Octopus's bills could not be read "
                    f"({type(exc).__name__}), so a new one is started. The old one is kept "
                    f"as {os.path.basename(aside)}.", level="WARNING")
                book = _bills.new_book()
        except OSError as exc:
            if not self._bills_warned:
                self._bills_warned = True
                log(f"[Bills] The record of Octopus's bills could not be opened "
                    f"({type(exc).__name__}). It is left as it is and tried again, and no "
                    f"bills are shown until then.", level="WARNING")
            return None
        self._bills_warned = False
        return book

    def _start_bills_read(self):
        """Ask on a worker. False while the last one is still running."""
        worker = getattr(self, "_bills_worker", None)
        if worker is not None and worker.is_alive():
            return False
        worker = threading.Thread(target=self._read_bills, name="SigenBills", daemon=True)
        self._bills_worker = worker
        worker.start()
        return True

    def _read_bills(self):
        """The worker: whatever goes wrong in it stops here."""
        try:
            self._read_bills_if_due()
        except Exception as exc:                        # noqa: BLE001
            log(f"[Bills] The check of Octopus's bills stopped on a fault "
                f"({type(exc).__name__}). Nothing else uses it, and it runs again in "
                f"six hours.", level="WARNING")

    def _read_bills_if_due(self):
        """Ask Octopus once a day, keep what it says, and save it. A failure leaves the
        last copy, and is said once for as long as it lasts, restarts included."""
        client = self.octopus
        if _bills is None or not client or not (client.api_key and client.account_id):
            return
        book, now = self._bills_book(), int(time.time())
        if book is None or _bills.read_lately(book, now):
            return
        fresh = None
        try:
            statements = client.get_statements()
            if statements is _OCTOPUS_NOT_ASKED:
                return
            if statements is not None:
                fresh = _bills.add_reading(book, statements, now)
        except Exception as exc:                        # noqa: BLE001
            self.logger.debug(f"[Bills] a reply that could not be read: {type(exc).__name__}")
        if fresh is None:
            fresh = _bills.note_failure(book, now)
            if not book["failing_since"]:
                log("[Bills] Octopus's bills could not be read"
                    + (", so the last copy stays on show" if book["statements"] else "")
                    + ". I will ask again every six hours.")
        self._bills_kept = fresh
        try:
            _write_private_text(self._bills_path(), json.dumps(fresh, separators=(",", ":")))
        except OSError as exc:
            log(f"[Bills] The record of Octopus's bills could not be saved "
                f"({type(exc).__name__}). It is held in memory until the plugin next "
                f"restarts, and then Octopus is asked again.", level="WARNING")

    def _import_rate_at(self, when_utc):
        """The import unit price in force at a moment, pence inc VAT, or None.

        Flux: the published band, which the store holds for today and tomorrow only.
        Older than that: what Octopus published for that moment. The rate in force
        now answers only for an hour that has just ended: on 29-10-2026 it priced
        4 October's day-rate hours at the 35.8p peak of the evening they were recorded.
        """
        if FLUX_AVAILABLE:
            try:
                p = self._flux_import_band_p(when_utc)
                if p is not None:
                    return p
            except Exception as exc:                    # noqa: BLE001
                self.logger.debug(f"[FreeHour] Flux band lookup failed: {exc!r}")
        if self.octopus:
            try:
                p = self.octopus.get_import_rate_at(when_utc)
                if p is not None:
                    return p
            except Exception as exc:                    # noqa: BLE001
                self.logger.debug(f"[FreeHour] published rate lookup failed: {exc!r}")
        if datetime.now(timezone.utc) - when_utc > timedelta(hours=FREE_HOUR_NOW_RATE_HOURS):
            return None
        try:
            return self._build_tariff_data().today_rate_p
        except Exception:                               # noqa: BLE001
            return None

    def _recent_session_history(self, history):
        cutoff = datetime.now(timezone.utc) - timedelta(days=SESSION_HISTORY_DAYS)
        out = []
        for row in history:
            try:
                start = datetime.fromisoformat(str(row.get("start")).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                continue
            if start >= cutoff:
                out.append(row)
        return out

    def _record_free_hour_claims(self, events):
        """Start a claim for each booked free hour that has ended."""
        if _fh_credits is None:
            return
        now = datetime.now(timezone.utc)
        ended = [e for e in events
                 if e.get("joined") and e.get("direction") == "WEEKEND_HAPPY_HOUR"
                 and e.get("end_at") is not None and e["end_at"] <= now]
        if not ended:
            return
        with self._free_hour_lock:
            known = self._load_free_hour_ledger()
        # Filtered first: an old hour's price is a network call, on every poll otherwise.
        hours = [{"id": e.get("id"), "start": e.get("start_at"), "end": e.get("end_at"),
                  "rate_p": self._import_rate_at(e.get("start_at"))} for e in ended
                 if _fh_credits.hour_wanted(known, e.get("id"), e["end_at"], now)]
        if not hours:
            return
        with self._free_hour_lock:
            ledger = self._load_free_hour_ledger()
            before = json.dumps(ledger, sort_keys=True)
            _fh_credits.record_hours(ledger, hours, now,
                                     lambda dt: _to_london(dt).strftime("%Y-%m-%d"))
            if json.dumps(ledger, sort_keys=True) != before:
                self._save_free_hour_ledger(ledger)
                self.store["last_free_hour_check"] = 0.0     # show it on the next tick

    def _note_free_hour_kwh(self, kwh):
        """The inverter's reading of what a Happy Hour import took, for the claim
        until Octopus's own meter reading settles."""
        if _fh_credits is None or kwh is None:
            return
        with self._free_hour_lock:
            ledger = self._load_free_hour_ledger()
            _fh_credits.add_inverter_kwh(ledger, _local_today_str(), kwh)
            self._save_free_hour_ledger(ledger)
        self.store["last_free_hour_check"] = 0.0

    def _check_free_hour_credits(self):
        """Read the meter and the account, match credits, and say so once."""
        if _fh_credits is None or not self.octopus:
            return
        now = datetime.now(timezone.utc)
        with self._free_hour_lock:
            ledger = self._load_free_hour_ledger()
        if not ledger.get("claims"):
            self.store["free_hour_credits"] = []
            self._write_free_credits_to_history()
            return
        # Network I/O outside the file lock: meter readings first, then credits.
        readings = {}
        for hid, start, end in _fh_credits.hours_needing_meter(ledger, now):
            try:
                kwh = self.octopus.get_import_kwh_between(start, end)
            except Exception as exc:                    # noqa: BLE001
                self.logger.debug(f"[FreeHour] meter read failed: {exc!r}")
                kwh = None
            if kwh is not None:
                readings[hid] = kwh
        credits = None
        needs_credits = any(
            _fh_credits.status(c, now)["state"] in (_fh_credits.STATE_AWAITING,
                                                    _fh_credits.STATE_LATE,
                                                    _fh_credits.STATE_SHORT,
                                                    _fh_credits.STATE_MEASURING)
            for c in ledger["claims"].values())
        if needs_credits:
            try:
                credits = self.octopus.get_account_credits()
            except Exception as exc:                    # noqa: BLE001
                self.logger.debug(f"[FreeHour] account credits failed: {exc!r}")
        with self._free_hour_lock:
            ledger = self._load_free_hour_ledger()      # re-read: the import may have written
            for hid, kwh in readings.items():
                _fh_credits.set_meter_kwh(ledger, hid, kwh)
            if credits is not None:
                left = []
                for c in _fh_credits.assign_credits(ledger, credits, now=now, left=left):
                    log(f"[FreeHour] Octopus credit of {_fh_credits.money(c['amount_p'])} "
                        f"on {c['posted']} ('{c.get('title')}') matched to a free hour")
                # Said once: the ledger remembers which credits it has left, and
                # it is saved a few lines down whatever else happens.
                for c in left:
                    log(f"[FreeHour] Octopus credit of {_fh_credits.money(c['amount_p'])} "
                        f"on {_fh_credits.day_words(str(c.get('posted')))} "
                        f"('{c.get('title')}') is named as a Saving Session and its sum "
                        f"fits no free hour and no free day that is owed. It has waited "
                        f"more than {_fh_credits.SESSION_CREDIT_WAIT_DAYS} days, so it is "
                        f"left out of the free-hour record for good and will not be tried "
                        f"again. It is still listed with the other credits.")
                self.store["account_credits"] = credits
            # Held, not dropped, in quiet hours: notifications() marks what it
            # returns as sent, so it is only asked once a message can go out.
            messages = ([] if self._is_in_quiet_hours()
                        else _fh_credits.notifications(ledger, now))
            display = _fh_credits.for_display(ledger, now,
                                              self.store.get("account_credits") or [])
            _fh_credits.prune(ledger, now)
            self._save_free_hour_ledger(ledger)
        self.store["free_hour_credits"] = display
        self._write_free_credits_to_history()
        for note in messages:
            title, body = note["title"], note["body"]
            log(f"[FreeHour] {title}. {body}")
            # The ledger has already marked these as told, so one that does not
            # go is kept and tried again (review 06-12-2026, finding 77).
            # KEYED ON THE CLAIM'S DAY AND THE KIND OF NEWS, never the wording
            # (audit of batch D). The key was the title, and titles repeat: two
            # credits for different days in one check replaced each other in
            # the list while the ledger had marked both as told.
            key = f"freehour:{note['day']}:{note['kind']}"
            # Newer news about the same day's credit makes a kept note untrue:
            # "still waiting" once it is paid, "paid short" once the rest came.
            _drop_kept_pushes(
                self, lambda item, _day=note["day"], _key=key: (
                    item["key"].startswith("freehour:")
                    and item.get("day") == _day and item["key"] != _key),
                "newer news about that day's credit has been written since")
            _push_or_keep(self, key, title, body, priority="0",
                          kind=f"credit_{note['kind']}", day=note["day"])

    def _check_saving_sessions(self):
        """Notify on newly-announced Octopus Saving Sessions events.

        Phase 1 — visibility only, no dispatch change. Octopus pays extra export
        during a session at the Saving Sessions incentive rate ON TOP OF the normal
        Outgoing export rate (confirmed against the account 03-Sep-2026: a session
        with 7.99 kWh exported earned both the normal ~96p export payment AND a
        120-point/15p Octopoints bonus for the 7.27 kWh above baseline). This just
        surfaces the announcement so CliveS can glance at the battery — it does not
        try to hold back or time discharge, which would need to arbitrate against
        the Axle VPP and bank-first export hold (deliberately deferred, see
        SigenEnergyManager CLAUDE.md).

        Cheap by design: hourly poll, one Pushover per event ever (deduped via
        saving_sessions_notified, persisted so a restart can't re-send), silent
        when nothing new. A failed poll is silent too — get_saving_sessions()
        serves the last good value or None, and this simply tries again next hour.
        """
        if not self.octopus:
            return
        try:
            data = self.octopus.get_saving_sessions()
        except Exception as exc:
            log(f"[SavingSessions] get_saving_sessions() raised: {exc}", level="WARNING")
            return
        if not data:
            return   # fetch failed (get_saving_sessions has already warned) or no account
        # Carry the balance forward on every successful fetch. Written before the
        # has_joined early-return below, because the token count is just as true for an
        # account that has not joined the campaign.
        self.store["happy_hour_tokens"] = data.get("token_balance")
        # v5.116.0: every joined event with Octopus's own result, and the OctoPoints
        # balance, for the Energy page. Display only — nothing drives off them.
        self.store["saving_sessions_history"] = self._recent_session_history(
            data.get("history") or [])
        self.store["octopoints_balance"] = data.get("points_balance")
        self._record_free_hour_claims(data.get("events") or [])
        if not data.get("has_joined"):
            # A REAL answer now, not the "couldn't tell" case — that returns None above and
            # warns from the API layer. Say it once per plugin start: an account that has
            # not joined the campaign earns nothing from a session, and silence about that
            # is indistinguishable from the feature being broken (which it was, in v5.80.0).
            if not self.store.get("saving_sessions_unjoined_logged"):
                self.store["saving_sessions_unjoined_logged"] = True
                log("[SavingSessions] This Octopus account has not joined the Saving "
                    "Sessions campaign, so no session alerts will fire. Join it in the "
                    "Octopus app under Octoplus if you want them.")
            return

        now_utc  = datetime.now(timezone.utc)
        # Opt in BEFORE the alert loop below, and before the window cache is built
        # at the end of this method. Both orderings matter:
        #   * the Pushover would otherwise tell the owner to "join it in the Octopus
        #     app" for a session this method has just joined them to, which is advice
        #     that is not merely useless but wrong;
        #   * the manager's window cache admits joined events only, so building it
        #     first would leave a session we just joined un-armed until the NEXT poll
        #     — up to an hour, and the session may not last that long.
        self._auto_join_saving_sessions(data, now_utc)
        # Book Weekend Happy Hours (v5.112.0) for the same reason and in the same
        # place: a booking flips `joined` on the event, and the window cache
        # below admits booked slots only. Isolated so a fault in the booking
        # check can never cost the poll its alerts or its window cache.
        #
        # First (5.112.1): a slot this plugin booked IS booked, whatever the
        # feed says this poll. Octopus's own list may lag the booking, and read
        # as unbooked it would both drop the slot from the window cache — no free
        # import — and invite a second booking of the same Sunday. Inside the
        # guard, so that if it ever fails the booking step is skipped with it,
        # which is the safe way round.
        try:
            self._apply_local_happy_hour_bookings(data)
            self._auto_book_happy_hours(data, now_utc)
            self._happy_hour_morning_note(data, now_utc)
        except Exception:                                           # noqa: BLE001
            self.logger.exception("[HappyHour] The booking check raised - skipped "
                                  "this poll")
        try:
            self._save_booked_free_hours(data, now_utc)
        except Exception as exc:                                    # noqa: BLE001
            log(f"[HappyHour] Could not save the booked hours: {exc}", level="WARNING")
        # Normalised to str on BOTH sides. GraphQL's ID type is specified to
        # serialise as a STRING, and this payload happens to return an int — so
        # comparing the raw value against a persisted set is one API tweak away
        # from a dedupe that never matches and re-announces every hour. Also
        # migrates a set persisted as ints by an earlier version.
        notified = {str(x) for x in (self.store.get("saving_sessions_notified") or [])}
        new_ids  = []

        for event in data.get("events") or []:
            event_id = str(event.get("id")) if event.get("id") is not None else None
            start_at = event.get("start_at")
            if not event_id or start_at is None or event_id in notified:
                continue
            if not self._saving_session_for_us(event):
                continue                      # another region's session: not our news
            if start_at <= now_utc:
                # Already started or in the past — either we've seen it before (and
                # it's in `notified`) or the plugin only just started watching after
                # it began. Either way a push now would be pointless or late.
                continue

            tz          = _london_tz()
            start_local = start_at.astimezone(tz) if tz else start_at
            end_at      = event.get("end_at")
            end_local   = (end_at.astimezone(tz) if (end_at and tz) else end_at)
            points      = event.get("reward_per_kwh_points", 0)
            duration_h  = ((end_at - start_at).total_seconds() / 3600.0) if end_at else None

            when = start_local.strftime("%a %d %b, %H:%M")
            if end_local:
                when += f"-{end_local.strftime('%H:%M')}"
            # Being JOINED is the difference between earning and not earning.
            # MEASURED 03-Sep-2026: campaign membership does NOT enrol you in each
            # event — this account read hasJoinedCampaign=True while every one of
            # the 17 sessions since 16-Aug was un-joined, so they were missed
            # silently. An alert that omits this reads as "you're covered", which
            # is the opposite of the truth, so it leads the message when it matters.
            joined = bool(event.get("joined"))
            direction = event.get("direction") or "UNKNOWN"
            turn_down = direction == SAVING_SESSION_TURN_DOWN
            happy_hour = direction == SAVING_SESSION_HAPPY_HOUR

            if happy_hour and _as_bool(self.pluginPrefs.get("happyHourAutoBook"), False):
                # v5.112.0: the plugin books these itself and sends ONE message
                # per Sunday saying what it booked or why it held back. Four
                # per-slot pushes on top of that would be the noise v5.85.0
                # already had to cut back once.
                new_ids.append(event_id)
                continue
            if happy_hour:
                # A Happy Hour is BOOKED, not opted into, and booking costs tokens.
                # Telling someone to "opt in to earn" on a slot they cannot book is
                # noise — it happened on 03-Sep-2026, four pushes for four slots
                # against a balance that could not pay for one. So the message says
                # what the reader can actually DO, and nothing else.
                body = _ascii_plain(self._happy_hour_alert_body(when, duration_h, event))
                title = ("Octopus Happy Hour booked" if joined
                         else "Octopus Happy Hour available")
            else:
                # v5.106.1 — THE POINTS ARE NOT THE POINT. CliveS, 15-Sep-2026:
                # "The reason i export at an Octopus Saving Session is it gives me
                # a 1 hour free token, 2 needed, for an hour of free electricity on
                # a Saturday or Sunday, the export amount I earn is not the reason
                # for the export, it is secondary."
                #
                # Octopus agree: "if you manage to use less electricity than you'd
                # normally use in two Power Down sessions, you'll earn one Weekend
                # Happy Hour" (octopus.energy help article, read 15-Sep-2026). So a
                # session is worth HALF A FREE HOUR, and the money is change. v5.106.0
                # led on the pence and closed by comparing it unfavourably with an
                # Axle event, which is true about the cash and reads as "not worth
                # bothering with" about the thing that actually matters.
                #
                # It also means SUCCEEDING matters more than exporting a lot: a
                # session that misses the baseline earns no token at all, however
                # many units went out.
                # v5.109.4 — PLAIN ENGLISH, AND ONLY ASK FOR WHAT HE CAN DO. CliveS,
                # 17-Sep-2026: the 12:50 push said "NOT OPTED IN — join it in the
                # Octopus app" about a session Octopus had just refused to let this
                # account join. The standing notification rules also want sentences,
                # people's times ("6pm"), no em-dashes and ASCII only.
                bonus_p  = _points_to_pence(points)
                need     = self._happy_hour_tokens_required()
                tokens   = self.store.get("happy_hour_tokens")
                auto_on  = _as_bool(self.pluginPrefs.get("savingSessionAutoJoin"), False)
                code     = str(event.get("code") or "")
                refused  = code and code in {str(x) for x in
                                             (self.store.get("saving_sessions_join_refused") or [])}
                skip_why = ""
                if turn_down and not joined and auto_on:
                    _sd = (start_local.date() if hasattr(start_local, "date") else start_local)
                    _ok, _why = self._session_join_verdict(event, _sd)
                    skip_why = "" if _ok else _why
                if not joined and refused:
                    # Cannot be joined at all, so it does not concern us: no push.
                    log(f"[SavingSessions] {code or event_id} ({when}) cannot be joined "
                        f"by this account, so it is not announced.")
                    new_ids.append(event_id)
                    continue
                if not joined and event.get("capacity") == "FULL":
                    # Full just now (finding 79). Not announced, and NOT marked as
                    # announced either: if places come free and the plugin joins
                    # it, that is news and it is told then. Said once in the log.
                    _log_session_once(
                        self, "full", event_id,
                        f"[SavingSessions] {code or event_id} ({when}) is full, so "
                        f"it is not announced unless places come free.")
                    continue
                day   = _session_day_words(start_local, now_utc)
                span  = _session_span_words(start_local, end_local)
                parts = [f"Octopus have announced a Saving Session {day} {span}."]
                if not turn_down:
                    if direction == "TURN_UP":
                        parts.append("It is a Power Up session, which wants you to use "
                                     "more rather than less, so the battery is not run "
                                     "for it.")
                    else:
                        parts.append("Octopus did not say which way this session runs, "
                                     "so the battery is not run for it.")
                    title = f"Saving Session {day}: not one for the battery"
                elif joined:
                    if self._flux_armed():
                        # 5.126.0: on Flux a session never has its own export.
                        if self._session_inside_flux_peak(start_at, end_at):
                            parts.append("You are in it. It falls in the 4pm to 7pm "
                                         "peak, when the battery is selling anyway, so "
                                         "nothing extra is needed.")
                        else:
                            parts.append("You are in it. It falls outside the 4pm to "
                                         "7pm peak, so the battery just runs the house "
                                         "through it and does not export: selling then "
                                         "earns less than the energy is worth later.")
                    elif _as_bool(self.pluginPrefs.get("savingSessionExport"), False):
                        parts.append("You are in it, and the battery will export for it.")
                    else:
                        parts.append("You are in it, but exporting for sessions is "
                                     "switched off in the plugin, so the battery will not "
                                     "be run for it.")
                    title = f"Saving Session {day}: you are in"
                elif skip_why:
                    parts.append(f"The plugin has not joined it, because {skip_why}.")
                    title = f"Saving Session {day}: not worth joining"
                elif auto_on:
                    parts.append("The plugin could not join it just now and will try "
                                 "again within the hour.")
                    title = f"Saving Session {day}: joining shortly"
                else:
                    parts.append("You are not in it yet. Join it in the Octopus app, or it "
                                 "earns nothing and the battery will not be run for it.")
                    title = f"Saving Session {day}: join it in the Octopus app"
                if turn_down and not skip_why:
                    parts.append("Beating your usual use in two of these earns a free hour "
                                 "of electricity at the weekend, so winning it matters more "
                                 "than how much goes out.")
                    # Only say where he stands if the API actually told us.
                    # One win is one token and an hour costs `need` (two here).
                    # Checked against the messages of 15-Sep to 9-Nov-2026: the
                    # balance rose by one after each session and fell by two for
                    # each hour booked, with the token arriving a day or two late.
                    if tokens is not None and need > 0:
                        plural = "" if tokens == 1 else "s"
                        held   = f"{_count_words(tokens)} token{plural}"
                        if tokens + 1 >= need:
                            parts.append(f"Octopus report {held}, so "
                                         "winning this one should unlock a free hour.")
                        else:
                            parts.append(f"Octopus report {held} and an "
                                         f"hour costs {_count_words(need)}, so this "
                                         "one is a step towards the next.")
                    parts.append(f"The Octopoints are change on top, about {bonus_p:.0f}p "
                                 "a unit added to what the export itself earns.")
                body = _ascii_plain(" ".join(parts))
            # MARKED ONLY WHEN IT WENT (review 06-12-2026, finding 76). The id
            # was added whatever _send_pushover did, and it returned nothing, so
            # an announcement dropped in quiet hours or by a Pushover plugin that
            # was off was never sent. It is built again on the next poll until
            # it goes; the log line below is written once for each session.
            sent = self._send_pushover(title, body, priority="0")
            _log_session_once(
                self, "new", event_id,
                f"[SavingSessions] New event {event.get('code') or event_id}: {when}, "
                f"{direction}, {points} pts/kWh (~{_points_to_pence(points):.1f}p/kWh), "
                f"opted in: {'YES' if joined else 'NO'}"
                + ("" if turn_down else " - battery NOT driven (not a turn-down)"),
                level="WARNING" if title.endswith("join it in the Octopus app") else "INFO")
            if sent:
                new_ids.append(event_id)

        # Cache the JOINED upcoming/live windows for the manager cycle. The manager
        # runs every 60s and must never do network I/O (one slow call there stalls
        # every action callback behind it), so the hourly poll leaves it a small
        # plain-data list and _saving_session_window() reads only that.
        upcoming = sorted(e["start_at"] for e in (data.get("events") or [])
                          if e.get("start_at") and e["start_at"] > now_utc
                          and self._saving_session_for_us(e))
        # Deliberately NOT filtered on `joined` — the whole point is to be polling
        # often enough to notice an opt-in made shortly before the window.
        self.store["saving_sessions_next_start"] = (
            upcoming[0].isoformat() if upcoming else "")

        horizon = now_utc + timedelta(days=2)
        self.store["saving_sessions_windows"] = [
            {"id": e.get("id"),
             "start": e["start_at"].isoformat(),
             "end":   e["end_at"].isoformat(),
             "points": e.get("reward_per_kwh_points", 0),
             "direction": e.get("direction")}
            for e in (data.get("events") or [])
            if e.get("joined") and e.get("end_at") and e["end_at"] > now_utc
            and e["start_at"] < horizon
            # ONLY a turn-down is earned by exporting. A TURN_UP session wants MORE
            # consumption and a WEEKEND_HAPPY_HOUR is free power you want to USE —
            # exporting the battery into either is backwards, and both arrive in
            # THIS SAME feed (12 of 62 events on this account are happy hours). An
            # absent or unrecognised direction is never treated as a turn-down.
            # Same class as the Axle import/export guard added in v5.57.0.
            # Both drivable directions are cached WITH their direction; each reader
            # filters to the one it drives. One cache means the freshness logic
            # cannot diverge between the two features.
            and e.get("direction") in (SAVING_SESSION_TURN_DOWN, SAVING_SESSION_HAPPY_HOUR)
        ]

        # The DISPLAY list: no joined filter and no direction filter, because a
        # session you are not in and a Power Up you cannot help with are both
        # things a person needs told about. A longer horizon than the manager's
        # two days so a weekend Happy Hour shows when it is announced.
        display_horizon = now_utc + timedelta(days=8)
        self.store["saving_sessions_upcoming"] = [
            {"id":        e.get("id"),
             "start":     e["start_at"].isoformat(),
             "end":       e["end_at"].isoformat(),
             "points":    e.get("reward_per_kwh_points", 0),
             "direction": e.get("direction"),
             "joined":    bool(e.get("joined")),
             "capacity":  e.get("capacity")}
            for e in (data.get("events") or [])
            if e.get("start_at") and e.get("end_at") and e["end_at"] > now_utc
            and e["start_at"] < display_horizon
            # ...but not another region's session: that is not news for this house.
            and self._saving_session_for_us(e)
        ]

        if new_ids:
            # Cap it — this only needs to remember enough to dedupe recent
            # announcements, not the account's whole history. Kept in order, so
            # the cap drops the oldest (finding 80): trimming a set dropped ids
            # in hash order, and an upcoming session could be announced twice.
            self.store["saving_sessions_notified"] = _remember_ids(
                self.store.get("saving_sessions_notified"), new_ids)
            self._save_accumulators()   # persist now so a restart can't re-send these

    def _saving_sessions_interval(self):
        """Poll cadence: hourly, or every 10 min once a session is imminent.

        Mirrors _vpp_poll_interval. The reason it matters is OPT-IN: joining a
        session is a tap in the Octopus app that the owner may make minutes before
        the window opens, and the `joined` flag is what gates the export. On the
        flat hourly cadence an opt-in at 17:45 would not be seen until after an
        18:00 session had started. Reads only the cached next-start, never the
        network.
        """
        nxt = self.store.get("saving_sessions_next_start")
        if not nxt:
            return SAVING_SESSIONS_INTERVAL
        try:
            start = datetime.fromisoformat(nxt)
        except (TypeError, ValueError):
            return SAVING_SESSIONS_INTERVAL
        hours = (start - datetime.now(timezone.utc)).total_seconds() / 3600.0
        if 0 <= hours <= SAVING_SESSIONS_SOON_HOURS:
            return SAVING_SESSIONS_SOON_INTERVAL
        return SAVING_SESSIONS_INTERVAL

    def _end_happy_hour_import(self, why):
        """Stop a Happy Hour import and record what it banked.

        Latches on the FLAG, not the clock, so this is equally the path for the
        window ending, the battery reaching target, and the overrun backstop.
        The hand-back is CONFIRMED — an unconfirmed write is what left a VPP
        window exporting past its end (v5.64.0) — and an unconfirmed one here
        would leave the house BUYING electricity after the free hour, which is
        the more expensive direction to get wrong.
        """
        anchor = self.store.get("happy_hour_anchor_kwh")
        banked = None
        imported = self._day_kwh("grid_import_daily_kwh")   # None while not read today
        if anchor is not None and imported is not None:
            banked = max(0.0, imported - float(anchor))
            self.store["happy_hour_free_kwh"] = round(banked, 2)
            try:
                self._note_free_hour_kwh(banked)
            except Exception as exc:                    # noqa: BLE001 — never block the hand-back
                self.logger.debug(f"[FreeHour] could not note the free kWh: {exc!r}")
        # 5.136.0: what the battery stored, from its own daily charge counter.
        # The grid figure above is the free power; this is where it went.
        battery = None
        battery_anchor = _as_float(self.store.get("happy_hour_battery_anchor_kwh"), None)
        battery_now    = _as_float((getattr(self, "latest_inverter_data", None) or {})
                                   .get("batteryDailyChargeKwh"), None)
        if battery_anchor is not None and battery_now is not None:
            battery = round(max(0.0, battery_now - battery_anchor), 2)
        self.store["happy_hour_battery_kwh"]        = battery
        self.store["happy_hour_battery_anchor_kwh"] = None
        self.store["happy_hour_import_active"] = False
        self.store["happy_hour_anchor_kwh"]    = None
        self.store["import_active"]            = False
        self.store["import_target_soc"]        = 0.0

        if self.modbus and self.modbus.connected:
            if not self.modbus.set_self_consumption():
                log("[Manager] Happy Hour hand-back to Self Consumption was NOT "
                    "confirmed - retrying on the next tick", level="WARNING")
                self.store["vpp_handback_pending"] = True
        else:
            log("[Manager] Happy Hour ended with the inverter unreachable - the "
                "hand-back will be re-asserted when it returns", level="WARNING")
            self.store["vpp_handback_pending"] = True
        # After the mode, whether or not the inverter answered (review 02-10-2026)
        # — see _end_cheap_window_import.
        self._restore_import_cutoff()

        banked_str = f"{banked:.2f} kWh banked free" if banked is not None else "amount unknown"
        if battery is not None:
            banked_str += f", {battery:.2f} kWh of it into the battery"
        log(f"[Manager] Happy Hour import ended ({why}) - {banked_str}")
        try:
            self._happy_hour_result_note(banked, battery_kwh=battery)
        except Exception:                                           # noqa: BLE001
            self.logger.exception("[HappyHour] Could not send the result note")
        self._save_accumulators()

    def _note_happy_hour_span(self, window):
        """Remember a free window the import actually ran in, for the day's
        result note. Kept per day; a new day starts a new record."""
        if not window:
            return
        tz = _london_tz()
        try:
            start = datetime.fromisoformat(str(window["start"]))
            end   = datetime.fromisoformat(str(window["end"]))
        except (KeyError, TypeError, ValueError):
            return
        today = str(start.astimezone(tz).date()) if tz else str(start.date())
        used = self.store.get("happy_hour_used") or {}
        if used.get("day") != today:
            used = {"day": today, "spans": [], "kwh": 0.0}
        span = [start.isoformat(), end.isoformat()]
        if span not in used["spans"]:
            used["spans"] = list(used["spans"]) + [span]
            self.store["happy_hour_used"] = used

    def _check_happy_hour_overrun(self):
        """Second, independent guard on an over-running Happy Hour import.

        Mirrors _check_vpp_overrun (v5.62.0), and for the same reason: the
        primary end path is one path, and one path ending a window is one path
        too few. Sharing no dependency with it — no Octopus call, no prefs, just
        the stored window end — is the whole point. Importing past a free hour
        means BUYING at 25p, so the exposure here is real money.
        """
        if not self.store.get("happy_hour_import_active"):
            return
        try:
            w = self._happy_hour_window()
            if w is not None:
                return                      # still inside the booked window
            # No live window but the flag is set: either it ended and the primary
            # path missed it, or the pref was switched off mid-window. Either way,
            # stop importing.
            #
            # 5.125.0: this tick runs every 10 s and the manager every 60 s, so in
            # the first minute after the window closes this check is normally
            # FIRST to see it -- that is the backstop doing its ordinary job, not
            # a missed end (27-Sep-2026 15:00:01: a WARNING for a 1.6 s overrun).
            # It only warns once the primary path has had its full minute.
            since = self._seconds_since_happy_hour_end()
            if since is not None and 0 <= since <= 90:
                log("[Manager] The free Happy Hour window has closed - ending the import")
                self._end_happy_hour_import("the free hour ended")
            else:
                log("[Manager] Happy Hour import still running with no live window - "
                    "force-ending it", level="WARNING")
                self._end_happy_hour_import("overrun backstop: no live window")
        except self.StopThread:
            raise    # plugin shutdown (self.sleep in a Modbus read): not a fault
        except Exception as exc:                                # noqa: BLE001
            log(f"[Manager] Happy Hour overrun check failed: {exc}", level="WARNING")

    def _seconds_since_happy_hour_end(self, now_utc=None):
        """Seconds since the latest free window the import ran in closed, or None."""
        spans = (self.store.get("happy_hour_used") or {}).get("spans") or []
        ends = []
        for span in spans:
            try:
                end = datetime.fromisoformat(str(span[1]))
            except (IndexError, TypeError, ValueError):
                continue
            if end.tzinfo is None:
                continue
            ends.append(end)
        if not ends:
            return None
        now_utc = now_utc or datetime.now(timezone.utc)
        return (now_utc - max(ends)).total_seconds()

    def _window_of_direction(self, direction, pref, now_utc=None):
        """The live cached window of one direction, or None. Pure cache read.

        Shared by both features so the freshness and malformed-row handling can
        only ever be written once. `pref` is the checkbox that gates driving the
        battery for that direction — read via as_bool, because Indigo stores a
        saved checkbox as the STRING "false" and bare bool() calls that True.
        """
        if not _as_bool(self.pluginPrefs.get(pref), False):
            return None
        now_utc = now_utc or datetime.now(timezone.utc)
        for w in self.store.get("saving_sessions_windows") or []:
            if w.get("direction") != direction:
                continue
            try:
                start = datetime.fromisoformat(w["start"])
                end   = datetime.fromisoformat(w["end"])
            except (KeyError, TypeError, ValueError):
                continue        # malformed row — skip it, never guess a window
            if start <= now_utc < end:
                hours = max(0.0, (end - start).total_seconds() / 3600.0)
                return dict(w, hours=hours)
        return None

    def _next_happy_hour_today(self, now_utc=None):
        """(start_utc, kWh) of the next BOOKED free hour still to come today, or (None, 0.0).

        v5.135.0, so Solar Overflow can leave the battery room for it. Gated on the
        same `happyHourImport` pref as the import itself, and sized the same way as
        the planner's commitment (inverter rate, capped at the fair-use limit): room
        kept for an hour the manager will not import through would only leave the
        battery short. Pure cache read, safe on the manager cycle.
        """
        if not _as_bool(self.pluginPrefs.get("happyHourImport"), False):
            return None, 0.0
        tz = _london_tz()
        if tz is None:
            return None, 0.0
        now   = now_utc or datetime.now(timezone.utc)
        today = now.astimezone(tz).date()
        best  = None
        for w in self.store.get("saving_sessions_windows") or []:
            if w.get("direction") != SAVING_SESSION_HAPPY_HOUR:
                continue
            try:
                start = datetime.fromisoformat(str(w["start"]))
                end   = datetime.fromisoformat(str(w["end"]))
            except (KeyError, TypeError, ValueError):
                continue        # malformed row — skip it, never guess a window
            if start.tzinfo is None or end.tzinfo is None:
                continue
            if start <= now or start.astimezone(tz).date() != today:
                continue
            if best is None or start < best[0]:
                best = (start, end)
        if best is None:
            return None, 0.0
        hours    = max(0.0, (best[1] - best[0]).total_seconds() / 3600.0)
        inv_kw   = _as_float(self.pluginPrefs.get("inverterMaxKw"), 10.0)
        per_hour = min(inv_kw, HAPPY_HOUR_FAIR_USE_KWH)
        return best[0], round(per_hour * hours, 3)

    def _happy_hour_window(self, now_utc=None):
        """A BOOKED Octopus Weekend Happy Hour live right now, or None.

        Booked is the whole point: Octopus offers four 1-hour slots each Sunday
        and only the one the owner reserved comes back joined — the cache admits
        joined events only, so the three unbooked siblings never reach here.
        """
        return self._window_of_direction(
            SAVING_SESSION_HAPPY_HOUR, "happyHourImport", now_utc)

    def _saving_session_window(self, now_utc=None):
        """The JOINED Saving Session window live right now, or None.

        Pure read of the cache `_check_saving_sessions` leaves behind — no network,
        no Octopus call, safe to run on the 60s manager cycle.

        Returns {"id", "start", "end", "points", "hours"} or None. Gated on the
        `savingSessionExport` pref: this drives the battery, so it is OFF unless
        the owner turned it on.

        5.126.0: NEVER on Flux. CliveS, 28-Sep-2026: "The winter saving sessions
        normally run inside the 4-7pm export window so do not need to have any kwh
        associated to them, if a saving session is outside that 4-7pm window then
        we should still join them but do not export as it is not cost effective."
        Inside the peak the Flux sale already exports through the session; outside
        it the battery simply runs the house, which is the turn-down the session
        asks for. So nothing drives an export for a session on Flux.
        """
        if self._flux_armed():
            return None
        return self._window_of_direction(
            SAVING_SESSION_TURN_DOWN, "savingSessionExport", now_utc)

    def _log_saving_session_auto_join_setting(self, at_startup=False):
        """Say whether the plugin will opt in on the owner's behalf, on every save.

        At start-up only the Happy Hour mismatch warning is logged (5.147.7).

        Auto-join commits his account to something, and it is one-way. An armed
        state that reaches outside the house has to be visible in the log without
        anyone going looking for it — the same reason the tariff override announces
        itself. Silence would leave "it joined that on my behalf" indistinguishable
        from "I must have tapped it in the app and forgotten".
        """
        try:
            if (not at_startup
                    and _as_bool(self.pluginPrefs.get("savingSessionAutoJoin"), False)):
                log("[SavingSessions] Automatic opt-in is ON - announced Power Down "
                    "sessions will be joined for you. Power Ups are never joined "
                    "automatically.")
            # v5.112.0: booking spends tokens, so it announces itself the same way.
            if _as_bool(self.pluginPrefs.get("happyHourAutoBook"), False):
                if _as_bool(self.pluginPrefs.get("happyHourImport"), False):
                    if not at_startup:
                        log("[HappyHour] Automatic booking is ON - Weekend Happy Hour "
                            "slots will be booked for you when the battery can use "
                            "them, and every token spent before the offer ends.")
                else:
                    log("[HappyHour] Automatic booking is ticked but charging during a "
                        "Happy Hour is not, so nothing will be booked.", level="WARNING")
        except Exception as exc:                                    # noqa: BLE001
            self.logger.debug(f"[SavingSessions] setting announcement skipped: {exc!r}")
