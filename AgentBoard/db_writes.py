"""SQLite guards for single-row writes that are part of a larger transaction."""
import sqlite3


def require_one(cursor):
    """An ignored statement must never produce a receipt for a change that did not happen."""
    if cursor.rowcount != 1:
        raise sqlite3.IntegrityError("预期的数据库写入未生效")
    return cursor
