import sys

import pytest

pytest_plugins = ["pytester"]

MAIL = """
import time

SENT = []

def send(to):
    SENT.append(to)
    return "real"
"""

ORDERS = """
from time import sleep
from shop import mail
from shop.mail import send

def place_order():
    return send("a@example.com")

def place_order_late_bound():
    return mail.send("a@example.com")

def wait():
    sleep(0)
"""


@pytest.fixture
def shop(pytester):
    package = pytester.path / "shop"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "mail.py").write_text(MAIL)
    (package / "orders.py").write_text(ORDERS)
    pytester.syspathinsert()
    return pytester


def run(shop, body, *args):
    shop.makepyfile(test_orders="from unittest import mock\nimport pytest\n"
                    "from shop import mail, orders\n" + body)
    return shop.runpytest_subprocess("-p", "no:cacheprovider", *args)


MISSED = "*patch of 'shop.mail.send' missed*orders.py:7 in place_order*"


@pytest.mark.parametrize("body", [
    "def test_a():\n    with mock.patch('shop.mail.send'):\n        orders.place_order()\n",
    "@mock.patch('shop.mail.send')\ndef test_a(send):\n    orders.place_order()\n    send.assert_not_called()\n",
    "@mock.patch.object(mail, 'send', autospec=True)\ndef test_a(send):\n    orders.place_order()\n",
    "def test_a():\n    p = mock.patch('shop.mail.send')\n    p.start()\n    orders.place_order()\n    p.stop()\n",
    "def test_a(monkeypatch):\n    monkeypatch.setattr(mail, 'send', lambda to: 'fake')\n    orders.place_order()\n",
    "def test_a(monkeypatch):\n    monkeypatch.setattr('shop.mail.send', lambda to: 'fake')\n    orders.place_order()\n",
])
def test_reports_the_module_that_kept_the_real_function(shop, body):
    result = run(shop, body)
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines([MISSED + "patch 'shop.orders.send'*"])


@pytest.mark.parametrize("body", [
    # the right target
    "def test_a():\n    with mock.patch('shop.orders.send'):\n        orders.place_order()\n",
    # the code looks the name up at call time
    "def test_a():\n    with mock.patch('shop.mail.send'):\n        orders.place_order_late_bound()\n",
    # the test itself calls the reference it saved
    "def test_a():\n    real = mail.send\n    with mock.patch('shop.mail.send'):\n        real('x')\n",
    # deliberate delegation through the mock or the replacement
    "def test_a():\n    with mock.patch('shop.mail.send', wraps=mail.send):\n        orders.place_order_late_bound()\n",
    "def test_a():\n    with mock.patch('shop.mail.send', side_effect=mail.send):\n        orders.place_order_late_bound()\n",
    "def test_a(monkeypatch):\n    monkeypatch.setattr(mail, 'send', lambda to: orders.place_order())\n    mail.send('x')\n",
    # after the patch ends
    "def test_a():\n    with mock.patch('shop.mail.send'):\n        pass\n    orders.place_order()\n",
    "def test_a(monkeypatch):\n    with monkeypatch.context() as m:\n        m.setattr(mail, 'send', None)\n    orders.place_order()\n",
    # opted out
    "@pytest.mark.allow_real_calls\ndef test_a():\n    with mock.patch('shop.mail.send'):\n        orders.place_order()\n",
])
def test_stays_quiet(shop, body):
    result = run(shop, body)
    result.assert_outcomes(passed=1, warnings=0)
    result.stdout.no_fnmatch_line("*missed*")


@pytest.mark.parametrize("body", [
    # a later patch puts the real function back under the patched name
    "def test_a():\n    real = mail.send\n    with mock.patch('shop.mail.send'):\n"
    "        with mock.patch('shop.mail.send', real):\n            orders.place_order_late_bound()\n",
    "def test_a(monkeypatch):\n    real = mail.send\n    monkeypatch.setattr(mail, 'send', None)\n"
    "    monkeypatch.setattr(mail, 'send', real)\n    orders.place_order_late_bound()\n",
    "def test_a(mocker=None):\n    real = mail.send\n    p = mock.patch.object(mail, 'send', lambda to: (\n"
    "        mock.patch.object(mail, 'send', real).start(), real(to))[1])\n    p.start()\n"
    "    orders.place_order_late_bound()\n    orders.place_order_late_bound()\n    mock.patch.stopall()\n    p.stop()\n",
])
def test_quiet_while_the_real_function_is_put_back(shop, body):
    result = run(shop, body)
    result.assert_outcomes(passed=1, warnings=0)


