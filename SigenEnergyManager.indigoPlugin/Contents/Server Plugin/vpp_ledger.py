#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    vpp_ledger.py
# Description: The VPP earnings ledger - what Axle has actually settled, held
#              beside what we observed ourselves, and never merged into one
#              ambiguous number.
# Author:      CliveS & Claude Opus 5; 1.4 Claude Opus 5.5; 1.6 and 1.7 Claude Fable 5.2
# Date:        02-10-2026; 1.4 01-11-2026; 1.5 06-11-2026; 1.6 and 1.7 06-12-2026
# Version:     1.7 (06-12-2026, deep review batch H: a run whose export could not
#              be measured is recorded with no figure, where it was recorded as a
#              run that exported 0 kWh; with no figure at all the estimate is
#              empty and its basis is "none")
# Previous:    1.6 (06-12-2026, deep review: a stored `axle` block that is not an
#              object is a load error, and a balance that is not an object is
#              not known; an event Axle mark opted out is neither pending nor
#              settled; the month to date files a row by its London month and
#              leaves withdrawals out)
#              1.5 (06-11-2026: unidentified_transactions, so a caller can say when
#              the import left rows out for want of a transaction_id)
#              1.4 (01-11-2026: load_ledger keeps axle.last_new_row_at, which every
#              reload used to drop, so "when did Axle last send something new"
#              never showed past one tick)
#              1.3 (review 02-10-2026: an email- stand-in never evicts Axle's real row)
#
# WHY THIS MODULE EXISTS
# ----------------------
# The plugin has always known what it EXPORTED - the per-event JSONL and the
# lastVpp* device states cover that in detail. What it has never known is what
# Axle PAID, and the two are not the same number. Axle settles on `flex_kwh`,
# which is the change in energy flow measured against a baseline, so a window
# the meter records as 4.00 kWh settles at 3.838. That is not a deduction to be
# chased; it is a different measurement, and the only place it exists is the
# Axle account.
#
# So there are two sources here and they stay separate:
#
#   axle   - the settled truth. Balance, transactions and the event list,
#            exactly as Axle's account page reports them. Imported wholesale;
#            never computed, never adjusted, never inferred.
#   local  - what we watched happen. One row per event we drove, taken from our
#            own snapshots, priced at the configured rate. An ESTIMATE, and
#            labelled as one everywhere it surfaces.
#
# THE RULE THAT MATTERS: an event with no Axle transaction against it is
# PENDING, not zero. Settlement runs days behind the event - the 16 Aug window
# was still unsettled two days later - so "no row yet" is the normal state for
# the newest event, and rendering it as GBP 0.00 would report a loss that never
# happened. `paid_gbp` is None until Axle says otherwise, and every consumer has
# to handle None rather than falling back to a number. A genuine zero (20 Apr
# 2026 settled at 0.000 kWh) arrives as a real transaction with credit_pence 0
# and is a different thing entirely - the ledger can tell them apart, and so
# must anything downstream.
#
# See also the standing estate rule: an absent value must never satisfy a
# comparison that a present one would.

import json
import math
import os
import tempfile

from datetime import datetime, timezone

try:
    from london_time import to_london
except ImportError:                                     # pragma: no cover
    def to_london(dt):
        return dt


LEDGER_FILENAME = "vpp_ledger.json"
SCHEMA_VERSION  = 1

# Transaction types Axle uses. Grouped for reporting, because "what have I
# earned from grid events" and "what has landed in the account" are different
# questions and the second one includes money the battery had nothing to do
# with. The referral credit alone is GBP 25 of the lifetime total.
FLEX_EVENT_TYPES = frozenset({"flex event"})
TOP_UP_TYPES     = frozenset({"flex period", "flex period top-up"})
WITHDRAWAL_TYPES = frozenset({"withdrawal"})


# ======================================================================
# Load / save
# ======================================================================

def empty_ledger():
    """A well-formed ledger with nothing in it.

    Every reader below assumes these keys exist, so a fresh install and a
    corrupt file both come back through here rather than through None.
    """
    return {
        "schema":     SCHEMA_VERSION,
        "updated_at": None,
        "axle": {
            "fetched_at":   None,
            "balance":      None,
            "transactions": [],
            "events":       [],
        },
        "local": [],
    }


def ledger_path(data_dir):
    return os.path.join(data_dir, LEDGER_FILENAME)


