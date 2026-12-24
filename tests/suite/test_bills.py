#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_bills.py
# Description: What Octopus really billed (/api/bills): closed statements into billing
#              periods, the plugin's own sums beside them, the daily read on a worker,
#              the owner-only file, and that nothing which decides can see any of it.
# Author:      CliveS & Claude Opus 5.6
# Date:        24-12-2026
# Version:     1.0
#
# The replies here are built to the shape Octopus answers this query with (dates as
# YYYY-MM-DD with the last day counted, pence as text, a sale below nought). The plugin
# itself had never made the call when they were written. Every date and figure is made up.

import ast
import glob
import http.client
import json
import os
import shutil
import stat
import tempfile
import threading
import time
import unittest
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

from test_concurrency import _mk_plugin        # the shared stand-in for Indigo and a tick
import plugin                                   # noqa: E402
import bills                                    # noqa: E402
import octopus_api                              # noqa: E402
import web_dashboard                            # noqa: E402

NOW     = 1_800_000_000
SECRETS = ("A-SECRET01", "STATEMENT-ID-7", "CHARGE-ID-9", "1234567890123")


# ---- Octopus's own shape -------------------------------------------------------

def charge(kind, first, last, pence, kwh=100, units=None, standing=None, **more):
    """One charge line. `pence` is what the reader of the bill sees; a sale goes in as
    a charge below nought, as Octopus has it."""
    sold  = kind == "sold"
    gross = -pence if sold else pence
    if units is None:
        standing = 0 if sold else 30
        units = gross - standing
    node = {"__typename": "Charge", "id": "CHARGE-ID-9", "postedDate": last,
            "title": "Gas" if kind == "gas" else "Electricity", "isReversed": False,
            "isExport": None if kind == "gas" else sold,
            "amounts": {"grossDetails": {"amount": str(gross)}, "taxDetails": {"amount": "1"}},
            "consumption": {"startDate": first, "endDate": last, "quantity": str(kwh),
                            "unit": "kWh", "usageCost": units, "supplyCharge": standing}}
    node.update(more)
    return node


def statement(issued, *charges, more=(), **changes):
    out = {"__typename": "StatementType", "id": "STATEMENT-ID-7", "billType": "PERIODIC",
           "fromDate": "2026-01-01", "toDate": issued, "issuedDate": issued,
           "status": "CLOSED", "isFinal": False, "openingBalance": 100, "closingBalance": 200,
           "totalCharges": {"grossTotal": 1}, "totalCredits": {"grossTotal": 1},
           "transactions": {"pageInfo": {"hasNextPage": False},
                            "edges": [{"node": c} for c in tuple(charges) + tuple(more)]}}
    out.update(changes)
    return out


def month(issued, first, last, bought=1000, sold=300, gas=500, **changes):
    """An ordinary statement: one line of each kind for the same days."""
    lines = [charge(k, first, last, p) for k, p in
             (("bought", bought), ("sold", sold), ("gas", gas)) if p is not None]
    return statement(issued, *lines, **changes)


JUN = month("2026-07-02", "2026-06-01", "2026-06-30")
JUL = month("2026-08-02", "2026-07-01", "2026-07-31", 1100, 310, 510)
AUG = month("2026-09-02", "2026-08-01", "2026-08-31", 1200, 320, 520)
SEP = month("2026-10-02", "2026-09-01", "2026-09-30", 1300, 330, 530)


def book_of(*nodes):
    return bills.add_reading(bills.new_book(), list(nodes), NOW)


def spans(book):
    """[(first, last, whole, waiting)], newest first."""
    return [(bills._iso(p["first"]), bills._iso(p["last"]), p["whole"], p["waiting"])
            for p in bills.periods(book["statements"])]


def row(day, elec=1.0, standing=0.5, sold=0.25, gas=2.0, gas_standing=0.3, settled=True):
    return {"date": day, "elec_unit_cost_gbp": elec, "elec_standing_gbp": standing,
            "export_revenue_gbp": sold, "gas_unit_cost_gbp": gas,
            "gas_standing_gbp": gas_standing, "cost_settled": settled}


def rows(first, last, **kw):
    day, out = date.fromisoformat(first), []
    while day <= date.fromisoformat(last):
        out.append(row(day.isoformat(), **kw))
        day += timedelta(days=1)
    return out


# ================================================================
# Statements into billing periods
# ================================================================