def test_reports_again_once_the_inner_restore_ends(shop):
    result = run(shop, "def test_a():\n    real = mail.send\n    with mock.patch('shop.mail.send'):\n"
                 "        with mock.patch('shop.mail.send', real):\n            pass\n"
                 "        orders.place_order()\n")
    result.stdout.fnmatch_lines(["*'shop.mail.send' missed*in place_order*"])


def test_builtin_function_imported_by_name(shop):
    result = run(shop, "def test_a():\n    with mock.patch('time.sleep'):\n        orders.wait()\n")
    result.stdout.fnmatch_lines(["*'time.sleep' missed*in wait*patch 'shop.orders.sleep'*"])


def test_one_instance_patched_leaves_others_alone(shop):
    (shop.path / "shop" / "client.py").write_text(
        "class Client:\n    def get(self):\n        return 1\n\n"
        "def fetch():\n    return Client().get()\n")
    result = run(shop, "from shop import client\ndef test_a():\n"
                 "    with mock.patch.object(client.Client(), 'get'):\n        client.fetch()\n")
    result.stdout.no_fnmatch_line("*missed*")


def test_method_saved_before_a_class_patch(shop):
    (shop.path / "shop" / "client.py").write_text(
        "class Client:\n    def get(self):\n        return 1\n\n"
        "GET = Client.get\n\ndef fetch():\n    return GET(Client())\n")
    result = run(shop, "from shop import client\ndef test_a():\n"
                 "    with mock.patch.object(client.Client, 'get'):\n        client.fetch()\n")
    result.stdout.fnmatch_lines(["*'shop.client.Client.get' missed*patch 'shop.client.GET'*"])


def test_decorated_functions_are_told_apart(shop):
    (shop.path / "shop" / "deco.py").write_text(
        "import functools\n\ndef logged(f):\n    @functools.wraps(f)\n"
        "    def inner(*a):\n        return f(*a)\n    return inner\n\n"
        "@logged\ndef one():\n    return 1\n\n@logged\ndef two():\n    return 2\n")
    (shop.path / "shop" / "use.py").write_text(
        "from shop.deco import one, two\n\ndef first():\n    return one()\n\n"
        "def second():\n    return two()\n")
    head = "from shop import use\ndef test_a():\n    with mock.patch('shop.deco.one'):\n"
    run(shop, head + "        use.second()\n").stdout.no_fnmatch_line("*missed*")
    run(shop, head + "        use.first()\n").stdout.fnmatch_lines(
        ["*'shop.deco.one' missed*in first*patch 'shop.use.one'*"])


def test_call_from_a_thread_started_during_the_patch(shop):
    result = run(shop, "import threading\ndef test_a():\n"
                 "    with mock.patch('shop.mail.send'):\n"
                 "        t = threading.Thread(target=orders.place_order)\n"
                 "        t.start()\n        t.join()\n")
    result.stdout.fnmatch_lines([MISSED])


def test_fail_mode_and_off(shop):
    body = "def test_a():\n    with mock.patch('shop.mail.send'):\n        orders.place_order()\n"
    result = run(shop, body, "--patchmiss=fail")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines([MISSED])
    assert result.ret == 1
    result = run(shop, body, "--patchmiss=off")
    result.assert_outcomes(passed=1, warnings=0)


def test_ini_setting_and_bad_value(shop):
    body = "def test_a():\n    with mock.patch('shop.mail.send'):\n        orders.place_order()\n"
    shop.makeini("[pytest]\npatchmiss = fail\n")
    run(shop, body).assert_outcomes(failed=1)
    shop.makeini("[pytest]\npatchmiss = loud\n")
    assert run(shop, body).ret == 4


def test_patch_in_a_fixture_and_unittest_class(shop):
    result = run(shop, "import unittest\n"
                 "@pytest.fixture\ndef fake():\n    with mock.patch('shop.mail.send') as m:\n        yield m\n"
                 "def test_a(fake):\n    orders.place_order()\n"
                 "class T(unittest.TestCase):\n    def setUp(self):\n"
                 "        p = mock.patch('shop.mail.send')\n        p.start()\n        self.addCleanup(p.stop)\n"
                 "    def test_b(self):\n        orders.place_order()\n", "--patchmiss=fail")
    result.assert_outcomes(failed=2)