def load_ledger(path):
    """Read the ledger, returning an empty one if it is missing or unreadable.

    A corrupt ledger must not stop the plugin starting, and it must not read as
    "no earnings" to anything downstream either - hence the `load_error` marker,
    which the summary carries through so the dashboard can say so out loud
    rather than showing a confident GBP 0.00.
    """
    if not path or not os.path.exists(path):
        return empty_ledger()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:
        led = empty_ledger()
        led["load_error"] = f"{type(exc).__name__}: {exc}"
        return led

    if not isinstance(data, dict):
        led = empty_ledger()
        led["load_error"] = "ledger file is not a JSON object"
        return led

    # Fill in anything a future/older schema left out rather than trusting the
    # shape - a half-written file should degrade to "less data", not to a
    # KeyError on the status endpoint.
    base = empty_ledger()
    base.update({k: v for k, v in data.items() if k in base or k == "load_error"})
    axle = data.get("axle") or {}
    # Review 06-12-2026 (finding 112): a wrongly shaped block is said, not walked
    # into. A list or a string here raised AttributeError on the next line, so a
    # hand-edited file was reported as a code fault, and a merge was refused with
    # that text instead of the deliberate "did not parse". Marked as a load
    # error, the summary says the file could not be read and no merge writes
    # over it.
    problems = []
    if not isinstance(axle, dict):
        problems.append("its 'axle' block is not an object")
        axle = {}
    rows = {}
    for key in ("transactions", "events"):
        value = axle.get(key)
        if value is not None and not isinstance(value, list):
            problems.append(f"its Axle '{key}' entry is not a list")
            value = []
        rows[key] = list(value or [])
    local = data.get("local")
    if local is not None and not isinstance(local, list):
        problems.append("its 'local' entry is not a list")
        local = []
    balance = axle.get("balance")
    if balance is not None and not isinstance(balance, dict):
        # Not known, and never walked as if it were: summarise reads .get() on it.
        problems.append("its Axle balance is not an object")
        balance = None
    base["axle"] = {
        "fetched_at":      axle.get("fetched_at"),
        "balance":         balance,
        "transactions":    rows["transactions"],
        "events":          rows["events"],
        "last_new_row_at": axle.get("last_new_row_at"),
    }
    base["local"] = list(local or [])
    if problems and not base.get("load_error"):
        base["load_error"] = "the ledger file is not in the expected shape: " + "; ".join(problems)
    return base


def save_ledger(path, ledger):
    """Write the ledger atomically.

    Same reasoning as every other JSON store in this plugin: a half-written
    file read back on the next boot is worse than no file, because it looks
    like data.
    """
    ledger = dict(ledger)
    ledger["schema"]     = SCHEMA_VERSION
    ledger["updated_at"] = datetime.now(timezone.utc).isoformat()
    ledger.pop("load_error", None)

    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".vpp_ledger-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(ledger, fh, indent=1, sort_keys=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return ledger


# ======================================================================
# Importing Axle's own numbers
# ======================================================================

def unidentified_transactions(payload):
    """How many transaction rows in `payload` carry no `transaction_id`.

    import_axle_payload keys every row on that id and skips a row without one,
    because a row it cannot identify cannot be told apart from the same payment
    imported twice. The skip is right; keeping quiet about it is not. On
    06-Nov-2026 an import file built without the ids brought in the balance and
    events, reported success, and left four email stand-ins in place. Callers
    use this to say how many rows were left out.
    """
    if not isinstance(payload, dict):
        return 0
    rows = payload.get("transactions") or []
    if not isinstance(rows, list):
        return 0
    return sum(1 for tx in rows if isinstance(tx, dict) and not tx.get("transaction_id"))


def _is_email_stand_in(transaction_id):
    """True for a row made from Axle's settlement EMAIL (`email-<start>`, the id
    convention axle_email.py and the hand-typed rows share), not Axle's account."""
    return str(transaction_id or "").startswith("email-")