class TestPeriods(unittest.TestCase):

    def test_ordinary_months_are_one_period_each_newest_first(self):
        self.assertEqual(spans(book_of(AUG, JUL, JUN)), [
            ("2026-08-01", "2026-08-31", True, []),
            ("2026-07-01", "2026-07-31", True, []),
            ("2026-06-01", "2026-06-30", True, [])])

    def test_three_stretches_of_electricity_and_one_of_gas_are_one_period(self):
        aug = statement("2026-09-02",
                        charge("bought", "2026-08-01", "2026-08-06", 100, 10),
                        charge("bought", "2026-08-07", "2026-08-18", 200, 20),
                        charge("bought", "2026-08-19", "2026-08-31", 40, 4),
                        charge("sold", "2026-08-01", "2026-08-31", 70, 7),
                        charge("gas", "2026-08-01", "2026-08-31", 500, 50))
        book = book_of(aug, JUL)
        self.assertEqual(spans(book)[0], ("2026-08-01", "2026-08-31", True, []))
        bought = bills.reply(book, [], [])["bills"][0]["lines"]["bought"]
        self.assertEqual((bought["gbp"], bought["kwh"]), (3.40, 34.0))

    def test_a_new_price_for_every_kind_on_one_day_does_not_cut_the_bill(self):
        """In the middle of a bill, and the clocks go forward in it as well."""
        def stretches(kind, *pence):
            days = (("2031-03-08", "2031-03-31"), ("2031-04-01", "2031-04-07"))
            return [charge(kind, a, b, p) for (a, b), p in zip(days, pence)]
        feb    = month("2031-03-11", "2031-02-08", "2031-03-07")
        bought, sold, gas = (stretches("bought", 6000, 12000), stretches("sold", 2000, 4000),
                             stretches("gas", 5000, 9000))
        mar    = ("2031-03-08", "2031-04-07", True, [])
        before = ("2031-02-08", "2031-03-07", True, [])
        one    = book_of(statement("2031-04-11", *bought, *sold, *gas), feb)
        self.assertEqual(spans(one), [mar, before])
        got = bills.reply(one, [], [])["bills"][0]["lines"]
        self.assertEqual({k: v["gbp"] for k, v in got.items()},
                         {"bought": 180.0, "sold": 60.0, "gas": 140.0})
        # The gas on a statement of its own, and one kind's bill made again in part.
        late = statement("2031-04-24", *gas)
        electricity = statement("2031-04-11", *bought, *sold)
        self.assertEqual(spans(book_of(late, electricity, feb)), [mar, before])
        self.assertEqual(spans(book_of(electricity, feb)), [mar[:2] + (False, ["gas"]), before])
        for again in (bought[0], bought[1], gas[0]):
            self.assertEqual(spans(book_of(statement("2031-04-29", again), late, electricity, feb)),
                             [mar, before])
        # A kind that starts or stops on that very day does not cut it either.
        starts = statement("2031-04-11", *bought, sold[1], *gas)
        self.assertEqual([s[:2] for s in spans(book_of(starts, month(
            "2031-03-11", "2031-02-08", "2031-03-07", sold=None)))], [mar[:2], before[:2]])
        stops = statement("2031-04-11", *bought, *sold, gas[0])
        self.assertEqual([s[:2] for s in spans(book_of(stops, feb))], [mar[:2], before[:2]])

    def test_three_prices_in_a_house_with_no_gas_are_one_bill(self):
        """The clocks go back in the second stretch, and no day is lost or counted twice."""
        lines = [charge(k, a, b, 100) for k in ("bought", "sold") for a, b in
                 (("2031-10-12", "2031-10-23"), ("2031-10-24", "2031-11-01"),
                  ("2031-11-02", "2031-11-11"))]
        book = book_of(statement("2031-11-15", *lines))
        self.assertEqual(spans(book), [("2031-10-12", "2031-11-11", True, [])])
        ours = bills.reply(book, rows("2031-10-12", "2031-11-11"), [])["bills"][0]["lines"]["bought"]["ours"]
        self.assertEqual(ours, {"gbp": 46.5, "days": 31, "missing": 0})

    def test_bills_stay_apart_when_the_gas_for_two_of_them_comes_on_one_statement(self):
        a, b = (month(*days, gas=None) for days in
                (("2026-08-02", "2026-07-01", "2026-07-31"), ("2026-09-02", "2026-08-01", "2026-08-31")))
        gas = statement("2026-09-09", charge("gas", "2026-07-01", "2026-07-31", 500),
                        charge("gas", "2026-08-01", "2026-08-31", 520))
        self.assertEqual(spans(book_of(gas, b, a)), [("2026-08-01", "2026-08-31", True, []),
                                                     ("2026-07-01", "2026-07-31", True, [])])

    def test_bills_stay_apart_when_two_of_them_are_made_again_on_one_statement(self):
        both = statement("2026-09-15", *[charge(k, a, b, 700) for k in bills.KINDS for a, b in
                                         (("2026-07-01", "2026-07-31"), ("2026-08-01", "2026-08-31"))])
        self.assertEqual(spans(book_of(both, AUG, JUL)), [("2026-08-01", "2026-08-31", True, []),
                                                          ("2026-07-01", "2026-07-31", True, [])])

    def test_a_kind_that_begins_later_is_wanted_from_its_first_day_only(self):
        """Panels fitted in the middle of a bill: the bills before it had nothing to sell."""
        june, july = (month(*days, sold=None) for days in
                      (("2026-07-02", "2026-06-01", "2026-06-30"), ("2026-08-02", "2026-07-01", "2026-07-31")))
        aug = statement("2026-09-02", charge("bought", "2026-08-01", "2026-08-31", 100),
                        charge("sold", "2026-08-10", "2026-08-31", 100),
                        charge("gas", "2026-08-01", "2026-08-31", 100))
        self.assertEqual([s[2:] for s in spans(book_of(SEP, aug, july, june))],
                         # The oldest on record may have had its sale on a statement not listed.
                         [(True, []), (True, []), (True, []), (False, [])])

    def test_gas_that_comes_later_is_waited_for_and_then_joins(self):
        """The electricity closes with no gas, and the gas for the same days comes alone on
        the next statement."""
        electricity = month("2026-09-04", "2026-08-01", "2026-08-31", gas=None)
        before = book_of(electricity, JUL)
        self.assertEqual(spans(before), [("2026-08-01", "2026-08-31", False, ["gas"]),
                                         ("2026-07-01", "2026-07-31", True, [])])
        self.assertNotIn("gas", bills.reply(before, [], [])["bills"][0]["lines"])
        gas   = statement("2026-09-12", charge("gas", "2026-08-01", "2026-08-31", 520))
        after = bills.add_reading(before, [gas, electricity, JUL], NOW + 1)
        self.assertEqual(spans(after)[0], ("2026-08-01", "2026-08-31", True, []))
        self.assertEqual(len(spans(after)), 2)

    def test_an_account_with_no_gas_or_that_only_buys_needs_no_gas_or_sale(self):
        no_gas = month("2026-09-02", "2026-08-01", "2026-08-31", gas=None)
        self.assertEqual(spans(book_of(no_gas)), [("2026-08-01", "2026-08-31", True, [])])
        buys = month("2026-09-02", "2026-08-01", "2026-08-31", gas=None, sold=None)
        self.assertEqual(spans(book_of(buys)), [("2026-08-01", "2026-08-31", True, [])])
        self.assertEqual(list(bills.reply(book_of(buys), [], [])["bills"][0]["lines"]), ["bought"])

    def test_gas_alone_at_the_start_of_the_record_is_never_a_whole_bill(self):
        """The oldest statement Octopus lists may be the gas whose electricity was on the
        one before it. Its period closes, so that it is not joined to the next."""
        gas = statement("2026-07-03", charge("gas", "2026-06-01", "2026-06-30", 500))
        self.assertEqual(spans(book_of(AUG, JUL, gas)), [
            ("2026-08-01", "2026-08-31", True, []), ("2026-07-01", "2026-07-31", True, []),
            ("2026-06-01", "2026-06-30", False, [])])

    def test_a_reversed_charge_is_left_out(self):
        wrong = charge("gas", "2026-08-01", "2026-08-31", 9999, isReversed=True)
        aug = statement("2026-09-02", charge("bought", "2026-08-01", "2026-08-31", 100), wrong,
                        charge("gas", "2026-08-01", "2026-08-31", 500))
        self.assertEqual(bills.reply(book_of(aug), [], [])["bills"][0]["lines"]["gas"]["gbp"], 5.0)

    def test_a_bill_made_again_counts_once_and_the_later_one_wins(self):
        again = month("2026-09-15", "2026-08-01", "2026-08-31", 1250, 320, 520)
        for order in ([again, AUG, JUL], [JUL, AUG, again]):
            got = bills.reply(book_of(*order), [], [])["bills"]
            self.assertEqual([b["from"] for b in got], ["2026-08-01", "2026-07-01"])
            self.assertEqual(got[0]["lines"]["bought"]["gbp"], 12.50)
            self.assertTrue(got[0]["whole"])

    def test_which_bill_is_the_later_goes_by_the_day_it_was_issued(self):
        first = month("2026-09-02", "2026-08-01", "2026-08-31", 1100, 320, 520, toDate="2026-09-20")
        again = month("2026-09-15", "2026-08-01", "2026-08-31", 1200, 320, 520, toDate="2026-08-31")
        for order in ([again, first, JUL], [JUL, first, again]):
            got = bills.reply(book_of(*order), [], [])["bills"]
            self.assertEqual(got[0]["lines"]["bought"]["gbp"], 12.00)

    def test_a_later_bill_for_part_of_the_days_leaves_the_period_not_whole(self):
        part = statement("2026-09-15", charge("bought", "2026-08-01", "2026-08-10", 90))
        self.assertEqual(spans(book_of(part, AUG, JUL))[0],
                         ("2026-08-01", "2026-08-31", False, []), "it was all billed once")
        # The next bill is a period of its own, not joined to this one.
        self.assertEqual(spans(book_of(SEP, part, AUG, JUL)), [
            ("2026-09-01", "2026-09-30", True, []), ("2026-08-01", "2026-08-31", False, []),
            ("2026-07-01", "2026-07-31", True, [])])

    def test_part_of_the_days_billed_again_for_every_kind_is_not_a_bill_of_its_own(self):
        for first, last in (("2026-08-01", "2026-08-10"), ("2026-08-11", "2026-08-22"),
                            ("2026-08-22", "2026-08-31")):
            part = month("2026-09-15", first, last, 90, 9, 50)
            self.assertEqual(spans(book_of(part, AUG, JUL)), [
                ("2026-08-01", "2026-08-31", False, []), ("2026-07-01", "2026-07-31", True, [])],
                (first, last))

    def test_a_line_pushed_out_still_hides_the_older_ones_under_it(self):
        """Three bills for August, the newest for ten days only: what the oldest said of the
        other days does not come back."""
        oldest = statement("2026-09-02", charge("bought", "2026-08-01", "2026-08-10", 10),
                           charge("bought", "2026-08-11", "2026-08-31", 777))
        middle = statement("2026-09-10", charge("bought", "2026-08-01", "2026-08-31", 1000))
        newest = statement("2026-09-15", charge("bought", "2026-08-01", "2026-08-10", 300))
        got = bills.reply(book_of(newest, middle, oldest), [], [])["bills"]
        self.assertEqual([(b["whole"], b["lines"]["bought"]["gbp"]) for b in got], [(False, 3.0)])

    def test_a_small_correction_that_takes_the_place_of_a_charge_is_not_a_whole_bill(self):
        small = statement("2026-10-02", charge("bought", "2026-08-01", "2026-08-31", 50),
                          *[charge(k, "2026-09-01", "2026-09-30", p) for k, p in
                            (("bought", 1300), ("sold", 330), ("gas", 530))])
        got = bills.reply(book_of(small, AUG, JUL), [], [])["bills"]
        self.assertEqual([(b["from"], b["whole"], b["waiting"], b["lines"]["bought"]["gbp"])
                          for b in got], [("2026-09-01", True, [], 13.0),
                                          ("2026-08-01", False, [], 0.5),
                                          ("2026-07-01", True, [], 11.0)])
        # The charge it corrects may be in stretches, none of them twice the correction.
        split = statement("2026-09-02", *[charge("bought", a, b, 60) for a, b in
                                          (("2026-08-01", "2026-08-10"), ("2026-08-11", "2026-08-22"),
                                           ("2026-08-23", "2026-08-31"))])
        fix = statement("2026-10-02", charge("bought", "2026-08-01", "2026-08-31", 50))
        self.assertEqual(spans(book_of(fix, split)), [("2026-08-01", "2026-08-31", False, [])])
        # With the first charge reversed, the small one is the charge.
        gone = month("2026-09-02", "2026-08-01", "2026-08-31")
        gone["transactions"]["edges"][0]["node"]["isReversed"] = True
        self.assertTrue(spans(book_of(small, gone, JUL))[1][2])

    def test_a_later_charge_with_no_standing_charge_is_not_the_bill_made_again(self):
        """It may come to more than half of the first and still be a correction to it. A bill
        made again has the standing charge again, so at any sum over half it is whole."""
        aug = month("2026-09-02", "2026-08-01", "2026-08-31", 1200, 320, 1200)
        for kind in ("bought", "gas"):
            def later(pence, standing):
                return statement("2026-09-15", charge(kind, "2026-08-01", "2026-08-31", pence,
                                                      units=pence - standing, standing=standing))
            got = {(pence, standing): spans(book_of(later(pence, standing), aug, JUL))[0]
                   for pence in (700, 1190) for standing in (0, 30)}
            self.assertEqual(got, {k: ("2026-08-01", "2026-08-31", k[1] == 30, []) for k in got}, kind)
            # Parts that do not come to the charge say nothing either way.
            unsure = statement("2026-09-15", charge(kind, "2026-08-01", "2026-08-31", 700,
                                                    units=None, standing=None, consumption={
                "startDate": "2026-08-01", "endDate": "2026-08-31", "quantity": "9", "unit": "kWh"}))
            self.assertTrue(spans(book_of(unsure, aug, JUL))[0][2], kind)

    def test_two_charges_for_the_same_days_on_one_statement_both_count(self):
        aug = statement("2026-09-02", charge("bought", "2026-08-01", "2026-08-31", 100, 10),
                        charge("bought", "2026-08-01", "2026-08-31", 40, 4))
        got = bills.reply(book_of(aug), rows("2026-08-01", "2026-08-31"), [])["bills"][0]
        self.assertTrue(got["whole"])
        self.assertEqual(got["lines"]["bought"]["gbp"], 1.40)
        self.assertEqual(got["lines"]["bought"]["ours"], {"gbp": 46.5, "days": 31, "missing": 0})

    def test_a_gap_makes_the_period_not_whole_and_waits_for_nothing(self):
        aug = statement("2026-09-02", charge("bought", "2026-08-01", "2026-08-10", 100),
                        charge("bought", "2026-08-12", "2026-08-31", 200),
                        charge("gas", "2026-08-01", "2026-08-31", 500))
        self.assertEqual(spans(book_of(aug)), [("2026-08-01", "2026-08-31", False, [])])

    def test_a_charge_that_cannot_be_read_spoils_its_own_period_only(self):
        for spoilt in (
                charge("gas", "2026-08-01", "2026-08-31", 500, amounts=None),
                charge("gas", "2026-08-01", "2026-08-31", 500, amounts={"grossDetails": {"amount": "x"}}),
                charge("gas", "2026-08-31", "2026-08-01", 500),
                charge("gas", "2026-07-31T23:00:00Z", "2026-08-31", 500),
                charge("gas", "0001-01-01", "9999-12-31", 500),
                charge("gas", "2026-08-01", "2026-08-31", 500, consumption=None)):
            aug = statement("2026-09-02", charge("bought", "2026-08-01", "2026-08-31", 100), spoilt)
            got = spans(book_of(aug, JUL))
            self.assertFalse(got[0][2], spoilt)
            self.assertNotIn("gas", bills.reply(book_of(aug, JUL), [], [])["bills"][0]["lines"], spoilt)
            self.assertEqual(got[-1], ("2026-07-01", "2026-07-31", True, []), spoilt)
        # Where nothing else would show it, the mark alone does.
        alone = statement("2026-09-02", charge("bought", "2026-08-01", "2026-08-31", 100),
                          charge("bought", None, None, 55))
        self.assertEqual(spans(book_of(alone)), [("2026-08-01", "2026-08-31", False, [])])

    def test_a_charge_for_more_days_than_any_bill_has_is_not_read(self):
        """Each day of a line is counted, so one from the year 1 to 9999 held up every
        request for seconds. A year caught up on in one go is still read."""
        first = date(2030, 1, 1)
        for days, read in ((365, 1), (bills.LONGEST_LINE_DAYS, 1), (bills.LONGEST_LINE_DAYS + 1, 0)):
            last = (first + timedelta(days=days - 1)).isoformat()
            kept = bills.read_statement(statement("2031-06-02", charge("gas", first.isoformat(), last, 500)))
            self.assertEqual((len(kept["lines"]), kept.get("odd", False)), (read, not read), days)

    def test_a_kind_that_has_left_the_account_is_not_waited_for_for_ever(self):
        months, first = [], date(2026, 7, 1)
        for n in range(6):
            last = first + timedelta(days=29)
            months.append(month(last.isoformat(), first.isoformat(), last.isoformat(),
                                gas=500 if n == 0 else None))
            first = last + timedelta(days=1)
        self.assertEqual([s[2:] for s in spans(book_of(*months[::-1]))], [(True, [])] * 6)
        # A month or two without gas is gas that is late.
        self.assertEqual([s[3] for s in spans(book_of(*months[:3][::-1]))], [["gas"], []])
        # Nor waited for in the bill in the middle of which it left.
        months[0]["transactions"]["edges"][2]["node"]["consumption"]["endDate"] = "2026-07-12"
        self.assertEqual([s[2:] for s in spans(book_of(*months[::-1]))], [(True, [])] * 6)

    def test_nothing_billed_is_no_period(self):
        self.assertEqual(bills.reply(book_of(), [], []),
                         {"read_at": NOW, "failing_since": None, "bills": []})

    def test_credits_payments_and_other_charges_are_not_lines(self):
        more = [{"__typename": "Credit", "title": "Electricity", "amounts": {"grossDetails": {"amount": "5"}}},
                {"__typename": "Payment", "title": "Gas", "amounts": {"grossDetails": {"amount": "5"}}},
                charge("bought", "2026-08-01", "2026-08-31", 77, title="Boiler cover")]
        aug = statement("2026-09-02", charge("bought", "2026-08-01", "2026-08-31", 100), more=more)
        got = bills.reply(book_of(aug), [], [])["bills"][0]
        self.assertEqual((got["whole"], got["lines"]["bought"]["gbp"]), (True, 1.0))


