"""Notice when a function runs while a test believes it is patched out.

`from mail import send` copies the function into the importing module. A later
patch of `mail.send` replaces the name in `mail` only, so the importing module
keeps calling the real function. Rather than guess from the source, this
watches the patch window with a profile hook and reports a call only when
project code really did run the original.
"""
import dis
import fnmatch
import functools
import inspect
import sys
import sysconfig
import threading
import types
import weakref
from unittest import mock

_RESUMABLE = (inspect.CO_GENERATOR | inspect.CO_COROUTINE
              | inspect.CO_ASYNC_GENERATOR)
_STDLIB = tuple({sysconfig.get_path(k) for k in ("stdlib", "platstdlib")})
# What lru_cache and cache return: written in C, so it never shows up in the
# profile hook itself. The function it wraps does, on every cache miss.
_CACHED = type(functools.lru_cache()(lambda: None))
_PYTHON = (types.FunctionType, _CACHED)
# Where a mock hands back what its `wraps` or `side_effect` returned.
_MOCK_CALL = mock.MagicMock._execute_mock_call.__code__
# Each kind of resumable object, with where it keeps its code and its frame.
_SUSPENDED = {types.GeneratorType: ("gi_code", "gi_frame"),
              types.CoroutineType: ("cr_code", "cr_frame"),
              types.AsyncGeneratorType: ("ag_code", "ag_frame")}


def _innermost(function):
    """The function under any stack of decorators and caches, and the code of
    the Python wrappers passed on the way."""
    wrappers = set()
    while isinstance(getattr(function, "__wrapped__", None), _PYTHON):
        if isinstance(function, types.FunctionType):
            wrappers.add(function.__code__)
        function = function.__wrapped__
    return function, wrappers


@functools.lru_cache(maxsize=256)
def _reads(code):
    """The global names and the attribute names that `code` reads."""
    names, attributes = set(), set()
    for op in dis.get_instructions(code):
        if op.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
            names.add(op.argval)
        elif op.opname in ("LOAD_ATTR", "LOAD_METHOD"):
            attributes.add(op.argval)
    return names, attributes


class Finding:
    def __init__(self, target, filename, line, function, module, aliases,
                 partial=False, read=True):
        self.target = target
        self.filename = filename
        self.line = line
        self.function = function
        self.module = module
        self.aliases = aliases
        self.partial = partial
        self.read = read  # did the caller's code read one of the aliases?

    def __str__(self):
        action = "the original partial was called" if self.partial else "the real function ran"
        text = "patch of %r missed: %s, called from %s:%d in %s" % (
            self.target, action, self.filename, self.line, self.function)
        if self.aliases:
            names = ", ".join(repr("%s.%s" % (self.module, a)) for a in self.aliases)
            if not self.read:
                return text + (". %s also holds it as %s, but the calling code does not "
                               "read that name, so check how it got the function"
                               % (self.module, names))
            return text + ". %s holds its own reference, so patch %s as well or instead" % (
                self.module, names)
        return text + ". The caller kept a reference taken before the patch"


def _defines(owner, name, function):
    """Is this patched place where the function lives, under any name?"""
    if isinstance(owner, type):
        return (getattr(function, "__name__", None) == name
                and getattr(function, "__module__", None) == owner.__module__
                and function.__qualname__ == "%s.%s" % (owner.__qualname__, name))
    if isinstance(function, _PYTHON):
        return inspect.unwrap(function).__globals__ is owner.__dict__
    return getattr(function, "__module__", None) == owner.__name__


def _partial_origin(value):
    # The wrapper has no defining module of its own. Use the wrapped
    # callable's module as a conservative anchor for cross-module reports.
    while type(value) is functools.partial:
        value = value.func
    return value