def import_axle_payload(ledger, payload, fetched_at=None):
    """Merge an Axle account payload into the ledger.

    `payload` is the object Axle's account page is built from - the same shape
    whichever way it was obtained, which is the point of doing the merge here.
    Today it arrives by hand. The automated feed, when it comes, will hand the
    identical dict through this one function - that is the whole point of doing
    the merge here rather than at the source.

    Researched 05-Sep-2026, so the next reader need not repeat it:
      - Axle DO publish the data. Their OpenAPI spec (docs.axle.energy) carries
        /rewards/{site_id}/info, /rewards/{site_id}/transactions and
        /entities/site/{site_id}/flex-events. All three are documented as
        requiring an ORGANISATIONAL bearer token, and a consumer token is
        reported to get HTTP 403 (ha-axle-vpp issue #19). Four independent
        integrations all stop at the events endpoint.
      - A cookie-authenticated fetch of the account page is NOT the answer, and
        the earlier note here saying it was is withdrawn: vpp.axle.energy is
        React Router v7, so there is no ?_data= route-loader URL, and Axle
        sign-in is magic-link only - no password, so no storable credential and
        no way to revive a dead session without a human clicking an email.
      - The settlement EMAIL is the live channel and already carries both
        numbers days before the account page catches up (see the class
        TestHandEnteredRowIsSuperseded, and the email- row in the live ledger).

    Expected keys (all optional): `balance`, `transactions`, `events`.

    Transactions are keyed on `transaction_id`, so re-importing the same
    payload is a no-op and a partial payload never truncates what is already
    held. Returns (ledger, added_count).
    """
    if not isinstance(payload, dict):
        raise ValueError("Axle payload must be a dict")

    axle     = ledger.setdefault("axle", {})
    existing = {t.get("transaction_id"): t
                for t in (axle.get("transactions") or [])
                if isinstance(t, dict) and t.get("transaction_id")}

    # A grid event settles ONCE, so its window identifies it as surely as its
    # transaction id does - and sometimes more usefully. A row entered by hand
    # from Axle's settlement email cannot know the id their account will later
    # give it, so id-only dedupe would leave the hand row sitting beside the
    # real one for ever and count the event twice. Keyed by window as well, the
    # authentic row REPLACES the stand-in on the next import.
    # Only flex events are collapsed this way: the monthly floor payment and
    # the referral credit carry no window, and two of those in one month are
    # two genuine payments.
    def _flex_window(tx):
        if (tx.get("transaction_type") or "").strip() not in FLEX_EVENT_TYPES:
            return None
        return _window_key(tx.get("start_time"))

    by_window = {}
    for tid, tx in existing.items():
        w = _flex_window(tx)
        if w:
            by_window[w] = tid

    added = 0
    for tx in (payload.get("transactions") or []):
        if not isinstance(tx, dict):
            continue
        tid = tx.get("transaction_id")
        if not tid:
            continue
        w = _flex_window(tx)
        if tid not in existing:
            clash = by_window.get(w) if w else None
            if clash and clash != tid:
                # review 02-10-2026: the mail scan re-imports every settlement email
                # every six hours, so after the account import had replaced
                # `email-<start>` with Axle's real transaction, the next scan popped
                # the real row and put the stand-in back (losing settlement_date and
                # payment_status). A stand-in may only supersede another stand-in;
                # an authentic row holding the window wins and the email is ignored.
                if (_is_email_stand_in(tid)
                        and not _is_email_stand_in(clash)):
                    continue
                # Same window, different id: the incoming row supersedes.
                existing.pop(clash, None)
            else:
                added += 1
        # Later payloads win: `settlement_date` and `payment_status` are filled
        # in after the fact, so an existing row is stale by definition.
        existing[tid] = tx
        if w:
            by_window[w] = tid

    axle["transactions"] = sorted(
        existing.values(),
        key=lambda t: (t.get("start_time") or ""),
        reverse=True,
    )

    if payload.get("balance") is not None:
        axle["balance"] = payload["balance"]

    # A settlement fingerprint, so a merge that only carries EVENTS can still
    # count as news. `settled_via` flipping from None to a method is Axle
    # telling us an event has been paid, which is exactly the thing worth
    # timing - see last_new_row_at below.
    def _settle_print(events):
        return {(e.get("start_time"), e.get("settled_via"))
                for e in (events or []) if isinstance(e, dict)}

    before_print = _settle_print(axle.get("events"))

    if payload.get("events"):
        by_window = {}
        for ev in (axle.get("events") or []):
            if isinstance(ev, dict):
                by_window[(ev.get("start_time"), ev.get("end_time"))] = ev
        for ev in payload["events"]:
            if isinstance(ev, dict):
                by_window[(ev.get("start_time"), ev.get("end_time"))] = ev
        axle["events"] = sorted(
            by_window.values(),
            key=lambda e: (e.get("start_time") or ""),
            reverse=True,
        )

    stamp = fetched_at or datetime.now(timezone.utc).isoformat()

    # WHEN DID WE LAST LOOK, AND WHEN DID AXLE LAST SAY SOMETHING NEW. They are
    # different questions and conflating them cost GBP 8 and a week.
    #
    # `fetched_at` is stamped on EVERY merge, no-op or not. The mail scan
    # re-imports the same old messages every six hours, so it sits at ~0 days
    # for ever - and both the staleness warning and the dashboard note were
    # gated on it, which is why a feed that had been dead for three weeks read
    # as perfectly healthy on 12-Sep-2026.
    #
    # `last_new_row_at` only moves when a merge actually brought something in.
    # Absent on a ledger written before this existed, and a consumer must treat
    # that as UNKNOWN rather than as stale - alarming about the past on the
    # first run after an upgrade would be inventing a fault.
    axle["fetched_at"] = stamp
    if added or _settle_print(axle.get("events")) != before_print:
        axle["last_new_row_at"] = stamp
    return ledger, added


