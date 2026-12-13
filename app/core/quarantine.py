"""Occurrences with an ambiguous command acknowledgement get no later automatic write."""
import threading

_lock = threading.Lock()
_operations: set[str] = set()


def mark(operation_id: str) -> None:
    with _lock:
        _operations.add(operation_id)


def holds(operation_id: str | None) -> bool:
    with _lock:
        return operation_id in _operations


def clear() -> None:
    with _lock:
        _operations.clear()