class _Watch:
    def __init__(self, target, owner, name, original, replacement):
        self.target = target
        self.owner = owner
        self.name = name
        self.names = {name, getattr(original, "__name__", None)}
        self.partial = type(original) is functools.partial
        origin = _partial_origin(original) if self.partial else original
        self.defines = _defines(owner, name, origin)
        self.original = original
        self.builtin = not self.partial and not isinstance(original, _PYTHON)
        self.wrappers = set()
        self.code = None
        if not self.builtin and not self.partial:
            # A decorator's wrapper code is shared by everything it decorates,
            # so watch the innermost function and look past the wrappers.
            function, self.wrappers = _innermost(original)
            self.code = function.__code__
        replacement = getattr(replacement, "__func__", replacement)
        self.replacement = getattr(replacement, "__code__", None)
        # Generators and coroutines the replacement handed out. Calling one
        # runs nothing, so their first frame appears later, under the consumer.
        self.resumable = bool(self.code and self.code.co_flags & _RESUMABLE)
        self.delegated = weakref.WeakSet()
        # `partial(original, stream=buffer)` as the stand-in runs the original
        # with no frame of its own to show for it.
        self.passes_through = False
        if type(replacement) is functools.partial:
            # A partial of a classmethod wraps the bound method.
            origin = _partial_origin(replacement)
            self.passes_through = getattr(origin, "__func__", origin) is original

    def matches(self, frame, event, arg):
        if event == "c_call":
            # A bound method is a new object on every lookup: compare parts.
            return (self.builtin and arg.__name__ == self.original.__name__
                    and getattr(arg, "__self__", None) is self.original.__self__)
        if event != "call" or frame.f_code is not self.code:
            return False
        if not self.defines and isinstance(self.owner, type):
            # An inherited or borrowed method: other classes run it rightly.
            if not self._receiver_is_owner(frame):
                return False
        # A generator or coroutine reports "call" again on every resume. One
        # created before the patch is not a missed call.
        return (not self.resumable
                or (frame.f_lineno == self.code.co_firstlineno
                    and not self._handed_out(frame)))

    def returned(self, frame, value):
        """Remember a generator or coroutine that came out of the replacement."""
        kind = _SUSPENDED.get(type(value))
        if (kind and getattr(value, kind[0]) is self.code
                and (frame.f_code is self.replacement or frame.f_code is _MOCK_CALL)):
            self.delegated.add(value)

    def _handed_out(self, frame):
        return any(getattr(value, _SUSPENDED[type(value)][1]) is frame
                   for value in list(self.delegated))

    def _receiver_is_owner(self, frame):
        if not self.code.co_argcount:
            return False
        first = frame.f_locals.get(self.code.co_varnames[0])
        return first is self.owner or type(first) is self.owner


def _also_uncached(owner, value, function):
    """`fast = lru_cache()(slow)` leaves `slow` callable on purpose, and its
    calls look the same as a missed patch of `fast`."""
    while isinstance(value, types.FunctionType):
        value = getattr(value, "__wrapped__", None)
    if not isinstance(value, _CACHED):
        return False
    names = list(function.__globals__.values())
    if isinstance(owner, type):
        names += vars(owner).values()
    return any(name is function for name in names)


def _class_owns_partial(owner, name, value):
    """Is `owner.name` the home of this partial, so other calls to it are misses?

    As for a module's partial, the wrapped callable has to be defined alongside:
    one imported from elsewhere is rightly called there. So is one the class
    inherits, or keeps under another name in the class or its module.
    """
    home = getattr(_partial_origin(value), "__module__", None)
    if home != owner.__module__:
        return False
    module = sys.modules.get(owner.__module__)
    others = list(vars(module).values()) if module else []
    for cls in owner.__mro__:
        others += (v for k, v in vars(cls).items() if cls is not owner or k != name)
    # type(), not isinstance or getattr: a lazy proxy among the module's
    # globals must not be woken up by looking at it.
    return not any(
        (v.__func__ if type(v) in (staticmethod, classmethod) else v) is value
        for v in others)


