#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    sigen_alarms.py
# Description: The Sigenergy inverter and plant alarm words, decoded into named
#              alarms in plain English, and the small record of which alarms
#              stand, since when, and what the owner has been told. Pure and
#              Indigo-free: the plugin reads the registers, writes the states,
#              fires the events and sends the pushes.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.4 (alarmCleared follows alarmRaised through a saved flag;
#              alarms held in quiet hours or by a failed send are told
#              later; an alarm clear for ten minutes is told again on its return;
#              grid-side alarms are quiet during a power cut; an unknown bit is
#              named by its table, not its register; a reading with some words
#              unread still names the alarms in the words that answered; the
#              grid-side quiet holds for ten minutes after a cut and only for
#              alarms first raised in it, and never for more than two days)
#
# WHERE THE BIT MEANINGS COME FROM
# --------------------------------
# Sigenergy Modbus Protocol V2.10 (2026-11-03), appendices 2, 3, 4, 5, 11, 12 and
# 13, read from the PDF bundled with the Sigenergy Local Modbus integration
# (github.com/TypQxQ/Sigenergy-Local-Modbus, Modbus_reference_documentation/,
# commit 200c944). V2.9 (2026-05-13) carries the same seven tables word for word.
# The integration's own table (custom_components/sigen/modbusregisterdefinitions.py,
# ALARM_CODES, MIT licence) was read as a cross-check and agrees bit for bit; no
# code was taken from it. The vendor's wording is kept beside each plain name so a
# name can always be traced back to the document.
#
# WHICH REGISTERS
# ---------------
#   inverter (slave 1)   30605 PCS alarm 1 (App. 2)   30606 PCS alarm 2 (App. 3)
#                        30607 ESS alarm   (App. 4)   30608 gateway     (App. 5)
#                        30609 DC charger  (App. 11)
#   plant (slave 247)    30027-30030 and 30072: the same five words merged over
#                        every hybrid inverter ("if any hybrid inverter has an
#                        alarm, this alarm is set"). This house has one inverter,
#                        so they repeat the inverter's own words; both are read
#                        and an alarm named by both is listed once.
#                        30280 plant alarm 6 (App. 12), 30281 plant alarm 7
#                        (App. 13): the plant's own, on no inverter register.
#
# 0xFFFF IS "NOT REPORTED", NOT SIXTEEN ALARMS
# --------------------------------------------
# Measured on this house's SigenStor (firmware V100R001C22SPC113) on 07-12-2026,
# a read-only probe: every alarm word read 0x0000 except 30281, which read
# 0xFFFF. The Sigenergy Local Modbus integration shows the same 30281 value from
# other sites as "unknown" (docs/releases/1.3.0.md), and the openHAB binding's
# author reads 0xFFFF as "not applicable". Taken at face value it would name OVGR
# and RPR faults (Japanese grid-protection relays) plus fourteen unknown bits, all
# at once. A word reading exactly 0xFFFF is therefore taken as "this word is not
# reported" for EVERY register, not just 30281: the tables leave bits undefined in
# all but PCS alarm 1, and PCS alarm 1 with every bit set would mean the grid is
# both over- and under-voltage and over- and under-frequency at the same moment.
#
# AN UNKNOWN BIT IS NEVER DROPPED
# -------------------------------
# A set bit the document does not name is listed as "unknown alarm bit N in the
# <table label>", so an alarm a later firmware adds shows up instead of vanishing.
# The name carries the table and not the register, because the inverter's word and
# its plant copy are read on different cycles: a register in the name would change
# between them, and the watch would take the same alarm for a new one.

import re

ALARM_NOT_REPORTED = 0xFFFF

