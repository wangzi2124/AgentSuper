"""工作区读写锁：写者优先，读不能饿死写。"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from execution.tool_registry import ToolDefinition, ToolRegistry
from graph.nodes.base import _AsyncRWLock
from graph.nodes.base import _execute_tool_call


async def test_writer_gets_priority_over_new_readers():
    lock = _AsyncRWLock()
    await lock.acquire_read()

    order: list[str] = []

    async def writer() -> None:
        await lock.acquire_write()
        order.append("w")
        await lock.release_write()

    async def reader() -> None:
        await lock.acquire_read()
        order.append("r")
        await lock.release_read()

    write_task = asyncio.create_task(writer())
    await asyncio.sleep(0)
    assert lock._waiting_writers == 1

    read_task = asyncio.create_task(reader())
    await asyncio.sleep(0)
    assert order == []

    await lock.release_read()
    await asyncio.gather(write_task, read_task)

    assert order == ["w", "r"]


@pytest.mark.asyncio
async def test_cancelled_sync_file_read_keeps_lock_until_worker_finishes():
    started = threading.Event()
    finish = threading.Event()

    def read_file(path: str) -> str:
        started.set()
        finish.wait()
        return path

    registry = ToolRegistry()
    registry.register(ToolDefinition(name="read_file", description="", fn=read_file))
    lock = _AsyncRWLock()
    read_task = asyncio.create_task(
        _execute_tool_call(
            SimpleNamespace(name="read_file", arguments='{"path":"file.txt"}'),
            "read-call",
            registry,
            "build",
            workspace_lock=lock,
        )
    )
    writer_task = None
    try:
        assert await asyncio.wait_for(asyncio.to_thread(started.wait), timeout=2)
        read_task.cancel()
        await asyncio.sleep(0)
        writer_task = asyncio.create_task(lock.acquire_write())
        await asyncio.sleep(0)

        assert not writer_task.done()
    finally:
        finish.set()
        try:
            await read_task
        except asyncio.CancelledError:
            pass
        if writer_task is not None:
            await writer_task
            await lock.release_write()
