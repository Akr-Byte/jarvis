"""Compatibility shim: the v0.8 CLI surface now lives in jarvis_cli.cli."""

from __future__ import annotations

from .cli import _ide, _parser, _permissions, _proof, _provider_options, _trust, main

__all__ = [
    "_ide",
    "_parser",
    "_permissions",
    "_proof",
    "_provider_options",
    "_trust",
    "main",
]
