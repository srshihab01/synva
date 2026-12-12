"""Install lightweight stand-ins for third-party packages that may be missing.

Only packages that FAIL to import are stubbed, so on a real install (all requirements
present) the real libraries are used. The stubs are inert: any network/provider behaviour
is provided per-test via monkeypatching, never silently by the stub.
"""
from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys
import types
from unittest import mock

_CANDIDATES = (
    "aiohttp", "aiohttp.web", "google", "google.auth", "google.auth.transport", "google.auth.transport.requests",
    "google.oauth2", "google.oauth2.service_account", "edge_tts", "gtts", "fpdf", "fpdf.enums", "uharfbuzz", "qrcode",
    "qrcode.constants", "yt_dlp", "yt_dlp.utils", "pyrogram", "pyrogram.errors", "pyrogram.raw", "imageio_ffmpeg",
    "pypdf", "pypdfium2", "PIL", "PIL.Image", "PIL.ImageDraw", "PIL.ImageFont", "PIL.ImageOps",
)
STUBBED: list[str] = []


class _Stub(types.ModuleType):
    __path__: list = []

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        value = mock.MagicMock(name=f"{self.__name__}.{name}")
        setattr(self, name, value)
        return value


class _Finder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in _MISSING:
            return importlib.machinery.ModuleSpec(fullname, self, is_package=True)
        return None

    def create_module(self, spec):
        return _Stub(spec.name)

    def exec_module(self, module):
        pass


_MISSING: set[str] = set()


def _importable(name: str) -> bool:
    try:
        importlib.import_module(name)
        return True
    except Exception:
        return False


def install() -> list[str]:
    if STUBBED:
        return STUBBED
    for name in _CANDIDATES:
        if name in _MISSING or _importable(name):
            continue
        _MISSING.add(name)
        parts = name.split(".")
        for i in range(1, len(parts)):  # every unimportable ancestor must be stubbed as well
            anc = ".".join(parts[:i])
            if not _importable(anc):
                _MISSING.add(anc)
    sys.meta_path.append(_Finder())
    STUBBED.extend(sorted(_MISSING))
    return STUBBED


install()
