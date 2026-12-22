import importlib
import sys
import types

import pytest


@pytest.fixture(autouse=True)
def _bind_autolangchat_submodules_to_parents():
    # 3.10's mock.patch walks parent attrs, which stub-swapping re-imports of autolangchat leave unbound or stale.
    if sys.version_info >= (3, 11):
        return
    names = [n for n, m in sys.modules.items() if m is not None and n.startswith("autolangchat.")]
    for name in sorted(names, key=lambda n: n.count(".")):
        module = sys.modules.get(name)
        if module is None:
            continue
        parent_name, _, child = name.rpartition(".")
        parent = sys.modules.get(parent_name) or importlib.import_module(parent_name)
        current = getattr(parent, child, None)
        if current is not module and (current is None or isinstance(current, types.ModuleType)):
            setattr(parent, child, module)