def watchable(owner, name, value):
    """Only plain functions reached through a module or class can be judged.

    Patching one object leaves every other instance calling the real method, on
    purpose. Nested functions share one code object, so they cannot be told
    apart either.
    """
    if not isinstance(owner, (types.ModuleType, type)):
        return None
    # pytest-mock patches the assert methods of mock itself for the whole
    # session. Watching those would hold the profile hook for every test.
    home = owner.__name__ if isinstance(owner, types.ModuleType) else owner.__module__
    if home in ("unittest.mock", "mock.mock"):
        return None
    value = getattr(value, "__func__", value)
    # An inherited static method has no receiver to judge by. A parent call
    # that merely passes this class or an instance first must not count.
    if (isinstance(owner, type) and not _defines(owner, name, value)
            and any(issubclass(type(attr), staticmethod) and attr.__func__ is value
                    for attr in (vars(base).get(name) for base in owner.__mro__[1:]))):
        return None
    if type(value) is functools.partial and hasattr(sys, "monitoring"):
        if (isinstance(owner, types.ModuleType)
                or _class_owns_partial(owner, name, value)):
            return value
        return None
    if isinstance(value, types.BuiltinFunctionType):
        return value
    if isinstance(value, _PYTHON):
        function = _innermost(value)[0]
        if (isinstance(function, types.FunctionType)
                and "<locals>" not in inspect.unwrap(function).__qualname__
                and not _also_uncached(owner, value, function)):
            return value
    return None