# Each entry: bit -> (vendor wording, plain name). Flags live in the sets below.
_PCS_1 = {      # Appendix 2, PCS alarm code 1
    0:  ("Software version mismatch",                   "inverter software versions do not match"),
    1:  ("Low insulation resistance",                   "low insulation resistance at the inverter"),
    2:  ("Over-temperature",                            "inverter too hot"),
    3:  ("Equipment fault",                             "inverter equipment fault"),
    4:  ("System grounding fault",                      "system earthing fault"),
    5:  ("PV string over-voltage",                      "solar string voltage too high"),
    6:  ("PV string reversely connected",               "solar string connected the wrong way round"),
    7:  ("PV string back-filling",                      "current flowing back into a solar string"),
    8:  ("AFCI fault",                                  "arc fault on the solar wiring (AFCI)"),
    9:  ("Grid power outage",                           "grid power cut"),
    10: ("Grid over-voltage",                           "grid voltage too high"),
    11: ("Grid under-voltage",                          "grid voltage too low"),
    12: ("Grid over-frequency",                         "grid frequency too high"),
    13: ("Grid under-frequency",                        "grid frequency too low"),
    14: ("Grid voltage imbalance",                      "grid voltage out of balance"),
    15: ("DC component of output current out of limit", "too much DC in the inverter's output"),
}
_PCS_2 = {      # Appendix 3, PCS alarm code 2 (bit 6 is not defined)
    0: ("Leak current out of limit",         "leakage current too high"),
    1: ("Communication abnormal",            "inverter communication fault"),
    2: ("System internal protection",        "inverter internal protection tripped"),
    3: ("AFCI self-checking circuit fault",  "arc fault detector failed its self-check"),
    4: ("Off-grid protection",               "off-grid protection tripped"),
    5: ("Manual operation protection",       "manual operation protection tripped"),
    7: ("Abnormal phase sequence",           "grid phases in the wrong order"),
    8: ("Short circuit to PE",               "short circuit to earth"),
    9: ("Soft start failure",                "inverter soft start failed"),
}
_ESS = {        # Appendix 4, ESS (battery) alarm code
    0: ("Software version mismatch",                                       "battery software versions do not match"),
    1: ("The energy storage module has low insulation resistance to ground", "low insulation resistance at the battery"),
    2: ("The temperature is too high",                                     "battery too hot"),
    3: ("Equipment fault",                                                 "battery equipment fault"),
    4: ("Under-temperature",                                               "battery too cold"),
    5: ("Internal protection",                                             "battery internal protection tripped"),
    6: ("Thermal runaway",                                                 "battery thermal runaway"),
}
_GATEWAY = {    # Appendix 5, gateway alarm code
    0: ("Software version mismatch",                   "gateway software versions do not match"),
    1: ("The temperature is too high",                 "gateway too hot"),
    2: ("Equipment fault",                             "gateway equipment fault"),
    3: ("Excessive leakage current in off-grid output", "leakage current too high on the off-grid output"),
    4: ("N line grounding fault",                      "neutral earthing fault"),
    5: ("Abnormal phase sequence of grid wiring",      "grid wiring phases in the wrong order"),
    6: ("Abnormal phase sequence of inverter wiring",  "inverter wiring phases in the wrong order"),
    7: ("Grid phase loss",                             "a grid phase missing"),
}
_DC_CHARGER = { # Appendix 11, DC charger alarm code
    0: ("Software version mismatch",           "DC charger software versions do not match"),
    1: ("Low insulation resistance to ground", "low insulation resistance at the DC charger"),
    2: ("Over-temperature",                    "DC charger too hot"),
    3: ("Equipment fault",                     "DC charger equipment fault"),
    4: ("Charging fault",                      "DC charger charging fault"),
    5: ("Equipment protection",                "DC charger protection tripped"),
}
_PLANT_6 = {    # Appendix 12, plant alarm 1 (merged alarm 6)
    0:  ("Gateway communication abnormal",                          "lost contact with the gateway"),
    1:  ("Meter communication abnormal",                            "lost contact with the meter"),
    2:  ("AC power sensor communication abnormal",                  "lost contact with the AC power sensor"),
    6:  ("Hard protection against grid-feed power limit exceedance", "export went over the hard limit and protection tripped"),
    8:  ("Generator failure to start",                              "generator failed to start"),
    10: ("CLS fault",                                               "CLS fault"),
}
_PLANT_7 = {    # Appendix 13, plant alarm 2 (merged alarm 7)
    0: ("OVGR fault", "earth over-voltage relay (OVGR) fault"),
    1: ("RPR fault",  "reverse power relay (RPR) fault"),
}

