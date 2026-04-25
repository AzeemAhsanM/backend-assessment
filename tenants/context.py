"""
Section 3: Tenant Context Storage
"""

from contextvars import ContextVar
from typing import Optional

# _current_tenant holds the active Tenant instance for the current
# request/coroutine. It defaults to None (no tenant set).
_current_tenant: ContextVar[Optional[object]] = ContextVar(
    '_current_tenant', default=None
)


def get_current_tenant():
    """Return the tenant for the current request, or None."""
    return _current_tenant.get()


def set_current_tenant(tenant) -> object:
    """
    Set the tenant for the current request.
    Returns a Token that can be used to reset the context later.
    """
    return _current_tenant.set(tenant)


def reset_tenant(token):
    """
    Reset the context variable using the token from set_current_tenant().
    Called in middleware finally block to ensure cleanup.
    """
    _current_tenant.reset(token)