# ======================================================================
# What we exported INSIDE the paid window
# ======================================================================

# How much of the paid window the snapshots must span, and the longest stretch
# with no snapshot, before the integral is called a measurement (review
# 06-12-2026). The driver samples about every 83 s from two minutes before the
# window to two minutes after, so a healthy run covers all of it with gaps well
# under two minutes. Five minutes without a reading is a restart or a dead link.
WINDOW_MIN_COVERAGE = 0.90
WINDOW_MAX_GAP_S    = 300.0


def integrate_window_kwh(samples, duration_hrs):
    """Grid export inside the paid window, in kWh, from per-minute snapshots.

    `samples` is [(elapsed_seconds, grid_watts), ...] where grid watts are
    NEGATIVE while exporting. Returns None when there is nothing to integrate,
    and None when the samples do not cover the window: a sample that cannot be
    read (None, text, not finite) is left out, never counted as 0 W, and if what
    is left spans under WINDOW_MIN_COVERAGE of the window, or leaves a gap longer
    than WINDOW_MAX_GAP_S inside it (the start and the end count as gaps), the
    answer is "not measured". It used to add up whatever spans it had, so
    snapshots that stopped at half time gave half the export as a measured
    figure, which then read as a shortfall against Axle's settlement.

    WHY THIS EXISTS, and why the obvious number is the wrong one.
    The plugin's own `export_kwh` is a counter delta across the whole time it
    drove the export — and that is deliberately WIDER than the paid window: the
    driver runs from two minutes before to two minutes after, so the full hour
    is captured rather than ramped into. On an ordinary event that adds ~0.22
    kWh of tails. On 11-Aug-2026 it added FORTY-FIVE MINUTES, because the
    window never stopped (the v5.61.1 bug), and the counter read 7.05 kWh for
    an hour whose DNO cap allows 4.

    Comparing that against Axle's in-window figure puts two different
    quantities in one subtraction. Measured across every event we have, the
    counter sits 0.2-0.3 kWh above the window and the difference against Axle
    scatters; integrated strictly inside the window it is 4.00 kWh every time
    (8.01 on the two-hour event — the cap times the duration, as it must be),
    and the gap against Axle collapses to a consistent +0.162 to +0.197 kWh.
    THAT is the baseline, and it only becomes visible once both sides are
    measured over the same hour.

    Trapezoid rather than a counter read because there is no counter reading at
    the window boundary — only the snapshots, at roughly 83-second spacing. The
    curve is nearly flat (grid pinned at the export cap for the duration), so
    the approximation is worth a couple of watt-hours, and it agrees with the
    counter to within the known width of the tails.
    """
    try:
        hrs = float(duration_hrs)
    except (TypeError, ValueError):
        return None
    if hrs <= 0:
        return None

    pts = []
    for s in (samples or []):
        try:
            if isinstance(s[0], bool) or isinstance(s[1], bool):
                continue
            t, w = float(s[0]), float(s[1])
        except (TypeError, ValueError, IndexError):
            continue
        if not (math.isfinite(t) and math.isfinite(w)):
            continue
        pts.append((t, w))
    if len(pts) < 2:
        return None
    pts.sort()

    end_s = hrs * 3600.0
    # Coverage: what the readings span inside [0, end_s], and the longest stretch
    # of the window with none.
    first_s = min(max(pts[0][0], 0.0), end_s)
    last_s  = max(min(pts[-1][0], end_s), 0.0)
    if last_s - first_s < WINDOW_MIN_COVERAGE * end_s:
        return None
    longest_gap_s = max(first_s, end_s - last_s)
    for (t0, _w0), (t1, _w1) in zip(pts, pts[1:]):
        a, b = max(t0, 0.0), min(t1, end_s)
        if b > a:
            longest_gap_s = max(longest_gap_s, b - a)
    if longest_gap_s > WINDOW_MAX_GAP_S:
        return None

    kwh = 0.0
    for (t0, w0), (t1, w1) in zip(pts, pts[1:]):
        a, b = max(t0, 0.0), min(t1, end_s)
        if b <= a or t1 == t0:
            continue
        # Interpolate to the clipped bounds so the lead-in and trail sit
        # outside the sum rather than being counted at their full width.
        f0 = w0 + (w1 - w0) * ((a - t0) / (t1 - t0))
        f1 = w0 + (w1 - w0) * ((b - t0) / (t1 - t0))
        # Export only. An importing minute inside the window did not earn
        # anything, and letting it subtract would flatter the total.
        exported_w = max(0.0, -(f0 + f1) / 2.0)
        kwh += exported_w * (b - a) / 3600.0 / 1000.0
    return round(kwh, 3)


