from collections import OrderedDict
from datetime import timezone
from logging import getLogger
import os
import threading

from bson.tz_util import FixedOffset
from django.core.exceptions import ImproperlyConfigured
from pymongo import MongoClient

logger = getLogger(__name__)
clients = {}
_pid = os.getpid()
_lock = threading.Lock()


def _after_fork():
    global clients, _pid, _lock
    clients = {}
    _pid = os.getpid()
    _lock = threading.Lock()


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_after_fork)


def _check_pid():
    if _pid != os.getpid():
        _after_fork()


def _freeze(value):
    kind = type(value)
    if kind in (str, bytes, int, float, bool, type(None)):
        return kind, value
    if isinstance(value, type):
        return type, value
    if kind in (timezone, FixedOffset):
        offset = value.utcoffset(None)
        name = value.tzname(None)
        if name is not None and type(name) is not str:
            raise ValueError
        return kind, (offset.days, offset.seconds, offset.microseconds), name
    if kind is dict:
        return kind, frozenset((_freeze(k), _freeze(v)) for k, v in value.items())
    if kind in (list, tuple):
        return kind, tuple(_freeze(item) for item in value)
    raise ValueError


def connect(db, *, alias=None, **kwargs):
    """Borrow a process-owned client. Database name does not affect identity."""
    _check_pid()
    kwargs['document_class'] = OrderedDict
    kwargs['connect'] = False
    key = []
    for option, value in kwargs.items():
        try:
            key.append((option, _freeze(value)))
        except (ValueError, TypeError, AttributeError, RecursionError):
            raise ImproperlyConfigured("Unsupported CLIENT option: %s for database alias %r" % (option, alias)) from None
    key = frozenset(key)
    with _lock:
        existing = clients.get(key)
    if existing is not None:
        return existing
    candidate = MongoClient(**kwargs)
    with _lock:
        existing = clients.setdefault(key, candidate)
    if existing is not candidate:
        candidate.close()
    else:
        logger.debug('MongoClient constructed in PID %s', _pid)
    return existing


def close_clients():
    """After draining callers and closing wrappers, release this process's pools.

    Attempt every close, clear the registry even on failure, and surface the
    first error. No interpreter-exit handler is installed.
    """
    _check_pid()
    with _lock:
        owned = list(clients.values())
        clients.clear()
    error = None
    for client in owned:
        try:
            client.close()
            logger.debug('MongoClient closed in PID %s: explicit shutdown', _pid)
        except Exception as exc:
            logger.error('MongoClient close failed in PID %s: explicit shutdown (%s)',
                         _pid, type(exc).__name__)
            if error is None:
                error = exc
    if error is not None:
        raise error


class Error(Exception):  # NOQA: StandardError undefined on PY3
    pass


class InterfaceError(Error):
    pass


class DatabaseError(Error):
    pass


class DataError(DatabaseError):
    pass


class OperationalError(DatabaseError):
    pass


class IntegrityError(DatabaseError):
    pass


class InternalError(DatabaseError):
    pass


class ProgrammingError(DatabaseError):
    pass


class NotSupportedError(DatabaseError):
    pass


def Binary(value):
    return value