class TestTheParts(unittest.TestCase):

    def _bought(self, **kw):
        aug = statement("2026-09-02", charge("bought", "2026-08-01", "2026-08-31", 1000, **kw))
        return bills.reply(book_of(aug), [], [])["bills"][0]["lines"]["bought"]

    def test_units_and_standing_charge_add_up_to_what_was_billed(self):
        got = self._bought(units=900, standing=100)
        self.assertEqual((got["units_gbp"], got["standing_gbp"], got["gbp"]), (9.0, 1.0, 10.0))
        got = self._bought(units=901, standing=100)            # rounded each by itself
        self.assertEqual((got["units_gbp"], got["standing_gbp"]), (9.0, 1.0))

    def test_a_part_of_a_penny_is_rounded_and_not_cut_off(self):
        got = self._bought(amounts={"grossDetails": {"amount": "1000.6"}}, units="900.6", standing="100")
        self.assertEqual((got["gbp"], got["units_gbp"]), (10.01, 9.01))

    def test_parts_that_do_not_come_to_the_charge_are_not_sent(self):
        for kw in ({"units": 850, "standing": 95}, {"units": 1000, "standing": None}):
            got = self._bought(**kw)
            self.assertEqual((got["units_gbp"], got["standing_gbp"], got["gbp"]), (None, None, 10.0))

    def test_a_sale_is_above_nought_and_its_direction_can_come_from_the_sign(self):
        sold = charge("sold", "2026-08-01", "2026-08-31", 700, -55, isExport=None)
        got = bills.reply(book_of(statement("2026-09-02", sold)), [], [])["bills"][0]["lines"]
        self.assertEqual(list(got), ["sold"])
        self.assertEqual((got["sold"]["gbp"], got["sold"]["kwh"], got["sold"]["units_gbp"]), (7.0, 55.0, 7.0))

    def test_a_quantity_that_is_not_kwh_is_not_called_kwh(self):
        line = charge("gas", "2026-08-01", "2026-08-31", 500, 20)
        line["consumption"]["unit"] = "m3"
        got = bills.reply(book_of(statement("2026-09-02", line)), [], [])["bills"][0]
        self.assertIsNone(got["lines"]["gas"]["kwh"])


