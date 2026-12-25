"""Keeps the bot's database in memory and saves it as JSON in the GitHub repo."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from utils.core import get_github_token
from utils.github_sql import JsonDatabase
from utils.github_store import GitHubStoreError, data_branch, github_get_json, github_put_json

log = logging.getLogger("wcrp_bot.github_db")

_SAVE_DELAY = 1.0
_MAX_RETRY_DELAY = 60.0

_lock = asyncio.Lock()
_save_lock = asyncio.Lock()
_store: JsonDatabase | None = None
_dirty = False
_flush_task: asyncio.Task | None = None


def db_path() -> str:
    return os.getenv("GITHUB_DB_PATH") or os.getenv("CAD_GITHUB_PATH", "data/cad/db.json")


def github_enabled() -> bool:
    mode = (os.getenv("BOT_DATABASE") or os.getenv("CAD_DATABASE") or "github").strip().lower()
    if mode in {"postgres", "postgresql", "neon"}:
        return False
    return bool(get_github_token())


async def _fetch_saved() -> dict:
    """Read the saved data. Raises if GitHub can't be read.

    Starting empty after a failed read would overwrite the real data on the next
    save, so only a file that is really missing counts as a new database.
    """
    for attempt in range(4):
        try:
            raw = await github_get_json(db_path(), branch=data_branch(), strict=True)
            if raw is None:
                raw = await github_get_json(db_path(), strict=True)
            return raw or {}
        except GitHubStoreError as exc:
            if attempt == 3:
                raise
            log.warning("Could not load the database from GitHub, retrying: %s", exc)
            await asyncio.sleep(2**attempt)
    return {}


async def warm() -> None:
    global _store
    async with _lock:
        if _store is not None:
            return
        _store = JsonDatabase(await _fetch_saved())
        log.info("GitHub database loaded from %s@%s", db_path(), data_branch())


async def cancel_flush() -> None:
    global _flush_task
    task = _flush_task
    _flush_task = None
    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def persist() -> bool:
    """Save pending changes to GitHub. Queries keep running during the upload."""
    global _dirty
    async with _save_lock:
        async with _lock:
            if not _dirty or _store is None:
                return True
            payload = _store.dump()
            _dirty = False
        ok = False
        try:
            ok = await github_put_json(
                db_path(),
                payload,
                message="Update bot JSON database",
                branch=data_branch(),
            )
        finally:
            if not ok:
                _dirty = True
    if ok:
        log.info("GitHub database saved")
    else:
        log.warning("GitHub database save failed")
    return ok


async def _flush_loop() -> None:
    delay = _SAVE_DELAY
    while _dirty:
        await asyncio.sleep(delay)
        try:
            ok = await persist()
        except Exception:
            log.exception("GitHub database flush failed")
            ok = False
        delay = _SAVE_DELAY if ok else min(max(delay, 2.0) * 2, _MAX_RETRY_DELAY)


def _schedule_flush() -> None:
    global _flush_task
    if _flush_task and not _flush_task.done():
        return
    _flush_task = asyncio.get_running_loop().create_task(_flush_loop())


class _Transaction:
    def __init__(self, store: JsonDatabase):
        self._cm = store.transaction()

    async def __aenter__(self):
        return self._cm.__enter__()

    async def __aexit__(self, *exc):
        return self._cm.__exit__(*exc)


class GithubConn:
    def __init__(self, store: JsonDatabase):
        self._store = store

    def transaction(self) -> _Transaction:
        return _Transaction(self._store)

    async def fetchval(self, sql: str, *args):
        return self._store.run(sql, args, "fetchval")

    async def fetchrow(self, sql: str, *args):
        return self._store.run(sql, args, "fetchrow")

    async def fetch(self, sql: str, *args):
        return self._store.run(sql, args, "fetch")

    async def execute(self, sql: str, *args):
        return self._store.run(sql, args, "execute")


@asynccontextmanager
async def github_connection():
    """One user at a time. Don't call Discord or open a second connection inside."""
    global _dirty
    await warm()
    async with _lock:
        before = _store.changes
        try:
            yield GithubConn(_store)
        finally:
            if _store.changes != before:
                _dirty = True
    if _dirty:
        _schedule_flush()