def test_existing_profiler_is_left_alone(shop):
    result = run(shop, "import sys\ndef test_a():\n    seen = []\n"
                 "    hook = lambda *a: None\n    sys.setprofile(hook)\n"
                 "    with mock.patch('shop.mail.send'):\n        orders.place_order()\n"
                 "    assert sys.getprofile() is hook\n    sys.setprofile(None)\n")
    result.assert_outcomes(passed=1, warnings=0)
    result.stdout.fnmatch_lines(["*another profiler was active*"])


def test_pytest_mock_session_patches_do_not_keep_the_hook(shop):
    pytest.importorskip("pytest_mock")
    result = run(shop, "import sys\ndef test_a():\n    assert sys.getprofile() is None\n"
                 "    sys.setprofile(None)\n\n"
                 "def test_b():\n    with mock.patch('shop.mail.send'):\n        orders.place_order()\n")
    result.assert_outcomes(passed=2, warnings=1)
    result.stdout.fnmatch_lines([MISSED])


def test_hook_is_taken_back_under_a_longer_patch(shop):
    result = run(shop, "import sys\n@pytest.fixture(scope='module')\ndef fake():\n"
                 "    with mock.patch('shop.mail.send') as m:\n        yield m\n\n"
                 "def test_a(fake):\n    sys.setprofile(None)\n\n"
                 "def test_b(fake):\n    orders.place_order()\n")
    result.assert_outcomes(passed=2, warnings=1)
    result.stdout.fnmatch_lines([MISSED])


def test_generators_and_coroutines(shop):
    (shop.path / "shop" / "gen.py").write_text(
        "def rows():\n    yield 1\n    yield 2\n\n"
        "async def fetch():\n    return 1\n")
    (shop.path / "shop" / "read.py").write_text(
        "import asyncio\nfrom shop.gen import rows, fetch\n\n"
        "def started():\n    it = rows()\n    next(it)\n    return it\n\n"
        "def finish(it):\n    return list(it)\n\n"
        "def new():\n    return list(rows())\n\n"
        "async def go():\n    return await fetch()\n\n"
        "def run():\n    return asyncio.run(go())\n")
    head = "from shop import read\ndef test_a():\n    it = read.started()\n"
    patch = "    with mock.patch('shop.gen.%s'):\n        %s\n"
    result = run(shop, head + patch % ("rows", "read.finish(it)"))
    result.stdout.no_fnmatch_line("*missed*")
    run(shop, head + patch % ("rows", "read.new()")).stdout.fnmatch_lines(
        ["*'shop.gen.rows' missed*in new*"])
    run(shop, head + patch % ("fetch", "read.run()")).stdout.fnmatch_lines(
        ["*'shop.gen.fetch' missed*in go*"])


LAZY = """
from shop import gen

def rows():
    return list(gen.rows())

def stream():
    async def go():
        return [x async for x in gen.stream()]
    return asyncio.run(go())

def fetch():
    async def go():
        return await gen.fetch()
    return asyncio.run(go())
"""


@pytest.fixture
def lazy(shop):
    (shop.path / "shop" / "gen.py").write_text(
        "def rows():\n    yield 1\n\n"
        "async def stream():\n    yield 1\n\n"
        "async def fetch():\n    return 1\n")
    (shop.path / "shop" / "lazy.py").write_text("import asyncio\n" + LAZY)
    return shop


@pytest.mark.parametrize("name", ["rows", "stream", "fetch"])
@pytest.mark.parametrize("patch", [
    "mock.patch('shop.gen.{0}', new_callable=mock.MagicMock, wraps=gen.{0})",
    "mock.patch('shop.gen.{0}', new_callable=mock.MagicMock, side_effect=gen.{0})",
    "mock.patch('shop.gen.{0}', new=lambda real=gen.{0}: real())",
    "mock.patch('shop.gen.{0}', autospec=True, side_effect=gen.{0})",
])
def test_delegating_to_a_lazy_function_is_quiet(lazy, name, patch):
    body = ("from shop import gen, lazy\ndef test_a():\n    with %s:\n        assert lazy.%s()\n"
            % (patch.format(name), name))
    run(lazy, body).assert_outcomes(passed=1, warnings=0)


def test_a_missed_lazy_function_is_still_reported_beside_a_delegated_one(lazy):
    body = ("from shop import gen, lazy\nreal = gen.rows\ndef test_a():\n"
            "    with mock.patch('shop.gen.rows', wraps=real):\n"
            "        first = gen.rows()\n        second = real()\n"
            "        list(first)\n        lazy.consume(second)\n")
    (lazy.path / "shop" / "lazy.py").write_text("def consume(it):\n    return list(it)\n")
    result = run(lazy, body)
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*'shop.gen.rows' missed*lazy.py:2 in consume*"])