# ================================================================
# The plugin's own sums beside them
# ================================================================

class TestOurs(unittest.TestCase):

    def _ours(self, records):
        return {k: v["ours"] for k, v in
                bills.reply(book_of(AUG), records, [])["bills"][0]["lines"].items()}

    def test_each_kind_is_summed_over_the_bills_own_days(self):
        got = self._ours(rows("2026-07-15", "2026-09-15"))
        self.assertEqual(got, {"bought": {"gbp": 46.50, "days": 31, "missing": 0},
                               "sold":   {"gbp": 7.75, "days": 31, "missing": 0},
                               "gas":    {"gbp": 71.30, "days": 31, "missing": 0}})

    def test_whole_pence_are_added_not_floats(self):
        got = self._ours(rows("2026-08-01", "2026-08-31", elec=0.58, standing=0.35))
        self.assertEqual(got["bought"]["gbp"], 28.83)

    def test_a_day_not_settled_is_missing_and_there_is_no_smaller_sum(self):
        records = rows("2026-08-01", "2026-08-31")
        records[4]["cost_settled"] = False
        self.assertEqual(self._ours(records)["bought"], {"gbp": None, "days": 30, "missing": 1})

    def test_a_day_with_no_row_or_with_a_blank_is_missing_for_that_kind_only(self):
        records = rows("2026-08-01", "2026-08-31")
        records[0]["gas_unit_cost_gbp"] = None
        got = self._ours(records)
        self.assertEqual((got["gas"]["gbp"], got["gas"]["missing"]), (None, 1))
        self.assertEqual(got["bought"]["missing"], 0)
        self.assertEqual(self._ours(records[1:])["sold"], {"gbp": None, "days": 30, "missing": 1})
        self.assertEqual(self._ours([])["sold"], {"gbp": None, "days": 0, "missing": 31})

    def test_free_hour_credits_are_by_the_day_paid_first_and_last_day_included(self):
        keys = ["2026-07-31|100|X", "2026-08-01|200|X", "2026-08-31|7|X", "2026-09-01|900|X",
                "rubbish", "2026-08-05|x|X"]
        self.assertEqual(bills.reply(book_of(AUG), [], keys)["bills"][0]["credits_gbp"], 2.07)
        self.assertEqual(bills.reply(book_of(AUG), [], ["2026-07-01|9|X"])["bills"][0]["credits_gbp"], 0.0)

    def test_with_no_credit_on_record_what_was_credited_is_not_known(self):
        for keys in (None, [], ["rubbish"]):
            self.assertIsNone(bills.reply(book_of(AUG), [], keys)["bills"][0]["credits_gbp"], keys)


# ================================================================
# The book
# ================================================================

class TestBook(unittest.TestCase):

    def test_bills_older_than_octopus_lists_are_kept(self):
        book  = book_of(JUL, JUN)
        later = bills.add_reading(book, [AUG, JUL], NOW + 5)
        self.assertEqual([s[0] for s in spans(later)], ["2026-08-01", "2026-07-01", "2026-06-01"])
        self.assertEqual(len(later["statements"]), 3)
        self.assertEqual(len(book["statements"]), 2, "the old book is not changed")

    def test_a_bill_octopus_has_withdrawn_goes(self):
        book = book_of(AUG, JUL, JUN)
        self.assertEqual([s[0] for s in spans(bills.add_reading(book, [JUL, JUN], NOW))],
                         ["2026-07-01", "2026-06-01"])

    def test_an_empty_answer_takes_nothing_away(self):
        self.assertEqual(len(bills.add_reading(book_of(AUG, JUL), [], NOW)["statements"]), 2)

    def test_a_bill_that_comes_back_with_no_lines_at_all_is_an_answer_not_to_be_trusted(self):
        """A reversed charge still comes, marked as reversed. None at all is a broken reply."""
        bare = dict(JUL, transactions={"pageInfo": {"hasNextPage": False}, "edges": []})
        with self.assertRaises(ValueError):
            bills.add_reading(book_of(AUG, JUL, JUN), [AUG, bare, JUN], NOW)
        undone = month("2026-08-02", "2026-07-01", "2026-07-31")
        for edge in undone["transactions"]["edges"]:
            edge["node"]["isReversed"] = True
        self.assertEqual(len(bills.add_reading(book_of(AUG, JUL, JUN), [AUG, undone, JUN],
                                               NOW)["statements"]), 2)
        self.assertEqual(len(bills.add_reading(book_of(AUG), [AUG, bare], NOW)["statements"]), 1,
                         "one never seen with lines is no loss")

    def test_two_statements_of_one_day_are_both_kept_when_one_falls_off_the_list(self):
        one = statement("2026-07-02", charge("bought", "2026-06-01", "2026-06-30", 100),
                        fromDate="2026-06-01")
        two = statement("2026-07-02", charge("gas", "2026-06-01", "2026-06-30", 500),
                        fromDate="2026-06-02")
        later = bills.add_reading(book_of(AUG, one, two), [AUG, one], NOW)
        self.assertEqual(len(later["statements"]), 3)

    def test_the_same_with_the_very_same_dates(self):
        """Electricity and gas issued on one day for the same days: only the lines differ."""
        one = statement("2026-07-02", charge("bought", "2026-06-01", "2026-06-30", 100))
        two = statement("2026-07-02", charge("gas", "2026-06-01", "2026-06-30", 500))
        for listed, other in ((one, "gas"), (two, "bought")):
            book = book_of(AUG, JUL, one, two)
            for n in range(3):
                book = bills.add_reading(book, [AUG, JUL, listed], NOW + n)
            self.assertEqual(len(book["statements"]), 4)
            self.assertIn(other, bills.reply(book, [], [])["bills"][-1]["lines"])

    def test_the_oldest_listed_takes_the_place_of_what_it_said_before(self):
        """A charge on it has been reversed since: the old copy must not keep it alive."""
        was = month("2026-07-02", "2026-06-01", "2026-06-30")
        now = month("2026-07-02", "2026-06-01", "2026-06-30", gas=None)
        book = bills.add_reading(book_of(AUG, JUL, was), [AUG, JUL, now], NOW)
        self.assertEqual(len(book["statements"]), 3)
        self.assertNotIn("gas", bills.reply(book, [], [])["bills"][-1]["lines"])

    def test_a_statement_with_no_date_is_kept_once(self):
        undated = month("2026-09-02", "2026-08-01", "2026-08-31", 1200, 320, 520,
                        issuedDate=None, toDate=None)
        book = bills.new_book()
        for n in range(4):
            book = json.loads(json.dumps(bills.add_reading(book, [undated, JUL], NOW + n)))
        self.assertEqual(len(book["statements"]), 2)
        self.assertEqual(len(bills.add_reading(book, [AUG, JUL], NOW)["statements"]), 2,
                         "Octopus has since dated it")
        other = month("2026-09-02", "2026-08-01", "2026-08-31", 7, issuedDate=None, toDate=None)
        self.assertEqual(len(bills.add_reading(book, [other, JUL], NOW)["statements"]), 3)

    def test_a_failure_keeps_the_bills_and_the_first_time_it_failed(self):
        book  = book_of(AUG)
        fails = bills.note_failure(bills.note_failure(book, NOW + 10), NOW + 99)
        self.assertEqual((fails["read_at"], fails["failing_since"]), (NOW, NOW + 10))
        self.assertEqual(fails["statements"], book["statements"])
        self.assertIsNone(bills.add_reading(fails, [AUG], NOW + 100)["failing_since"])

    def test_what_is_kept_holds_no_number_that_names_the_account(self):
        text = json.dumps(book_of(AUG, JUL))
        for secret in SECRETS:
            self.assertNotIn(secret, text)
        self.assertNotIn('"id"', text)

    def test_a_file_that_is_no_book_is_refused(self):
        good = json.loads(json.dumps(book_of(AUG)))
        self.assertEqual(bills.open_book(good), book_of(AUG))
        for bad in ([], {}, {"statements": 3}, {"statements": [None]}, {"statements": [{"lines": [{}]}]},
                    {"statements": [{"lines": [dict(good["statements"][0]["lines"][0], pence=None)]}]},
                    {"statements": [dict(good["statements"][0], issued=None)]},
                    {"statements": [dict(good["statements"][0], issued=7)]},
                    {"statements": [{"issued": "2026-09-02", "lines": [
                        dict(good["statements"][0]["lines"][0], pence=10 ** 400)]}]},
                    {"statements": [{"issued": "2026-09-02", "lines": [
                        dict(good["statements"][0]["lines"][0], **{"from": "0001-01-01",
                                                                   "to": "9999-12-31"})]}]}):
            with self.assertRaises(ValueError):
                bills.open_book(bad)


