#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    unsent_pushes.py
# Description: A short list of Pushover messages that did not go, kept so they
#              can be tried again. Pure and Indigo-free: the plugin does the
#              sending, this only holds the list.
# Author:      CliveS & Claude Fable 5.2
# Date:        06-12-2026
# Version:     1.0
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

MAX_KEPT   = 20            # the most messages held; the oldest goes first
KEEP_FOR_S = 24 * 3600.0   # a message older than this is dropped, and said so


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
        try:
            at = float(item.get("at"))
        except (TypeError, ValueError):
            continue
        if at != at or at in (float("inf"), float("-inf")):
            continue
        out.append({"key":      str(item.get("key") or ""),
                    "title":    title,
                    "body":     body,
                    "priority": str(item.get("priority") or "0"),
                    "at":       at})
    return out[-MAX_KEPT:]


def add(queue, key, title, body, priority, now):
    """The list with one more message. A message with the same key replaces the
    one already held (keeping its first time), so nothing is held twice."""
    kept  = clean(queue)
    key   = str(key or "")
    first = float(now)
    if key:
        for item in kept:
            if item["key"] == key:
                first = item["at"]
        kept = [item for item in kept if item["key"] != key]
    kept.append({"key": key, "title": str(title), "body": str(body),
                 "priority": str(priority), "at": first})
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
