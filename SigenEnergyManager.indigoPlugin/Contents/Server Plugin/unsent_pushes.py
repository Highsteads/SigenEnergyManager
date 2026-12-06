#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    unsent_pushes.py
# Description: A short list of Pushover messages that did not go, kept so they
#              can be tried again. Pure and Indigo-free: the plugin does the
#              sending, this only holds the list.
# Author:      CliveS & Claude Fable 5.2
# Date:        06-12-2026
# Version:     1.1
#
# WHY THIS MODULE EXISTS (review 06-12-2026, finding 77)
# -------------------------------------------------------
# Some messages are written once and can never be written again: "I booked your
# free hour for 1pm" is built in the poll that made the booking, and a credit
# from Octopus is marked as told in its ledger before the message goes. Each
# such message marked itself as sent BEFORE the push, so that a restart could
# not send it twice. But a push that did not go (quiet hours, the Pushover
# plugin switched off, an error) was then lost for good.
#
# The "already told" mark stays where it is, because it is what stops a
# duplicate. What changes is that a message that did not go is put in this list
# and tried again until it does, or until it is a day old.
#
# The list is small on purpose. It holds what failed, not a history, and a
# message nobody could be sent in a day is news no longer.
#
# Each entry is a plain dict, so the list can be saved in accumulators.json:
#   {"key": str, "title": str, "body": str, "priority": str, "at": float}
# `key` names the message (the same structured key the sender dedupes on, never
# the wording), so the same message is never held twice. "" means "no key".
#
# A LATE MESSAGE MUST STILL BE TRUE WHEN IT IS READ (audit of batch D, 06-12-2026)
# -------------------------------------------------------------------------------
# A kept message was resent word for word for up to a day, so "Free electricity
# booked for tomorrow", written at 11:30pm on Saturday and held by quiet hours,
# arrived on Sunday morning still saying "tomorrow". An entry may therefore also
# carry, each only when the sender gave it:
#   "kind"        what sort of note it is ("booked", "hold", "reminder", ...)
#   "day"         the day the note is about, as YYYY-MM-DD
#   "until"       the moment after which it is not worth sending (epoch seconds)
#   "late_title"  the title to use when it goes on a later day than it was written
#   "late_body"   the body for that case: the same news with the day named, never
#                 "today" or "tomorrow"
#   "written"     when the words held were written, if later than "at" (a message
#                 with the same key replaced an older one)
# At send time `stale()` says whether to drop it and `words_for()` gives the
# words to send: as written on the day they were written, and on a later day
# the late wording, led by a sentence saying when it was written.

from datetime import datetime

MAX_KEPT   = 20            # the most messages held; the oldest goes first
KEEP_FOR_S = 24 * 3600.0   # a message older than this is dropped, and said so

_TEXT_EXTRAS = ("kind", "day", "late_title", "late_body")


def _finite(value):
    """The value as a finite float, or None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _with_extras(entry, source):
    """Copy the optional fields of `source` that are present and well formed."""
    for name in _TEXT_EXTRAS:
        value = source.get(name)
        if isinstance(value, str) and value:
            entry[name] = value
    for name in ("until", "written"):
        if source.get(name) is not None and not isinstance(source.get(name), bool):
            number = _finite(source.get(name))
            if number is not None:
                entry[name] = number
    return entry


def clean(raw):
    """The list as read from the store or a saved file, with anything malformed
    left out. Never raises: a damaged file must not stop the plugin starting."""
    out = []
    if not isinstance(raw, (list, tuple)):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        body  = item.get("body")
        if not isinstance(title, str) or not isinstance(body, str) or not title:
            continue
        at = _finite(item.get("at"))
        if at is None:
            continue
        out.append(_with_extras({"key":      str(item.get("key") or ""),
                                 "title":    title,
                                 "body":     body,
                                 "priority": str(item.get("priority") or "0"),
                                 "at":       at}, item))
    return out[-MAX_KEPT:]


def add(queue, key, title, body, priority, now, **extras):
    """The list with one more message. A message with the same key replaces the
    one already held (keeping its first time), so nothing is held twice.

    `extras` are the optional fields listed at the top of this file. One that is
    missing, empty or malformed is simply left out.
    """
    kept  = clean(queue)
    key   = str(key or "")
    first = float(now)
    if key:
        for item in kept:
            if item["key"] == key:
                first = item["at"]
        kept = [item for item in kept if item["key"] != key]
    entry = _with_extras({"key": key, "title": str(title), "body": str(body),
                          "priority": str(priority), "at": first}, extras)
    if first != float(now):
        entry["written"] = float(now)       # these words are newer than the first try
    kept.append(entry)
    return kept[-MAX_KEPT:]


def split(queue, now):
    """(still worth sending, too old to send), both in the order they were kept.

    A time in the future (the clock was set back) counts as fresh: the message
    is tried, and ages from there.
    """
    live, expired = [], []
    for item in clean(queue):
        (expired if float(now) - item["at"] >= KEEP_FOR_S else live).append(item)
    return live, expired


def is_high_priority(item):
    """True for a message that goes out even in quiet hours (priority 1 or 2)."""
    try:
        return int(item.get("priority", "0")) >= 1
    except (TypeError, ValueError):
        return False


def written_at(item):
    """When the words this entry holds were written (epoch seconds)."""
    return item.get("written", item["at"])


def stale(item, now):
    """True when the entry carries an `until` and that moment has come.

    A message with no `until` is never stale here: it is dropped only by age.
    """
    until = item.get("until")
    return until is not None and float(now) >= until


def without(queue, matches):
    """(kept, removed): the list with every entry `matches(entry)` is true for
    taken out, and those entries."""
    kept, removed = [], []
    for item in clean(queue):
        (removed if matches(item) else kept).append(item)
    return kept, removed


def words_for(item, now, tz, clock_words):
    """(title, body) to send for this entry at `now`.

    On the day it was written (in the zone `tz`) a message goes as it was
    written. On a later day it goes in its late wording where it has one, and
    its body is led by "Written at 11:30pm on Saturday.", so nothing in it is
    read as having just been said. `clock_words` turns a datetime into "11:30pm".
    With no zone the day cannot be told, and the message goes as written.
    """
    title, body = item["title"], item["body"]
    if tz is None:
        return title, body
    try:
        written = datetime.fromtimestamp(written_at(item), tz)
        today   = datetime.fromtimestamp(float(now), tz)
    except (OverflowError, OSError, ValueError):
        return title, body
    if today.date() <= written.date():
        return title, body
    title = item.get("late_title") or title
    body  = item.get("late_body") or body
    return title, f"Written at {clock_words(written)} on {written:%A}. {body}"