# ================================================================
# The call to Octopus
# ================================================================

class _Refused(Exception):
    pass


class _Reply:
    """A reply read piece by piece. A text goes out as it stands, anything else as JSON."""
    def __init__(self, payload, status=200, before=lambda: None):
        self.status_code, self.ok = status, status < 400
        self.body = (payload if isinstance(payload, str) else json.dumps(payload)).encode()
        self.before, self.sent, self.closed = before, 0, False

    def iter_content(self, size):
        for at in range(0, len(self.body), size):
            self.before()
            self.sent += 1
            yield self.body[at:at + size]

    def close(self):
        self.closed = True


def _listed(*nodes):
    return {"data": {"account": {"bills": {"edges": [{"node": n} for n in nodes]}}}}


class TestTheCall(unittest.TestCase):

    def setUp(self):
        self.api = octopus_api.OctopusAPI(api_key="k", account_id="A-SECRET01",
                                          mpan="1234567890123", serial="21M0", logger=MagicMock())
        self.api._kraken_token, self.api._kraken_token_at = "tok", time.time()
        self.net = MagicMock(RequestException=_Refused, Timeout=_Refused, ConnectionError=_Refused)
        swap = patch.object(octopus_api, "requests", self.net)
        swap.start()
        self.addCleanup(swap.stop)

    def _ask(self, payload, status=200):
        self.net.post.side_effect = None
        self.net.post.return_value = _Reply(payload, status)
        return self.api.get_statements()

    def _nothing_named(self):
        said = " ".join(str(c) for c in self.api.logger.mock_calls)
        for secret in SECRETS:
            self.assertNotIn(secret, said)

    def test_it_asks_once_signed_in_for_six_and_gives_the_closed_ones(self):
        still_open = month("2026-10-02", "2026-09-01", "2026-09-30")
        still_open["status"] = "OPEN"
        other = {"__typename": "InvoiceType", "id": "x"}
        self.assertEqual(self._ask(_listed(still_open, AUG, other, JUL)), [AUG, JUL])
        self.assertEqual(self.net.post.call_count, 1)
        args, kw = self.net.post.call_args
        self.assertEqual(args[0], octopus_api.KRAKEN_GRAPHQL)
        self.assertEqual(kw["headers"]["Authorization"], "JWT tok")
        self.assertEqual(kw["timeout"], octopus_api.REQUEST_TIMEOUT)
        self.assertIs(kw["stream"], True)
        self.assertTrue(self.net.post.return_value.closed)
        sent = json.loads(kw["data"])
        self.assertEqual(sent["variables"], {"a": "A-SECRET01", "n": 6})
        self.assertEqual(sent["query"], octopus_api.STATEMENT_QUERY)
        self.assertEqual(sent["query"].count("{"), sent["query"].count("}"))

    def test_no_closed_statement_is_an_answer_and_not_a_failure(self):
        self.assertEqual(self._ask(_listed()), [])

    def test_a_refusal_is_a_failure_and_leaves_the_shared_sign_in(self):
        refusals = (({"errors": [{"message": "No account A-SECRET01", "extensions": {"errorCode": "KT-1"}}],
                      "data": None}, 200),
                    ({"errors": [{"message": "A-SECRET01"}], **_listed(AUG)}, 200),
                    ({}, 401), ({}, 500), ("<p>A-SECRET01", 200), ("", 200), ([], 200), (None, 200),
                    ({"data": None}, 200), ({"data": {"account": {"bills": None}}}, 200))
        for payload, status in refusals:
            self.assertIsNone(self._ask(payload, status), payload)
            self.assertEqual(self.api._kraken_token, "tok")
        self.net.post.side_effect = _Refused("https://x/A-SECRET01")
        self.assertIsNone(self.api.get_statements())
        self.assertEqual(self.api._kraken_token, "tok")
        self._nothing_named()
        self.api.logger.warning.assert_not_called()
        self.api.logger.error.assert_not_called()

    def test_a_statement_with_only_part_of_its_lines_is_a_failure(self):
        cut = month("2026-09-02", "2026-08-01", "2026-08-31")
        cut["transactions"]["pageInfo"]["hasNextPage"] = True
        self.assertIsNone(self._ask(_listed(cut)))
        cut["transactions"] = None
        self.assertIsNone(self._ask(_listed(cut)))

    def test_the_call_counts_as_one_of_the_hours_requests(self):
        self.assertEqual(self._ask(_listed(AUG)), [AUG])
        self.assertEqual(len(self.api._request_log), 1)

    def test_it_stands_aside_when_the_hour_is_busy_and_says_nothing(self):
        self.api._request_log = [time.time()] * (self.api._RATE_LIMIT_WARN - 2)
        self.assertIs(self._ask(_listed(AUG)), octopus_api.NOT_ASKED)
        self.net.post.assert_not_called()
        self.api.logger.warning.assert_not_called()
        self.api._request_log = [time.time() - 3700] * 90       # an hour ago does not count
        self.assertEqual(self._ask(_listed(AUG)), [AUG])

    def test_a_reply_that_trickles_is_given_up_and_its_thread_ends(self):
        """Every piece comes in good time, so the timeout of each never ends it."""
        reply = _Reply(_listed(AUG, JUL, JUN) | {"more": "x" * 2_000_000}, before=lambda: time.sleep(0.05))
        self.net.post.return_value = reply
        with patch.object(octopus_api, "STATEMENT_DEADLINE", 0.3):
            begun = time.monotonic()
            self.assertIsNone(self.api.get_statements())
            self.assertLess(time.monotonic() - begun, 5)
        self._no_asker_left()
        self.assertTrue(reply.closed)
        self.assertLess(reply.sent, 1000, "it was read to the end")
        self.assertEqual(self.api._kraken_token, "tok")
        self.api.logger.warning.assert_not_called()
        self.api.logger.error.assert_not_called()
        self._nothing_named()

    def test_one_that_hangs_before_its_first_piece_is_given_up_too(self):
        """In the sign-in or in the headers: the limit is for all of it."""
        for where in ("sign-in", "headers"):
            let_go = threading.Event()
            self.addCleanup(let_go.set)
            self.net.post.reset_mock()

            def hang(*_a, **_kw):
                let_go.wait(20)
                return _Reply(_listed(AUG)) if where == "headers" else "tok"
            self.net.post.side_effect = hang
            sign_in = hang if where == "sign-in" else lambda: "tok"
            with patch.object(octopus_api, "STATEMENT_DEADLINE", 0.2), \
                    patch.object(self.api, "_get_kraken_token", sign_in):
                begun = time.monotonic()
                self.assertIsNone(self.api.get_statements(), where)
                self.assertLess(time.monotonic() - begun, 5)
            let_go.set()
            self._no_asker_left()
            self.assertEqual(self.net.post.call_count, int(where == "headers"),
                             "nobody waits for it, so it is not asked for")

    def test_a_fault_nobody_thought_of_is_an_ordinary_quiet_failure(self):
        """The thread that asks must not die of it, nor outlive the plugin."""
        daemons = []

        def odd(*_a):
            daemons.append(threading.current_thread().daemon)
            raise ZeroDivisionError("A-SECRET01")
        with patch.object(self.api, "_read_statements", odd), \
                patch.object(threading, "excepthook") as died:
            self.assertIsNone(self.api.get_statements())
            self._no_asker_left()
            died.assert_not_called()
        self.assertEqual(daemons, [True])
        self.assertIn("ZeroDivisionError", str(self.api.logger.debug.mock_calls))
        self._nothing_named()

    def _no_asker_left(self):
        for thread in threading.enumerate():
            if thread.name == "SigenStatements":
                thread.join(10)
                self.assertFalse(thread.is_alive())

    def test_no_key_or_account_asks_nothing(self):
        self.api.account_id = ""
        self.assertIsNone(self._ask(_listed(AUG)))
        self.net.post.assert_not_called()