ALARM_TABLES = {
    "pcs1":      _PCS_1,
    "pcs2":      _PCS_2,
    "ess":       _ESS,
    "gateway":   _GATEWAY,
    "dcCharger": _DC_CHARGER,
    "plant6":    _PLANT_6,
    "plant7":    _PLANT_7,
}

# A fire risk: the push goes at high priority, through quiet hours.
URGENT = frozenset((("ess", 6), ("pcs1", 8)))
URGENT_NAMES = frozenset(ALARM_TABLES[t][b][1] for t, b in URGENT)

# Already told another way: the plugin's own power-cut alert covers a grid power
# cut, so the alarm push leaves it out. The states and the event still carry it.
NOT_PUSHED = frozenset((("pcs1", 9),))

# Alarms the grid itself causes when the mains fails: a power cut drags the
# inverter's view of the grid with it (voltage and frequency out of range, a
# phase gone). While the plugin's own power-cut state is active these are kept
# out of the pushes and the alarmRaised event, and no all-clear follows them;
# they still appear in the alarm states. Grid wiring faults (phase order) are
# not here: a cut does not cause them.
GRID_SIDE = frozenset((
    ("pcs1", 10),       # grid voltage too high
    ("pcs1", 11),       # grid voltage too low
    ("pcs1", 12),       # grid frequency too high
    ("pcs1", 13),       # grid frequency too low
    ("pcs1", 14),       # grid voltage out of balance
    ("gateway", 7),     # a grid phase missing
))

# The alarm words are slow-tier, read once every full rotation (about 1.5 to 3
# minutes), so a grid-side alarm raised by a short cut can reach the plugin
# after the plugin's own power-cut state has already ended. Grid-side alarms are
# therefore kept quiet for this long after the cut ends, which is more than three
# full rotations.
GRID_QUIET_AFTER_CUT_S = 600
# A power-cut state that has lasted longer than this is taken as stuck, not as a
# real cut: after it, grid-side alarms take the normal path again.
GRID_QUIET_MAX_CUT_S = 48 * 3600

# (register, slave side, table). Inverter words first, so an alarm both sides
# report is credited to the inverter's register.
ALARM_REGISTERS = (
    (30605, "inverter", "pcs1"),
    (30606, "inverter", "pcs2"),
    (30607, "inverter", "ess"),
    (30608, "inverter", "gateway"),
    (30609, "inverter", "dcCharger"),
    (30027, "plant",    "pcs1"),
    (30028, "plant",    "pcs2"),
    (30029, "plant",    "ess"),
    (30030, "plant",    "gateway"),
    (30072, "plant",    "dcCharger"),
    (30280, "plant",    "plant6"),
    (30281, "plant",    "plant7"),
)


# How an unknown bit's table is named in its alarm name (never a register number).
TABLE_LABELS = {
    "pcs1":      "inverter alarm 1 word",
    "pcs2":      "inverter alarm 2 word",
    "ess":       "battery alarm word",
    "gateway":   "gateway alarm word",
    "dcCharger": "DC charger alarm word",
    "plant6":    "plant alarm 1 word",
    "plant7":    "plant alarm 2 word",
}
_LABEL_TABLE = {label: table for table, label in TABLE_LABELS.items()}
_NAME_TABLE = {entry[1]: table for table, bits in ALARM_TABLES.items() for entry in bits.values()}
TABLE_REGISTERS = {t: tuple(r for r, _side, tt in ALARM_REGISTERS if tt == t)
                   for t in ALARM_TABLES}


def table_of_name(name):
    """The table an alarm name belongs to, or None."""
    name = str(name)
    if name in _NAME_TABLE:
        return _NAME_TABLE[name]
    if name.startswith("unknown alarm bit "):
        return _LABEL_TABLE.get(name.split(" in the ", 1)[-1])
    return None


_OLD_UNKNOWN = re.compile(r"^unknown alarm bit (\d+) in register (\d+)$")


