"""Category-aware measured routing and local/remote hybrid optimization."""

from __future__ import annotations

from jarvis_cli import config as jarvis_config

from .runtime_util import difficulty_score as _difficulty
from .runtime_util import is_local_endpoint, task_category

import os
from urllib.parse import urlparse

from .observability import CalibrationStore

_INSTALLED = False


def _is_local(profile) -> bool:
    return is_local_endpoint(profile.base_url, str(profile.provider))


def install_v07_routing() -> None:
    """No-op compatibility shim.

    Category-aware measured routing now lives directly in
    ``profiles.select_calibrated`` (collapsed from the former
    profiles -> observability -> routing_v07 wrapper stack in the
    0.23 adoption wave); there is nothing left to install.
    """
    return None
