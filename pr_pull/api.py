"""Backwards-compatible re-exports; ADO implementation lives in pr_pull.providers.ado."""
from .providers.ado import Api, parse_target
from .providers.base import AuthError, PostError

__all__ = ["Api", "AuthError", "PostError", "parse_target"]
