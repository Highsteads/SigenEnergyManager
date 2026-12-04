#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    _tmpdirs.py
# Description: A mkdtemp that removes its folder when the test run ends, so the suite
#              leaves nothing behind in $TMPDIR (it used to leave about 2,400 empty folders
#              a run). Works wherever the old bare tempfile.mkdtemp() did: inside a test, in
#              setUp, in a module-level helper or in a module constant.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

import atexit
import shutil
import tempfile


def mkdtemp(prefix=None):
    """tempfile.mkdtemp(prefix=...), removed (ignoring errors) when the process exits."""
    d = tempfile.mkdtemp(prefix=prefix)
    atexit.register(shutil.rmtree, d, ignore_errors=True)
    return d