def migrate_name(name):
    """An alarm name as 5.151.0's first commit saved it, in today's form.

    That commit named an unknown bit after its register ("unknown alarm bit 6 in
    register 30606"); the name now carries the table. A record saved by the old
    code is read through this, so a standing alarm is not taken for a new one.
    """
    m = _OLD_UNKNOWN.match(str(name))
    if not m:
        return name
    bit, register = int(m.group(1)), int(m.group(2))
    for reg, _side, table in ALARM_REGISTERS:
        if reg == register:
            return f"unknown alarm bit {bit} in the {TABLE_LABELS[table]}"
    return name


def word_key(register):
    """The read_all() data key a register's raw alarm word travels under."""
    return f"alarmWord{int(register)}"


ALARM_WORD_KEYS = tuple(word_key(r) for r, _side, _table in ALARM_REGISTERS)


class Alarm:
    """One named alarm: which table and bit, its plain name, and its flags."""

    __slots__ = ("table", "bit", "register", "name", "vendor", "known", "urgent", "push",
                 "grid_side")

    def __init__(self, table, bit, register):
        self.table    = table
        self.bit      = bit
        self.register = register
        entry = ALARM_TABLES.get(table, {}).get(bit)
        self.known  = entry is not None
        self.vendor = entry[0] if entry else ""
        self.name   = entry[1] if entry else (
            f"unknown alarm bit {bit} in the {TABLE_LABELS.get(table, str(table))}")
        self.urgent = (table, bit) in URGENT
        self.push   = (table, bit) not in NOT_PUSHED
        self.grid_side = (table, bit) in GRID_SIDE

    def __repr__(self):
        return f"Alarm({self.table!r}, {self.bit}, {self.name!r})"


class AlarmReading:
    """Every alarm word decoded at once.

    `alarms` is ordered by register (inverter first) then bit, with each
    (table, bit) listed once. `not_reported` names the registers that read
    0xFFFF. `words` keeps the raw values, register -> int. `missing` lists the
    registers that could not be read at all (5.151.0: a reading with some words
    unread still stands for the words that answered).
    """

    def __init__(self, alarms, not_reported, words, missing=()):
        self.alarms       = tuple(alarms)
        self.not_reported = tuple(not_reported)
        self.words        = dict(words)
        self.missing      = tuple(missing)

    def silent_registers(self, names):
        """Registers that read 0xFFFF and are all that could show one of `names`.

        These are the registers a carried alarm is waiting on; a register that
        always reads 0xFFFF but carries no standing alarm is not worth a note.
        """
        out = set()
        for name in names or ():
            table = table_of_name(name)
            if table and all(r in set(self.missing) | set(self.not_reported)
                             for r in TABLE_REGISTERS[table]):
                out.update(r for r in TABLE_REGISTERS[table] if r in self.not_reported)
        return tuple(sorted(out))

    def standing(self, previous):
        """Every alarm standing: the names read now plus those carried from before."""
        return tuple(self.names) + self.carried(previous)

    def carried(self, previous):
        """Names standing before that this reading cannot judge.

        A name is unjudged only when every register that could carry its table
        went unread, or read 0xFFFF ("not reported" says nothing either way); one
        word that did answer is enough to say it has cleared.
        """
        unread = set(self.missing) | set(self.not_reported)
        out = []
        for name in previous or ():
            if name in self.names:
                continue
            table = table_of_name(name)
            if table and all(r in unread for r in TABLE_REGISTERS[table]):
                out.append(name)
        return tuple(out)

    @property
    def names(self):
        return tuple(a.name for a in self.alarms)

    def raw_text(self):
        """A short diagnostic line of every word, for a device state."""
        parts = []
        for register, _side, _table in ALARM_REGISTERS:
            value = self.words.get(register)
            if value is None:
                continue
            shown = "not reported" if value == ALARM_NOT_REPORTED else f"0x{value:04X}"
            parts.append(f"{register} {shown}")
        return ", ".join(parts)


def _as_word(value):
    """A raw register as a 16-bit int, or None if it is not one."""
    if isinstance(value, bool):
        return None
    try:
        word = int(value)
    except (TypeError, ValueError):
        return None
    if word != value or not 0 <= word <= 0xFFFF:
        return None
    return word