# ======================================================================
# Recording what we saw ourselves
# ======================================================================

def record_local_event(ledger, start_time, end_time, export_kwh,
                       rate_per_kwh, driver=None, log_path=None,
                       window_kwh=None):
    """Upsert one locally-observed event, keyed on its window.

    Keyed on the window rather than appended, so a re-run of the summariser
    after a restart corrects the row instead of double-counting it.

    TWO figures, because they answer different questions:
      export_kwh  the counter delta over the whole time we drove the export,
                  lead-in and trail included — what actually left the house.
      window_kwh  integrated strictly inside the PAID window — the only one
                  comparable with what Axle settled.
    Where they differ by more than the ordinary couple of minutes of tails,
    the export ran outside the paid hour and earned the standard export rate
    rather than the event rate. Keeping both is what makes that visible;
    keeping only the first is what made 11-Aug look like a 3.2 kWh shortfall
    when the paid hour was in fact textbook.

    estimate_gbp is priced off window_kwh from v5.91.0, falling back to
    export_kwh only when the window figure was never measured. estimate_basis
    records which of the two it used.
    """
    key_start = _iso(start_time)
    key_end   = _iso(end_time)
    if not key_start:
        raise ValueError("record_local_event needs a start time")

    # None means the run's export is NOT KNOWN (the inverter's counter had no
    # reading to measure it from), and it stays None: it used to become 0.0,
    # which reads as a run that exported nothing (batch H, point 9).
    try:
        kwh = float(export_kwh) if export_kwh is not None else None
    except (TypeError, ValueError):
        kwh = None
    try:
        rate = float(rate_per_kwh)
    except (TypeError, ValueError):
        rate = 1.0

    try:
        win = round(float(window_kwh), 3) if window_kwh is not None else None
    except (TypeError, ValueError):
        win = None

    # Price the PAID hour, not the whole driven run. The driver deliberately
    # runs two minutes either side of the window, so export_kwh is ~0.23 kWh
    # larger than the settled figure on a textbook event — and estimate_gbp was
    # built from it, so every row read ~6% high (measured 05-Sep-2026 over the
    # eight local rows: GBP 40.77 recorded against GBP 35.99 on the settled
    # basis). Axle's own settlements decide which figure is right: across the
    # seven events they have settled, window_kwh sits 0.17 kWh from their
    # number and export_kwh sits 0.82 kWh from it.
    # Fall back to the run total only when the window figure was never measured
    # — older rows, or an event whose snapshots we lost. Never to zero.
    basis_kwh = win if win is not None else kwh
    row = {
        "start_time":   key_start,
        "end_time":     key_end,
        "export_kwh":   round(kwh, 3) if kwh is not None else None,
        # None means "not measured", never zero — an event whose snapshots we
        # do not have must not read as an hour that exported nothing.
        "window_kwh":   win,
        "rate_per_kwh": rate,
        "estimate_gbp": round(basis_kwh * rate, 2) if basis_kwh is not None else None,
        # Say which figure the money was priced off, so the row cannot be
        # misread the way the old one was.
        "estimate_basis": ("window" if win is not None
                           else "run" if kwh is not None else "none"),
        "driver":       driver or "",
        "log_path":     log_path or "",
    }

    rows = [r for r in (ledger.get("local") or [])
            if isinstance(r, dict) and r.get("start_time") != key_start]
    rows.append(row)
    ledger["local"] = sorted(rows, key=lambda r: r.get("start_time") or "",
                             reverse=True)
    return ledger


# ======================================================================
# The display view
# ======================================================================

