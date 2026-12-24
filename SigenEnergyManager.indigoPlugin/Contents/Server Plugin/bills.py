#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    bills.py
# Description: What Octopus really billed: turns its closed statements into billing
#              periods and puts the plugin's own sums for the same days beside them.
#              Pure: no Indigo, no network, no files. For show only.
# Author:      CliveS & Claude Opus 5.6
# Date:        24-12-2026
# Version:     1.0
#
# WHY THIS EXISTS
# ---------------
# The plugin works out what each day costs, and until now nothing set that beside
# what Octopus then charged. octopus_api.get_statements() fetches the closed
# statements once a day, this module reads them, plugin_events.py keeps them in
# octopus_bills.json, and /api/bills answers with reply().
#
# NOTHING THAT DECIDES MAY READ THIS. A bill is weeks old when it closes, and it says
# nothing about what the battery should do. A test (test_bills.py) holds that.
#
# WHAT IS KEPT
# ------------
# The "book" is {"version", "read_at", "failing_since", "statements"}. A statement is
# {"issued", "from", "to", "lines", "odd"?} and a line
# {"kind": "bought"|"sold"|"gas", "from", "to", "pence", "kwh", "units_p", "standing_p"}.
# Pence are whole and VAT is in them. "sold" is what Octopus paid, so it is above
# nought when money came to the house. No account number, meter number or statement id
# is copied out of Octopus's reply.
#
# ONE STATEMENT IS NOT ONE BILL
# -----------------------------
# A new price splits a charge into stretches, and one kind can come on a later statement
# than the others for the same days. So the lines are taken out of the statements and
# grouped again by the days they are for:
#   * a period ends on a day on which every kind of line the account has ends, unless
#     one statement billed both sides of that day: then only the prices changed on it;
#   * lines after the last such day are a period that is not whole, and `waiting`
#     names the kinds still to come;
#   * a charge Octopus has reversed is left out;
#   * where two statements bill the same days, the later one counts. Two charges for
#     the same days on ONE statement were both made, and both count;
#   * where the later one bills only part of the days, or comes to less than half of
#     what it takes the place of, in all or in its standing charge, the period is not
#     whole and nothing is waited for;
#   * a kind is wanted from the day it first had a line, but for the oldest period;
#   * lines that do not run end to end, or a charge that could not be read, make the
#     period not whole with nothing waited for. Its parts are shown, never a total.

import math
from bisect import bisect_right
from datetime import date

BOOK_VERSION = 1
KINDS = ("bought", "sold", "gas")

# A bill closes about once a month, so once a day is ample. A little under a day: the
# plugin looks every six hours, and the fourth look must not fall a moment short.
READ_EVERY_S = 24 * 3600 - 600

# A kind with no line for this long while the others go on has left the account, and
# is no longer waited for. A bill comes about once a month, so this allows for some that
# are late.
GONE_AFTER_DAYS = 120

# A charge for more days than this is a date gone wrong, not a bill: every day of a line
# is counted one by one, so the years 1 to 9999 would hold up each request for seconds.
LONGEST_LINE_DAYS = 400

# Octopus rounds the units and the standing charge each by itself, so together they
# may miss the charge by a penny or two. Further out than that they are not its parts.
PARTS_TOLERANCE_P = 2

# The plugin's own figures for a settled day, as daily_history.json holds them.
OUR_FIELDS = {"bought": ("elec_unit_cost_gbp", "elec_standing_gbp"),
              "sold":   ("export_revenue_gbp",),
              "gas":    ("gas_unit_cost_gbp", "gas_standing_gbp")}


# ================================================================
# Reading what Octopus sends
# ================================================================

def _day(text):
    """The day in 'YYYY-MM-DD' as a number (one more is the day after), or None."""
    if not isinstance(text, str) or len(text) != 10:
        return None
    try:
        return date.fromisoformat(text).toordinal()
    except ValueError:
        return None


def _iso(day):
    return date.fromordinal(day).isoformat()


def _date_text(value):
    """The date at the front of a date or a time, or ''."""
    text = str(value or "")[:10]
    return text if _day(text) is not None else ""


