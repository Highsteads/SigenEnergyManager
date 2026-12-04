#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_plugin_source_split.py
# Description: Guards the split of plugin.py into plugin_*.py mixin files (stage 1:
#              plugin_flux.py, class FluxMixin): the methods are found by the source
#              helper, bound to plugin.py's globals, and defined in one place only.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        04-12-2026
# Version:     1.0

import ast
import builtins
import dis
import importlib.util
import os
import sys
import types
import unittest
from unittest.mock import MagicMock

_ind = types.ModuleType("indigo")


class _PB:
    class StopThread(Exception):
        pass

    def __init__(self, *a, **k):
        pass


_ind.PluginBase = _PB
_ind.Dict = dict
_ind.List = list
for _a in ("kStateImageSel", "server", "devices", "variables", "variable",
           "kDeviceAction", "activePlugin", "trigger"):
    setattr(_ind, _a, MagicMock())
sys.modules.setdefault("indigo", _ind)

_pm = MagicMock()
sys.modules.setdefault("pymodbus", _pm)
sys.modules.setdefault("pymodbus.client", _pm.client)
sys.modules.setdefault("pymodbus.exceptions", _pm.exceptions)
sys.modules.setdefault("requests", MagicMock())

import plugin                 # noqa: E402
import plugin_flux            # noqa: E402
import _plugin_source         # noqa: E402


def _own_functions(cls):
    return {n: a for n, a in vars(cls).items()
            if isinstance(a, (types.FunctionType, staticmethod, classmethod))}


class TestThePluginSourceSplit(unittest.TestCase):

    def test_the_helper_finds_a_moved_method_and_a_remaining_one_and_fails_on_a_missing_one(self):
        self.assertEqual(_plugin_source.find_method("_flux_supervisor_tick").name,
                         "_flux_supervisor_tick")
        self.assertEqual(_plugin_source.find_method("_tick").name, "_tick")
        self.assertIn("def _flux_supervisor_tick", _plugin_source.method_source("_flux_supervisor_tick"))
        with self.assertRaises(AssertionError):
            _plugin_source.find_method("_no_such_method_zz")

    def test_the_combined_source_holds_both_files(self):
        files = [os.path.basename(p) for p in _plugin_source.plugin_source_files()]
        self.assertEqual(files[0], "plugin.py")
        self.assertIn("plugin_flux.py", files)
        src = _plugin_source.plugin_source()
        self.assertIn("class Plugin(FluxMixin", src)
        self.assertIs(plugin.Plugin.__mro__[1], plugin.FluxMixin)
        self.assertIn("class FluxMixin:", src)

    def test_every_moved_method_runs_in_pluginpys_globals(self):
        funcs = _own_functions(plugin.FluxMixin)
        self.assertGreaterEqual(len(funcs), 45, "the mixin has lost methods")
        for name, attr in funcs.items():
            f = attr.__func__ if isinstance(attr, (staticmethod, classmethod)) else attr
            self.assertIs(f.__globals__, vars(plugin), name)
            self.assertEqual(f.__module__, "plugin", name)

    def test_a_patched_plugin_global_is_seen_by_a_moved_method(self):
        marker = object()
        self.assertIs(plugin.Plugin._flux_supervisor_tick.__globals__["indigo"], plugin.indigo)
        from unittest.mock import patch
        with patch.object(plugin, "_flux_strategy", marker):
            self.assertIs(plugin.Plugin._flux_supervisor_tick.__globals__["_flux_strategy"], marker)

    def test_no_method_is_defined_in_both_plugin_and_a_mixin(self):
        tree = ast.parse(open(os.path.join(_plugin_source.plugin_dir(), "plugin.py"),
                              encoding="utf-8").read())
        cls  = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Plugin")
        own  = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
        moved = set(_own_functions(plugin_flux.FluxMixin))
        self.assertEqual(sorted(own & moved), [], "the mixin's method would be hidden by Plugin's")
        # And the pure move left no Flux method behind in plugin.py's class body.
        self.assertEqual([n for n in own if n.lstrip("_").startswith("flux")], [])


    def _every_code_object(self, code):
        yield code
        for c in code.co_consts:
            if isinstance(c, types.CodeType):
                yield from self._every_code_object(c)

    def test_every_global_a_mixin_method_loads_exists_in_plugin_or_builtins(self):
        """The net that replaces ruff's F821 for the mixin files: names are looked up in
        plugin.py's globals, so each one a method loads must be defined there."""
        known   = set(vars(plugin)) | set(vars(builtins))
        checked = 0
        for name, attr in _own_functions(plugin_flux.FluxMixin).items():
            f = attr.__func__ if isinstance(attr, (staticmethod, classmethod)) else attr
            for code in self._every_code_object(f.__code__):
                for ins in dis.get_instructions(code):
                    if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
                        checked += 1
                        self.assertIn(ins.argval, known,
                                      f"{name} loads {ins.argval!r}, which plugin.py does not define")
        self.assertGreater(checked, 200, "the scan found almost nothing: it is not looking")

    def test_the_global_scan_can_fail(self):
        """Prove the scan above bites: an undefined name inside a lambda is reported."""
        ns = {}
        exec("def m(self):\n    return [x for x in (lambda: zz_undefined_name)()]\n", ns)
        names = {i.argval for c in self._every_code_object(ns["m"].__code__)
                 for i in dis.get_instructions(c) if i.opname in ("LOAD_GLOBAL", "LOAD_NAME")}
        self.assertIn("zz_undefined_name", names)

    def test_importing_plugin_twice_does_not_repoint_the_first_modules_methods(self):
        path = os.path.join(_plugin_source.plugin_dir(), "plugin.py")
        spec = importlib.util.spec_from_file_location("plugin_second_copy", path)
        two  = importlib.util.module_from_spec(spec)
        sys.modules["plugin_second_copy"] = two
        try:
            spec.loader.exec_module(two)
        finally:
            sys.modules.pop("plugin_second_copy", None)
        self.assertIsNot(two.Plugin, plugin.Plugin)
        for mod in (plugin, two):
            for name in _own_functions(mod.FluxMixin):
                f = getattr(mod.Plugin, name)
                f = getattr(f, "__func__", f)
                self.assertIs(f.__globals__, vars(mod), f"{mod.__name__}.{name}")
        # and the shared source mixin was never touched
        for name, attr in _own_functions(plugin_flux.FluxMixin).items():
            f = attr.__func__ if isinstance(attr, (staticmethod, classmethod)) else attr
            self.assertIsNot(f.__globals__, vars(plugin), name)


