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
    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("*missed*")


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
    result.assert_outcomes(passed=1)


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
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*another profiler was active*"])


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
    result.assert_outcomes(passed=1)


def test_a_second_name_in_the_patched_module_is_still_a_miss(shop):
    (shop.path / "shop" / "two.py").write_text(
        "from shop.mail import send\nfrom shop.mail import send as notify\n\n"
        "def go():\n    return notify('a')\n")
    result = run(shop, "from shop import two\ndef test_a():\n"
                 "    with mock.patch('shop.two.send'):\n        two.go()\n")
    result.stdout.fnmatch_lines(["*'shop.two.send' missed*in go*patch 'shop.two.notify'*"])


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
    result.assert_outcomes(passed=1)