def summarise(ledger, now=None, recent=12):
    """Build the view the dashboard and the device states render from.

    Everything money-shaped is GBP as a float rounded to pence. Anything not
    yet known is None, never 0.0 - see the module docstring.
    """
    now    = now or datetime.now(timezone.utc)
    axle   = ledger.get("axle") or {}
    txs    = [t for t in (axle.get("transactions") or []) if isinstance(t, dict)]
    locals_ = [r for r in (ledger.get("local") or []) if isinstance(r, dict)]

    balance = axle.get("balance")
    if not isinstance(balance, dict):
        balance = {}                       # not known; every figure from it is None
    lifetime_gbp  = _pence_to_gbp(balance.get("total_earnings_pence"))
    available_gbp = _pence_to_gbp(balance.get("current_balance_pence"))
    threshold_gbp = _pence_to_gbp(balance.get("minimum_withdrawal_threshold_pence"))

    # Split the lifetime figure by where the money came from. Lumping a GBP 25
    # referral in with grid earnings flatters the battery by a wide margin.
    by_kind = {"events_gbp": 0.0, "top_ups_gbp": 0.0,
               "other_gbp": 0.0, "withdrawals_gbp": 0.0}
    for tx in txs:
        gbp  = _pence_to_gbp(tx.get("credit_pence")) or 0.0
        kind = (tx.get("transaction_type") or "").strip()
        if kind in FLEX_EVENT_TYPES:
            by_kind["events_gbp"] += gbp
        elif kind in TOP_UP_TYPES:
            by_kind["top_ups_gbp"] += gbp
        elif kind in WITHDRAWAL_TYPES:
            by_kind["withdrawals_gbp"] += gbp
        else:
            by_kind["other_gbp"] += gbp
    by_kind = {k: round(v, 2) for k, v in by_kind.items()}

    # THE BALANCE BLOCK CAN FALL BEHIND ITS OWN ROWS, and silently.
    # `lifetime_gbp` and `available_gbp` are Axle's figures, imported verbatim
    # and never computed here - that is the rule the axle side turns on. But a
    # payload carrying transactions and NO balance (a row typed from a
    # settlement email, which is the normal way a fresh event arrives) leaves
    # the headline stating one number while the table beneath it sums to
    # another. Live on 19-Aug-2026: headline GBP 87.60, rows GBP 91.47, and the
    # portal agreed with the rows.
    # So the disagreement is DETECTED and REPORTED - never quietly corrected.
    # Reporting a computed total as Axle's would be the worse fault: it reads
    # as settled truth while being our arithmetic.
    # Skipped entirely once any withdrawal row exists: a withdrawal reduces the
    # available balance without reducing lifetime earnings, and this estate has
    # never seen one, so the sign convention is UNVERIFIED and a check built on
    # a guess is worse than no check.
    rows_total_gbp   = round(sum(_pence_to_gbp(t.get("credit_pence")) or 0.0
                                 for t in txs), 2)
    balance_behind_gbp = None
    if lifetime_gbp is not None and not by_kind["withdrawals_gbp"]:
        gap = round(rows_total_gbp - lifetime_gbp, 2)
        if abs(gap) >= 0.01:
            balance_behind_gbp = gap

    settled_by_start = {}
    for tx in txs:
        if (tx.get("transaction_type") or "").strip() in FLEX_EVENT_TYPES:
            key = _window_key(tx.get("start_time"))
            if key:
                settled_by_start[key] = tx

    # One row per event, from the union of the windows either source knows
    # about. Axle's list is authoritative for "did this event happen"; ours
    # covers a window Axle has not published yet.
    windows = {}
    for ev in (axle.get("events") or []):
        if isinstance(ev, dict):
            key = _window_key(ev.get("start_time"))
            if key:
                windows[key] = {"start": ev.get("start_time"),
                                "end":   ev.get("end_time"),
                                "settled_via": ev.get("settled_via"),
                                # Axle's own mark that this house opted out of the
                                # event. None on every event seen so far; any other
                                # value is taken as "opted out" (finding 52).
                                "opted_out": bool(ev.get("opted_out_at"))}
    for tx in txs:
        if (tx.get("transaction_type") or "").strip() in FLEX_EVENT_TYPES:
            key = _window_key(tx.get("start_time"))
            if key and key not in windows:
                windows[key] = {"start": tx.get("start_time"),
                                "end":   tx.get("end_time"),
                                "settled_via": None, "opted_out": False}
    for row in locals_:
        key = _window_key(row.get("start_time"))
        if key and key not in windows:
            windows[key] = {"start": row.get("start_time"),
                            "end":   row.get("end_time"),
                            "settled_via": None, "opted_out": False}

    local_by_start = {}
    for row in locals_:
        key = _window_key(row.get("start_time"))
        if key:
            local_by_start[key] = row

    events = []
    for key in sorted(windows, reverse=True):
        win = windows[key]
        tx  = settled_by_start.get(key)
        loc = local_by_start.get(key)
        paid_gbp = _pence_to_gbp(tx.get("credit_pence")) if tx else None
        paid_kwh = abs(tx["flex_kwh"]) if tx and isinstance(tx.get("flex_kwh"), (int, float)) else None
        run_kwh  = loc.get("export_kwh") if loc else None
        # The in-window figure is the ONLY one comparable with Axle's. Older
        # rows predate it being recorded and carry None; they fall back to the
        # run total, which is what they always were — never to a zero.
        our_kwh  = (loc.get("window_kwh") if loc and loc.get("window_kwh") is not None
                    else run_kwh)
        measured_in_window = bool(loc and loc.get("window_kwh") is not None)

        # Export outside the paid hour. Real, but paid at the ordinary export
        # rate rather than the event rate, so it is NOT a shortfall against
        # Axle and must not be shown in the same column as one.
        outside_kwh = None
        if measured_in_window and run_kwh is not None:
            gap = round(run_kwh - loc["window_kwh"], 3)
            # The driver deliberately runs two minutes either side, so a small
            # gap is the design working. Only flag a genuine over-run.
            outside_kwh = gap if gap > 0.5 else None

        events.append({
            "start":       win["start"],
            "end":         win["end"],
            "start_local": _local_str(win["start"], "%d %b %Y %H:%M"),
            "end_local":   _local_str(win["end"], "%H:%M"),
            # settled is a fact about whether Axle has published a figure, and
            # nothing else. A settled event may legitimately have paid nothing.
            "settled":     tx is not None,
            "paid_gbp":    paid_gbp,
            "paid_kwh":    round(paid_kwh, 3) if paid_kwh is not None else None,
            "our_kwh":     our_kwh,
            "run_kwh":     run_kwh,
            "in_window":   measured_in_window,
            "outside_kwh": outside_kwh,
            # The baseline: what Axle reckons the house would have done anyway.
            # Only meaningful when both sides cover the same hour, so it is
            # withheld rather than guessed when ours does not.
            "diff_kwh":    (round(our_kwh - paid_kwh, 3)
                            if (measured_in_window and our_kwh is not None
                                and paid_kwh is not None) else None),
            "settled_via": win.get("settled_via"),
            "opted_out":   bool(win.get("opted_out")),
            "driver":      (loc or {}).get("driver") or "",
        })

    # Review 06-12-2026 (finding 52): an event Axle mark as opted out will never
    # be settled, so it is not "waiting for a settlement figure". Counted as
    # pending, it would raise the seven-day alarm about money nobody owes. If
    # Axle do publish a figure for it after all, it counts as settled like any
    # other.
    pending   = [e for e in events if not e["settled"] and not e["opted_out"]]
    settled_n = sum(1 for e in events if e["settled"])
    opted_out_n = sum(1 for e in events if e["opted_out"] and not e["settled"])

    # HOW LONG HAS THE OLDEST UNPAID EVENT BEEN WAITING. This is the backstop
    # that owes nothing to any feed: it moves only when Axle settle something,
    # so no amount of scanning, re-importing or re-stamping on our side can
    # flatter it. Measured on this account, settlement lands 2.8 to 5.8 days
    # after the event (n=7, the parsed settlement emails to 16-Aug-2026), so a
    # week of waiting is genuinely unusual rather than merely slow.
    oldest_pending_start = None
    oldest_pending_days  = None
    for ev in pending:
        age = _age_days(ev.get("start"), now)
        if age is not None and (oldest_pending_days is None or age > oldest_pending_days):
            oldest_pending_days  = age
            oldest_pending_start = ev.get("start")

    # Month to date, on Axle's settled rows only. An estimate has no business
    # in a figure presented as earnings.
    # Review 06-12-2026 (finding 111). Both sides are London months now: the
    # row's month used to be read in UTC against a London "this month", so an
    # event starting between midnight and 1am BST on the 1st was filed under
    # the month before, for good. WHAT IT COUNTS: everything Axle credited whose
    # start falls in this London month, which is events, top-ups and bonuses,
    # as "Earned This Month" on the device says. A withdrawal is money taken
    # out, not earned, so it is left out; none has ever been seen, and its sign
    # is not known.
    month_key = _month_key(now)
    month_gbp = 0.0
    month_has_rows = False
    for tx in txs:
        if (tx.get("transaction_type") or "").strip() in WITHDRAWAL_TYPES:
            continue
        stamp = _month_key(tx.get("start_time"))
        if stamp and month_key and stamp == month_key:
            month_gbp += _pence_to_gbp(tx.get("credit_pence")) or 0.0
            month_has_rows = True

    return {
        "lifetime_gbp":       lifetime_gbp,
        "available_gbp":      available_gbp,
        "withdraw_threshold_gbp": threshold_gbp,
        "can_withdraw":       balance.get("can_withdraw"),
        "by_kind":            by_kind,
        # What the transactions themselves add up to, and by how much Axle's
        # stored headline disagrees (None = they agree, or a withdrawal makes
        # the comparison unsafe). A non-None value means the balance block is
        # older than the rows - import the account page to refresh it.
        "rows_total_gbp":     rows_total_gbp,
        "balance_behind_gbp": balance_behind_gbp,
        "events_total":       len(events),
        "events_settled":     settled_n,
        "events_pending":     len(pending),
        "events_opted_out":   opted_out_n,
        # None, not 0.0, when this month has no settled rows at all - the two
        # look identical on a tile and mean opposite things in August.
        "month_to_date_gbp":  round(month_gbp, 2) if month_has_rows else None,
        "events":             events[:recent],
        "axle_fetched_at":    (ledger.get("axle") or {}).get("fetched_at"),
        "axle_fetched_local": _local_str((ledger.get("axle") or {}).get("fetched_at"),
                                         "%d/%m %H:%M"),
        "axle_age_days":      _age_days((ledger.get("axle") or {}).get("fetched_at"), now),
        # When Axle last told us something NEW, as against when we last looked.
        # None means no merge has brought anything in since this was added -
        # UNKNOWN, not stale. See the note in import_axle_payload.
        "axle_new_row_at":       (ledger.get("axle") or {}).get("last_new_row_at"),
        "axle_new_row_local":    _local_str((ledger.get("axle") or {}).get("last_new_row_at"),
                                            "%d/%m %H:%M"),
        "axle_new_row_age_days": _age_days((ledger.get("axle") or {}).get("last_new_row_at"), now),
        "oldest_pending_start":      oldest_pending_start,
        "oldest_pending_start_local": _local_str(oldest_pending_start, "%d %b %Y %H:%M"),
        "oldest_pending_days":       oldest_pending_days,
        "load_error":         ledger.get("load_error"),
    }