class Watcher:
    def __init__(self, root, test_patterns):
        self.root = str(root).rstrip("/\\")
        self.test_patterns = list(test_patterns) + ["conftest.py"]
        self.active = {}
        self.partials = {}
        self.partial_blocked = False
        self._monitor_id = None
        self.findings = {}
        self.enabled = True
        self.blocked = False
        self._installed = False

    def start(self, key, owner, name, original, replacement):
        original = watchable(owner, name, original)
        if not self.enabled or original is None or replacement is original:
            return
        if isinstance(original, _PYTHON):
            # Swapping in `f.__wrapped__`, or a fresh cache around it, runs the
            # same body on purpose.
            # Only caches are peeled off the replacement: a fake made with
            # functools.wraps also points back at the original, and is a fake.
            swapped = getattr(replacement, "__func__", replacement)
            while isinstance(swapped, _CACHED):
                swapped = swapped.__wrapped__
            link = original
            while link is not None:
                if swapped is link:
                    return
                link = getattr(link, "__wrapped__", None)
        prefix = getattr(owner, "__module__", None)
        qualname = (owner.__name__ if prefix is None
                    else "%s.%s" % (prefix, owner.__qualname__))
        watch = _Watch("%s.%s" % (qualname, name), owner, name, original, replacement)
        if watch.partial:
            if self._install_partial_monitor():
                self.partials[key] = watch
        else:
            self.active[key] = watch
            self._install()

    def stop(self, key):
        self.active.pop(key, None)
        self.partials.pop(key, None)
        if not self.active:
            self._uninstall()
        if not self.partials:
            self._uninstall_partial_monitor()

    def close(self):
        self.active.clear()
        self.partials.clear()
        self._uninstall()
        self._uninstall_partial_monitor()

    def _install_partial_monitor(self):
        if self._monitor_id is not None:
            return True
        monitor = sys.monitoring
        # The other slots have named purposes (debugger, coverage, profiler,
        # optimizer). Never take an ID that another tool already uses.
        for slot in (3, 4):
            try:
                monitor.use_tool_id(slot, "pytest-patchmiss")
            except ValueError:
                continue
            self._monitor_id = slot
            break
        else:
            self.partial_blocked = True
            return False
        events = monitor.events
        monitor.register_callback(slot, events.C_RETURN, self._partial_call)
        monitor.register_callback(slot, events.C_RAISE, self._partial_call)
        monitor.set_events(slot, events.CALL | events.C_RETURN | events.C_RAISE)
        return True

    def _uninstall_partial_monitor(self):
        slot = self._monitor_id
        if slot is None:
            return
        self._monitor_id = None
        monitor = sys.monitoring
        monitor.set_events(slot, 0)
        monitor.register_callback(slot, monitor.events.C_RETURN, None)
        monitor.register_callback(slot, monitor.events.C_RAISE, None)
        monitor.free_tool_id(slot)

    def _partial_call(self, code, offset, called, arg0):
        # A frame for the underlying function cannot tell us which partial
        # was called. The C event supplies the exact callable, including when
        # two partials wrap the same function and pre-bind the same arguments.
        if type(called) is functools.partial:
            caller = sys._getframe(1)
            if caller.f_code is code:
                for watch in tuple(self.partials.values()):
                    if called is watch.original:
                        self._record(watch, caller)

    def rearm(self):
        """Take the hook back if a test cleared it while a patch stayed active."""
        if self.active:
            self._install()

    def _install(self):
        if self._installed:
            if sys.getprofile() is None:
                sys.setprofile(self._profile)
            return
        if sys.getprofile() is not None:
            self.blocked = True  # another profiler owns the hook; leave it
            return
        self._installed = True
        self._thread_hook = getattr(threading, "_profile_hook", None)
        threading.setprofile(self._profile)
        sys.setprofile(self._profile)

    def _uninstall(self):
        if not self._installed:
            return
        self._installed = False
        threading.setprofile(self._thread_hook)
        if sys.getprofile() == self._profile:
            sys.setprofile(None)

    def _profile(self, frame, event, arg):
        if not self._installed:
            return
        if event == "return":
            if type(arg) in _SUSPENDED:
                for watch in list(self.active.values()):
                    if watch.resumable:
                        watch.returned(frame, arg)
            return
        if event not in ("call", "c_call"):
            return
        for watch in list(self.active.values()):
            if watch.matches(frame, event, arg):
                self._record(watch, frame if event == "c_call" else frame.f_back)

    def _record(self, watch, caller):
        current = vars(watch.owner).get(watch.name)
        if getattr(current, "__func__", current) is watch.original:
            return  # a later patch put the real one back for now
        while caller is not None and caller.f_code in watch.wrappers:
            caller = caller.f_back
        if caller is None or not self._is_product_code(caller, watch.target):
            return
        frame = caller
        while frame is not None:  # the replacement may delegate on purpose
            if frame.f_code is watch.replacement:
                return
            frame = frame.f_back
        scope = caller.f_globals
        aliases = sorted(n for n, v in list(scope.items()) if v is watch.original)
        names, attributes = _reads(caller.f_code)
        read = [a for a in aliases if a in names]
        if watch.passes_through and not aliases:
            return  # most likely the call went through the partial
        if (not watch.defines and isinstance(watch.owner, types.ModuleType)
                and self._is_project_module(watch.owner, scope)):
            # The test patched one of your modules' copy of an imported
            # function. Other modules using their own copy is expected. The
            # stdlib and installed packages re-export, so those still count.
            if scope is not watch.owner.__dict__ or not aliases:
                return
            # `saved = send` is a second name, but `mail.send()` in the same
            # module goes to the defining module, which was not patched.
            if not read and attributes & watch.names:
                return
        finding = Finding(watch.target, self._short(caller.f_code.co_filename),
                          caller.f_lineno, caller.f_code.co_name,
                          scope.get("__name__", "?"), read or aliases,
                          watch.partial, bool(read))
        self.findings[(finding.target, finding.filename, finding.line)] = finding

    def _is_product_code(self, frame, target):
        filename = frame.f_code.co_filename
        if filename.startswith("<"):
            return False
        parts = filename.replace("\\", "/").split("/")
        if parts[-1] == "conftest.py" or "tests" in parts[:-1] or "test" in parts[:-1]:
            return False
        if any(fnmatch.fnmatch(parts[-1], p) for p in self.test_patterns):
            return False
        installed = "site-packages" in parts or "dist-packages" in parts
        if self._under_root(filename) and not installed:
            return True
        # An installed (not editable) copy of the package being patched.
        package = str(frame.f_globals.get("__name__", "")).split(".")[0]
        stdlib = filename.startswith(_STDLIB) and not installed
        return not stdlib and package == target.split(".")[0]

    def _is_project_module(self, module, caller_scope):
        filename = getattr(module, "__file__", None) or ""
        parts = filename.replace("\\", "/").split("/")
        installed = "site-packages" in parts or "dist-packages" in parts
        if self._under_root(filename) and not installed:
            return True
        # An installed copy of your own package.
        caller = str(caller_scope.get("__name__", ""))
        return module.__name__.split(".")[0] == caller.split(".")[0]

    def _under_root(self, filename):
        return filename.startswith((self.root + "/", self.root + "\\"))

    def _short(self, filename):
        return filename[len(self.root) + 1:] if self._under_root(filename) else filename

    def drain(self):
        found, self.findings = list(self.findings.values()), {}
        return found