def decode(data):
    """Decode the alarm words in a read_all() dict, or None.

    None only when no word at all can be read. A word that is missing or not a
    16-bit value goes into `missing`, and the reading stands for the others, so
    one register a later firmware stops answering cannot freeze every alarm
    state. An alarm that was not read is not an alarm that cleared: the caller
    carries forward the standing names AlarmReading.carried() says it cannot
    judge. (The slow-tier cache keeps every word present in normal running; a
    gap means that block has been out of reach for ten minutes.)
    """
    if not isinstance(data, dict):
        return None
    words, missing = {}, []
    for register, _side, _table in ALARM_REGISTERS:
        word = _as_word(data.get(word_key(register)))
        if word is None:
            missing.append(register)
        else:
            words[register] = word
    if not words:
        return None
    alarms, seen, not_reported = [], set(), []
    for register, _side, table in ALARM_REGISTERS:
        if register not in words:
            continue
        word = words[register]
        if word == ALARM_NOT_REPORTED:
            not_reported.append(register)
            continue
        for bit in range(16):
            if word & (1 << bit) and (table, bit) not in seen:
                seen.add((table, bit))
                alarms.append(Alarm(table, bit, register))
    return AlarmReading(alarms, not_reported, words, missing)


def decode_block(start_register, count):
    """A slow-tier block decoder: raw words -> {alarmWordNNNNN: int}, or None."""
    def _decode(raw):
        if not raw or len(raw) < count:
            return None
        out = {}
        for i in range(count):
            word = _as_word(raw[i])
            if word is None:
                return None
            out[word_key(start_register + i)] = word
        return out
    return _decode


# --- What stands, since when, and what the owner has been told ---------------

# A clear must hold this long before the all-clear push, so an alarm that drops
# and comes back within a few minutes costs one message, not two per flicker.
# The same hold applies to each alarm on its own: one clear for this long is
# forgotten, so its return is told again even while another alarm stands.
CLEAR_HOLD_S = 600
# A push that did not go (Pushover off, an error) is tried again this often.
# Quiet hours are not a failure: nothing is tried while they last, and what was
# held is told as soon as they end.
RETRY_S = 1800


def is_unknown_name(name):
    return str(name).startswith("unknown alarm bit ")


class Change:
    """What one complete reading changed."""

    __slots__ = ("changed", "raised", "gone", "cleared")

    def __init__(self, changed, raised, gone, cleared):
        self.changed = changed
        self.raised  = tuple(raised)      # names new in this reading
        self.gone    = tuple(gone)        # names no longer reported
        self.cleared = cleared            # the last alarm went