def _whole(value):
    """Whole pence, or None. Octopus sends them as a number or as text."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return int(round(number)) if math.isfinite(number) else None


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _line(node):
    """One electricity or gas charge as a line, or None when it cannot be read."""
    used  = node.get("consumption") or {}
    first, last = _day(used.get("startDate")), _day(used.get("endDate"))
    gross = _whole(((node.get("amounts") or {}).get("grossDetails") or {}).get("amount"))
    if (first is None or last is None or gross is None
            or not 0 <= last - first < LONGEST_LINE_DAYS):
        return None
    gas  = str(node.get("title") or "").strip().casefold() == "gas"
    sold = not gas and (bool(node["isExport"]) if node.get("isExport") is not None
                        else gross < 0)
    sign = -1 if sold else 1           # a sale is a charge below nought on a statement
    units, standing = _whole(used.get("usageCost")), _whole(used.get("supplyCharge"))
    if (units is None or standing is None
            or abs(units + standing - gross) > PARTS_TOLERANCE_P):
        units = standing = None
    else:
        units = gross - standing       # so that the two add up to what was billed
    kwh = _number(used.get("quantity"))
    if str(used.get("unit") or "kWh").strip().casefold() != "kwh":
        kwh = None
    return {"kind": "gas" if gas else "sold" if sold else "bought",
            "from": _iso(first), "to": _iso(last), "pence": sign * gross,
            "kwh": None if kwh is None else round(abs(kwh), 3),
            "units_p": None if units is None else sign * units,
            "standing_p": None if standing is None else sign * standing}


def read_statement(node):
    """A statement as Octopus sends it -> what is kept of it.

    Credits, payments and charges that are not electricity or gas are left out. A
    charge that cannot be read marks the statement "odd": a period it is part of is
    never called whole, because something is missing from it.
    """
    lines, odd = [], False
    for edge in node["transactions"]["edges"]:
        tx = (edge or {}).get("node") or {}
        if (tx.get("__typename") != "Charge" or tx.get("isReversed")
                or str(tx.get("title") or "").strip().casefold() not in ("electricity", "gas")):
            continue
        line = _line(tx)
        if line is None:
            odd = True
        else:
            lines.append(line)
    out = {"issued": _date_text(node.get("issuedDate")) or _date_text(node.get("toDate")),
           "from": _date_text(node.get("fromDate")), "to": _date_text(node.get("toDate")),
           "lines": lines}
    if odd:
        out["odd"] = True
    return out


# ================================================================
# The book: every bill seen so far
# ================================================================

def new_book():
    return {"version": BOOK_VERSION, "read_at": None, "failing_since": None,
            "statements": []}


def _stamp(value):
    number = _number(value)
    return int(number) if number is not None and number > 0 else None


def open_book(data):
    """What was read back from the file, checked piece by piece. ValueError if it is no book."""
    if not isinstance(data, dict) or not isinstance(data.get("statements"), list):
        raise ValueError("not a record of bills")
    book = new_book()
    book["read_at"], book["failing_since"] = (_stamp(data.get("read_at")),
                                              _stamp(data.get("failing_since")))
    for statement in data["statements"]:
        if (not isinstance(statement, dict) or not isinstance(statement.get("lines"), list)
                or not isinstance(statement.get("issued"), str)):
            raise ValueError("a statement that cannot be read")
        for line in statement["lines"]:
            if (not isinstance(line, dict) or line.get("kind") not in KINDS
                    or _day(line.get("from")) is None or _day(line.get("to")) is None
                    or not 0 <= _day(line["to"]) - _day(line["from"]) < LONGEST_LINE_DAYS
                    or _whole(line.get("pence")) is None):
                raise ValueError("a line that cannot be read")
        book["statements"].append(statement)
    return book


def add_reading(book, nodes, now):
    """A new book with what Octopus has just sent. The old one is not changed.

    Octopus lists only its newest statements. What it lists takes the place of what
    was kept for the same stretch of time, so a bill it has withdrawn goes, and
    everything older stays. On the oldest day listed there may have been another
    statement that has just dropped off the list, so there each listed one takes the
    place of one kept, the most like it. One with no date takes the place of its equal.
    ValueError if a bill comes back with no lines at all: the old copy is then the better.
    """
    fresh = [read_statement(node) for node in nodes]
    held  = {(s["issued"], s.get("from"), s.get("to")) for s in book["statements"] if s["lines"]}
    if any(not node["transactions"]["edges"] and (s["issued"], s["from"], s["to"]) in held
           for node, s in zip(nodes, fresh)):
        # A charge that is taken back still comes, marked as reversed. None at all is no answer.
        raise ValueError("a bill that has lost all its lines")
    said  = [(s["lines"], s.get("odd")) for s in fresh]
    kept  = [s for s in book["statements"]
             if s["issued"] or (s["lines"], s.get("odd")) not in said]
    dated = [s["issued"] for s in fresh if s["issued"]]
    if dated:
        oldest = min(dated)
        kept = [s for s in kept if s["issued"] <= oldest]
        for new in fresh:
            same = [s for s in kept if new["issued"] == oldest
                    and all(s.get(key) == new[key] for key in ("issued", "from", "to"))]
            if same:
                kept.remove(max(same, key=lambda s: sum(x in new["lines"] for x in s["lines"])))
    fresh = [s for s in fresh if s["lines"] or s.get("odd")]
    return {"version": BOOK_VERSION, "read_at": int(now), "failing_since": None,
            "statements": fresh + kept}


def note_failure(book, now):
    """A new book that says since when Octopus has not been read. The bills stay."""
    return dict(book, failing_since=book.get("failing_since") or int(now))


def read_lately(book, now):
    """Has Octopus been read within the day? A time in the future is a clock that has been
    put back, and does not count."""
    read_at = book.get("read_at")
    return read_at is not None and 0 <= now - read_at < READ_EVERY_S


# ================================================================
# From statements to billing periods
# ================================================================

def billed_lines(statements):
    """(counted, older, first_on): the lines that count, the lines a later statement has
    taken the place of, and which statement first billed each day.

    A line comes as (line, first day, last day, odd, number of its statement), the newest
    statement being 0. Where two statements bill the same days of one kind, the later one's
    line counts. `first_on` is {kind: {day: number}}.
    """
    counted, older = [], []
    taken, first_on = {kind: set() for kind in KINDS}, {kind: {} for kind in KINDS}
    # Newest first. Two issued on one day keep Octopus's own order, newest first.
    order = sorted(statements, key=lambda s: s.get("issued") or "", reverse=True)
    for number, statement in enumerate(order):
        mine = []
        for line in statement["lines"]:
            first, last = _day(line["from"]), _day(line["to"])
            free = taken[line["kind"]].isdisjoint(range(first, last + 1))
            (counted if free else older).append(
                (line, first, last, bool(statement.get("odd")), number))
            mine.append((line["kind"], range(first, last + 1)))
        for kind, days in mine:
            taken[kind].update(days)
            first_on[kind].update(dict.fromkeys(days, number))
    return counted, older, first_on


def _lost(counted, older):
    """[(kind, first day, last day)]: days that only a line no longer counted was for.
    Octopus billed them, then billed other days of the same line again."""
    covered = {kind: set() for kind in KINDS}
    for line, first, last, _odd, _number in counted:
        covered[line["kind"]].update(range(first, last + 1))
    out = []
    for line, first, last, _odd, _number in older:
        begun = None
        for day in range(first, last + 2):
            if day <= last and day not in covered[line["kind"]]:
                begun = day if begun is None else begun
            elif begun is not None:
                out.append((line["kind"], begun, day - 1))
                begun = None
    return out


def _much_less(mine, older):
    """Has a line taken the place of a charge more than twice its size? Octopus reverses a
    charge that it makes again, and a reversed one is not here. So the small one is more
    likely to be a correction, to be added to the other, than the charge itself. The
    standing charge is judged by itself as well: a bill made again has it again, whatever
    became of the units, and a correction of the units has not. Where either charge came
    without its parts, only the sums are compared."""
    was = {}
    for line, first, last, _odd, number in older:
        was.setdefault((line["kind"], number), []).append((line, first, last))
    for (kind, _number), lines in was.items():
        now = [x[0] for x in mine if x[0]["kind"] == kind
               and any(x[1] <= last and first <= x[2] for _line, first, last in lines)]
        for field in ("pence", "standing_p"):
            new, old = _total(now, field), _total([x[0] for x in lines], field)
            if new is not None and old is not None and 2 * new < old:
                return True
    return False


def _inside_one_bill(day, first_on):
    """Was every kind that goes on past this day billed, on both sides of it, by one and the
    same statement? Then a price changed on it, and no bill ended. It goes by the statement
    that billed each day first, so a bill made again in part is not cut either."""
    same = []
    for on, days in first_on:
        at = bisect_right(days, day)
        if 0 < at < len(days):
            same.append(on[days[at - 1]] == on[days[at]])
    return bool(same) and all(same)


def _end_to_end(spans, first, last):
    """The spans run from first to last with no gap and no overlap. The same span twice
    is two charges for the same days, not an overlap."""
    want = first
    for a, b in sorted(set(spans)):
        if a != want:
            return False
        want = b + 1
    return want == last + 1


def periods(statements):
    """The billing periods, newest first:
    [{"first", "last", "whole", "waiting", "lines": {kind: [line, ...]}}], days as numbers."""
    lines, older, first_on = billed_lines(statements)
    if not lines:
        return []
    lost     = _lost(lines, older)
    first_on = [(on, sorted(on)) for on in first_on.values()]
    begins, ends = {}, {}
    for kind, first, last in [(x[0]["kind"], x[1], x[2]) for x in lines] + lost:
        begins[kind] = min(first, begins.get(kind, first))
        ends.setdefault(kind, set()).add(last)
    final  = {kind: max(days) for kind, days in ends.items()}
    newest = max(final.values())
    gone   = {kind for kind, last in final.items() if newest - last > GONE_AFTER_DAYS}

    def expected(day):
        """The kinds that have a bill for this day, or will have one."""
        return [kind for kind in final if begins[kind] <= day
                and not (kind in gone and day > final[kind])]

    cuts = [day for day in sorted(set().union(*ends.values()))
            if all(day in ends[kind] for kind in expected(day))
            and not _inside_one_bill(day, first_on)]
    out, before = [], None
    for cut in cuts + [None]:
        after, upto = before or 0, newest if cut is None else cut
        mine  = [x for x in lines if after < x[2] <= upto]
        holes = [x for x in lost if after < x[2] <= upto]
        less  = _much_less(mine, [x for x in older if after < x[2] <= upto])
        before = upto
        if not mine:
            continue
        first = min(x[1] for x in mine + holes)
        last  = max(x[2] for x in mine + holes)
        spans = {kind: [(x[1], x[2]) for x in mine if x[0]["kind"] == kind] for kind in KINDS}
        # A kind is wanted from the day it first had a line. In the oldest period every kind
        # on record has to be there from the start: the oldest statement in the list may be
        # the gas alone, its electricity on one before it.
        since = {kind: first if not out else max(first, begins[kind]) for kind in final}
        whole = (cut is not None and not less and not any(x[3] for x in mine)
                 and all(_end_to_end(spans[kind], since[kind],
                                     min(last, final[kind]) if kind in gone else last)
                         for kind in final if since[kind] <= last
                         and not (kind in gone and first > final[kind])))
        billed = {kind: max([b for _a, b in spans[kind]] + [x[2] for x in holes if x[0] == kind],
                            default=0) for kind in KINDS}
        out.append({
            "first": first, "last": last, "whole": whole,
            "waiting": [kind for kind in KINDS if kind in expected(last) and billed[kind] < last],
            "lines": {kind: [x[0] for x in mine if x[0]["kind"] == kind]
                      for kind in KINDS if spans[kind]}})
    return out[::-1]


# ================================================================
# The answer
# ================================================================

def our_sum(rows, kind, lines):
    """What the plugin's own settled days come to for the days of these lines.

    {"gbp", "days", "missing"}: `days` are counted, `missing` are not settled here or
    not on record. With any missing there is no sum: part of one beside a whole bill
    would read as a mistake in one of them.
    """
    days = set()
    for line in lines:
        days.update(range(_day(line["from"]), _day(line["to"]) + 1))
    pence = counted = 0
    for day in days:
        row   = rows.get(_iso(day)) or {}
        parts = [_number(row.get(field)) for field in OUR_FIELDS[kind]]
        if row.get("cost_settled") and None not in parts:
            pence   += sum(int(round(part * 100)) for part in parts)
            counted += 1
    missing = len(days) - counted
    return {"gbp": None if missing else pence / 100, "days": counted, "missing": missing}


def _total(lines, field):
    values = [_number(line.get(field)) for line in lines]
    return None if None in values else sum(values)


def _pounds(pence):
    return None if pence is None else round(pence) / 100


def credits_paid(keys):
    """[(day, pence)] from the free-hour record's keys, 'YYYY-MM-DD|pence|reason'."""
    out = []
    for key in keys or []:
        parts = str(key).split("|")
        day, pence = _day(parts[0]), _whole(parts[1]) if len(parts) == 3 else None
        if day is not None and pence is not None:
            out.append((day, pence))
    return out


def reply(book, records, credit_keys):
    """What /api/bills answers. `records` are the rows of daily_history.json, and
    `credit_keys` the credits for free hours the plugin has matched. With none at all it is
    not known whether there were any: the record may be missing or damaged."""
    rows    = {r["date"]: r for r in records if isinstance(r, dict) and r.get("date")}
    credits = credits_paid(credit_keys) or None
    out = []
    for period in periods(book["statements"]):
        lines = {}
        for kind, mine in period["lines"].items():
            kwh = _total(mine, "kwh")
            lines[kind] = {"gbp": _pounds(_total(mine, "pence")),
                           "kwh": None if kwh is None else round(kwh, 1),
                           "units_gbp": _pounds(_total(mine, "units_p")),
                           "standing_gbp": _pounds(_total(mine, "standing_p")),
                           "ours": our_sum(rows, kind, mine)}
        out.append({"from": _iso(period["first"]), "to": _iso(period["last"]),
                    "whole": period["whole"], "waiting": period["waiting"], "lines": lines,
                    "credits_gbp": None if credits is None else sum(
                        pence for day, pence in credits
                        if period["first"] <= day <= period["last"]) / 100})
    return {"read_at": book.get("read_at"), "failing_since": book.get("failing_since"),
            "bills": out}