def test_patch_multiple(shop):
    result = run(shop, "def test_a():\n"
                 "    with mock.patch.multiple('shop.mail', SENT=[], send=mock.DEFAULT):\n"
                 "        orders.place_order()\n", "--patchmiss=fail")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines([MISSED])


def test_mocker_fixture(shop):
    pytest.importorskip("pytest_mock")
    result = run(shop, "def test_a(mocker):\n    mocker.patch('shop.mail.send')\n"
                 "    orders.place_order()\n", "--patchmiss=fail")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines([MISSED])


@pytest.mark.parametrize("args", [
    ["-W", "error"],
    ["-o", "filterwarnings=error"],
])
def test_warnings_as_errors_fail_the_test_not_the_run(shop, args):
    body = ("def test_a():\n    with mock.patch('shop.mail.send'):\n"
            "        orders.place_order()\ndef test_b():\n    pass\n")
    result = run(shop, body, *args)
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines([MISSED])
    result.stdout.no_fnmatch_line("*INTERNALERROR*")
    assert result.ret == 1


def test_patching_one_modules_copy_leaves_other_modules_alone(shop):
    (shop.path / "shop" / "billing.py").write_text(
        "import time\nfrom shop.mail import send\n\n"
        "def bill():\n    time.sleep(0)\n    return send('b')\n")
    result = run(shop, "from shop import billing\ndef test_a():\n"
                 "    with mock.patch('shop.orders.send'), mock.patch('shop.orders.sleep'):\n"
                 "        orders.place_order()\n        orders.wait()\n"
                 "        billing.bill()\n", "--patchmiss=fail")
    result.assert_outcomes(passed=1, warnings=0)


def test_a_second_name_in_the_patched_module_is_still_a_miss(shop):
    (shop.path / "shop" / "two.py").write_text(
        "from shop.mail import send\nfrom shop.mail import send as notify\n\n"
        "def go():\n    return notify('a')\n")
    result = run(shop, "from shop import two\ndef test_a():\n"
                 "    with mock.patch('shop.two.send'):\n        two.go()\n")
    result.stdout.fnmatch_lines(["*'shop.two.send' missed*in go*patch 'shop.two.notify'*"])


SECOND = """
from shop import mail
from shop.mail import send
saved = send

def by_module():
    return mail.send('a')

def by_local_module():
    from shop import mail as post
    return post.send('a')

def by_second_name():
    return saved('a')

def by_both():
    mail.send('a')
    return saved('a')

def by_default(fn=saved):
    return fn('a')
"""


@pytest.mark.parametrize("call", ["by_module", "by_local_module"])
def test_a_second_name_that_was_not_used_is_left_alone(shop, call):
    (shop.path / "shop" / "two.py").write_text(SECOND)
    result = run(shop, "from shop import two\ndef test_a():\n"
                 "    with mock.patch('shop.two.send'):\n        two.%s()\n" % call,
                 "--patchmiss=fail")
    result.assert_outcomes(passed=1, warnings=0)


@pytest.mark.parametrize("call", ["by_second_name", "by_both"])
def test_a_call_that_reads_the_second_name_is_told_to_patch_it(shop, call):
    (shop.path / "shop" / "two.py").write_text(SECOND)
    result = run(shop, "from shop import two\ndef test_a():\n"
                 "    with mock.patch('shop.two.send'):\n        two.%s()\n" % call)
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*in %s*patch 'shop.two.saved' as well*" % call])


@pytest.mark.parametrize("target, call", [
    # held in a default argument: no name is read at call time
    ("shop.two.send", "by_default"),
    # the defining module is patched, the caller got the function elsewhere
    ("shop.mail.send", "by_helper"),
])
def test_the_advice_is_softened_when_the_name_was_not_read(shop, target, call):
    (shop.path / "shop" / "helper.py").write_text("from shop.mail import send\n")
    (shop.path / "shop" / "two.py").write_text(
        SECOND + "\nfrom shop import helper\ndef by_helper():\n    return helper.send('a')\n")
    result = run(shop, "from shop import two\ndef test_a():\n"
                 "    with mock.patch(%r):\n        two.%s()\n" % (target, call))
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*in %s*does not read that name*" % call])
    result.stdout.no_fnmatch_line("*as well or instead*")