# ================================================================
# The plugin: the worker, the file and the answer
# ================================================================

def _made(*statements):
    """A plugin with a data folder of its own and an Octopus that lists these."""
    p = _mk_plugin()
    p.data_dir = tempfile.mkdtemp()
    p.octopus = MagicMock(api_key="k", account_id="A-SECRET01")
    p.octopus.get_statements.return_value = list(statements)
    return p


class _PluginBase(unittest.TestCase):

    def setUp(self):
        self.said = []
        swap = patch.object(plugin, "log", lambda text, level="INFO": self.said.append((level, text)))
        swap.start()
        self.addCleanup(swap.stop)

    def made(self, *statements):
        p = _made(*statements)
        self.addCleanup(shutil.rmtree, p.data_dir, True)
        return p

    @staticmethod
    def silent(p):
        p.octopus.get_statements.return_value = None

    @staticmethod
    def on_disk(p):
        with open(p._bills_path(), encoding="utf-8") as fh:
            return json.load(fh)

    @staticmethod
    def later(p, seconds):
        """The same plugin, that much later: the book is made older instead of the clock."""
        book = dict(p._bills_book())
        for key in ("read_at", "failing_since"):
            if book[key] is not None:
                book[key] -= seconds
        p._bills_kept = book


class TestTheDailyRead(_PluginBase):

    def test_what_was_read_is_kept_in_an_owner_only_file_that_names_nobody(self):
        p, was = self.made(AUG, JUL), os.umask(0)
        try:
            p._read_bills()
        finally:
            os.umask(was)
        self.assertEqual(stat.S_IMODE(os.stat(p._bills_path()).st_mode), 0o600)
        self.assertEqual(os.listdir(p.data_dir), ["octopus_bills.json"])
        text = json.dumps(self.on_disk(p)) + json.dumps(p.get_dashboard_bills())
        for secret in SECRETS:
            self.assertNotIn(secret, text)
        self.assertEqual(self.said, [])

    def test_octopus_is_asked_once_a_day(self):
        p = self.made(AUG)
        p._read_bills()
        p._read_bills()
        self.later(p, 18 * 3600)
        p._read_bills()
        self.assertEqual(p.octopus.get_statements.call_count, 1)
        self.later(p, 6 * 3600 - 30)               # the fourth look, a moment short of a day
        p._read_bills()
        self.assertEqual(p.octopus.get_statements.call_count, 2)

    def test_a_restart_reads_the_file_and_does_not_ask_again(self):
        p = self.made(AUG)
        p._read_bills()
        again = self.made()
        again.data_dir = p.data_dir
        again._read_bills()
        again.octopus.get_statements.assert_not_called()
        self.assertEqual(again.get_dashboard_bills(), p.get_dashboard_bills())

    def test_a_clock_put_back_does_not_stop_the_reading(self):
        p = self.made(AUG)
        p._read_bills()
        self.later(p, -40 * 86400)
        p._read_bills()
        self.assertEqual(p.octopus.get_statements.call_count, 2)

    def test_a_refusal_keeps_the_last_copy_and_says_one_quiet_line(self):
        p = self.made(AUG)
        p._read_bills()
        before = p.get_dashboard_bills()
        self.later(p, 86400)
        self.silent(p)
        p._read_bills()
        since = self.on_disk(p)["failing_since"]
        self.assertIsNotNone(since, "a restart has to find it in the file")
        self.assertEqual(self.on_disk(p)["statements"], p._bills_book()["statements"])
        p._read_bills()
        p.octopus.get_statements.side_effect = RuntimeError("A-SECRET01")
        p._read_bills()
        self.assertEqual(p.octopus.get_statements.call_count, 4, "a failure is tried again")
        after = p.get_dashboard_bills()
        self.assertEqual(after["bills"], before["bills"])
        self.assertIsNotNone(after["failing_since"])
        self.assertEqual([level for level, _t in self.said], ["INFO"])
        # Still failing after a restart is not said again.
        again = self.made()
        again.data_dir = p.data_dir
        self.silent(again)
        self.assertEqual(again.get_dashboard_bills()["failing_since"], since)
        again._read_bills()
        self.assertEqual(len(self.said), 1)
        self.assertEqual(self.on_disk(again)["failing_since"], since)
        self.assertNotIn("A-SECRET01", str(self.said) + str(p.logger.mock_calls))
        # And it is cleared by the next good answer.
        again.octopus.get_statements.return_value = [AUG]
        again._read_bills()
        self.assertIsNone(again.get_dashboard_bills()["failing_since"])
        self.assertIsNone(self.on_disk(again)["failing_since"])

    def test_a_reply_of_a_shape_never_seen_is_a_failure_and_not_a_loss(self):
        p = self.made(AUG)
        p._read_bills()
        self.later(p, 86400)
        p.octopus.get_statements.return_value = [{"transactions": {"edges": 7}}]
        p._read_bills()
        self.assertEqual(len(p.get_dashboard_bills()["bills"]), 1)
        self.assertEqual([level for level, _t in self.said], ["INFO"])

    def test_a_file_that_cannot_be_read_is_put_aside(self):
        p = self.made(AUG)
        with open(p._bills_path(), "w", encoding="utf-8") as fh:
            fh.write('{"statements": [')
        p._read_bills()
        self.assertEqual(len(p.get_dashboard_bills()["bills"]), 1)
        with open(p._bills_path() + ".unreadable", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), '{"statements": [')
        self.assertEqual([level for level, _t in self.said], ["WARNING"])

    def test_a_second_damaged_file_does_not_take_the_place_of_the_first(self):
        p = self.made(AUG)
        for n in range(3):
            with open(p._bills_path(), "w", encoding="utf-8") as fh:
                fh.write(f"damaged {n}")
            p._bills_kept = None
            p.get_dashboard_bills()
        kept = []
        for name in sorted(os.listdir(p.data_dir)):
            with open(os.path.join(p.data_dir, name), encoding="utf-8") as fh:
                kept.append(fh.read())
            self.assertIn(name, " ".join(text for _l, text in self.said))
        self.assertEqual(sorted(kept), ["damaged 0", "damaged 1", "damaged 2"])

    def _opening(self, p, fault, times):
        """open() with a fault for the bills' own file, that many times."""
        real, left = open, [times]

        def opened(path, *a, **kw):
            if str(path) == p._bills_path() and left[0]:
                left[0] -= 1
                raise fault
            return real(path, *a, **kw)
        return patch("builtins.open", opened)

    def test_a_passing_fault_in_opening_the_file_loses_nothing(self):
        """Too many open files at a restart: the record is sound and stays where it is."""
        p = self.made(AUG, JUL, JUN)
        p._read_bills()
        with open(p._bills_path(), encoding="utf-8") as fh:
            before = fh.read()
        again = self.made(AUG)
        again.data_dir = p.data_dir
        with self._opening(p, OSError(24, "Too many open files"), 3):
            self.assertEqual(again.get_dashboard_bills(),
                             {"read_at": None, "failing_since": None, "bills": []})
            again._read_bills()
            again._read_bills()
            again.octopus.get_statements.assert_not_called()
            with open(p._bills_path(), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), before)
            self.assertEqual(again.get_dashboard_bills(), p.get_dashboard_bills())
        self.assertEqual(os.listdir(p.data_dir), ["octopus_bills.json"])
        self.assertEqual([level for level, _t in self.said], ["WARNING"], "said once")

    def test_a_damaged_file_that_cannot_be_moved_is_not_written_over(self):
        p = self.made(AUG)
        with open(p._bills_path(), "w", encoding="utf-8") as fh:
            fh.write("damaged")
        with patch.object(os, "rename", side_effect=OSError(1, "no")), \
                patch.object(os, "replace", side_effect=OSError(1, "no")):
            p._read_bills()
        p.octopus.get_statements.assert_not_called()
        with open(p._bills_path(), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "damaged")
        p._read_bills()
        self.assertEqual(len(p.get_dashboard_bills()["bills"]), 1)

    def test_a_first_read_that_fails_does_not_speak_of_a_last_copy(self):
        p = self.made()
        self.silent(p)
        p._read_bills()
        self.assertEqual([level for level, _t in self.said], ["INFO"])
        self.assertNotIn("last copy", self.said[0][1])
        self.said.clear()
        p = self.made(AUG)
        p._read_bills()
        self.later(p, 86400)
        self.silent(p)
        p._read_bills()
        self.assertIn("last copy", self.said[0][1])

    def test_standing_aside_is_not_a_failure(self):
        p = self.made(AUG)
        p._read_bills()
        self.later(p, 86400)
        before = p.get_dashboard_bills()
        p.octopus.get_statements.return_value = octopus_api.NOT_ASKED
        p._read_bills()
        self.assertEqual((p.get_dashboard_bills(), self.said), (before, []))
        # Nor does it end a spell in which Octopus could not be read.
        self.silent(p)
        p._read_bills()
        failing = p.get_dashboard_bills()["failing_since"]
        self.assertIsNotNone(failing)
        p.octopus.get_statements.return_value = octopus_api.NOT_ASKED
        p._read_bills()
        self.assertEqual(p.get_dashboard_bills()["failing_since"], failing)

    def test_two_that_want_the_file_at_once_read_it_once(self):
        p = self.made(AUG)
        p._read_bills()
        p._bills_kept, real, loads = None, p._load_bills, []

        def slow():
            loads.append(1)
            time.sleep(0.2)
            return real()
        p._load_bills = slow
        askers = [threading.Thread(target=p.get_dashboard_bills) for _ in range(3)]
        for asker in askers:
            asker.start()
        for asker in askers:
            asker.join(10)
        self.assertEqual(len(loads), 1)

    def test_a_folder_that_cannot_be_written_still_shows_the_bills(self):
        p = self.made(AUG)
        with patch.object(plugin, "_write_private_text", side_effect=OSError("/private/x")):
            p._read_bills()
        self.assertEqual(len(p.get_dashboard_bills()["bills"]), 1)
        self.assertEqual([level for level, _t in self.said], ["WARNING"])
        self.assertNotIn("/private/x", self.said[0][1])

    def test_a_file_that_is_written_a_bit_at_a_time_is_written_whole(self):
        p, real = self.made(AUG, JUL), os.write
        with patch.object(os, "write", lambda fd, data: real(fd, data[:100])):
            p._read_bills()
        self.assertEqual(self.on_disk(p), p._bills_book())
        self.assertEqual(self.said, [])

    def test_a_file_that_is_cut_short_does_not_take_the_place_of_the_good_one(self):
        """The disk fills in the middle of it, or takes no more and says nothing."""
        p = self.made(AUG)
        p._read_bills()
        before, real = self.on_disk(p), os.write
        for end in (OSError(28, "No space left on device"), 0):
            self.later(p, 86400)
            self.said.clear()
            with patch.object(os, "write", side_effect=lambda fd, data, n=iter((40, end, end)):
                              self._part(real, fd, data, next(n))):
                p._read_bills()
            self.assertEqual(self.on_disk(p), before)
            self.assertEqual(os.listdir(p.data_dir), ["octopus_bills.json"])
            self.assertEqual([level for level, _t in self.said], ["WARNING"])

    @staticmethod
    def _part(real, fd, data, how):
        if isinstance(how, OSError):
            raise how
        return real(fd, data[:how]) if how else 0

    def test_with_no_octopus_no_account_or_no_module_nothing_happens(self):
        p = self.made(AUG)
        p.octopus.account_id = ""
        p._read_bills()
        p.octopus.get_statements.assert_not_called()
        p.octopus = None
        p._read_bills()
        with patch.object(plugin, "_bills", None):
            p.octopus = MagicMock(api_key="k", account_id="a")
            p._read_bills()
            self.assertEqual(p.get_dashboard_bills(),
                             {"read_at": None, "failing_since": None, "bills": []})
        self.assertEqual((os.listdir(p.data_dir), self.said), ([], []))


