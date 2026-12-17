# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Source plug-in registry. Add a new way of reaching footage (MTP, camera over
Wi-Fi, wired USB...) by writing a Source subclass and registering a provider."""
from __future__ import annotations

import logging
from typing import Callable

from .base import Cap, RemoteFile, Source, classify, recording_key  # noqa: F401

log = logging.getLogger(__name__)
_providers: list[Callable[..., list[Source]]] = []


def register_provider(fn):
    """Decorator: fn(extra_roots=None) -> list[Source] currently reachable."""
    _providers.append(fn)
    return fn


def detect_sources(extra_roots: list[str] | None = None) -> list[Source]:
    found: list[Source] = []
    for p in _providers:
        try:
            found.extend(p(extra_roots))
        except Exception:  # one broken provider must not hide the others
            log.exception("source provider %s failed", getattr(p, "__name__", p))
    return found


from . import mounted  # noqa: E402,F401  (registers itself)
from . import gopro_net  # noqa: E402,F401  (cameras over USB / the network)