MODELS = """
class Base:
    def save(self):
        return 1

    @classmethod
    def make(cls):
        return cls()

class User(Base):
    pass

class Order(Base):
    pass

class Borrow:
    save = Base.save

SAVE = Base.save
MAKE_USER = User.make
MAKE_ORDER = Order.make

def order():
    return Order().save()

def saved_order():
    return SAVE(Order())

def saved_user():
    return SAVE(User())

def made_order():
    return MAKE_ORDER()

def made_user():
    return MAKE_USER()

def base():
    return Base().save()
"""


@pytest.mark.parametrize("target, call, missed", [
    ("User.save", "order", False),
    ("User.save", "saved_order", False),
    ("User.save", "saved_user", True),
    ("User.make", "made_order", False),
    ("User.make", "made_user", True),
    ("Borrow.save", "base", False),
    ("Base.save", "saved_order", True),
])
def test_inherited_methods_are_judged_by_receiver(shop, target, call, missed):
    (shop.path / "shop" / "models.py").write_text(MODELS)
    result = run(shop, "from shop import models\ndef test_a():\n"
                 "    with mock.patch.object(models.%s, %r):\n        models.%s()\n"
                 % (*target.split("."), call), "--patchmiss=fail")
    result.assert_outcomes(**({"failed": 1} if missed else {"passed": 1}))


def test_os_functions_count_os_as_their_home(shop):
    (shop.path / "shop" / "files.py").write_text(
        "from os import getcwd\n\ndef where():\n    return getcwd()\n")
    result = run(shop, "from shop import files\ndef test_a():\n"
                 "    with mock.patch('os.getcwd', return_value='/'):\n        files.where()\n")
    result.stdout.fnmatch_lines(["*'os.getcwd' missed*in where*"])


@pytest.mark.parametrize("module, source, target, call", [
    ("os_use", "from os.path import exists\n\ndef go():\n    return exists('/')\n",
     "os.path.exists", "os_use.go()"),
    ("heap_use", "from heapq import heappush\n\ndef go():\n    heappush([], 1)\n",
     "heapq.heappush", "heap_use.go()"),
    ("alias_use", "from shop.impl import public\n\ndef go():\n    return public()\n",
     "shop.impl.public", "alias_use.go()"),
])
def test_reexports_and_aliases_are_still_reported(shop, module, source, target, call):
    (shop.path / "shop" / "impl.py").write_text(
        "def _impl():\n    return 1\n\npublic = _impl\n")
    (shop.path / "shop" / (module + ".py")).write_text(source)
    result = run(shop, "from shop import %s\ndef test_a():\n"
                 "    with mock.patch(%r):\n        %s\n" % (module, target, call),
                 "--patchmiss=fail")
    result.assert_outcomes(failed=1)
    # os.path is really posixpath or ntpath, and is named that way.
    name = target.rsplit(".", 1)[1]
    result.stdout.fnmatch_lines(["*.%s' missed*in go*" % name])


def test_right_target_stays_quiet_in_a_package_outside_the_rootdir(shop):
    (shop.path / "shop" / "billing.py").write_text(
        "from shop.mail import send\n\ndef bill():\n    return send('b')\n")
    project = shop.path / "proj"
    project.mkdir()
    (project / "test_b.py").write_text(
        "from unittest import mock\nfrom shop import billing, orders\n"
        "def test_a():\n    with mock.patch('shop.orders.send'):\n        billing.bill()\n")
    result = shop.runpytest_subprocess(
        "-p", "no:cacheprovider", "--patchmiss=fail", "--rootdir", str(project), str(project))
    result.assert_outcomes(passed=1, warnings=0)


CACHED = """
import functools

def logged(function):
    @functools.wraps(function)
    def wrapper(*args):
        return function(*args)
    return wrapper

@functools.lru_cache(maxsize=None)
def rate(code):
    return 1.0

@logged
@functools.lru_cache()
def outer(code):
    return 2.0

@functools.lru_cache()
@logged
def inner(code):
    return 3.0

def slow(code):
    return 4.0

fast = functools.lru_cache()(slow)

@logged
def plain(code):
    return 5.0

class Client:
    @functools.lru_cache()
    def get(self, key):
        return key
"""

USE_CACHED = """
from shop import cached
from shop.cached import rate, outer, inner, Client

def price(code="usd"):
    return rate(code)

def price_late_bound():
    return cached.rate("usd")

def both():
    return outer("usd"), inner("usd")

def uncached():
    return cached.slow("usd")
"""