class TestTheAnswer(_PluginBase):

    def _with_rows(self, p, records):
        with open(os.path.join(p.data_dir, "daily_history.json"), "w", encoding="utf-8") as fh:
            json.dump(records, fh)

    def test_never_read_is_told_from_no_bill_yet(self):
        p = self.made()
        self.assertEqual(p.get_dashboard_bills(), {"read_at": None, "failing_since": None, "bills": []})
        p._read_bills()
        got = p.get_dashboard_bills()
        self.assertEqual(got["bills"], [])
        self.assertIsNotNone(got["read_at"])

    def test_the_whole_shape(self):
        p = self.made(AUG)
        self._with_rows(p, rows("2026-08-01", "2026-08-31"))
        with open(os.path.join(p.data_dir, "free_hour_credits.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": 3, "claims": {}, "assigned_credit_keys": ["2026-08-09|250|HAPPY_HOUR"]}, fh)
        p._read_bills()
        got = p.get_dashboard_bills()
        self.assertEqual(sorted(got), ["bills", "failing_since", "read_at"])
        self.assertEqual(got["bills"], [{
            "from": "2026-08-01", "to": "2026-08-31", "whole": True, "waiting": [],
            "lines": {
                "bought": {"gbp": 12.0, "kwh": 100.0, "units_gbp": 11.7, "standing_gbp": 0.3,
                           "ours": {"gbp": 46.5, "days": 31, "missing": 0}},
                "sold":   {"gbp": 3.2, "kwh": 100.0, "units_gbp": 3.2, "standing_gbp": 0.0,
                           "ours": {"gbp": 7.75, "days": 31, "missing": 0}},
                "gas":    {"gbp": 5.2, "kwh": 100.0, "units_gbp": 4.9, "standing_gbp": 0.3,
                           "ours": {"gbp": 71.3, "days": 31, "missing": 0}}},
            "credits_gbp": 2.5}])

    def test_a_bill_of_years_ago_has_its_sum_beside_it(self):
        old = month("2024-02-02", "2024-01-01", "2024-01-31")
        p = self.made(AUG, old)
        self._with_rows(p, rows("2024-01-01", "2024-01-31") + rows("2026-08-01", "2026-08-31"))
        p._read_bills()
        self.assertEqual([b["lines"]["bought"]["ours"]["gbp"] for b in p.get_dashboard_bills()["bills"]],
                         [46.5, 46.5])

    def test_without_the_free_hour_record_the_credits_are_not_known(self):
        p = self.made(AUG)
        p._read_bills()
        self.assertIsNone(p.get_dashboard_bills()["bills"][0]["credits_gbp"], "no file")
        for text in ("{", "[]", '{"version": 3, "claims": {}, "assigned_credit_keys": []}'):
            with open(os.path.join(p.data_dir, "free_hour_credits.json"), "w", encoding="utf-8") as fh:
                fh.write(text)
            self.assertIsNone(p.get_dashboard_bills()["bills"][0]["credits_gbp"], text)

    def test_a_repaired_day_shows_at_once_and_no_request_asks_octopus(self):
        p = self.made(AUG)
        records = rows("2026-08-01", "2026-08-31")
        records[3]["cost_settled"] = False
        self._with_rows(p, records)
        p._read_bills()
        p.octopus.reset_mock()
        self.assertIsNone(p.get_dashboard_bills()["bills"][0]["lines"]["gas"]["ours"]["gbp"])
        records[3]["cost_settled"] = True
        self._with_rows(p, records)
        self.assertEqual(p.get_dashboard_bills()["bills"][0]["lines"]["gas"]["ours"]["gbp"], 71.3)
        self.assertEqual(p.octopus.mock_calls, [])

    def test_the_path_answers_over_http(self):
        p = self.made(AUG)
        p._read_bills()
        web = web_dashboard.WebDashboard(plugin=p, port=18197)
        web.start()
        self.addCleanup(web.stop)
        conn = http.client.HTTPConnection("127.0.0.1", 18197, timeout=5)
        conn.request("GET", "/api/bills")
        answer = conn.getresponse()
        self.assertEqual(answer.status, 200)
        self.assertEqual(json.loads(answer.read()), p.get_dashboard_bills())
        conn.close()


