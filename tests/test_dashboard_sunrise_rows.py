#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_dashboard_sunrise_rows.py
# Description: Runs the plugin page's own script for "Lasts until sunrise" and
#              "Battery at sunrise" with made-up replies. Needs node, so it
#              lives outside tests/suite, which runs with nothing installed.
# Author:      CliveS & Claude Sonnet 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import os
import re
import subprocess
from pathlib import Path

PAGE = (Path(__file__).resolve().parent.parent / "SigenEnergyManager.indigoPlugin"
        / "Contents" / "Server Plugin" / "dashboard.html")


def _function(html, name):
    """The source of one top-level function on the page, braces matched."""
    found = re.search(r"^function %s\(" % name, html, re.M)
    assert found, "the page has no function %s" % name
    depth, i = 0, html.index("{", found.start())
    while True:
        depth += {"{": 1, "}": -1}.get(html[i], 0)
        i += 1
        if not depth:
            return html[found.start():i]


def _rows(*decisions):
    """What the page would show for each decision block."""
    html = PAGE.read_text(encoding="utf-8")
    script = "\n".join([_function(html, "fmtKwh"), _function(html, "houseTime"),
                        _function(html, "sunriseRows"),
                        "console.log(JSON.stringify(%s.map(d => sunriseRows(d))));"
                        % json.dumps(list(decisions))])
    # a browser set to another country still shows the house's time
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True,
                         timeout=30, env=dict(os.environ, TZ="Asia/Tokyo"))
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _dec(basis, viable, kwh=31.8, pct=90.7, charged=False, at="2026-12-22T08:29:40Z"):
    return {"soc_at_dawn_basis": basis, "dawn_viable": viable, "soc_at_dawn_kwh": kwh,
            "soc_at_dawn_pct": pct, "soc_at_dawn_after_charge": charged, "dawn_at": at}


def _shown(row):
    return (row["lasts"], row["value"], row["note"])


def test_the_plan_gives_yes_or_no_with_the_time_and_the_charge():
    yes, no, plain = _rows(_dec("plan", True, charged=True), _dec("plan", False, charged=True),
                           _dec("plan", True))
    assert _shown(yes) == ("Yes", "31.8 kWh, 91%", "at 8:29am, after the 2am charge")
    assert _shown(no) == ("No", "31.8 kWh, 91%", "at 8:29am, after the 2am charge")
    assert _shown(plain) == ("Yes", "31.8 kWh, 91%", "at 8:29am")
    assert (yes["tone"], no["tone"]) == ("dawn-ok", "dawn-warn")


def test_without_a_plan_a_battery_that_lasts_anyway_says_so():
    row, = _rows(_dec("no-charge", True, 12.4, 35.4))
    assert _shown(row) == ("Yes", "12.4 kWh, 35%", "at 8:29am, even without tonight's charge")


def test_without_a_plan_or_a_verdict_the_figure_is_not_the_answer():
    row, = _rows(_dec("no-charge", None, 2.8, 8.0))
    assert _shown(row) == ("not known yet", "not known yet",
                           "without tonight's charge it would be 2.8 kWh, 8%")
    assert row["tone"] == ""


def test_a_basis_with_no_figure_is_not_known_yet_with_nothing_under_it():
    # sunrise to the first hour of useful sun: the manager's sum is about this morning
    row, = _rows(_dec("no-charge", None, None, None, None))
    assert _shown(row) == ("not known yet", "not known yet", "")
    assert row["tone"] == ""


def test_nothing_known_is_a_dash_and_nothing_under_it():
    nothing = _dec(None, None, None, None, None)
    row, old = _rows(nothing, {})
    assert _shown(row) == _shown(old) == ("\u2014", "\u2014", "")


def test_the_time_is_the_houses_in_summer_too_and_is_left_off_when_unknown():
    summer, none = _rows(_dec("plan", True, at="2027-06-21T03:43:05Z"),
                         _dec("no-charge", True, 12.4, 35.4, at=None))
    assert summer["note"] == "at 4:43am"
    assert none["note"] == "even without tonight's charge"
    on_the_hour, noon = _rows(_dec("plan", True, at="2026-12-22T08:00:59Z"),
                              _dec("plan", True, at="2026-12-22T12:05:00Z"))
    assert on_the_hour["note"] == "at 8am"
    assert noon["note"] == "at 12:05pm"


def test_the_page_puts_all_four_into_its_rows():
    html = PAGE.read_text(encoding="utf-8")
    update = _function(html, "update")
    for wired in ("sunriseRows(d.decision)", "dawnEl.textContent  = dawn.lasts",
                  "dawnEl.className    = 'dv' + (dawn.tone ? ' ' + dawn.tone : '')",
                  "getElementById('dec-soc-dawn').textContent = dawn.value",
                  "whenEl.textContent  = dawn.note", "whenEl.hidden       = !dawn.note"):
        assert wired in update, wired
