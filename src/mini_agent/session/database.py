"""Подключение к локальному хранилищу харнесса."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def connect(database: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(database, timeout=15)
    try:
        with connection:
            yield connection
    finally:
        connection.close()
