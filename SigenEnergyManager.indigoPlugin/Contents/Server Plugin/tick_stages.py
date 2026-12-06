#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    tick_stages.py
# Description: Runs each stage of the plugin's 10-second tick by itself, so one
#              stage that raises cannot stop the stages after it. Indigo-free.
# Author:      CliveS & Claude Fable 5.2
# Date:        06-12-2026
# Version:     1.1
#
# WHY THIS MODULE EXISTS (review 06-12-2026, findings 1, 25, 92, 93 and 136)
# ---------------------------------------------------------------------------
# The tick ran its stages one after another inside ONE try. A stage that raised
# skipped every stage after it, and because most stages write their "last ran"
# stamp after the call, it raised again on the next tick ten seconds later. A
# fault in the forecast stage would have stopped the Flux supervisor and the
# manager; a fault in the midnight task would have stopped the VPP hand-back
# retry and the Happy Hour overrun backstop. All it left was one full traceback
# every ten seconds, about 360 an hour.
#
# Each stage now runs inside `with stages.guard(...)`:
#   * StopThread (the plugin stopping) and anything that is not an Exception
#     pass straight through, exactly as before;
#   * any other exception is logged with its traceback and the tick carries on
#     with the next stage;
#   * the traceback is rate-limited per stage: the first failure at once, then
#     at most one every TRACEBACK_EVERY_S, each saying how many failures went
#     unreported in between;
#   * a stage that failed is not tried again on the very next tick. Its stamp is
#     moved so the next attempt comes after min(its own interval, MAX_BACKOFF_S).
#     A stage with no stamp runs on every tick anyway (the Flux supervisor, the
#     hand-back retry, the overrun backstop), so it simply tries again next tick.
#
# Nothing here changes WHEN a stage runs while it is working: the guard only
# acts once an exception has left the stage.
#
# A STAGE THAT RECOVERS SAYS SO (audit of batch B, 06-12-2026). A failure inside
# the ten-minute window was only counted, and the count was printed only by the
# next LOGGED failure. A stage that failed five times and then mended therefore
# left one traceback and nothing else: the log could not tell one failure from
# five, or say that it had stopped. When a stage next runs cleanly and failures
# went unreported, one line says it is working again and how many there were.
# The limit of one traceback per stage per ten minutes is unchanged.
#
# The same count-and-limit is offered to callers that catch their own
# exceptions (note_failure / recovered), so the Flux supervisor's own error
# line is limited in the same way.

TRACEBACK_EVERY_S = 600.0   # at most one traceback per stage in this long
MAX_BACKOFF_S     = 60.0    # a failed stage waits this long, or its own interval if shorter


class _Guard:
    """One `with` block around one stage. Built by TickStages.guard()."""

    __slots__ = ("_stages", "_name", "_now", "_stamp", "_interval", "_stamp_was")

    def __init__(self, stages, name, now, stamp, interval):
        self._stages    = stages
        self._name      = name
        self._now       = now
        self._stamp     = stamp
        self._interval  = interval
        self._stamp_was = None

    def __enter__(self):
        # Only a stage with unreported failures needs to know whether it ran.
        if self._stamp and self._stages.has_unreported(self._name):
            self._stamp_was = self._stages.stamp_value(self._stamp)
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            if self._stages.has_unreported(self._name) and self._ran():
                self._stages.recovered(self._name)
            return False
        stop = self._stages.stop_exception()
        if stop is not None and issubclass(exc_type, stop):
            return False                    # the plugin is stopping: not a fault
        if not issubclass(exc_type, Exception):
            return False                    # KeyboardInterrupt, SystemExit and the like
        self._stages.failed(self._name, self._now, (exc_type, exc, tb),
                            stamp=self._stamp, interval=self._interval)
        return True                         # swallowed: the next stage runs

    def _ran(self):
        """True when a clean exit means the stage did its work.

        A stage with no stamp runs on every tick, so a clean exit is a clean
        run. A stage with a stamp is skipped on most ticks; it ran only when
        its stamp moved inside the block (every stamped stage writes its stamp
        when it runs).
        """
        if not self._stamp:
            return True
        return self._stages.stamp_value(self._stamp) != self._stamp_was


