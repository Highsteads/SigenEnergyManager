#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_sigen_alarms.py
# Description: The inverter and plant alarm words named in plain English (5.151.0):
#              the decode in sigen_alarms.py, the alarm record and its push rules,
#              the Modbus reads that carry the words, the plugin's states, events and
#              pushes, and the XML that declares them.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0
#
# Where the fixtures come from:
#   * LIVE_PROBE is a read-only probe of this house's SigenStor (firmware
#     V100R001C22SPC113) taken on 07-12-2026 at 23:03: every alarm word 0x0000
#     except 30281, which read 0xFFFF.
#   * The bit meanings checked in TestTablesMatchTheVendorDocument are copied from
#     Sigenergy Modbus Protocol V2.10 (2026-11-03), appendices 2, 3, 4, 5, 11, 12 and
#     13 (V2.9 is word for word the same), the PDF bundled with the Sigenergy Local
#     Modbus integration at github.com/TypQxQ/Sigenergy-Local-Modbus, commit 200c944.

import json
import os
import sys
import types
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import _tmpdirs

_indigo = types.ModuleType("indigo")


class _PluginBase:
    class StopThread(Exception):
        pass

    def __init__(self, *a, **k):
        pass


_indigo.PluginBase = _PluginBase
_indigo.Dict = dict
_indigo.List = list
for _attr in ("kStateImageSel", "server", "devices", "variables", "kDeviceAction",
              "kDimmerRelayAction", "kSensorAction", "kUniversalAction", "activePlugin"):
    setattr(_indigo, _attr, MagicMock())
sys.modules.setdefault("indigo", _indigo)
_pm = MagicMock()
sys.modules.setdefault("pymodbus", _pm)
sys.modules.setdefault("pymodbus.client", sys.modules["pymodbus"].client)
sys.modules.setdefault("pymodbus.exceptions", sys.modules["pymodbus"].exceptions)
sys.modules.setdefault("requests", MagicMock())

PLUGIN_DIR = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..",
    "SigenEnergyManager.indigoPlugin", "Contents", "Server Plugin"))
sys.path.insert(0, PLUGIN_DIR)

import sigen_alarms as sa          # noqa: E402
import sigenergy_modbus as sm      # noqa: E402
import plugin                      # noqa: E402

REGISTERS = [r for r, _s, _t in sa.ALARM_REGISTERS]

# Read-only probe of this house's inverter, 07-12-2026 23:03 (see the header).
LIVE_PROBE = {r: 0x0000 for r in REGISTERS}
LIVE_PROBE[30281] = 0xFFFF


def _data(words=None, **over):
    """A read_all()-shaped dict carrying every alarm word."""
    w = dict(LIVE_PROBE if words is None else words)
    w.update({int(k[1:]): v for k, v in over.items()})
    return {sa.word_key(r): v for r, v in w.items()}


class TestDecode(unittest.TestCase):

    def test_the_live_probe_decodes_as_no_alarms(self):
        reading = sa.decode(_data())
        self.assertIsNotNone(reading)
        self.assertEqual(reading.names, ())
        self.assertEqual(reading.not_reported, (30281,))

    def test_0xffff_is_not_reported_on_any_word_not_sixteen_alarms(self):
        for register in REGISTERS:
            reading = sa.decode(_data(**{f"r{register}": 0xFFFF}))
            self.assertEqual(reading.names, (), register)
            self.assertIn(register, reading.not_reported)

    def test_each_set_bit_is_named(self):
        reading = sa.decode(_data(r30605=(1 << 2) | (1 << 10), r30607=1 << 4))
        self.assertEqual(reading.names,
                         ("inverter too hot", "grid voltage too high", "battery too cold"))

    def test_an_unknown_bit_is_named_never_dropped(self):
        reading = sa.decode(_data(r30606=1 << 6, r30280=1 << 15))
        self.assertEqual(reading.names, ("unknown alarm bit 6 in the inverter alarm 2 word",
                                         "unknown alarm bit 15 in the plant alarm 1 word"))
        self.assertTrue(all(not a.known for a in reading.alarms))

    def test_the_plant_copy_of_an_inverter_alarm_is_listed_once(self):
        reading = sa.decode(_data(r30605=1 << 2, r30027=1 << 2))
        self.assertEqual(reading.names, ("inverter too hot",))
        self.assertEqual(reading.alarms[0].register, 30605)

    def test_a_plant_only_alarm_is_named(self):
        reading = sa.decode(_data(r30280=1 << 1, r30029=1 << 6))
        self.assertEqual(reading.names, ("battery thermal runaway", "lost contact with the meter"))

    def test_a_missing_word_leaves_the_others_standing(self):
        for register in REGISTERS:
            data = _data(r30605=1 << 2, r30607=1 << 4)
            del data[sa.word_key(register)]
            reading = sa.decode(data)
            self.assertIsNotNone(reading, register)
            self.assertEqual(reading.missing, (register,))
            self.assertNotIn(register, reading.words)

    def test_no_readable_word_means_no_reading(self):
        self.assertIsNone(sa.decode({}))
        self.assertIsNone(sa.decode({sa.word_key(r): None for r in REGISTERS}))

    def test_a_word_that_is_not_16_bit_is_unread(self):
        for bad in (None, -1, 0x10000, "3", 2.5, True):
            reading = sa.decode(_data(r30605=bad))
            self.assertEqual(reading.missing, (30605,), bad)
        self.assertIsNone(sa.decode(None))

    def test_unknown_names_do_not_change_with_the_register(self):
        """The inverter's word and its plant copy are read on different cycles."""
        a = sa.decode(_data(r30606=1 << 6)).names
        b = sa.decode(_data(r30028=1 << 6)).names          # only the plant copy
        self.assertEqual(a, b)
        self.assertNotIn("register", a[0])
        self.assertEqual(sa.table_of_name(a[0]), "pcs2")

    def test_the_same_bit_in_two_tables_has_two_names(self):
        names = sa.decode(_data(r30606=1 << 6, r30280=1 << 6)).names
        self.assertEqual(len(set(names)), 2)

    def test_every_plain_name_belongs_to_one_table(self):
        seen = {}
        for table, bits in sa.ALARM_TABLES.items():
            for _vendor, name in bits.values():
                self.assertNotIn(name, seen, name)
                seen[name] = table
                self.assertEqual(sa.table_of_name(name), table)

    def test_names_the_missing_words_cannot_judge_are_carried(self):
        data = _data()
        del data["alarmWord30280"]                       # plant6 has only this word
        del data["alarmWord30605"]                       # pcs1 still has 30027
        reading = sa.decode(data)
        prev = ("lost contact with the meter", "inverter too hot")
        self.assertEqual(reading.carried(prev), ("lost contact with the meter",))
        del data["alarmWord30027"]                       # now pcs1 is wholly unread
        self.assertEqual(sa.decode(data).carried(prev), prev)

    def test_flags(self):
        reading = sa.decode(_data(r30605=(1 << 8) | (1 << 9), r30607=1 << 6))
        by_name = {a.name: a for a in reading.alarms}
        self.assertTrue(by_name["arc fault on the solar wiring (AFCI)"].urgent)
        self.assertTrue(by_name["battery thermal runaway"].urgent)
        self.assertFalse(by_name["grid power cut"].urgent)
        self.assertFalse(by_name["grid power cut"].push)    # the power-cut alert covers it
        self.assertTrue(by_name["battery thermal runaway"].push)

    def test_raw_text(self):
        text = sa.decode(_data(r30605=0x0204)).raw_text()
        self.assertTrue(text.startswith("30605 0x0204, 30606 0x0000"))
        self.assertTrue(text.endswith("30280 0x0000, 30281 not reported"))

    def test_decode_block(self):
        dec = sa.decode_block(30027, 4)
        self.assertEqual(dec([1, 2, 3, 4]), {"alarmWord30027": 1, "alarmWord30028": 2,
                                             "alarmWord30029": 3, "alarmWord30030": 4})
        self.assertIsNone(dec([1, 2, 3]))
        self.assertIsNone(dec(None))
        self.assertIsNone(dec([1, 2, 3, -4]))


class TestTablesMatchTheVendorDocument(unittest.TestCase):
    """Copied from Sigenergy Modbus Protocol V2.10 appendices (see the header)."""

    VENDOR = {
        "pcs1": {0: "Software version mismatch", 1: "Low insulation resistance",
                 2: "Over-temperature", 3: "Equipment fault", 4: "System grounding fault",
                 5: "PV string over-voltage", 6: "PV string reversely connected",
                 7: "PV string back-filling", 8: "AFCI fault", 9: "Grid power outage",
                 10: "Grid over-voltage", 11: "Grid under-voltage",
                 12: "Grid over-frequency", 13: "Grid under-frequency",
                 14: "Grid voltage imbalance",
                 15: "DC component of output current out of limit"},
        "pcs2": {0: "Leak current out of limit", 1: "Communication abnormal",
                 2: "System internal protection", 3: "AFCI self-checking circuit fault",
                 4: "Off-grid protection", 5: "Manual operation protection",
                 7: "Abnormal phase sequence", 8: "Short circuit to PE",
                 9: "Soft start failure"},
        "ess": {0: "Software version mismatch",
                1: "The energy storage module has low insulation resistance to ground",
                2: "The temperature is too high", 3: "Equipment fault",
                4: "Under-temperature", 5: "Internal protection", 6: "Thermal runaway"},
        "gateway": {0: "Software version mismatch", 1: "The temperature is too high",
                    2: "Equipment fault", 3: "Excessive leakage current in off-grid output",
                    4: "N line grounding fault",
                    5: "Abnormal phase sequence of grid wiring",
                    6: "Abnormal phase sequence of inverter wiring", 7: "Grid phase loss"},
        "dcCharger": {0: "Software version mismatch",
                      1: "Low insulation resistance to ground", 2: "Over-temperature",
                      3: "Equipment fault", 4: "Charging fault", 5: "Equipment protection"},
        "plant6": {0: "Gateway communication abnormal", 1: "Meter communication abnormal",
                   2: "AC power sensor communication abnormal",
                   6: "Hard protection against grid-feed power limit exceedance",
                   8: "Generator failure to start", 10: "CLS fault"},
        "plant7": {0: "OVGR fault", 1: "RPR fault"},
    }

    def test_every_bit_and_vendor_wording(self):
        self.assertEqual(set(sa.ALARM_TABLES), set(self.VENDOR))
        for table, bits in self.VENDOR.items():
            ours = {b: v for b, (v, _plain) in sa.ALARM_TABLES[table].items()}
            self.assertEqual(ours, bits, table)

    def test_register_to_appendix(self):
        # V2.10: 30605-30609 -> App. 2, 3, 4, 5, 11; 30027-30030 -> 2, 3, 4, 5;
        # 30072 -> 11; 30280 -> 12; 30281 -> 13.
        expect = {30605: "pcs1", 30606: "pcs2", 30607: "ess", 30608: "gateway",
                  30609: "dcCharger", 30027: "pcs1", 30028: "pcs2", 30029: "ess",
                  30030: "gateway", 30072: "dcCharger", 30280: "plant6", 30281: "plant7"}
        self.assertEqual({r: t for r, _s, t in sa.ALARM_REGISTERS}, expect)

    def test_plain_names_are_unique_ascii_lower_case_phrases(self):
        names = [p for t in sa.ALARM_TABLES.values() for _v, p in t.values()]
        self.assertEqual(len(names), 54)
        self.assertEqual(len(set(names)), len(names))
        for n in names:
            n.encode("ascii")
            self.assertFalse(n.endswith("."), n)
            self.assertNotIn("|", n)
            self.assertNotIn("=", n)