class AlarmWatch:
    """The standing alarms, since when, and which have been pushed.

    Saved as a small JSON dict so a restart neither fires the events again for
    an alarm that already stood nor tells the owner twice.
    """

    def __init__(self):
        self.names         = None     # None until the first reading ever
        self.since         = None     # epoch the current set of names began
        self.raised_at     = {}       # name -> epoch it was raised (current names only)
        self.episode_start = None     # epoch the first alarm of this spell was raised
        self.clear_since   = None     # epoch the last alarm cleared, while nothing stands
        self.pushed        = {}       # name -> epoch a push naming it went
        self.gone_at       = {}       # pushed name -> epoch it stopped being reported
        self.spell_pushed  = False    # a standing alarm was told and the all-clear is owed
        # name -> {"raised", "cleared", "times", "quiet"}: alarms that could not be
        # told when they were raised (quiet hours or a failed send), kept until a
        # message about them goes, even if they have cleared since.
        self.missed        = {}
        self.silenced      = set()    # standing names kept quiet (grid side, in a power cut)
        self.event_open    = False    # alarmRaised fired (or a push went) in this spell, alarmCleared owed
        self.cut_since     = None     # epoch the present power-cut spell was first seen
        self.cut_seen_at   = None     # epoch a power cut was last seen active
        self.last_try      = None     # epoch of a push that did not go
        self.last_try_kind = ""
        self.last_try_names = ()

    # -- persistence --
    def to_dict(self):
        return {
            "names":          None if self.names is None else list(self.names),
            "since":          self.since,
            "raised_at":      dict(self.raised_at),
            "episode_start":  self.episode_start,
            "clear_since":    self.clear_since,
            "pushed":         dict(self.pushed),
            "gone_at":        dict(self.gone_at),
            "spell_pushed":   self.spell_pushed,
            "missed":         {n: dict(r) for n, r in self.missed.items()},
            "silenced":       sorted(self.silenced),
            "event_open":     self.event_open,
            "cut_since":      self.cut_since,
            "cut_seen_at":    self.cut_seen_at,
            "last_try":       self.last_try,
            "last_try_kind":  self.last_try_kind,
            "last_try_names": list(self.last_try_names),
        }

    @classmethod
    def from_dict(cls, d):
        w = cls()
        if not isinstance(d, dict):
            return w

        def _num(v):
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

        names = d.get("names")
        if isinstance(names, list) and all(isinstance(n, str) for n in names):
            w.names = tuple(migrate_name(n) for n in names)
        w.since         = _num(d.get("since"))
        w.episode_start = _num(d.get("episode_start"))
        w.clear_since   = _num(d.get("clear_since"))
        w.last_try      = _num(d.get("last_try"))
        for attr in ("raised_at", "pushed", "gone_at"):
            src = d.get(attr)
            if isinstance(src, dict):
                setattr(w, attr, {migrate_name(str(k)): _num(v)
                                  for k, v in src.items() if _num(v) is not None})
        w.spell_pushed = d.get("spell_pushed") is True
        missed = d.get("missed")
        if isinstance(missed, dict):
            for name, rec in missed.items():
                if not isinstance(rec, dict) or _num(rec.get("raised")) is None:
                    continue
                times = rec.get("times")
                w.missed[migrate_name(str(name))] = {
                    "raised":  _num(rec.get("raised")),
                    "cleared": _num(rec.get("cleared")),
                    "times":   times if isinstance(times, int) and not isinstance(times, bool)
                               and times > 0 else 1,
                    "quiet":   rec.get("quiet") is True,
                }
        silenced = d.get("silenced")
        if isinstance(silenced, list):
            w.silenced = {migrate_name(n) for n in silenced if isinstance(n, str)}
        # A record from before the flag existed: a told alarm still standing owes
        # its alarmCleared. Never with no alarm standing: nothing could have raised it.
        w.event_open  = bool(w.names) and (d.get("event_open") is True
                                           or d.get("spell_pushed") is True)
        w.cut_since   = _num(d.get("cut_since"))
        w.cut_seen_at = _num(d.get("cut_seen_at"))
        kind = d.get("last_try_kind")
        w.last_try_kind = kind if kind in ("raised", "went", "clear") else ""
        tried = d.get("last_try_names")
        if isinstance(tried, list):
            w.last_try_names = tuple(migrate_name(str(n)) for n in tried)
        return w

    # -- readings --
    def observe(self, names, now):
        """Take one complete reading's alarm names. Returns a Change."""
        names = tuple(names)
        old   = self.names if self.names is not None else ()
        if self.names is not None and set(names) == set(self.names):
            return Change(False, (), (), False)       # the same set in another order
        raised  = tuple(n for n in names if n not in old)
        gone    = tuple(n for n in old if n not in names)
        cleared = bool(old) and not names
        self.names = names
        self.silenced &= set(names)
        self.since = now
        self.raised_at = {n: self.raised_at.get(n, now) if n in old else now for n in names}
        for n in gone:
            if n in self.pushed:
                self.gone_at[n] = now
            rec = self.missed.get(n)
            if rec is not None:
                rec["cleared"] = now
        for n in raised:
            self._forget(n, now)
            self.gone_at.pop(n, None)
            rec = self.missed.get(n)
            if rec is not None and rec["cleared"] is not None:
                rec["cleared"] = None
                rec["times"] += 1
        if names:
            if not old:
                self.episode_start = now
            self.clear_since = None
        elif cleared:
            self.clear_since = now
        return Change(True, raised, gone, cleared)

    def silence(self, names):
        """Keep these standing names out of the pushes for as long as they stand.

        Used for the grid-side alarms of a power cut: once silenced, a name stays
        quiet until it clears, so the cut ending first does not make a leftover
        look like a new alarm. Only names that stand are kept.
        """
        self.silenced |= set(names) & set(self.names or ())

    def _forget(self, name, now):
        """Forget a told alarm once it has been clear for CLEAR_HOLD_S."""
        gone = self.gone_at.get(name)
        if name in self.pushed and gone is not None and now - gone >= CLEAR_HOLD_S:
            del self.pushed[name]
            del self.gone_at[name]

    def _hold(self, names, now, quiet):
        """Keep alarms that could not be told, to tell them later."""
        for n in names:
            rec = self.missed.get(n)
            if rec is None:
                self.missed[n] = {"raised": self.raised_at.get(n, now), "cleared": None,
                                  "times": 1, "quiet": bool(quiet)}
            elif not quiet:
                rec["quiet"] = False

    def came_and_went(self):
        """Held alarms that have cleared since: (name, raised, cleared, times, quiet).

        A held alarm that is raised again has its "cleared" put back to None by
        observe(), so a cleared record is never a standing alarm.
        """
        out = [(n, r["raised"], r["cleared"], r["times"], r["quiet"])
               for n, r in self.missed.items() if r["cleared"] is not None]
        return sorted(out, key=lambda x: (x[1], x[0]))

    def push_due(self, pushable, now, quiet=False):
        """("raised", names), ("went", ()), ("clear", ()) or None.

        `pushable` is the current names worth a push. A raise push names the
        alarms not told yet (one clear for CLEAR_HOLD_S counts as not told);
        "went" tells held alarms that have cleared since, when nothing new
        stands; the all-clear goes once the clear has held CLEAR_HOLD_S, and
        only if a standing alarm was told. In quiet hours only an urgent alarm
        is sent: the rest are held, untried, and told once quiet hours end.
        """
        standing = self.names or ()
        for n in list(self.pushed):
            if n not in standing:
                self.gone_at.setdefault(n, now)
                self._forget(n, now)
        fresh = tuple(n for n in pushable if n not in self.pushed)
        went  = self.came_and_went()
        if fresh or went:
            urgent = any(n in URGENT_NAMES for n in fresh) or any(w[0] in URGENT_NAMES for w in went)
            if quiet and not urgent:
                self._hold(fresh, now, quiet=True)
                return None
            if (self.last_try_kind in ("raised", "went") and self.last_try is not None
                    and now - self.last_try < RETRY_S
                    and set(fresh) <= set(self.last_try_names)):
                return None
            return ("raised", fresh) if fresh else ("went", ())
        if standing:
            return None
        if (self.spell_pushed and self.clear_since is not None
                and now - self.clear_since >= CLEAR_HOLD_S):
            if quiet:
                return None
            if (self.last_try_kind == "clear" and self.last_try is not None
                    and now - self.last_try < RETRY_S):
                return None
            return ("clear", ())
        return None

    def push_result(self, kind, names, sent, now):
        """Record whether a push from push_due() went."""
        if sent:
            if kind == "clear":
                self.spell_pushed = False
            else:
                if names:
                    self.event_open = True          # a message about an alarm went: end it with alarmCleared
                for n in names:
                    self.pushed[n] = now
                    self.gone_at.pop(n, None)
                # The held ones that came and went were told: count them as told
                # from when they cleared, so a return inside the hold is not news.
                for n, _r, cleared, _t, _q in self.came_and_went():
                    self.pushed[n] = now
                    self.gone_at[n] = cleared
                self.missed = {}
                if names:
                    self.spell_pushed = True
                if not self.names:
                    self.spell_pushed = False    # the message said every alarm had cleared
            self.last_try, self.last_try_kind, self.last_try_names = None, "", ()
        else:
            self.last_try, self.last_try_kind, self.last_try_names = now, kind, tuple(names)
            if kind == "raised":
                self._hold(names, now, quiet=False)