# ======================================================================
# Helpers
# ======================================================================

def ledger_problem(summary, limit_days):
    """Is the earnings feed in trouble, and in which of its three ways?

    Returns the problem in plain words, or "" when all is well. Lifted out of
    the plugin so it can be driven by a test: left inline in a tick handler the
    decision was reachable only by a structural assertion, and a mutation
    disabling the whole pending-age branch survived a 1407-test suite.

    THE ORDER IS THE POINT. The pending-age question goes first because it is
    the only one of the three that owes nothing to our own behaviour: an unpaid
    event stops ageing only when Axle settle it. The import-age check below it
    reads from `fetched_at`, which every scan re-stamps whether or not anything
    arrived - which is exactly how a dead feed reported itself as 0.1 days old
    for three weeks in September 2026.
    """
    if not isinstance(summary, dict):
        return ""
    if summary.get("load_error"):
        return f"the ledger file could not be read ({summary['load_error']})"

    try:
        limit_days = float(limit_days)
    except (TypeError, ValueError):
        limit_days = 7.0
    if limit_days <= 0:
        return ""                      # checking switched off

    age = summary.get("axle_age_days")
    if age is None:
        # "Never imported" is reported distinctly from "gone stale". Treating an
        # empty ledger as fresh would make a feed that has never delivered once
        # read healthier than one a day late.
        return ("no Axle figures have ever been imported, so nothing here knows "
                "what the events have paid")

    pending_days = summary.get("oldest_pending_days")
    if pending_days is not None and pending_days >= limit_days:
        days = int(round(pending_days))
        when = summary.get("oldest_pending_start_local") or "an earlier event"
        return (f"the {when} event has been waiting {days} day"
                f"{'' if days == 1 else 's'} for a settlement figure, and Axle "
                f"normally pay within three")

    if age >= limit_days:
        days = int(round(age))
        return (f"the last import was {days} day{'' if days == 1 else 's'} ago, "
                f"past the {limit_days:.0f}-day mark")
    return ""