@pytest.fixture
def cached_shop(shop):
    (shop.path / "shop" / "cached.py").write_text(CACHED)
    (shop.path / "shop" / "usecache.py").write_text(USE_CACHED)
    return shop


def run_cached(shop, body):
    return run(shop, "from shop import cached, usecache\n" + body)


@pytest.mark.parametrize("name, call", [
    ("rate", "usecache.price()"),
    ("outer", "usecache.both()"),
    ("inner", "usecache.both()"),
])
def test_reports_a_cached_function_imported_by_name(cached_shop, name, call):
    result = run_cached(cached_shop, "def test_a():\n"
                        "    with mock.patch('shop.cached.%s'):\n        %s\n" % (name, call))
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines([
        "*patch of 'shop.cached.%s' missed*usecache.py*patch 'shop.usecache.%s'*" % (name, name)])


def test_reports_a_cached_method(cached_shop):
    (cached_shop.path / "shop" / "usecache.py").write_text(
        USE_CACHED + "\ndef saved(get):\n    return get(Client(), 1)\n")
    result = run_cached(cached_shop, "def test_a():\n"
                        "    real = cached.Client.get\n"
                        "    with mock.patch.object(cached.Client, 'get'):\n"
                        "        usecache.saved(real)\n")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*patch of 'shop.cached.Client.get' missed*in saved*"])


@pytest.mark.parametrize("body", [
    "def test_a():\n    with mock.patch('shop.usecache.rate'):\n        usecache.price()\n",
    "def test_a():\n    with mock.patch('shop.cached.rate'):\n        usecache.price_late_bound()\n",
    # dropping the cache for a test runs the same body on purpose
    "def test_a(monkeypatch):\n    monkeypatch.setattr(cached, 'rate', cached.rate.__wrapped__)\n"
    "    usecache.price_late_bound()\n",
    "def test_a(monkeypatch):\n    import functools\n"
    "    monkeypatch.setattr(cached, 'rate', functools.lru_cache()(cached.rate.__wrapped__))\n"
    "    usecache.price_late_bound()\n",
    "def test_a():\n    with mock.patch('shop.cached.rate', wraps=cached.rate):\n        usecache.price_late_bound()\n",
    # the plain function is public too, and calling it is not a miss
    "def test_a():\n    with mock.patch('shop.cached.fast'):\n        usecache.uncached()\n",
    # answered from the cache: documented as not seen
    "def test_a():\n    usecache.price()\n    with mock.patch('shop.cached.rate'):\n        usecache.price()\n",
])
def test_cached_functions_stay_quiet(cached_shop, body):
    run_cached(cached_shop, body).assert_outcomes(passed=1, warnings=0)


@pytest.mark.parametrize("name, call", [
    ("slow", "usecache.uncached()"),
    ("plain", "usecache.plain_price()"),
    ("rate", "usecache.price()"),
])
@pytest.mark.parametrize("patch", ["monkeypatch.setattr(cached, '{0}', fake)",
                                   "mock.patch.object(cached, '{0}', new=fake).start()"])
def test_a_fake_made_with_wraps_is_still_a_fake(cached_shop, name, call, patch):
    (cached_shop.path / "shop" / "usecache.py").write_text(
        USE_CACHED + "\nfrom shop.cached import slow, plain\n"
        "\ndef plain_price():\n    return plain('usd')\n"
        "\ndef uncached():\n    return slow('usd')\n")
    result = run_cached(cached_shop, "import functools\ndef test_a(monkeypatch):\n"
                        "    fake = functools.wraps(cached.%s)(lambda code: 0)\n"
                        "    %s\n    %s\n" % (name, patch.format(name), call))
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*patch of 'shop.cached.%s' missed*" % name])


PARTIALS = """
from functools import partial

def quote(currency, number):
    if number == -1:
        raise ValueError('negative')
    return currency, number

usd = partial(quote, 'USD')
other = partial(quote, 'USD')
"""

USE_PARTIALS = """
from shop import partials
from shop.partials import usd, other

saved = usd

def call():
    return usd(1)

def call_star():
    return usd(*[1])

def call_raising():
    try:
        usd(-1)
    except ValueError:
        pass

def late():
    return partials.usd(1)

def different():
    return other(1), partials.quote('USD', 1)
"""


@pytest.fixture
def partial_shop(shop):
    (shop.path / "shop" / "partials.py").write_text(PARTIALS)
    (shop.path / "shop" / "usepartial.py").write_text(USE_PARTIALS)
    return shop


