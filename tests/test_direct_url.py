"""The install source named in direct_url.json (PEP 610), on each system."""
import json
import os

import pytest

from kaiusap import system
from kaiusap.setup import direct_url_source

POSIX_PATHS = [
    ("file:///home/user/kaiusap", "/home/user/kaiusap"),
    ("file:///path/with%20space", "/path/with space"),
    ("file:///caf%C3%A9/kaiusap", "/café/kaiusap"),
    ("file://localhost/home/user/kaiusap", "/home/user/kaiusap"),
    ("file:///", "/"),
    ("file://", None),
]
# Never read as a drive or a network share on macOS and Linux.
POSIX_ONLY = [
    ("file:///C:/Users/x/kaiusap", "/C:/Users/x/kaiusap"),
    ("file://server/share/kaiusap", "/share/kaiusap"),
    ("file:////server/share/kaiusap", "//server/share/kaiusap"),
]
WINDOWS_PATHS = [
    ("file:///C:/Users/x/kaiusap", "C:/Users/x/kaiusap"),
    ("file:///d:/kaiusap", "d:/kaiusap"),
    ("file:///C:/", "C:/"),
    ("file:///C%3A/Users/x/kaiusap", "C:/Users/x/kaiusap"),
    ("file://localhost/C:/Users/x/kaiusap", "C:/Users/x/kaiusap"),
    ("file:///C:/Users/a%20b/my%20kaiusap", "C:/Users/a b/my kaiusap"),
    ("file:///C:/Users/a%26b/100%25/caf%C3%A9/%23x", "C:/Users/a&b/100%/café/#x"),
    ("file://server/share/kaiusap", "//server/share/kaiusap"),
    ("file://server/my%20share/kaiusap", "//server/my share/kaiusap"),
    ("file:////server/share/kaiusap", "//server/share/kaiusap"),
    ("file://wsl.localhost/Ubuntu/home/x/kaiusap", "//wsl.localhost/Ubuntu/home/x/kaiusap"),
    ("file:///Cat:/x", "/Cat:/x"),  # not a drive
]
OTHER_SOURCES = [
    ("https://github.com/x/kaiusap", "https://github.com/x/kaiusap"),
    ("git+ssh://git@github.com/x/kaiusap.git", "ssh://git@github.com/x/kaiusap.git"),
]


def source(url):
    return direct_url_source(json.dumps({"url": url, "dir_info": {}}))


@pytest.mark.parametrize("url,expected", POSIX_PATHS + POSIX_ONLY + OTHER_SOURCES)
def test_the_source_on_macos_and_linux(monkeypatch, url, expected):
    monkeypatch.setattr(system, "WINDOWS", False)
    assert source(url) == expected


@pytest.mark.parametrize("url,expected", POSIX_PATHS + WINDOWS_PATHS + OTHER_SOURCES)
def test_the_source_on_windows(monkeypatch, url, expected):
    monkeypatch.setattr(system, "WINDOWS", True)
    assert source(url) == expected


@pytest.mark.parametrize("windows", [False, True])
def test_no_source_on_any_system(monkeypatch, windows):
    monkeypatch.setattr(system, "WINDOWS", windows)
    assert [direct_url_source(text) for text in ("", "{bad", '{"x":1}', '{"url":3}', '[]')] == [None] * 5


@pytest.mark.skipif(not system.WINDOWS, reason="a drive path exists only on Windows")
def test_a_real_folder_is_found_again_from_its_url(tmp_path):
    folder = tmp_path / "a b & café"
    folder.mkdir()
    found = source(folder.as_uri())
    assert "\\" not in found and os.path.samefile(found, folder)
