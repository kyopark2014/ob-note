import importlib

import pytest


def test_code_tools_are_gone():
    from application.open_agent import graph

    names = {t.name for t in graph.get_all_tools()}
    assert "execute_code" not in names and "bash" not in names
    assert {"vault_read", "vault_write"} <= names
    with pytest.raises(ImportError):
        importlib.import_module("application.open_agent.tools_code")