def run_partial(shop, body, *args):
    return run(shop, "from shop import partials, usepartial\n" + body, *args)


@pytest.mark.parametrize("call", ["call", "call_star", "call_raising"])
def test_missed_partial_call(partial_shop, call):
    result = run_partial(partial_shop, "def test_a():\n"
                         "    with mock.patch('shop.partials.usd'):\n"
                         "        usepartial.%s()\n" % call)
    if not hasattr(sys, "monitoring"):
        result.assert_outcomes(passed=1, warnings=0)
    else:
        result.assert_outcomes(passed=1, warnings=1)
        result.stdout.fnmatch_lines([
            "*patch of 'shop.partials.usd' missed: the original partial was called*usepartial.py*shop.usepartial.usd*"])


@pytest.mark.parametrize("body", [
    "    with mock.patch('shop.partials.usd'):\n        usepartial.different()\n",
    "    with mock.patch('shop.partials.usd'):\n        usepartial.late()\n",
    "    with mock.patch('shop.partials.usd', wraps=partials.usd):\n        usepartial.late()\n",
    "    with mock.patch('shop.partials.usd'):\n        usepartial.saved(1)\n",
    "    with mock.patch('shop.partials.usd'):\n        pass\n    usepartial.call()\n",
])
def test_partial_watch_has_no_false_matches(partial_shop, body):
    run_partial(partial_shop, "def test_a():\n" + body).assert_outcomes(passed=1, warnings=0)


@pytest.mark.skipif(not hasattr(sys, "monitoring"), reason="needs sys.monitoring")
def test_partial_and_profile_hooks_overlap_and_release(partial_shop):
    result = run_partial(partial_shop, """
import sys

def test_a(monkeypatch):
    monitor = sys.monitoring
    monitor.use_tool_id(3, "other tool")
    with monkeypatch.context() as patch:
        patch.setattr(partials, "usd", lambda n: "fake")
        assert monitor.get_tool(4) == "pytest-patchmiss"
        with mock.patch('shop.mail.send'):
            usepartial.call()
            orders.place_order()
    assert monitor.get_tool(4) is None
    assert monitor.get_events(4) == 0
    assert monitor.get_tool(3) == "other tool"
    monitor.free_tool_id(3)
""")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*patch of 'shop.partials.usd' missed*",
                                 "*patch of 'shop.mail.send' missed*"])


@pytest.mark.skipif(not hasattr(sys, "monitoring"), reason="needs sys.monitoring")
def test_partial_watch_leaves_occupied_monitoring_slots_alone(partial_shop):
    result = run_partial(partial_shop, """
import sys

def test_a():
    monitor = sys.monitoring
    for slot in (3, 4):
        monitor.use_tool_id(slot, "other tool")
    try:
        with mock.patch('shop.partials.usd'):
            usepartial.call()
        assert all(monitor.get_tool(slot) == "other tool" for slot in (3, 4))
    finally:
        for slot in (3, 4):
            monitor.free_tool_id(slot)
""")
    result.assert_outcomes(passed=1, warnings=0)
    result.stdout.fnmatch_lines(["*partials were not watched because no monitoring slot*"])


CLASS_ATTRS = """
import functools
from shop.shared import SHARED

class Lazy:
    def __getattr__(self, name):
        raise AssertionError("looked inside a lazy object: " + name)

    @property
    def __class__(self):
        raise AssertionError("woke a lazy object")

LAZY = Lazy()

def quote(cur, n=0):
    return "real"

class Base:
    def save(self):
        return "real"

    @classmethod
    def make(cls):
        return "real"

    @staticmethod
    def ping(arg=None):
        return "real"

    base_usd = functools.partial(quote, "USD")

class Shop(Base):
    usd = functools.partial(quote, "USD")
    eur = staticmethod(functools.partial(quote, "EUR"))
    gbp = functools.partial(quote, "GBP")
    also_gbp = gbp
    chf = functools.partial(quote, "CHF")
    shared = SHARED

CHF = Shop.__dict__["chf"]
"""

USE_CLASS_ATTRS = """
from shop.attrs import Base, Shop

save = Shop.save
make = Shop.make
ping = Shop.ping
usd = Shop.usd
eur = Shop.eur
gbp = Shop.gbp
chf = Shop.chf
base_usd = Shop.base_usd
shared = Shop.shared

def call_save():
    return save(Shop())

def call_make():
    return make()

def call_ping():
    return ping()

def call_usd():
    return usd(1)

def call_eur():
    return eur(1)

def call_gbp():
    return gbp(1)

def call_chf():
    return chf(1)

def call_base_usd():
    return base_usd(1)

def parent_instance():
    return Base.ping(Shop())

def parent_class():
    return Base.ping(Shop)

def call_shared():
    return shared()

def late():
    return Shop().save(), Shop.make(), Shop.usd(), Shop.eur()

def parent():
    return Base().save(), Base.make()
"""

