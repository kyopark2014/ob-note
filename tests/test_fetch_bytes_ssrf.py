import sys
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "MCP" / "use-vault"))
import vault_client  # noqa: E402


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("socket opened")
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", boom)


@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data/",
    "https://169.254.169.254/latest/meta-data/",
    "https://127.0.0.1/",
    "https://localhost/",
    "https://10.0.0.5/",
    "https://192.168.1.1/",
    "https://[::1]/",
    "https://[fc00::1]/",
    "https://user:pw@example.com/",
    "file:///etc/passwd",
])
def test_internal_targets_rejected_before_any_request(url):
    with pytest.raises(ValueError):
        vault_client.fetch_bytes(url)


def test_hostname_resolving_to_private_is_rejected(monkeypatch):
    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.1.2.3", 0))])
    with pytest.raises(ValueError):
        vault_client.fetch_bytes("https://evil.example.com/x")


def test_redirects_are_refused():
    h = vault_client._NoRedirect()
    with pytest.raises(Exception):
        h.redirect_request(urllib.request.Request("https://a.example"), None, 302, "x", {}, "http://127.0.0.1/")
