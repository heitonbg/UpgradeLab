"""Cooperative limits for queued search calculations."""
from contextvars import ContextVar
from time import perf_counter


class SearchStopped(Exception):
    pass


_checkpoint = ContextVar('search_checkpoint', default=None)


def checkpoint():
    check = _checkpoint.get()
    if check is not None:
        check(perf_counter())