HOW = {
    "mock": "def test_a():\n    with mock.patch.object(attrs.Shop, %r):\n        useattrs.%s()\n",
    "monkeypatch": "def test_a(monkeypatch):\n    monkeypatch.setattr(attrs.Shop, %r, lambda *a: 0)\n    useattrs.%s()\n",
}


def run_attrs(shop, how, name, call):
    (shop.path / "shop" / "shared.py").write_text(
        "import functools, json\nSHARED = functools.partial(json.dumps, 1)\n")
    (shop.path / "shop" / "attrs.py").write_text(CLASS_ATTRS)
    (shop.path / "shop" / "useattrs.py").write_text(USE_CLASS_ATTRS)
    return run(shop, "from shop import attrs, useattrs\n" + HOW[how] % (name, call))


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("name", ["save", "make", "usd", "eur"])
def test_missed_class_attribute(shop, how, name):
    result = run_attrs(shop, how, name, "call_" + name)
    if name in ("usd", "eur") and not hasattr(sys, "monitoring"):
        result.assert_outcomes(passed=1, warnings=0)
    else:
        result.assert_outcomes(passed=1, warnings=1)
        result.stdout.fnmatch_lines([
            "*patch of 'shop.attrs.Shop.%s' missed*useattrs.py*" % name])


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("name, call", [
    ("save", "late"), ("make", "late"), ("usd", "late"), ("eur", "late"),
    ("save", "parent"), ("make", "parent"),
    ("ping", "call_ping"), ("base_usd", "call_base_usd"),
    ("gbp", "call_gbp"), ("chf", "call_chf"), ("shared", "call_shared"),
    ("ping", "parent_instance"), ("ping", "parent_class"),
])
def test_class_attribute_stays_quiet(shop, how, name, call):
    run_attrs(shop, how, name, call).assert_outcomes(passed=1, warnings=0)


def test_a_partial_of_the_original_as_replacement_stays_quiet(shop):
    # The stand-in runs the real function with no frame of its own.
    (shop.path / "shop" / "out.py").write_text(
        "def write(text, stream=None):\n    return stream\n\n"
        "def line():\n    return write('x')\n")
    result = run(shop, "import functools\nfrom shop import out\n"
                 "def test_a():\n"
                 "    fake = functools.partial(out.write, stream=1)\n"
                 "    with mock.patch.object(out, 'write', fake):\n"
                 "        assert out.line() == 1\n"
                 "def test_b(monkeypatch):\n"
                 "    monkeypatch.setattr(out, 'write', functools.partial(out.write, stream=2))\n"
                 "    assert out.line() == 2\n")
    result.assert_outcomes(passed=2, warnings=0)


@pytest.mark.parametrize("fake", [
    "functools.partial(mail.send)",  # the importer's own copy bypasses it
    "functools.partial(print)",
])
def test_a_partial_replacement_does_not_hide_a_kept_reference(shop, fake):
    result = run(shop, "import functools\ndef test_a():\n"
                 "    with mock.patch.object(mail, 'send', %s):\n"
                 "        orders.place_order()\n" % fake)
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines([MISSED + "patch 'shop.orders.send'*"])


def test_a_partial_of_a_classmethod_as_replacement_stays_quiet(shop):
    # Such a partial wraps the bound method, not the function on the class.
    (shop.path / "shop" / "maker.py").write_text(
        "class Maker:\n    @classmethod\n    def make(cls, size=1):\n        return size\n\n"
        "def build():\n    return Maker.make()\n")
    result = run(shop, "import functools\nfrom shop import maker\n"
                 "def test_a():\n"
                 "    fake = functools.partial(maker.Maker.make, size=2)\n"
                 "    with mock.patch.object(maker.Maker, 'make', fake):\n"
                 "        assert maker.build() == 2\n"
                 "def test_b(monkeypatch):\n"
                 "    fake = functools.partial(maker.Maker.make, size=3)\n"
                 "    monkeypatch.setattr(maker.Maker, 'make', fake)\n"
                 "    assert maker.build() == 3\n")
    result.assert_outcomes(passed=2, warnings=0)