class TickStages:
    """Per-stage isolation, traceback rate limit and failure back-off for the tick.

    `owner` is the plugin. It is read at call time, never copied, so a logger or
    a store replaced after this object was built (the tests do both) is the one
    used: owner.logger, owner.store and owner.StopThread.
    """

    def __init__(self, owner):
        self._owner  = owner
        self._faults = {}       # stage name -> {"last_log": epoch or None, "unreported": int, "total": int}

    def stop_exception(self):
        return getattr(self._owner, "StopThread", None)

    def guard(self, name, now, stamp=None, interval=None):
        """A context manager for one stage.

        `stamp` is the store key holding when the stage last ran and `interval`
        its period in seconds (a number, or a callable returning one). Both are
        used only after a failure, to back the stage off. Leave them out for a
        stage that runs on every tick.
        """
        return _Guard(self, name, now, stamp, interval)

    def fault_count(self, name):
        """How many times this stage has failed since the plugin started."""
        return int((self._faults.get(name) or {}).get("total", 0))

    def has_unreported(self, name):
        """True when this stage has failures that no log line has counted yet."""
        return bool((self._faults.get(name) or {}).get("unreported"))

    def stamp_value(self, stamp):
        """The store's value for a stamp key, or None when it cannot be read."""
        try:
            return self._owner.store.get(stamp)
        except Exception:                               # noqa: BLE001
            return None

    def note_failure(self, name, now):
        """Count one failure of `name` and say whether to log it.

        Returns None when this failure is inside the ten-minute window and must
        not be logged (it is counted, and reported later). Otherwise returns how
        many failures went unreported since the last logged one: 0 for the first.
        """
        state = self._faults.setdefault(name, {"last_log": None, "unreported": 0, "total": 0})
        state["total"] += 1
        last = state["last_log"]
        if last is None or now - last >= TRACEBACK_EVERY_S or now < last:
            unreported = state["unreported"]
            state["last_log"]   = now
            state["unreported"] = 0
            return unreported
        state["unreported"] += 1
        return None

    @staticmethod
    def more_words(unreported):
        """The sentence saying how many failures went unreported, or ""."""
        if not unreported:
            return ""
        return (f" It also failed {unreported} more "
                f"{'time' if unreported == 1 else 'times'} since the last report.")

    def recovered(self, name, what=None, tag="[Tick]"):
        """Say once that `name` is working again, if failures went unreported.

        Returns how many there were (0 when there is nothing to say). The time
        of the last traceback is kept, so a stage that fails again straight
        away is still held to one traceback in ten minutes.
        """
        state = self._faults.get(name)
        if not state or not state.get("unreported"):
            return 0
        unreported = state["unreported"]
        state["unreported"] = 0
        try:
            self._owner.logger.info(
                f"{tag} {what or f'The {name} stage'} is working again. It failed "
                f"{unreported} more {'time' if unreported == 1 else 'times'} after "
                f"the last report.")
        except Exception:                               # noqa: BLE001
            pass                                        # a log line must never fail a stage
        return unreported

    def failed(self, name, now, exc_info, stamp=None, interval=None):
        """Record one failure of a stage: log it (rate-limited) and back it off."""
        unreported = self.note_failure(name, now)
        if unreported is not None:
            self._owner.logger.error(
                f"[Tick] The {name} stage raised; the stages after it still run and it "
                f"is tried again shortly.{self.more_words(unreported)}",
                exc_info=exc_info)
        self._back_off(now, stamp, interval)

    def _back_off(self, now, stamp, interval):
        """Move a failed stage's stamp so its next attempt is after
        min(interval, MAX_BACKOFF_S). A stamp already in the future is left
        alone: the stage pushed it there itself (the Modbus outage back-off)."""
        if not stamp:
            return
        try:
            if callable(interval):
                interval = interval()
            interval = float(interval)
        except Exception:                               # noqa: BLE001
            interval = MAX_BACKOFF_S
        if interval <= 0:
            return
        store = self._owner.store
        try:
            current = float(store.get(stamp) or 0.0)
        except (TypeError, ValueError):
            current = 0.0
        if current > now:
            return
        store[stamp] = now - interval + min(interval, MAX_BACKOFF_S)


def for_plugin(owner):
    """The TickStages of a plugin, made on first use.

    Kept in the instance's own __dict__ under a private name, so a plugin built
    without __init__ (the test harness uses __new__) gets one too.
    """
    stages = owner.__dict__.get("_tick_stages")
    if stages is None:
        stages = owner.__dict__["_tick_stages"] = TickStages(owner)
    return stages


class _StartupStep:
    """One `with` block around one step of startup(). Built by startup_step()."""

    __slots__ = ("_owner", "_name")

    def __init__(self, owner, name):
        self._owner = owner
        self._name  = name

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            return False
        stop = getattr(self._owner, "StopThread", None)
        if stop is not None and issubclass(exc_type, stop):
            return False
        if not issubclass(exc_type, Exception):
            return False
        self._owner.logger.error(
            f"[Startup] The step '{self._name}' failed ({exc!r}); the rest of the "
            f"start-up carries on without it.",
            exc_info=(exc_type, exc, tb))
        return True


def startup_step(owner, name):
    """A context manager for one step of startup() (review 06-12-2026, finding 14).

    Most steps had no guard of their own, so one exception skipped everything
    after it: the flood-prevention rehydrate, the web dashboard, the pause
    variable and the settings file. Each step now fails by itself, with one
    ERROR line that names it.
    """
    return _StartupStep(owner, name)