class TestBindToPluginGlobals(unittest.TestCase):
    """_bind_to_plugin_globals on a synthetic class: every branch, every copied field."""

    def setUp(self):
        self.g = {"__name__": "fake_module", "X": 7}
        ns = {}
        exec("""
class Src:
    \"\"\"class doc\"\"\"
    marker = 5
    def plain(self, a, b=2, *, k=3) -> int:
        \"\"\"plain doc\"\"\"
        return X + a + b + k
    @staticmethod
    def stat(a, b=4):
        return X + a + b
    @classmethod
    def clas(cls, a, *, k=6):
        return X + a + k
    @property
    def prop(self):
        \"\"\"prop doc\"\"\"
        return X + self._v
    @prop.setter
    def prop(self, v):
        self._v = X + v
    @prop.deleter
    def prop(self):
        self._v = X
""", ns)
        self.src = ns["Src"]
        self.src.plain.extra = "attr"
        self.src.plain.__module__ = "src_module"
        self.new = plugin._bind_to_plugin_globals(self.src, self.g)

    def test_it_returns_a_new_class_and_leaves_the_source_alone(self):
        self.assertIsNot(self.new, self.src)
        self.assertEqual(self.new.__name__, "Src")
        self.assertEqual(self.new.__module__, "fake_module")
        self.assertIsNot(self.src.plain.__globals__, self.g)
        self.assertEqual(self.new.marker, 5)
        self.assertEqual(self.new.__doc__, "class doc")

    def test_plain_function(self):
        f = self.new.__dict__["plain"]
        self.assertIs(f.__globals__, self.g)
        self.assertEqual(f.__defaults__, (2,))
        self.assertEqual(f.__kwdefaults__, {"k": 3})
        self.assertEqual(f.__qualname__, "Src.plain")
        self.assertEqual(f.__doc__, "plain doc")
        self.assertEqual(f.__module__, "fake_module")
        self.assertEqual(f.__annotations__, {"return": int})
        self.assertEqual(f.extra, "attr")
        self.assertEqual(self.new().plain(1), 7 + 1 + 2 + 3)

    def test_staticmethod(self):
        a = self.new.__dict__["stat"]
        self.assertIsInstance(a, staticmethod)
        self.assertIs(a.__func__.__globals__, self.g)
        self.assertEqual(a.__func__.__defaults__, (4,))
        self.assertEqual(a.__func__.__qualname__, "Src.stat")
        self.assertEqual(self.new.stat(1), 7 + 1 + 4)

    def test_classmethod(self):
        a = self.new.__dict__["clas"]
        self.assertIsInstance(a, classmethod)
        self.assertIs(a.__func__.__globals__, self.g)
        self.assertEqual(a.__func__.__kwdefaults__, {"k": 6})
        self.assertIs(self.new.clas.__self__, self.new)
        self.assertEqual(self.new.clas(1), 7 + 1 + 6)

    def test_property_getter_setter_and_deleter(self):
        pr = self.new.__dict__["prop"]
        self.assertIsInstance(pr, property)
        for fn in (pr.fget, pr.fset, pr.fdel):
            self.assertIs(fn.__globals__, self.g)
        self.assertEqual(pr.__doc__, "prop doc")
        o = self.new()
        o.prop = 1
        self.assertEqual(o._v, 8)
        self.assertEqual(o.prop, 15)
        del o.prop
        self.assertEqual(o._v, 7)

    def test_a_property_with_only_a_getter_stays_read_only(self):
        ns = {}
        exec("class R:\n    @property\n    def p(self):\n        return X\n", ns)
        new = plugin._bind_to_plugin_globals(ns["R"], self.g)
        pr = new.__dict__["p"]
        self.assertIsNone(pr.fset)
        self.assertIsNone(pr.fdel)
        self.assertEqual(new().p, 7)

    def test_a_closure_cell_survives(self):
        ns = {}
        exec("class C:\n    def m(self):\n        return __class__.__name__\n", ns)
        new = plugin._bind_to_plugin_globals(ns["C"], self.g)
        self.assertIsNotNone(new.__dict__["m"].__closure__)


if __name__ == "__main__":
    unittest.main()
