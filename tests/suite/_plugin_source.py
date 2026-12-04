#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    _plugin_source.py
# Description: One place that reads the plugin's source: plugin.py plus every plugin_*.py
#              mixin file that holds methods cut out of class Plugin.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0
#
# WHY THIS EXISTS
#
# Plugin methods are being moved out of plugin.py into plugin_*.py mixin classes (stage 1:
# plugin_flux.py, class FluxMixin). Several tests read the source of the plugin to check
# how it is wired, and a test that reads only plugin.py would stop seeing a moved
# method. Worse, a test that asserts something is ABSENT (assertNotIn, a count of
# zero) would go on passing for the wrong reason. So every such test goes through this
# module, and a lookup by name FAILS when the name is not found anywhere.
#
#   plugin_source()          plugin.py followed by each mixin file, as one string
#   plugin_tree()            the same, as one ast.Module (all top-level nodes, in order)
#   find_method(name)        the FunctionDef of a method of class Plugin or of any mixin
#                            class; raises AssertionError if there is none
#   method_source(name)      that method's source text
#   plugin_class_names()     "Plugin" plus the mixin classes found

import ast
import glob
import importlib.util
import os


def plugin_dir():
    """The folder that holds plugin.py, found without importing it."""
    spec = importlib.util.find_spec("plugin")
    if spec is None or not spec.origin:
        raise AssertionError("plugin.py is not on sys.path")
    return os.path.dirname(os.path.abspath(spec.origin))


def plugin_source_files():
    """plugin.py first, then each plugin_*.py beside it that defines a *Mixin class, in name order."""
    here  = plugin_dir()
    files = [os.path.join(here, "plugin.py")]
    for path in sorted(glob.glob(os.path.join(here, "plugin_*.py"))):
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        # Only a file that defines a *Mixin class is a split-out part of the plugin
        # (plugin_utils.py is an ordinary module).
        if any(isinstance(n, ast.ClassDef) and n.name.endswith("Mixin") for n in tree.body):
            files.append(path)
    return files


def plugin_source():
    parts = []
    for path in plugin_source_files():
        with open(path, encoding="utf-8") as fh:
            parts.append(fh.read())
    return "\n".join(parts)


def plugin_tree():
    body = []
    for path in plugin_source_files():
        with open(path, encoding="utf-8") as fh:
            body.extend(ast.parse(fh.read()).body)
    return ast.Module(body=body, type_ignores=[])


def _plugin_classes(tree):
    out = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and (node.name == "Plugin" or node.name.endswith("Mixin")):
            out.append(node)
    return out


def plugin_class_names():
    return [c.name for c in _plugin_classes(plugin_tree())]


def find_method(name):
    """The method called name on class Plugin or any mixin class. Fails if absent or ambiguous."""
    found = []
    for cls in _plugin_classes(plugin_tree()):
        for node in cls.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                found.append(node)
    if not found:
        raise AssertionError(f"{name} is not a method of Plugin or of any plugin_*.py mixin class")
    if len(found) > 1:
        raise AssertionError(f"{name} is defined {len(found)} times across Plugin and the mixins")
    return found[0]


def method_source(name):
    """The method's source text, found by name (plugin.py or a mixin file)."""
    node = find_method(name)
    for path in plugin_source_files():
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        tree = ast.parse(text)
        for cls in _plugin_classes(tree):
            if node.name in [n.name for n in cls.body if isinstance(n, ast.FunctionDef)]:
                for n in cls.body:
                    if isinstance(n, ast.FunctionDef) and n.name == node.name:
                        return ast.get_source_segment(text, n)
    raise AssertionError(f"{name}: source not found")


def plugin_class_source():
    """Source text of class Plugin and every mixin class, joined (class bodies only)."""
    parts = []
    for path in plugin_source_files():
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        for cls in _plugin_classes(ast.parse(text)):
            parts.append(ast.get_source_segment(text, cls))
    return "\n".join(parts)
