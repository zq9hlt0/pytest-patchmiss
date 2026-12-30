# pytest-patchmiss

Tells you when a test patched the wrong place and the real function ran anyway.

```python
# shop/orders.py
from shop.mail import send          # orders now has its own "send"

def place_order():
    return send("a@example.com")

# test_orders.py
def test_order():
    with mock.patch("shop.mail.send"):   # replaces the name in shop.mail only
        place_order()                    # the real send() still runs
```

This test passes. With the plugin installed, pytest also says:

```
PatchMissWarning: patch of 'shop.mail.send' missed: the real function ran, called from shop/orders.py:5 in place_order. shop.orders holds its own reference, so patch 'shop.orders.send' as well or instead
```

It does not guess from your source. While a patch is active it watches for
calls to the function that was replaced, and reports only calls that really
happened and came from your code.

## Install

```
pip install .
```

pytest picks it up by itself. It follows `mock.patch`, `patch.object`,
`patch.multiple`, `mocker.patch` and `monkeypatch.setattr`.

## Options

- `--patchmiss=warn` (default), `fail` or `off`. The same values work as the
  `patchmiss` ini setting. With `-W error`, a reported test fails.
- `@pytest.mark.allow_real_calls` silences one test that means to reach the
  real function.

## When it stays quiet on purpose

- The call comes from a test file, `conftest.py`, or a `tests` or `test` folder.
- The mock or replacement delegates to the original (`wraps=`, `side_effect=`,
  or a fake that calls it), including a generator or coroutine that it returns
  and your code runs later.
- A later patch has put the real function back under the patched name. Calls
  count again once that later patch ends.
- The replacement is a `functools.partial` of the original, and the calling
  module holds no name of its own for the original. This also hides real misses
  where the original was kept some other way: a default argument, an object
  attribute, a dict or list in the module, or another module's copy called as
  `other.send()`.
- One object was patched (`patch.object(client, "get")`) and another instance
  ran the real method.
- A generator or coroutine created before the patch is resumed during it.
- You patched one of your modules' copy of an imported function
  (`shop.orders.send`) and other modules use their own.
- You patched an inherited method on one class and another class ran it.

Patching a name inside a stdlib or installed module (`heapq.heappush`,
`os.path.exists`) reports any of your calls to the real function, including when
you only meant to change what that library sees.

## What it cannot see

- A miss only shows up if the test actually runs that call.
- Only the direct caller is checked. A real function handed to a library, a
  thread pool that already existed, or `asyncio.run(f())` is not attributed to
  your code.
- Functions defined inside other functions share one code object and are not
  watched. Neither are patched classes or C types, or patches of `unittest.mock`
  itself (`pytest-mock` keeps some in place for the whole run).
- A function cached with `functools.lru_cache` or `functools.cache` is caught
  only when its body runs. A call answered from the cache is not seen, so a
  cache filled by an earlier test can hide a miss. A cache built next to the
  plain function (`fast = lru_cache()(slow)`) is not watched.
- On CPython 3.12 and later, patches of a `functools.partial` held by a
  module or a class are watched by object identity using `sys.monitoring`. It sees direct
  Python calls to that exact partial, including a call that raises. For
  calls from another module, the wrapped callable needs to be defined in
  the patched module; this avoids treating a patch to one imported copy as
  a patch to all copies. For example, if `shop.formatting` defines
  `dumps = partial(json.dumps, indent=2)` and `shop.orders` imports `dumps`
  by name, patching `shop.formatting.dumps` will not report calls through
  `shop.orders.dumps`, because `json.dumps` is defined outside `shop.formatting`.
  A partial on a class is watched only when its wrapped callable is defined in
  the class's module and the class attribute is its one home: a partial that
  is inherited, or also bound to another name in the class or its module, is
  left alone. So `dumps = partial(json.dumps, indent=2)` in a class body is
  not watched. One case slips through: if a class attribute is set from
  another module's partial (`other = helpers.SHARED`) and the wrapped
  function is defined in the class's module, direct `helpers.SHARED()` calls
  are reported as misses. Partial subclasses, `partialmethod`,
  indirect calls from C, and Python versions without `sys.monitoring` are not
  watched.
  If both monitoring slots it can use are occupied, it leaves them alone
  and says so in the summary.
- If the patched module also keeps the function under a second name (patch
  `u.send` while `u` holds `saved = send`), calls through `saved` are
  reported. A call that reads `.send` from another module (`mail.send()`) and
  does not read `saved` is left alone. That is judged from the whole calling
  function, so one that reads `saved` and also calls `mail.send()` is still
  reported, and one that gets
  it without reading `saved` (default argument, dict, closure) and also reads
  some `.send` attribute is missed.
- When a report cannot see the calling code read the second name, it says so
  instead of telling you to patch that name.
- A function your own package re-exports (`from shop.core import f` in
  `shop/__init__.py`, patched as `shop.f`) is only checked against calls from
  the module you patched.
- Patching an inherited static method is not reported: its calls look the
  same as calls made through the parent class.
- It uses `sys.setprofile`. If another profiler is already installed it leaves
  it alone and says so in the summary.

Tested on Python 3.9, 3.10, 3.12, 3.13 and 3.15.

MIT license.