# ================================================================
# It is for show only
# ================================================================

class TestOffTheSharedThread(_PluginBase):

    def test_a_silent_octopus_holds_up_a_worker_and_not_the_tick(self):
        p = self.made(AUG)
        let_go, asked = threading.Event(), threading.Event()

        def hang():
            asked.set()
            let_go.wait(20)
            return [AUG]
        p.octopus.get_statements.side_effect = hang
        self.addCleanup(let_go.set)
        p.octopus.get_saving_sessions.return_value = None
        now = time.time()
        with patch.object(plugin, "_ensure_plugin_log", MagicMock()):
            p._tick(now)                          # the start: not yet
            self.assertFalse(hasattr(p, "_bills_worker"))
            p._tick(now + plugin.BILLS_START_WAIT - 1)
            self.assertFalse(hasattr(p, "_bills_worker"))
            begun = time.monotonic()
            p._tick(now + plugin.BILLS_START_WAIT + 1)
            took = time.monotonic() - begun
            self.assertTrue(asked.wait(5), "the worker never asked")
            first = p._bills_worker
            self.assertIsNot(first, threading.current_thread())
            self.assertTrue(first.daemon)
            # Still hanging six hours on: no second one is stacked on it.
            p._tick(now + plugin.BILLS_START_WAIT + 1 + plugin.BILLS_CHECK_INTERVAL)
            self.assertIs(p._bills_worker, first)
        self.assertLess(took, 5)
        self.assertFalse(p._state_lock._is_owned())
        let_go.set()
        first.join(5)
        self.assertEqual(len(p.get_dashboard_bills()["bills"]), 1)

    def test_a_silent_octopus_is_asked_every_six_hours_and_no_more(self):
        p, now, start = self.made(), int(time.time()), plugin.BILLS_START_WAIT
        self.silent(p)
        p.octopus.get_saving_sessions.return_value = None
        asked = []
        with patch.object(plugin, "_ensure_plugin_log", MagicMock()):
            for after in (0, start, start + 10, start + 5 * 3600 + 59 * 60, start + 6 * 3600,
                          start + 6 * 3600 + 10):
                p._tick(now + after)
                if hasattr(p, "_bills_worker"):
                    p._bills_worker.join(10)
                    self.assertFalse(p._bills_worker.is_alive())
                asked.append(p.octopus.get_statements.call_count)
        self.assertEqual(asked, [0, 1, 1, 1, 2, 2])

    def test_the_tick_itself_opens_no_file_and_asks_nothing(self):
        """The stage's body starts the worker and names nothing else of the bills."""
        with open(plugin.__file__, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        stage = [n for n in ast.walk(tree) if isinstance(n, ast.With)
                 and isinstance(n.items[0].context_expr, ast.Call) and n.items[0].context_expr.args
                 and getattr(n.items[0].context_expr.args[0], "value", "") == "Octopus bills"]
        self.assertEqual(len(stage), 1)
        calls = {ast.unparse(n.func) for part in stage[0].body for n in ast.walk(part)
                 if isinstance(n, ast.Call)}
        self.assertEqual(calls, {"self.store.setdefault", "self._start_bills_read"})

    def test_a_fault_in_the_worker_stops_there(self):
        p = self.made(AUG)
        with patch.object(plugin.Plugin, "_bills_book", side_effect=RuntimeError("A-SECRET01")):
            p._read_bills()
        self.assertEqual([level for level, _t in self.said], ["WARNING"])
        self.assertNotIn("A-SECRET01", self.said[0][1])


class TestNothingThatDecidesSeesIt(unittest.TestCase):

    # Where the bills may be named: file -> the functions, "" for the module or class body.
    MAY = {"plugin.py":           {"", "_tick"},
           "plugin_events.py":    {"_bills_path", "_bills_book", "_load_bills", "_start_bills_read",
                                   "_read_bills", "_read_bills_if_due"},
           "plugin_dashboard.py": {"get_dashboard_bills"},
           "web_dashboard.py":    {"do_GET"},
           "octopus_api.py":      {"", "get_statements", "_read_statements"}}

    @staticmethod
    def _named(tree):
        """The functions of a module in which a name, or a text used as a key, is the bills'."""
        found = set()

        def walk(node, where):
            for child in ast.iter_child_nodes(node):
                inside = where
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    inside = where or child.name
                    words = [child.name]
                elif isinstance(child, ast.Attribute):
                    words = [child.attr]
                elif isinstance(child, ast.Name):
                    words = [child.id]
                elif isinstance(child, ast.alias):
                    words = [child.name, child.asname or ""]
                elif isinstance(child, ast.Constant) and isinstance(child.value, str) and len(child.value) < 60:
                    words = [child.value]
                else:
                    words = []
                for word in words:
                    low = word.lower()
                    if ("_bills" in low or low.startswith("bills") or "/bills" in low
                            or "statement" in low):
                        found.add(inside)
                walk(child, inside)
        walk(tree, "")
        return found

    def test_only_the_reader_the_worker_and_the_web_page_name_the_bills(self):
        folder = os.path.dirname(os.path.abspath(plugin.__file__))
        seen = {}
        for path in sorted(glob.glob(os.path.join(folder, "*.py"))):
            name = os.path.basename(path)
            if name == "bills.py":
                continue
            with open(path, encoding="utf-8") as fh:
                found = self._named(ast.parse(fh.read()))
            if found:
                seen[name] = found
        self.assertEqual(seen, self.MAY)

    def test_the_search_can_find_one(self):
        for code in ("def decide(self):\n    return self._bills_kept",
                     "def decide(self):\n    return self.octopus.get_statements()",
                     "def decide(self):\n    import bills",
                     "def decide(self):\n    return open('octopus_bills.json')"):
            self.assertEqual(self._named(ast.parse(code)), {"decide"}, code)

    def test_the_reader_is_pure(self):
        with open(bills.__file__, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        brought = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        brought |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertEqual(brought, {"bisect", "math", "datetime"})


if __name__ == "__main__":
    unittest.main()