class TestAlarmWatch(unittest.TestCase):

    def test_first_reading_with_no_alarms_changes_but_raises_nothing(self):
        w = sa.AlarmWatch()
        ch = w.observe((), 100.0)
        self.assertTrue(ch.changed)
        self.assertEqual((ch.raised, ch.gone, ch.cleared), ((), (), False))
        self.assertEqual(w.since, 100.0)
        self.assertFalse(w.observe((), 200.0).changed)
        self.assertEqual(w.since, 100.0)

    def test_raise_add_drop_clear(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        ch = w.observe(("a",), 10.0)
        self.assertEqual(ch.raised, ("a",))
        self.assertEqual(w.episode_start, 10.0)
        ch = w.observe(("a", "b"), 20.0)
        self.assertEqual(ch.raised, ("b",))
        self.assertEqual(w.raised_at, {"a": 10.0, "b": 20.0})
        self.assertEqual(w.episode_start, 10.0)
        ch = w.observe(("b",), 30.0)
        self.assertEqual((ch.raised, ch.gone, ch.cleared), ((), ("a",), False))
        self.assertEqual(w.since, 30.0)
        ch = w.observe((), 40.0)
        self.assertEqual((ch.gone, ch.cleared), (("b",), True))
        self.assertEqual(w.clear_since, 40.0)

    def test_round_trip_and_bad_input(self):
        w = sa.AlarmWatch()
        w.observe(("a",), 10.0)
        w.push_result("raised", ("a",), True, 11.0)
        back = sa.AlarmWatch.from_dict(json.loads(json.dumps(w.to_dict())))
        self.assertEqual(back.to_dict(), w.to_dict())
        self.assertFalse(back.observe(("a",), 12.0).changed)   # a restart does not re-raise
        for junk in (None, [], "x", {"names": "a", "since": "x", "pushed": [1]}):
            fresh = sa.AlarmWatch.from_dict(junk)
            self.assertIsNone(fresh.names)
            self.assertEqual(fresh.pushed, {})

    def test_push_once_per_alarm_then_all_clear_after_the_hold(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        w.observe(("a",), 100.0)
        self.assertEqual(w.push_due(("a",), 100.0), ("raised", ("a",)))
        w.push_result("raised", ("a",), True, 100.0)
        self.assertIsNone(w.push_due(("a",), 200.0))
        w.observe(("a", "b"), 300.0)
        self.assertEqual(w.push_due(("a", "b"), 300.0), ("raised", ("b",)))
        w.push_result("raised", ("b",), True, 300.0)
        w.observe((), 400.0)
        self.assertIsNone(w.push_due((), 400.0 + sa.CLEAR_HOLD_S - 1))
        self.assertEqual(w.push_due((), 400.0 + sa.CLEAR_HOLD_S), ("clear", ()))
        w.push_result("clear", (), True, 1000.0)
        self.assertIsNone(w.push_due((), 5000.0))

    def test_a_flicker_inside_the_hold_costs_nothing(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        w.observe(("a",), 10.0)
        w.push_result("raised", ("a",), True, 10.0)
        w.observe((), 20.0)
        w.observe(("a",), 100.0)                       # back within the hold
        self.assertIsNone(w.push_due(("a",), 100.0))
        w.observe((), 200.0)
        self.assertIsNone(w.push_due((), 200.0 + sa.CLEAR_HOLD_S - 1))
        self.assertEqual(w.push_due((), 200.0 + sa.CLEAR_HOLD_S)[0], "clear")

    def test_a_push_that_did_not_go_is_tried_again_later(self):
        w = sa.AlarmWatch()
        w.observe(("a",), 0.0)
        w.push_result("raised", ("a",), False, 0.0)
        self.assertIsNone(w.push_due(("a",), sa.RETRY_S - 1))
        self.assertEqual(w.push_due(("a",), sa.RETRY_S), ("raised", ("a",)))
        # a new alarm does not wait for the retry interval
        w.observe(("a", "b"), 10.0)
        self.assertEqual(w.push_due(("a", "b"), 10.0), ("raised", ("a", "b")))

    def test_nothing_pushed_means_no_all_clear(self):
        w = sa.AlarmWatch()
        w.observe(("grid power cut",), 0.0)
        self.assertIsNone(w.push_due((), 0.0))          # not pushable
        w.observe((), 10.0)
        self.assertIsNone(w.push_due((), 10.0 + 10 * sa.CLEAR_HOLD_S))

    def test_an_unsent_clear_is_tried_again(self):
        w = sa.AlarmWatch()
        w.observe(("a",), 0.0)
        w.push_result("raised", ("a",), True, 0.0)
        w.observe((), 10.0)
        t = 10.0 + sa.CLEAR_HOLD_S
        self.assertEqual(w.push_due((), t)[0], "clear")
        w.push_result("clear", (), False, t)
        self.assertIsNone(w.push_due((), t + sa.RETRY_S - 1))
        self.assertEqual(w.push_due((), t + sa.RETRY_S)[0], "clear")


class TestModbusReads(unittest.TestCase):

    def _mk(self):
        m = sm.SigenergyModbus("192.168.1.49")
        m._connected = True
        m._last_request_time = 0
        m._sleep = lambda _s: None
        return m

    def test_the_slow_tier_reads_every_alarm_word(self):
        specs = {s[0]: s for s in self._mk()._slow_read_specs()}
        self.assertNotIn("alarm1Raw", specs)              # now carried by the block
        k, rd, reg, slave, _post = specs["_inverterAlarms"]
        self.assertEqual((rd, reg, slave), ("block", (30605, 5), 1))
        self.assertEqual(specs["_plantAlarmsA"][1:4], ("block", (30027, 4), None))
        self.assertEqual(specs["_plantAlarmsB"][1:4], ("block", (30280, 2), None))
        k, rd, reg, slave, _post = specs["alarmWord30072"]
        self.assertEqual((reg, slave), (30072, None))

    def test_read_all_carries_every_word_and_alarm1raw(self):
        m = self._mk()
        probe = dict(LIVE_PROBE)
        probe[30605] = 0x0004
        for name in ("_read_int16", "_read_int32", "_read_uint32", "_read_uint64"):
            setattr(m, name, lambda register, slave=None, *a, **k: 100)
        m._read_uint16 = lambda register, slave=None, *a, **k: probe.get(register, 100)

        def _blk(register, count, slave=None, *a, **k):
            if register == sm.PLANT_PV_POWER:
                return [0, 5000, 0xFFFF, 0xFB50]
            if register in probe:
                return [probe[register + i] for i in range(count)]
            return None
        m._read_block_u16 = _blk
        data = m.read_all(force_full=True)
        self.assertIsNotNone(data)
        for register in REGISTERS:
            self.assertEqual(data[sa.word_key(register)], probe[register], register)
        self.assertEqual(data["alarm1Raw"], 4)
        self.assertEqual(sa.decode(data).names, ("inverter too hot",))

    def test_the_alarm_reads_are_reads_and_nothing_else(self):
        """Through the real read primitives: a full sweep reaches the client only
        with read_holding_registers, and every alarm register is among them."""
        m = self._mk()
        m.client = MagicMock()

        def _reply(address, count, device_id):
            r = MagicMock()
            r.isError.return_value = False
            r.registers = [0] * count
            return r
        m.client.read_holding_registers.side_effect = _reply
        m._run_slow_reads({}, force_full=True)
        used = {c[0] for c in m.client.method_calls}
        self.assertEqual(used, {"read_holding_registers"})
        reads = [(c.kwargs["address"], c.kwargs["count"], c.kwargs["device_id"])
                 for c in m.client.read_holding_registers.call_args_list]
        for want in ((30605, 5, 1), (30027, 4, 247), (30072, 1, 247), (30280, 2, 247)):
            self.assertIn(want, reads)


class _Dev:
    def __init__(self, with_new_states=True):
        self.states = {"inverterAlarm": "clear", "inverterAlarmRaw": 0}
        if with_new_states:
            self.states.update(alarmNames="", alarmSince="", alarmWordsRaw="")
        self.writes = []

    def updateStatesOnServer(self, states):
        self.writes.append(list(states))
        for s in states:
            self.states[s["key"]] = s["value"]


class TestPluginAlarms(unittest.TestCase):

    def _mk(self, prefs=None, dev=None, data_dir=True):
        p = plugin.Plugin.__new__(plugin.Plugin)
        p.logger = MagicMock()
        p.pluginPrefs = {} if prefs is None else prefs
        p.data_dir = _tmpdirs.mkdtemp() if data_dir is True else data_dir
        p.dev = _Dev() if dev is None else dev
        p._find_device = lambda which: p.dev
        p._trigger_event = MagicMock()
        p._send_pushover = MagicMock(return_value=True)
        p.modbus = MagicMock()
        return p

    def _run(self, p, data, now):
        with patch.object(plugin, "log") as lg:
            p._update_alarms(data, now=now)
        return lg

    def test_no_alarms_writes_states_and_says_nothing(self):
        p = self._mk()
        lg = self._run(p, _data(), 1_700_000_000.0)
        self.assertEqual(p.dev.states["inverterAlarm"], "clear")
        self.assertEqual(p.dev.states["alarmNames"], "No alarms")
        self.assertTrue(p.dev.states["alarmSince"].startswith("2023-11-14 22:13:20"))
        self.assertIn("30281 not reported", p.dev.states["alarmWordsRaw"])
        lg.assert_not_called()
        p._trigger_event.assert_not_called()
        p._send_pushover.assert_not_called()

    def test_an_alarm_is_named_fired_and_pushed_once(self):
        p = self._mk()
        self._run(p, _data(), 1000.0)
        lg = self._run(p, _data(r30605=1 << 2), 2000.0)
        self.assertEqual(p.dev.states["inverterAlarm"], "raised")
        self.assertEqual(p.dev.states["alarmNames"], "Inverter too hot")
        p._trigger_event.assert_called_once_with("alarmRaised")
        self.assertEqual(lg.call_args[1].get("level"), "WARNING")
        p._send_pushover.assert_called_once()
        title, body = p._send_pushover.call_args[0][:2]
        self.assertEqual(title, "Inverter alarm: inverter too hot")
        self.assertIn("raised an alarm: inverter too hot.", body)
        self.assertEqual(p._send_pushover.call_args[1]["priority"], "0")
        self._run(p, _data(r30605=1 << 2), 3000.0)
        p._send_pushover.assert_called_once()                  # not again
        self.assertEqual(p._trigger_event.call_count, 1)

    def test_clear_fires_at_once_and_pushes_after_the_hold(self):
        p = self._mk()
        self._run(p, _data(), 0.0)
        self._run(p, _data(r30607=1 << 4), 100.0)
        p._trigger_event.reset_mock()
        p._send_pushover.reset_mock()
        self._run(p, _data(), 200.0)
        p._trigger_event.assert_called_once_with("alarmCleared")
        self.assertEqual(p.dev.states["alarmNames"], "No alarms")
        p._send_pushover.assert_not_called()
        self._run(p, _data(), 200.0 + sa.CLEAR_HOLD_S)
        title, body = p._send_pushover.call_args[0][:2]
        self.assertEqual(title, "All inverter alarms have cleared")
        self.assertIn("had been raised at", body)

    def test_a_partial_snapshot_keeps_what_it_cannot_judge(self):
        p = self._mk()
        self._run(p, _data(r30280=1 << 1), 0.0)           # a plant-only alarm
        p._trigger_event.reset_mock()
        data = _data()
        del data["alarmWord30280"]
        self._run(p, data, 100.0)
        self.assertEqual(p.dev.states["inverterAlarm"], "raised")
        self.assertIn("Lost contact with the meter", p.dev.states["alarmNames"])
        self.assertIn("could not read register 30280", p.dev.states["alarmNames"])
        p._trigger_event.assert_not_called()            # no "cleared"

    def test_one_unread_word_does_not_freeze_the_alarm_state(self):
        p = self._mk()
        data = _data()
        del data["alarmWord30072"]                       # a plant register stops answering
        self._run(p, data, 0.0)
        self.assertEqual(p.dev.states["inverterAlarm"], "clear")
        self.assertEqual(p.dev.states["alarmNames"], "No alarms (could not read register 30072)")
        data = _data(r30605=1 << 2)
        del data["alarmWord30072"]
        self._run(p, data, 100.0)
        self.assertEqual(p.dev.states["inverterAlarm"], "raised")
        p._trigger_event.assert_called_once_with("alarmRaised")

    def test_two_unread_words_are_both_named(self):
        self.assertEqual(plugin._alarm_names_text((), (30072, 30280)),
                         "No alarms (could not read registers 30072 and 30280)")

    def test_a_reading_with_no_word_changes_nothing(self):
        p = self._mk()
        self._run(p, _data(r30605=1 << 2), 0.0)
        before = dict(p.dev.states)
        self._run(p, {}, 100.0)
        self.assertEqual(p.dev.states, before)
        self.assertEqual(p._trigger_event.call_count, 1)

    def test_the_same_alarms_in_another_order_are_no_change(self):
        w = sa.AlarmWatch()
        w.observe(("a", "b"), 100.0)
        change = w.observe(("b", "a"), 500.0)
        self.assertFalse(change.changed)
        self.assertEqual(w.since, 100.0)
        self.assertEqual(w.raised_at, {"a": 100.0, "b": 100.0})

    def test_the_state_text_is_sorted(self):
        self.assertEqual(plugin._alarm_names_text(["b", "a"]), plugin._alarm_names_text(["a", "b"]))

    def test_a_partial_reading_in_another_order_keeps_alarm_since(self):
        p = self._mk()
        self._run(p, _data(r30605=(1 << 2) | (1 << 10), r30607=1 << 4), 1000.0)
        since = p.dev.states["alarmSince"]
        data = _data(r30605=(1 << 2) | (1 << 10), r30607=1 << 4)
        del data["alarmWord30605"]                      # pcs1 now judged by 30027 (all zero)
        data["alarmWord30027"] = (1 << 2) | (1 << 10)
        self._run(p, data, 1100.0)
        self.assertEqual(p.dev.states["alarmSince"], since)
        self.assertEqual(p._trigger_event.call_count, 1)

    def test_the_new_states_wait_for_the_state_list(self):
        p = self._mk(dev=_Dev(with_new_states=False))
        self._run(p, _data(r30605=1 << 2), 0.0)
        self.assertEqual(p.dev.writes, [])
        p._trigger_event.assert_called_once_with("alarmRaised")

    def test_a_power_cut_alarm_is_not_pushed(self):
        p = self._mk()
        self._run(p, _data(), 0.0)
        self._run(p, _data(r30605=1 << 9), 10.0)
        self.assertEqual(p.dev.states["alarmNames"], "Grid power cut")
        p._trigger_event.assert_called_once_with("alarmRaised")
        p._send_pushover.assert_not_called()
        self._run(p, _data(), 20.0)
        self._run(p, _data(), 20.0 + sa.CLEAR_HOLD_S)
        p._send_pushover.assert_not_called()                    # no all-clear either

    def test_thermal_runaway_goes_at_high_priority(self):
        p = self._mk()
        self._run(p, _data(r30607=1 << 6), 0.0)
        self.assertEqual(p._send_pushover.call_args[1]["priority"], "1")
        self.assertIn("risk of fire", p._send_pushover.call_args[0][1])

    def test_the_setting_turns_the_pushes_off_not_the_events(self):
        p = self._mk(prefs={"alarmNotify": False})
        self._run(p, _data(r30605=1 << 2), 0.0)
        p._send_pushover.assert_not_called()
        p._trigger_event.assert_called_once_with("alarmRaised")

    def test_a_push_that_did_not_go_is_sent_later(self):
        p = self._mk()
        p._send_pushover.return_value = False
        self._run(p, _data(r30605=1 << 2), 0.0)
        self._run(p, _data(r30605=1 << 2), 60.0)
        self.assertEqual(p._send_pushover.call_count, 1)
        p._send_pushover.return_value = True
        self._run(p, _data(r30605=1 << 2), sa.RETRY_S)
        self.assertEqual(p._send_pushover.call_count, 2)
        self.assertIn("At ", p._send_pushover.call_args[0][1])

    def test_a_restart_does_not_raise_or_push_again(self):
        p = self._mk()
        self._run(p, _data(r30605=1 << 2), 0.0)
        q = self._mk(data_dir=p.data_dir)
        q.dev = p.dev
        self._run(q, _data(r30605=1 << 2), 100.0)
        q._trigger_event.assert_not_called()
        q._send_pushover.assert_not_called()
        self.assertTrue(os.path.exists(os.path.join(p.data_dir, "alarm_watch.json")))

    def test_no_control_path_is_touched(self):
        p = self._mk()
        self._run(p, _data(r30605=0xBFFF, r30607=0x7F, r30280=0xFFF0), 0.0)
        self.assertEqual(p.modbus.mock_calls, [])

    def test_the_stage_never_raises_and_warns_once(self):
        p = self._mk()
        p._update_alarms = MagicMock(side_effect=RuntimeError("boom"))
        with patch.object(plugin, "log") as lg:
            p._alarm_stage(_data())
            p._alarm_stage(_data())
        self.assertEqual(lg.call_count, 1)
        self.assertEqual(lg.call_args[1].get("level"), "WARNING")

    def test_the_poll_runs_the_stage_outside_the_lock(self):
        import threading
        p = self._mk()
        p._state_lock = threading.RLock()
        p.modbus = MagicMock()
        p.modbus.read_all.return_value = _data()
        p._apply_modbus_result = MagicMock()
        seen = {}

        def _stage(data):
            seen["locked"] = p._state_lock._is_owned()
        p._alarm_stage = _stage
        p._poll_modbus()
        self.assertEqual(seen, {"locked": False})
        p.modbus.read_all.return_value = None
        seen.clear()
        p._poll_modbus()
        self.assertEqual(seen, {})                              # nothing read, nothing checked


# 11:15pm on 7 December 2026, London (GMT, so the same in UTC).
T0 = 1796685300.0


class TestAlarmText(unittest.TestCase):

    def _check(self, text):
        text.encode("ascii")
        self.assertNotIn("|", text)
        self.assertNotIn("=", text)
        self.assertLessEqual(len(text), 1024)

    def test_one_and_several(self):
        t, b = plugin._alarm_raised_text(["inverter too hot"], ["inverter too hot"],
                                         {"inverter too hot": T0})
        self.assertEqual(t, "Inverter alarm: inverter too hot")
        self.assertIn("At 11:15pm the Sigenergy system raised an alarm: inverter too hot.", b)
        self._check(t)
        self._check(b)
        names = ["inverter too hot", "battery too cold", "grid voltage too high"]
        t, b = plugin._alarm_raised_text(names, names + ["grid power cut"],
                                         {n: T0 for n in names})
        self.assertEqual(t, "Inverter alarms: inverter too hot, battery too cold and "
                            "grid voltage too high")
        self.assertIn("raised three alarms: inverter too hot, battery too cold and grid "
                      "voltage too high. It was already reporting grid power cut.", b)
        for para in b.split("\n\n"):
            self.assertTrue(para.endswith("."), para)
        self._check(b)

    def test_different_times_say_since(self):
        _t, b = plugin._alarm_raised_text(["a", "b"], ["a", "b"], {"a": T0, "b": T0 + 3600})
        self.assertIn("Since 11:15pm the Sigenergy system has raised two alarms: a and b.", b)

    def test_unknown_bit_note(self):
        _t, b = plugin._alarm_raised_text(["unknown alarm bit 6 in the inverter alarm 2 word"], [],
                                          {}, unknown=True)
        self.assertIn("protocol document does not name", b)

    def test_clear(self):
        t, b = plugin._alarm_clear_text(T0 + 2100, T0)
        self.assertEqual(t, "All inverter alarms have cleared")
        self.assertEqual(b, "The last Sigenergy alarm cleared at 11:50pm. The first had "
                            "been raised at 11:15pm, 35 minutes earlier.")
        self._check(b)
        self.assertEqual(plugin._alarm_clear_text(None, None)[1],
                         "Every Sigenergy alarm has cleared.")

    def test_state_text(self):
        self.assertEqual(plugin._alarm_names_text(()), "No alarms")
        self.assertEqual(plugin._alarm_names_text(["a", "b"]), "A and b")
        self.assertEqual(plugin._alarm_since_text(None), "")


class TestPowerCutQuietAlarms(unittest.TestCase):
    """5.151.0 review: a power cut must not also send the grid-side alarms."""

    def _mk(self, cut=True):
        p = TestPluginAlarms._mk(TestPluginAlarms(), None)
        p.store = {"power_cut_started_at": datetime.now(timezone.utc) if cut else None}
        return p

    def _run(self, p, data, now):
        with patch.object(plugin, "log"):
            p._update_alarms(data, now=now)

    def test_the_constant_lists_the_grid_side_bits(self):
        names = {sa.ALARM_TABLES[t][b][1] for t, b in sa.GRID_SIDE}
        self.assertEqual(names, {"grid voltage too high", "grid voltage too low",
                                 "grid frequency too high", "grid frequency too low",
                                 "grid voltage out of balance", "a grid phase missing"})
        self.assertNotIn(("pcs1", 9), sa.GRID_SIDE)          # held back by NOT_PUSHED

    def test_grid_voltage_too_low_in_a_cut_gives_no_push_and_no_event(self):
        p = self._mk()
        self._run(p, _data(), 0.0)
        self._run(p, _data(r30605=1 << 11), 10.0)
        p._send_pushover.assert_not_called()
        p._trigger_event.assert_not_called()
        self.assertEqual(p.dev.states["alarmNames"], "Grid voltage too low")   # still shown
        self.assertEqual(p.dev.states["inverterAlarm"], "raised")

    def test_every_grid_side_bit_is_quiet_in_a_cut(self):
        for table, bit in sorted(sa.GRID_SIDE):
            p = self._mk()
            reg = {"pcs1": "r30605", "gateway": "r30608"}[table]
            self._run(p, _data(**{reg: 1 << bit}), 0.0)
            p._send_pushover.assert_not_called()
            p._trigger_event.assert_not_called()

    def test_the_inverters_own_cut_alarm_counts_as_a_cut(self):
        p = self._mk(cut=False)                 # the plugin has not noticed yet
        self._run(p, _data(r30605=(1 << 9) | (1 << 11)), 0.0)
        p._trigger_event.assert_called_once_with("alarmRaised")    # the cut alarm itself
        p._send_pushover.assert_not_called()

    def test_another_alarm_in_a_cut_is_still_told_alone(self):
        p = self._mk()
        self._run(p, _data(r30605=(1 << 11) | (1 << 2)), 0.0)
        p._trigger_event.assert_called_once_with("alarmRaised")
        title, body = p._send_pushover.call_args[0][:2]
        self.assertEqual(title, "Inverter alarm: inverter too hot")
        self.assertNotIn("grid voltage", title)

    def test_outside_a_cut_the_same_alarm_is_pushed(self):
        p = self._mk(cut=False)
        self._run(p, _data(r30605=1 << 11), 0.0)
        p._trigger_event.assert_called_once_with("alarmRaised")
        self.assertEqual(p._send_pushover.call_args[0][0], "Inverter alarm: grid voltage too low")

    def test_no_late_push_and_no_all_clear_when_the_grid_returns(self):
        p = self._mk()
        self._run(p, _data(r30605=1 << 11), 0.0)
        p.store["power_cut_started_at"] = None             # the grid is back
        self._run(p, _data(r30605=1 << 11), 30.0)          # still standing for a poll
        p._send_pushover.assert_not_called()
        self._run(p, _data(), 60.0)
        self._run(p, _data(), 60.0 + sa.CLEAR_HOLD_S)
        p._send_pushover.assert_not_called()
        self.assertEqual(p.dev.states["alarmNames"], "No alarms")

    def test_a_silenced_alarm_survives_a_restart(self):
        p = self._mk()
        self._run(p, _data(r30605=1 << 11), 0.0)
        q = self._mk(cut=False)
        q.data_dir = p.data_dir
        self._run(q, _data(r30605=1 << 11), 30.0)
        q._send_pushover.assert_not_called()

    def test_a_silenced_alarm_that_clears_and_returns_is_told(self):
        p = self._mk()
        self._run(p, _data(r30605=1 << 11), 0.0)
        self._run(p, _data(), 10.0)
        p.store["power_cut_started_at"] = None
        later = 20.0 + sa.GRID_QUIET_AFTER_CUT_S + 1        # past the quiet after a cut
        self._run(p, _data(r30605=1 << 11), later)
        p._send_pushover.assert_called_once()


class TestCorruptRecord(unittest.TestCase):
    """The alarm record on disk can be junk: start afresh and say so, never raise."""

    def _go(self, write):
        p = TestPluginAlarms._mk(TestPluginAlarms(), None)
        path = os.path.join(p.data_dir, "alarm_watch.json")
        write(path)
        with patch.object(plugin, "log") as lg:
            p._update_alarms(_data(r30605=1 << 2), now=1000.0)
        return p, lg

    def _warned(self, lg):
        return [c for c in lg.call_args_list
                if c[1].get("level") == "WARNING" and "could not be read" in c[0][0]]

    def test_truncated_json(self):
        p, lg = self._go(lambda path: open(path, "w").write('{"names": ["a"'))
        self.assertEqual(len(self._warned(lg)), 1)
        p._trigger_event.assert_called_once_with("alarmRaised")    # starts afresh

    def test_bytes_that_are_not_utf8(self):
        p, lg = self._go(lambda path: open(path, "wb").write(b"\xff\xfe\x00junk"))
        self.assertEqual(len(self._warned(lg)), 1)
        p._send_pushover.assert_called_once()

    def test_a_file_that_cannot_be_opened(self):
        p, lg = self._go(lambda path: os.mkdir(path))             # a directory, not a file
        self.assertEqual(len(self._warned(lg)), 1)
        p._trigger_event.assert_called_once_with("alarmRaised")

    def test_valid_json_of_the_wrong_shape_starts_afresh(self):
        p, _lg = self._go(lambda path: open(path, "w").write("[1, 2, 3]"))
        p._trigger_event.assert_called_once_with("alarmRaised")


class TestReviewTwoFixes(unittest.TestCase):
    """The audit of fcf0e04: carried 0xFFFF, the cut's edges, a stuck state, old records."""

    def _mk(self, cut=False, quiet=False):
        p = TestPluginAlarms._mk(TestPluginAlarms(), None)
        p.store = {"power_cut_started_at": datetime.now(timezone.utc) if cut else None}
        p._is_in_quiet_hours = MagicMock(return_value=quiet)
        return p

    def _run(self, p, data, now):
        with patch.object(plugin, "log") as lg:
            p._update_alarms(data, now=now)
        return lg

    # -- 2: a word that reads 0xFFFF is not an answer ------------------------
    def test_a_not_reported_word_does_not_judge_a_carried_alarm(self):
        data = _data(r30072=1 << 3, r30609=0xFFFF)          # DC charger alarm, plant copy
        reading = sa.decode(data)
        self.assertEqual(reading.names, ("DC charger equipment fault",))
        del data["alarmWord30072"]                          # now 30609 reads 0xFFFF, 30072 gone
        reading = sa.decode(data)
        self.assertEqual(reading.carried(("DC charger equipment fault",)),
                         ("DC charger equipment fault",))

    def test_no_false_cleared_when_the_only_judging_word_goes_unread(self):
        p = self._mk()
        data = _data(r30072=1 << 3, r30609=0xFFFF)
        self._run(p, data, 0.0)
        p._trigger_event.reset_mock()
        del data["alarmWord30072"]
        self._run(p, data, 100.0)
        p._trigger_event.assert_not_called()
        self.assertEqual(p.dev.states["inverterAlarm"], "raised")
        self.assertIn("DC charger equipment fault", p.dev.states["alarmNames"])

    # -- 3: no cleared, no all-clear for what was never announced ------------
    def test_alarm_cleared_is_not_fired_when_only_a_cuts_grid_alarms_stood(self):
        p = self._mk(cut=True)
        self._run(p, _data(r30605=1 << 11), 0.0)
        p.store["power_cut_started_at"] = None
        self._run(p, _data(), 30.0)
        p._trigger_event.assert_not_called()
        self._run(p, _data(), 30.0 + sa.CLEAR_HOLD_S + 1)
        p._send_pushover.assert_not_called()

    def test_the_cut_bit_itself_still_raises_and_clears(self):
        p = self._mk(cut=True)
        self._run(p, _data(r30605=1 << 9), 0.0)
        self._run(p, _data(), 50.0)
        self.assertEqual([c[0][0] for c in p._trigger_event.call_args_list],
                         ["alarmRaised", "alarmCleared"])

    def test_cleared_still_fires_when_an_announced_alarm_stood_with_them(self):
        p = self._mk(cut=True)
        self._run(p, _data(r30605=(1 << 11) | (1 << 2)), 0.0)
        p._trigger_event.reset_mock()
        self._run(p, _data(), 50.0)
        p._trigger_event.assert_called_once_with("alarmCleared")

    # -- 4: the slow tier lags the cut ---------------------------------------
    def test_a_grid_alarm_just_after_the_cut_ends_is_still_quiet(self):
        p = self._mk(cut=True)
        self._run(p, _data(), 0.0)
        self._run(p, _data(), 20.0)                         # last poll with the cut active
        p.store["power_cut_started_at"] = None             # a short cut, over
        self._run(p, _data(), 25.0)
        self._run(p, _data(r30605=1 << 11), 20.0 + sa.GRID_QUIET_AFTER_CUT_S - 5)
        p._send_pushover.assert_not_called()
        p._trigger_event.assert_not_called()

    def test_a_grid_alarm_well_after_the_cut_is_pushed(self):
        p = self._mk(cut=True)
        self._run(p, _data(), 0.0)
        self._run(p, _data(), 20.0)
        p.store["power_cut_started_at"] = None
        self._run(p, _data(), 25.0)
        self._run(p, _data(r30605=1 << 11), 20.0 + sa.GRID_QUIET_AFTER_CUT_S + 5)
        p._send_pushover.assert_called_once()

    def test_the_grace_survives_a_restart(self):
        p = self._mk(cut=True)
        self._run(p, _data(), 0.0)
        q = self._mk(cut=False)
        q.data_dir = p.data_dir
        self._run(q, _data(r30605=1 << 11), 60.0)
        q._send_pushover.assert_not_called()

    def test_the_grace_is_ten_minutes(self):
        self.assertEqual(sa.GRID_QUIET_AFTER_CUT_S, 600)

    # -- 5: an alarm standing before the cut keeps its normal path ------------
    def test_an_alarm_held_in_quiet_hours_before_the_cut_is_not_silenced_by_it(self):
        p = self._mk(cut=False, quiet=True)
        self._run(p, _data(), 0.0)
        self._run(p, _data(r30605=1 << 11), 10.0)           # held: quiet hours
        p._send_pushover.assert_not_called()
        p.store["power_cut_started_at"] = datetime.now(timezone.utc)
        self._run(p, _data(r30605=1 << 11), 40.0)            # the cut begins, alarm still there
        self.assertNotIn("grid voltage too low", p._alarm_watch.silenced)
        p.store["power_cut_started_at"] = None
        p._is_in_quiet_hours.return_value = False
        self._run(p, _data(r30605=1 << 11), 2000.0)
        p._send_pushover.assert_called_once()

    # -- 6: a stuck power-cut state --------------------------------------------
    def test_a_cut_state_older_than_two_days_is_not_believed(self):
        import time
        p = self._mk(cut=False)
        p.store["power_cut_started_at"] = datetime.now(timezone.utc) - timedelta(hours=49)
        with patch.object(plugin, "log") as lg:
            p._update_alarms(_data(r30605=1 << 11), now=time.time())
            p._update_alarms(_data(r30605=1 << 11), now=time.time() + 60)
        p._send_pushover.assert_called_once()                # treated normally
        warns = [c for c in lg.call_args_list
                 if c[1].get("level") == "WARNING" and "over two days" in c[0][0]]
        self.assertEqual(len(warns), 1)                      # said once

    def test_a_cut_state_under_two_days_is_believed(self):
        import time
        p = self._mk(cut=False)
        p.store["power_cut_started_at"] = datetime.now(timezone.utc) - timedelta(hours=47)
        self._run(p, _data(r30605=1 << 11), time.time())
        p._send_pushover.assert_not_called()

    def test_a_stuck_state_releases_what_it_silenced(self):
        import time
        p = self._mk(cut=False)
        p.store["power_cut_started_at"] = datetime.now(timezone.utc) - timedelta(hours=47)
        t = time.time()
        self._run(p, _data(r30605=1 << 11), t)
        p._send_pushover.assert_not_called()
        self._run(p, _data(r30605=1 << 11), t + 3 * 3600 + 1)    # now past 48 hours
        p._send_pushover.assert_called_once()

    # -- 8: wording ------------------------------------------------------------
    def test_the_earlier_paragraph_counts_what_it_lists(self):
        went = [(f"alarm number {i} " + "x" * 60, T0, T0 + 60, 1, True) for i in range(8)]   # long: forces the short list
        _t, b = plugin._alarm_raised_text(["x"], ["x"], {}, went=went)
        para = [x for x in b.split("\n\n") if x.startswith("Earlier")][0]
        self.assertIn("raised eight alarms", para)
        self.assertEqual(para.count("was raised at"), 4)
        self.assertIn("Four more also came and went.", para)

    def test_the_fire_paragraph_names_the_alarm(self):
        _t, b = plugin._alarm_raised_text(["inverter too hot", "arc fault on the solar wiring (AFCI)"],
                                          [], {}, urgent=True)
        self.assertTrue(b.startswith("Arc fault on the solar wiring (AFCI) can mean a risk of fire"))

    # -- 9: a record saved by the first 5.151.0 commit ---------------------------
    def test_an_old_register_name_is_read_as_the_new_name(self):
        self.assertEqual(sa.migrate_name("unknown alarm bit 6 in register 30606"),
                         "unknown alarm bit 6 in the inverter alarm 2 word")
        self.assertEqual(sa.migrate_name("unknown alarm bit 15 in register 30280"),
                         "unknown alarm bit 15 in the plant alarm 1 word")
        self.assertEqual(sa.migrate_name("inverter too hot"), "inverter too hot")
        self.assertEqual(sa.migrate_name("unknown alarm bit 1 in register 99999"),
                         "unknown alarm bit 1 in register 99999")

    def test_a_standing_alarm_in_an_old_record_is_not_pushed_again(self):
        p = self._mk()
        old = "unknown alarm bit 6 in register 30606"
        path = os.path.join(p.data_dir, "alarm_watch.json")
        w = sa.AlarmWatch()
        w.names = (old,)
        w.raised_at = {old: 100.0}
        w.pushed = {old: 100.0}
        w.spell_pushed = True
        with open(path, "w") as fh:
            json.dump(w.to_dict(), fh)
        self._run(p, _data(r30606=1 << 6), 500.0)
        p._send_pushover.assert_not_called()
        p._trigger_event.assert_not_called()
        self.assertEqual(p._alarm_watch.names, ("unknown alarm bit 6 in the inverter alarm 2 word",))


class TestThirdReviewFixes(unittest.TestCase):
    """The audit of 4026a19: alarmCleared owed, a clock step, a silent word, saves."""

    def _mk(self, cut=False, quiet=False):
        return TestReviewTwoFixes._mk(TestReviewTwoFixes(), cut=cut, quiet=quiet)

    def _run(self, p, data, now):
        with patch.object(plugin, "log"):
            p._update_alarms(data, now=now)

    def _events(self, p):
        return [c[0][0] for c in p._trigger_event.call_args_list]

    # -- 1: alarmCleared owed once alarmRaised has fired ----------------------
    def test_cut_bit_clears_first_and_a_grid_alarm_stays_into_the_next_reading(self):
        p = self._mk(cut=True)
        self._run(p, _data(r30605=(1 << 9) | (1 << 11)), 0.0)    # cut bit + grid voltage low
        self._run(p, _data(r30605=1 << 11), 30.0)                # cut bit gone, voltage stays
        self.assertEqual(self._events(p), ["alarmRaised"])
        self._run(p, _data(), 60.0)                              # voltage clears: the spell ends
        self.assertEqual(self._events(p), ["alarmRaised", "alarmCleared"])
        p._send_pushover.assert_not_called()

    def test_a_told_alarm_clears_first_then_a_silenced_one_ends_the_spell(self):
        p = self._mk(cut=False)
        self._run(p, _data(r30605=1 << 2), 0.0)                  # inverter too hot, told
        p.store["power_cut_started_at"] = datetime.now(timezone.utc)
        self._run(p, _data(r30605=(1 << 2) | (1 << 11)), 30.0)   # a grid alarm, silenced
        self._run(p, _data(r30605=1 << 11), 60.0)                # hot clears first
        self.assertEqual(self._events(p), ["alarmRaised"])
        self._run(p, _data(), 90.0)                              # the silenced one ends it
        self.assertEqual(self._events(p), ["alarmRaised", "alarmCleared"])
        self._run(p, _data(), 90.0 + sa.CLEAR_HOLD_S)
        titles = [c[0][0] for c in p._send_pushover.call_args_list]
        self.assertEqual(titles, ["Inverter alarm: inverter too hot",
                                  "All inverter alarms have cleared"])    # push and event agree

    def test_only_silenced_alarms_fire_neither(self):
        p = self._mk(cut=True)
        self._run(p, _data(r30605=1 << 11), 0.0)
        self._run(p, _data(), 30.0)
        self._run(p, _data(), 30.0 + sa.CLEAR_HOLD_S)
        p._trigger_event.assert_not_called()
        p._send_pushover.assert_not_called()

    def test_the_flag_is_saved_and_cleared(self):
        p = self._mk()
        self._run(p, _data(r30605=1 << 2), 0.0)
        self.assertTrue(p._alarm_watch.event_open)
        q = self._mk()
        q.data_dir = p.data_dir
        self._run(q, _data(), 30.0)                              # a restart in the middle
        self.assertEqual(self._events(q), ["alarmCleared"])
        self.assertFalse(q._alarm_watch.event_open)
        self._run(q, _data(r30605=1 << 2), 60.0)
        self._run(q, _data(), 90.0)
        self.assertEqual(self._events(q), ["alarmCleared", "alarmRaised", "alarmCleared"])

    def test_a_released_silenced_alarm_that_is_then_told_ends_with_alarmCleared(self):
        import time
        p = self._mk(cut=False)
        p.store["power_cut_started_at"] = datetime.now(timezone.utc) - timedelta(hours=47)
        t = time.time()
        self._run(p, _data(r30605=1 << 11), t)                   # silenced: no event
        self._run(p, _data(r30605=1 << 11), t + 3 * 3600 + 1)    # stale, released, pushed
        p._send_pushover.assert_called_once()
        self._run(p, _data(), t + 3 * 3600 + 30)
        self.assertEqual(self._events(p), ["alarmCleared"])

    # -- 2: the clock steps back in the grace ---------------------------------
    def test_a_clock_step_back_does_not_end_the_grace(self):
        p = self._mk(cut=True)
        self._run(p, _data(), 1000.0)
        p.store["power_cut_started_at"] = None
        self._run(p, _data(), 1005.0)
        self._run(p, _data(r30605=1 << 11), 900.0)               # the clock stepped back 100 s
        p._send_pushover.assert_not_called()
        p._trigger_event.assert_not_called()

    def test_a_clock_step_back_inside_a_cut_keeps_it_one_spell(self):
        p = self._mk(cut=True)
        self._run(p, _data(), 1000.0)
        self._run(p, _data(r30605=1 << 11), 900.0)
        p._send_pushover.assert_not_called()
        self.assertEqual(p._alarm_watch.cut_since, 1000.0)

    # -- the audit of 052c853 --------------------------------------------------
    def test_a_saved_cut_time_a_day_in_the_future_is_dropped(self):
        T = 1_800_000_000.0
        p = self._mk(cut=True)
        self._run(p, _data(), T + 86400)                         # the cut, by a clock a day ahead
        p.store["power_cut_started_at"] = None
        self._run(p, _data(), T + 86400 + 5)
        self._run(p, _data(r30605=1 << 11), T)                   # the clock was set back a day
        p._send_pushover.assert_called_once()
        self.assertEqual(self._events(p), ["alarmRaised"])
        self.assertIsNone(p._alarm_watch.cut_seen_at)

    def test_a_cut_started_a_day_ahead_is_a_new_spell_after_a_step_back(self):
        T = 1_800_000_000.0
        p = self._mk(cut=True)
        p.store["power_cut_started_at"] = datetime.fromtimestamp(T, timezone.utc)
        self._run(p, _data(), T + 86400)
        self._run(p, _data(), T)                                 # clock back a day, cut still on
        self.assertEqual(p._alarm_watch.cut_since, T)
        self._run(p, _data(r30605=1 << 11), T + 10)
        p._send_pushover.assert_not_called()                     # still quiet: a cut is on

    def test_a_saved_cut_since_in_the_future_is_reset(self):
        T = 1_800_000_000.0
        p = self._mk(cut=True)
        self._run(p, _data(), T)
        p._alarm_watch.cut_since = T + 86400                     # as a stepped clock leaves it
        self._run(p, _data(), T + 5)
        self.assertEqual(p._alarm_watch.cut_since, T + 5)

    def test_an_old_record_with_a_told_alarm_standing_owes_alarmCleared(self):
        w = sa.AlarmWatch.from_dict({"names": ["inverter too hot"], "spell_pushed": True})
        self.assertTrue(w.event_open)
        p = self._mk()
        path = os.path.join(p.data_dir, "alarm_watch.json")
        with open(path, "w") as fh:
            json.dump({"names": ["inverter too hot"], "spell_pushed": True,
                       "raised_at": {"inverter too hot": 1.0}}, fh)
        self._run(p, _data(), 30.0)
        self.assertEqual(self._events(p), ["alarmCleared"])

    def test_the_flag_is_not_loaded_with_no_alarm_standing(self):
        for rec in ({"event_open": True}, {"event_open": True, "names": []},
                    {"spell_pushed": True}, {"event_open": True, "names": None}):
            self.assertFalse(sa.AlarmWatch.from_dict(rec).event_open, rec)
        self.assertTrue(sa.AlarmWatch.from_dict(
            {"event_open": True, "names": ["a"]}).event_open)
        p = self._mk()
        path = os.path.join(p.data_dir, "alarm_watch.json")
        with open(path, "w") as fh:
            json.dump({"event_open": True}, fh)
        self._run(p, _data(), 30.0)
        p._trigger_event.assert_not_called()

    def test_a_went_message_leaves_the_flag_unset(self):
        w = sa.AlarmWatch()
        w.observe(("a",), 0.0)
        w._hold(("a",), 0.0, quiet=True)                          # raised in quiet hours
        w.observe((), 10.0)                                       # came and went, never told
        self.assertTrue(w.came_and_went())
        w.push_result("went", (), True, 700.0)
        self.assertFalse(w.event_open)
        w.push_result("raised", ("b",), True, 800.0)
        self.assertTrue(w.event_open)

    def test_the_two_notes_are_joined_with_a_comma(self):
        self.assertEqual(plugin._alarm_names_text(["a"], (30027, 30605), (30609,)),
                         "A (could not read registers 30027 and 30605, "
                         "no reading from register 30609)")

    # -- 3: a carried alarm waiting on a word that reads 0xFFFF ---------------
    def test_a_carried_alarm_waiting_on_a_silent_word_is_noted(self):
        p = self._mk()
        data = _data(r30072=1 << 3, r30609=0xFFFF)
        self._run(p, data, 0.0)
        self.assertEqual(p.dev.states["alarmNames"], "DC charger equipment fault")
        del data["alarmWord30072"]
        self._run(p, data, 30.0)
        self.assertEqual(p.dev.states["alarmNames"],
                         "DC charger equipment fault (could not read register 30072, "
                         "no reading from register 30609)")

    def test_a_register_that_always_reads_0xffff_is_not_noted(self):
        p = self._mk()
        self._run(p, _data(), 0.0)                                # 30281 reads 0xFFFF
        self.assertEqual(p.dev.states["alarmNames"], "No alarms")

    def test_the_state_text_for_silent_registers(self):
        self.assertEqual(plugin._alarm_names_text(["a"], (), (30609,)),
                         "A (no reading from register 30609)")
        self.assertEqual(plugin._alarm_names_text(["a"], (), (30609, 30072)),
                         "A (no reading from registers 30609 and 30072)")

    # -- 4: the record is not rewritten every poll of a cut --------------------
    def _saves(self, p):
        return [c for c in p._alarm_watch_save_calls]

    def _mk_counting(self, **kw):
        p = self._mk(**kw)
        p._alarm_watch_save_calls = []
        orig = p._alarm_watch_save
        p._alarm_watch_save = lambda: (p._alarm_watch_save_calls.append(1), orig())[1]
        return p

    def test_a_cut_does_not_rewrite_the_record_every_poll(self):
        p = self._mk_counting(cut=True)
        self._run(p, _data(), 1000.0)
        base = len(p._alarm_watch_save_calls)
        for i in range(1, 11):
            self._run(p, _data(), 1000.0 + 5 * i)                # ten polls in under a minute
        self.assertEqual(len(p._alarm_watch_save_calls), base)
        self._run(p, _data(), 1000.0 + 61)                       # a minute on: written
        self.assertEqual(len(p._alarm_watch_save_calls), base + 1)

    def test_a_real_change_during_a_cut_is_saved_at_once(self):
        p = self._mk_counting(cut=True)
        self._run(p, _data(), 1000.0)
        base = len(p._alarm_watch_save_calls)
        self._run(p, _data(r30605=1 << 2), 1005.0)
        self.assertEqual(len(p._alarm_watch_save_calls), base + 1)

    def test_the_grace_is_right_after_a_restart_within_a_minute_of_drift(self):
        p = self._mk(cut=True)
        for i in range(0, 12):
            self._run(p, _data(), 1000.0 + 5 * i)                # last poll 1055, saved 1000
        q = self._mk(cut=False)
        q.data_dir = p.data_dir
        self._run(q, _data(r30605=1 << 11), 1055.0 + sa.GRID_QUIET_AFTER_CUT_S - 70)
        q._send_pushover.assert_not_called()

    # -- 5: gaps that survived mutation ------------------------------------------
    def test_a_second_cut_days_later_is_not_judged_stale(self):
        import time
        t = time.time()
        p = self._mk(cut=False)
        p.store["power_cut_started_at"] = datetime.fromtimestamp(t, timezone.utc)
        self._run(p, _data(), t)
        p.store["power_cut_started_at"] = None
        self._run(p, _data(), t + 60)
        later = t + 3 * 86400
        p.store["power_cut_started_at"] = datetime.fromtimestamp(later, timezone.utc)
        self._run(p, _data(r30605=1 << 11), later + 10)
        p._send_pushover.assert_not_called()                      # a fresh spell, quiet
        self.assertEqual(p._alarm_watch.cut_since, later + 10)

    def test_the_list_limit_names_one_over_and_counts_two(self):
        five = ["a", "b", "c", "d", "e"]
        self.assertEqual(plugin._alarm_list_words(five, 4), "a, b, c, d and e")
        self.assertEqual(plugin._alarm_list_words(five + ["f"], 4), "a, b, c, d and two more")
        self.assertEqual(plugin._alarm_list_words(["a", "b", "c"], 2), "a, b and c")
        self.assertEqual(plugin._alarm_list_words(["a", "b", "c", "d"], 2), "a, b and two more")
        self.assertEqual(plugin._alarm_list_words(five, None), "a, b, c, d and e")

    def test_a_long_body_falls_back_to_the_short_list(self):
        six = [chr(97 + i) * 150 for i in range(6)]
        _t, b = plugin._alarm_raised_text(six, six, {})
        self.assertIn(" and two more.", b)
        self.assertNotIn(six[5], b)

    def test_the_dashboard_names_are_sorted(self):
        h = TestDashboardPayload()._health(_data(r30605=(1 << 2) | (1 << 10), r30607=1 << 4))
        self.assertEqual(h["alarm_names"], sorted(h["alarm_names"]))
        self.assertEqual(len(h["alarm_names"]), 3)


class TestLongPushes(unittest.TestCase):
    """A push for many alarms: a short title, and the fire warning never cut."""

    def _fifteen(self):
        return [f"unknown alarm bit {i} in the inverter alarm 2 word" for i in range(15)]

    def test_the_title_is_short_and_says_how_many_more(self):
        names = self._fifteen()
        t, _b = plugin._alarm_raised_text(names, names, {n: T0 for n in names})
        self.assertEqual(t, "Inverter alarms: " + names[0] + ", " + names[1] + " and 13 more")
        t4, _ = plugin._alarm_raised_text(names[:7], names[:7], {})
        self.assertTrue(t4.endswith(" and five more"), t4)
        self.assertLess(len(t), 250)
        t.encode("ascii")

    def test_three_are_all_named(self):
        t, _b = plugin._alarm_raised_text(["a", "b", "c"], ["a", "b", "c"], {})
        self.assertEqual(t, "Inverter alarms: a, b and c")

    def test_a_very_long_name_is_still_capped(self):
        t, _b = plugin._alarm_raised_text(["x" * 400], ["x" * 400], {})
        self.assertLessEqual(len(t), 200)           # a literal: not the constant under test
        self.assertLess(len(t), 250)

    def test_fifteen_alarms_keep_the_fire_warning_and_the_cap(self):
        names = self._fifteen() + ["battery thermal runaway"]
        _t, b = plugin._alarm_raised_text(names, names, {n: T0 for n in names},
                                          urgent=True, unknown=True)
        self.assertLessEqual(len(b), 1024)
        self.assertTrue(b.startswith("Battery thermal runaway can mean a risk of fire"))
        b.encode("ascii")
        self.assertNotIn("|", b)
        self.assertNotIn("=", b)

    def test_even_an_extreme_body_keeps_the_fire_warning(self):
        names = ["a rather long alarm name number %d" % i for i in range(80)]
        _t, b = plugin._alarm_raised_text(names, names, {}, urgent=True)
        self.assertLessEqual(len(b), 1024)
        self.assertIn("risk of fire", b)

    def test_names_that_stay_long_are_cut_at_the_end_not_the_front(self):
        names = [chr(97 + i) * 300 for i in range(6)]
        _t, b = plugin._alarm_raised_text(names, names, {}, urgent=True)
        self.assertLessEqual(len(b), 1024)
        self.assertTrue(b.startswith("This can mean a risk of fire"))      # no named urgent alarm
        self.assertTrue(b.endswith("..."))

    def test_the_fire_warning_comes_before_the_list(self):
        _t, b = plugin._alarm_raised_text(["battery thermal runaway"],
                                          ["battery thermal runaway"], {}, urgent=True)
        self.assertLess(b.index("risk of fire"), b.index("raised an alarm"))

    def test_the_went_title_is_short_too(self):
        went = [(n, T0, T0 + 60, 1, False) for n in self._fifteen()]
        t, _b = plugin._alarm_went_text(went, ())
        self.assertLess(len(t), 250)
        self.assertIn("and 13 more", t)


class TestHeldAlarmsAreToldLater(unittest.TestCase):
    """Gap 1 (coordinator, 07-12-2026): an alarm raised while no push could go
    (quiet hours or a failed send) and cleared before the next try was never
    told. Now it is held and told once quiet hours end or a retry goes."""

    def _quiet_spell(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        w.observe(("a",), 100.0)
        self.assertIsNone(w.push_due(("a",), 100.0, quiet=True))
        w.observe((), 700.0)
        self.assertIsNone(w.push_due((), 700.0, quiet=True))
        return w

    def test_quiet_hours_hold_without_trying(self):
        w = self._quiet_spell()
        self.assertIsNone(w.last_try)                  # nothing was attempted
        self.assertEqual(w.came_and_went(), [("a", 100.0, 700.0, 1, True)])

    def test_told_when_quiet_hours_end_even_though_cleared(self):
        w = self._quiet_spell()
        self.assertEqual(w.push_due((), 5000.0), ("went", ()))
        w.push_result("went", (), True, 5000.0)
        self.assertEqual(w.came_and_went(), [])
        self.assertIsNone(w.push_due((), 5001.0))
        self.assertIsNone(w.push_due((), 50000.0))     # no separate all-clear

    def test_a_failed_send_then_a_clear_is_told_at_the_retry(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        w.observe(("a",), 10.0)
        self.assertEqual(w.push_due(("a",), 10.0), ("raised", ("a",)))
        w.push_result("raised", ("a",), False, 10.0)
        w.observe((), 70.0)
        self.assertIsNone(w.push_due((), 10.0 + sa.RETRY_S - 1))
        self.assertEqual(w.push_due((), 10.0 + sa.RETRY_S), ("went", ()))
        self.assertEqual(w.came_and_went(), [("a", 10.0, 70.0, 1, False)])

    def test_an_unsent_came_and_went_is_kept_for_the_next_try(self):
        w = self._quiet_spell()
        self.assertEqual(w.push_due((), 5000.0), ("went", ()))
        w.push_result("went", (), False, 5000.0)
        self.assertIsNone(w.push_due((), 5000.0 + sa.RETRY_S - 1))
        self.assertEqual(w.push_due((), 5000.0 + sa.RETRY_S), ("went", ()))

    def test_a_return_just_after_the_message_is_not_news(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        w.observe(("a",), 100.0)
        w.push_due(("a",), 100.0, quiet=True)
        w.observe((), 4900.0)
        self.assertEqual(w.push_due((), 5000.0), ("went", ()))
        w.push_result("went", (), True, 5000.0)
        w.observe(("a",), 5100.0)                      # inside the hold from 4900
        self.assertIsNone(w.push_due(("a",), 5100.0))
        w.observe((), 5200.0)
        w.observe(("a",), 5200.0 + sa.CLEAR_HOLD_S)
        self.assertEqual(w.push_due(("a",), 5200.0 + sa.CLEAR_HOLD_S), ("raised", ("a",)))

    def test_one_message_when_the_held_news_says_all_clear(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        w.observe(("a",), 10.0)
        w.push_result("raised", ("a",), True, 10.0)
        w.observe(("a", "b"), 100.0)
        self.assertIsNone(w.push_due(("a", "b"), 100.0, quiet=True))
        w.observe((), 200.0)
        self.assertEqual(w.push_due((), 5000.0), ("went", ()))
        w.push_result("went", (), True, 5000.0)
        self.assertIsNone(w.push_due((), 6000.0))      # no all-clear on top

    def test_a_hold_that_then_fails_to_send_is_not_called_quiet(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        w.observe(("a",), 100.0)
        self.assertIsNone(w.push_due(("a",), 100.0, quiet=True))
        self.assertEqual(w.push_due(("a",), 5000.0), ("raised", ("a",)))
        w.push_result("raised", ("a",), False, 5000.0)
        w.observe((), 5100.0)
        self.assertEqual(w.push_due((), 5000.0 + sa.RETRY_S), ("went", ()))
        self.assertEqual(w.came_and_went(), [("a", 100.0, 5100.0, 1, False)])

    def test_a_flapping_held_alarm_is_counted(self):
        w = self._quiet_spell()
        w.observe(("a",), 800.0)
        self.assertIsNone(w.push_due(("a",), 800.0, quiet=True))
        w.observe((), 900.0)
        self.assertEqual(w.came_and_went(), [("a", 100.0, 900.0, 2, True)])

    def test_a_held_alarm_still_standing_is_announced_as_standing(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        w.observe(("a",), 100.0)
        self.assertIsNone(w.push_due(("a",), 100.0, quiet=True))
        self.assertEqual(w.push_due(("a",), 5000.0), ("raised", ("a",)))
        self.assertEqual(w.came_and_went(), [])

    def test_held_ones_ride_with_a_new_raise(self):
        w = self._quiet_spell()
        w.observe(("b",), 1000.0)
        self.assertIsNone(w.push_due(("b",), 1000.0, quiet=True))
        self.assertEqual(w.push_due(("b",), 5000.0), ("raised", ("b",)))
        self.assertEqual([x[0] for x in w.came_and_went()], ["a"])
        w.push_result("raised", ("b",), True, 5000.0)
        self.assertEqual(w.came_and_went(), [])
        w.observe((), 6000.0)                          # b was pushed: all-clear due
        self.assertEqual(w.push_due((), 6000.0 + sa.CLEAR_HOLD_S), ("clear", ()))

    def test_an_urgent_alarm_goes_through_quiet_hours(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        name = "battery thermal runaway"
        self.assertIn(name, sa.URGENT_NAMES)
        w.observe((name,), 10.0)
        self.assertEqual(w.push_due((name,), 10.0, quiet=True), ("raised", (name,)))

    def test_the_all_clear_waits_for_quiet_hours_to_end(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        w.observe(("a",), 10.0)
        w.push_result("raised", ("a",), True, 10.0)
        w.observe((), 20.0)
        t = 20.0 + sa.CLEAR_HOLD_S
        self.assertIsNone(w.push_due((), t, quiet=True))
        self.assertIsNone(w.last_try)
        self.assertEqual(w.push_due((), t + 60), ("clear", ()))

    def test_round_trip_keeps_what_is_held(self):
        w = self._quiet_spell()
        back = sa.AlarmWatch.from_dict(json.loads(json.dumps(w.to_dict())))
        self.assertEqual(back.to_dict(), w.to_dict())
        self.assertEqual(back.came_and_went(), [("a", 100.0, 700.0, 1, True)])
        junk = sa.AlarmWatch.from_dict({"missed": {"a": "x", "b": {"raised": "y"}},
                                        "gone_at": [1], "spell_pushed": "yes"})
        self.assertEqual(junk.came_and_went(), [])
        self.assertFalse(junk.spell_pushed)


class TestAReturningAlarmIsToldAgain(unittest.TestCase):
    """Gap 2 (coordinator, 07-12-2026): an alarm that cleared and came back while
    another stood was never pushed again. Now each alarm is forgotten once it
    has been clear for CLEAR_HOLD_S; a flicker inside that costs nothing."""

    def _two(self):
        w = sa.AlarmWatch()
        w.observe((), 0.0)
        w.observe(("a", "b"), 10.0)
        w.push_result("raised", ("a", "b"), True, 10.0)
        w.observe(("b",), 100.0)
        return w

    def test_back_after_the_hold_is_pushed(self):
        w = self._two()
        self.assertIsNone(w.push_due(("b",), 100.0 + sa.CLEAR_HOLD_S))
        w.observe(("a", "b"), 100.0 + sa.CLEAR_HOLD_S + 50)
        self.assertEqual(w.push_due(("a", "b"), 100.0 + sa.CLEAR_HOLD_S + 50),
                         ("raised", ("a",)))

    def test_back_after_the_hold_with_no_check_between(self):
        w = self._two()
        w.observe(("a", "b"), 100.0 + sa.CLEAR_HOLD_S)
        self.assertEqual(w.push_due(("a", "b"), 100.0 + sa.CLEAR_HOLD_S),
                         ("raised", ("a",)))

    def test_back_inside_the_hold_is_not_pushed(self):
        w = self._two()
        self.assertIsNone(w.push_due(("b",), 100.0 + sa.CLEAR_HOLD_S - 1))
        w.observe(("a", "b"), 100.0 + sa.CLEAR_HOLD_S - 1)
        self.assertIsNone(w.push_due(("a", "b"), 100.0 + sa.CLEAR_HOLD_S - 1))
        # and the hold starts again from its next clear
        w.observe(("b",), 2000.0)
        w.observe(("a", "b"), 2000.0 + sa.CLEAR_HOLD_S - 1)
        self.assertIsNone(w.push_due(("a", "b"), 2000.0 + sa.CLEAR_HOLD_S - 1))

    def test_the_all_clear_still_follows_a_spell(self):
        w = self._two()
        w.observe((), 200.0)
        self.assertIsNone(w.push_due((), 200.0 + sa.CLEAR_HOLD_S - 1))
        self.assertEqual(w.push_due((), 200.0 + sa.CLEAR_HOLD_S), ("clear", ()))
        self.assertEqual((w.pushed, w.gone_at), ({}, {}))   # forgotten, not kept for ever
        w.push_result("clear", (), True, 200.0 + sa.CLEAR_HOLD_S)
        self.assertIsNone(w.push_due((), 99999.0))
        w.observe(("a",), 100000.0)                    # a new spell is told
        self.assertEqual(w.push_due(("a",), 100000.0), ("raised", ("a",)))


class TestPluginHeldAndReturning(unittest.TestCase):

    def _mk(self, quiet=False):
        p = TestPluginAlarms._mk(TestPluginAlarms(), None)
        p._is_in_quiet_hours = MagicMock(return_value=quiet)
        return p

    def _run(self, p, data, now):
        with patch.object(plugin, "log"):
            p._update_alarms(data, now=now)

    def test_came_and_went_in_quiet_hours_is_told_after(self):
        p = self._mk(quiet=True)
        self._run(p, _data(), T0 - 60)
        self._run(p, _data(r30605=1 << 2), T0)
        self._run(p, _data(), T0 + 600)
        self._run(p, _data(), T0 + 3600)
        p._send_pushover.assert_not_called()           # nothing tried in quiet hours
        self.assertTrue(os.path.exists(os.path.join(p.data_dir, "alarm_watch.json")))
        p._is_in_quiet_hours.return_value = False
        self._run(p, _data(), T0 + 8 * 3600)
        p._send_pushover.assert_called_once()
        title, body = p._send_pushover.call_args[0][:2]
        self.assertEqual(title, "An inverter alarm came and went: inverter too hot")
        self.assertIn("During quiet hours", body)
        self.assertIn("Inverter too hot was raised at 11:15pm and cleared at 11:25pm.", body)
        self.assertIn("Every alarm has now cleared.", body)
        self.assertEqual(p._send_pushover.call_args[1]["priority"], "0")
        self._run(p, _data(), T0 + 9 * 3600)
        p._send_pushover.assert_called_once()          # no all-clear on top

    def test_a_held_set_survives_a_restart(self):
        p = self._mk(quiet=True)
        self._run(p, _data(), T0 - 60)
        self._run(p, _data(r30605=1 << 2), T0)
        self._run(p, _data(), T0 + 600)
        q = self._mk(quiet=False)
        q.data_dir, q.dev = p.data_dir, p.dev
        self._run(q, _data(), T0 + 8 * 3600)
        self.assertEqual(q._send_pushover.call_args[0][0],
                         "An inverter alarm came and went: inverter too hot")

    def test_an_urgent_alarm_that_came_and_went_is_told_at_high_priority(self):
        p = self._mk()
        p._send_pushover.return_value = False
        self._run(p, _data(), T0 - 60)
        self._run(p, _data(r30607=1 << 6), T0)
        self._run(p, _data(), T0 + 60)
        p._send_pushover.return_value = True
        self._run(p, _data(), T0 + sa.RETRY_S)
        self.assertEqual(p._send_pushover.call_count, 2)
        self.assertEqual(p._send_pushover.call_args[0][0],
                         "An inverter alarm came and went: battery thermal runaway")
        self.assertEqual(p._send_pushover.call_args[1]["priority"], "1")
        self.assertIn("While its messages could not be sent", p._send_pushover.call_args[0][1])

    def test_a_retry_that_goes_is_remembered_over_a_restart(self):
        p = self._mk()
        p._send_pushover.return_value = False
        self._run(p, _data(), 0.0)
        self._run(p, _data(r30605=1 << 2), 10.0)
        p._send_pushover.return_value = True
        self._run(p, _data(r30605=1 << 2), 10.0 + sa.RETRY_S)
        self.assertEqual(p._send_pushover.call_count, 2)
        q = self._mk()
        q.data_dir, q.dev = p.data_dir, p.dev
        self._run(q, _data(r30605=1 << 2), 20.0 + sa.RETRY_S)
        q._send_pushover.assert_not_called()

    def test_quiet_hours_unknown_means_not_quiet(self):
        p = self._mk()
        p._is_in_quiet_hours = MagicMock(side_effect=RuntimeError("x"))
        self._run(p, _data(), 0.0)
        self._run(p, _data(r30605=1 << 2), 10.0)
        p._send_pushover.assert_called_once()

    def test_thermal_runaway_still_goes_in_quiet_hours(self):
        p = self._mk(quiet=True)
        self._run(p, _data(), T0 - 60)
        self._run(p, _data(r30607=1 << 6), T0)
        p._send_pushover.assert_called_once()
        self.assertEqual(p._send_pushover.call_args[1]["priority"], "1")

    def test_a_returning_alarm_is_pushed_while_another_stands(self):
        p = self._mk()
        self._run(p, _data(), 0.0)
        self._run(p, _data(r30605=(1 << 2) | (1 << 3)), 10.0)
        self.assertEqual(p._send_pushover.call_count, 1)
        self._run(p, _data(r30605=1 << 3), 100.0)
        self._run(p, _data(r30605=(1 << 2) | (1 << 3)), 200.0)        # flicker
        self.assertEqual(p._send_pushover.call_count, 1)
        self._run(p, _data(r30605=1 << 3), 300.0)
        self._run(p, _data(r30605=(1 << 2) | (1 << 3)), 300.0 + sa.CLEAR_HOLD_S)
        self.assertEqual(p._send_pushover.call_count, 2)
        self.assertEqual(p._send_pushover.call_args[0][0], "Inverter alarm: inverter too hot")


class TestWentText(unittest.TestCase):

    def _check(self, text):
        TestAlarmText._check(self, text)

    def test_one_and_several(self):
        t, b = plugin._alarm_went_text([("inverter too hot", T0, T0 + 600, 1, True)], ())
        self.assertEqual(t, "An inverter alarm came and went: inverter too hot")
        self.assertEqual(b.split("\n\n")[0],
                         "During quiet hours the Sigenergy system raised an alarm that "
                         "cleared again before it could be told. Inverter too hot was "
                         "raised at 11:15pm and cleared at 11:25pm. Every alarm has now cleared.")
        went = [("inverter too hot", T0, T0 + 600, 1, False),
                ("lost contact with the meter", T0 + 3600, T0 + 4500, 3, True)]
        t, b = plugin._alarm_went_text(went, ("battery too cold",))
        self.assertEqual(t, "Two inverter alarms came and went: inverter too hot and "
                            "lost contact with the meter")
        self.assertIn("While its messages could not be sent the Sigenergy system raised two "
                      "alarms that cleared again before they could be told.", b)
        self.assertIn("Lost contact with the meter came and went three times between "
                      "12:15am and 12:30am.", b)
        self.assertIn("It is still reporting battery too cold.", b)
        self.assertNotIn("Every alarm has now cleared", b)
        for para in b.split("\n\n"):
            self.assertTrue(para.endswith("."), para)
        self._check(t)
        self._check(b)

    def test_twice_and_same_minute(self):
        _t, b = plugin._alarm_went_text([("a", T0, T0 + 20, 2, True)], ())
        self.assertIn("A came and went twice at 11:15pm.", b)
        _t, b = plugin._alarm_went_text([("a", T0, T0 + 20, 1, True)], ())
        self.assertIn("A was raised and cleared at 11:15pm.", b)

    def test_urgent_and_unknown_notes(self):
        _t, b = plugin._alarm_went_text(
            [("battery thermal runaway", T0, T0 + 60, 1, False),
             ("unknown alarm bit 6 in the inverter alarm 2 word", T0, T0 + 60, 1, False)], ())
        self.assertIn("risk of fire", b)
        self.assertIn("protocol document does not name", b)

    def test_riding_with_a_raise(self):
        _t, b = plugin._alarm_raised_text(["b"], ["b"], {"b": T0 + 3600},
                                          went=[("a", T0, T0 + 600, 1, True)])
        self.assertIn("Earlier, during quiet hours, it also raised an alarm that cleared "
                      "again. A was raised at 11:15pm and cleared at 11:25pm.", b)


class TestDashboardPayload(unittest.TestCase):
    """/api/status inverter_health: alarm from every word, and the names."""

    def _health(self, inv):
        import test_concurrency as TC                 # its dashboard-ready plugin
        p = TC._mk_plugin()
        p.latest_inverter_data = inv
        d = p.get_dashboard_data()
        self.assertNotIn("error", d, d.get("error"))
        return d["inverter_health"]

    def test_raised_from_a_word_other_than_word_1(self):
        h = self._health(_data(r30607=1 << 4))
        self.assertEqual(h["alarm"], "raised")
        self.assertEqual(h["alarm_names"], ["battery too cold"])

    def test_clear_and_unknown(self):
        h = self._health(_data())
        self.assertEqual((h["alarm"], h["alarm_names"]), ("clear", []))
        partial = _data(r30607=1 << 4)
        del partial["alarmWord30281"]
        h = self._health(partial)               # no alarm record to carry from
        self.assertEqual((h["alarm"], h["alarm_names"]), (None, None))
        h = self._health({})
        self.assertEqual((h["alarm"], h["alarm_names"]), (None, None))


    def _health_with_record(self, inv, names):
        import test_concurrency as TC
        p = TC._mk_plugin()
        p.latest_inverter_data = inv
        p._alarm_watch = sa.AlarmWatch()
        p._alarm_watch.names = tuple(names)
        d = p.get_dashboard_data()
        self.assertNotIn("error", d, d.get("error"))
        return d["inverter_health"]

    def test_a_carried_alarm_still_shows_on_the_dashboard(self):
        """Audit: thermal runaway stands, then 30607 and 30029 go unread."""
        inv = _data()
        del inv["alarmWord30607"]
        del inv["alarmWord30029"]
        h = self._health_with_record(inv, ["battery thermal runaway"])
        self.assertEqual((h["alarm"], h["alarm_names"]), ("raised", ["battery thermal runaway"]))

    def test_words_read_and_clear_still_clear_the_dashboard(self):
        h = self._health_with_record(_data(), ["battery thermal runaway"])
        self.assertEqual((h["alarm"], h["alarm_names"]), ("clear", []))


class TestXml(unittest.TestCase):

    def _root(self, name):
        return ET.parse(os.path.join(PLUGIN_DIR, name)).getroot()

    def test_events(self):
        ids = {e.get("id") for e in self._root("Events.xml").iter("Event")}
        self.assertTrue({"alarmRaised", "alarmCleared"} <= ids)

    def test_inverter_states(self):
        for dev in self._root("Devices.xml").iter("Device"):
            if dev.get("id") == "sigenergyInverter":
                ids = {s.get("id") for s in dev.iter("State")}
                self.assertTrue({"inverterAlarm", "inverterAlarmRaw", "alarmNames",
                                 "alarmSince", "alarmWordsRaw"} <= ids)
                return
        self.fail("no inverter device")

    def test_the_setting(self):
        f = [x for x in self._root("PluginConfig.xml").iter("Field") if x.get("id") == "alarmNotify"]
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0].get("type"), f[0].get("defaultValue")), ("checkbox", "true"))


if __name__ == "__main__":
    unittest.main()