def _pence_to_gbp(pence):
    """Pence to GBP, preserving None. None means "not known", and it has to
    survive all the way to the renderer to stay distinguishable from zero."""
    if pence is None:
        return None
    try:
        return round(int(pence) / 100.0, 2)
    except (TypeError, ValueError):
        return None


def _iso(value):
    """Normalise a datetime or string to an ISO-8601 string, or ''."""
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _parse(value):
    """Parse an ISO-8601 string to an aware datetime, or None.

    Axle stamps everything +00:00. A naive value is treated as UTC rather than
    as local: guessing local here would shift a summer event by an hour, and an
    hour is enough to move an event into the wrong day on the tile.
    """
    if value is None or value == "":
        return None
    if hasattr(value, "tzinfo"):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _window_key(value):
    """A stable per-event key: the UTC minute the window opens."""
    dt = _parse(value)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M") if dt else None


def _month_key(value):
    """'YYYY-MM' for the London month a moment falls in, or None."""
    dt = _parse(value)
    if not dt:
        return None
    try:
        return to_london(dt).strftime("%Y-%m")
    except Exception:
        return None


def _local_str(value, fmt):
    dt = _parse(value)
    if not dt:
        return ""
    try:
        return to_london(dt).strftime(fmt)
    except Exception:
        return dt.strftime(fmt)


def _age_days(value, now):
    dt = _parse(value)
    if not dt or not now:
        return None
    now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return round((now - dt).total_seconds() / 86400.0, 1)
