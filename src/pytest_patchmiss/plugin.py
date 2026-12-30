"""pytest hooks: follow mock.patch and monkeypatch.setattr, then report."""
from unittest import mock

import pytest
from _pytest import monkeypatch as _monkeypatch
from _pytest.monkeypatch import MonkeyPatch

from .watch import Watcher

# What monkeypatch saves when there was no value: NOTSET from pytest 9.1,
# notset before that.
_UNSET = getattr(_monkeypatch, "NOTSET", getattr(_monkeypatch, "notset", None))


class PatchMissWarning(pytest.PytestWarning):
    """A patched function was still run by the code under test."""


def pytest_addoption(parser):
    parser.addoption(
        "--patchmiss", choices=["warn", "fail", "off"], default=None,
        help="what to do when a patched function still runs (default: warn)")
    parser.addini("patchmiss", "warn, fail or off", default="warn")


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "allow_real_calls: do not report missed patches in this test")
    mode = config.getoption("--patchmiss") or config.getini("patchmiss")
    if mode not in ("warn", "fail", "off"):
        raise pytest.UsageError("patchmiss must be warn, fail or off, not %r" % mode)
    if mode != "off":
        plugin = PatchMiss(config, mode)
        config.pluginmanager.register(plugin, "patchmiss-session")
        plugin.hook()


class PatchMiss:
    def __init__(self, config, mode):
        self.mode = mode
        self.watcher = Watcher(config.rootpath, config.getini("python_files"))
        self._restore = []

    def hook(self):
        watcher = self.watcher
        patcher = type(mock.patch("os.sep"))
        enter, leave = patcher.__enter__, patcher.__exit__
        setattr_, undo = MonkeyPatch.setattr, MonkeyPatch.undo

        def __enter__(patch):
            replacement = enter(patch)
            watcher.start(id(patch), patch.target, patch.attribute,
                          patch.temp_original,
                          getattr(patch.target, patch.attribute, None))
            return replacement

        def __exit__(patch, *exc_info):
            watcher.stop(id(patch))
            return leave(patch, *exc_info)

        def patched_setattr(monkeypatch, *args, **kwargs):
            before = len(monkeypatch._setattr)
            setattr_(monkeypatch, *args, **kwargs)
            for owner, name, original in monkeypatch._setattr[before:]:
                # An inherited attribute is not in the class's own dict, so
                # pytest saved nothing. Take the one the patch hides.
                if original is _UNSET and isinstance(owner, type):
                    original = next((vars(base)[name] for base in owner.__mro__[1:]
                                     if name in vars(base)), None)
                watcher.start((id(monkeypatch), id(owner), name), owner, name,
                              original, getattr(owner, name, None))

        def patched_undo(monkeypatch):
            for owner, name, _ in monkeypatch._setattr:
                watcher.stop((id(monkeypatch), id(owner), name))
            undo(monkeypatch)

        for owner, name, new, old in (
                (patcher, "__enter__", __enter__, enter),
                (patcher, "__exit__", __exit__, leave),
                (MonkeyPatch, "setattr", patched_setattr, setattr_),
                (MonkeyPatch, "undo", patched_undo, undo)):
            setattr(owner, name, new)
            self._restore.append((owner, name, old))

    def pytest_unconfigure(self):
        self.watcher.close()
        for owner, name, old in reversed(self._restore):
            setattr(owner, name, old)
        self._restore = []

    def pytest_runtest_setup(self, item):
        self.watcher.drain()
        self.watcher.enabled = item.get_closest_marker("allow_real_calls") is None
        self.watcher.rearm()

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        outcome = yield
        report = outcome.get_result()
        found = self.watcher.drain()
        if item.get_closest_marker("allow_real_calls") is not None or not found:
            return
        message = "\n".join(str(f) for f in found)
        if self.mode == "fail" and report.outcome == "passed":
            report.outcome = "failed"
            report.longrepr = message
        elif self.mode == "warn":
            try:
                item.warn(PatchMissWarning(message))
            except PatchMissWarning:
                # -W error: fail this test. Raising here would abort the run.
                if report.outcome == "passed":
                    report.outcome = "failed"
                    report.longrepr = message
                else:
                    report.sections.append(("patchmiss", message))
        else:
            report.sections.append(("patchmiss", message))

    def pytest_terminal_summary(self, terminalreporter):
        if self.watcher.blocked:
            terminalreporter.write_line(
                "patchmiss: some patches were not watched because another "
                "profiler was active")
        if self.watcher.partial_blocked:
            terminalreporter.write_line(
                "patchmiss: some partials were not watched because no "
                "monitoring slot was available")
