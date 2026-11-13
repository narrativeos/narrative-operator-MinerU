"""Router 提交链路上 router→worker 传输层错误不应把任务判成终态失败。

这条回归来自一条只在完整套件里偶发的红：Router 的提交流水线把**任何**失败（含 PUT 上传那一跳的
传输层错误）一律写成任务终态 `failed` 并取消远端任务，于是负载高时一次连接抖动就是用户可见的失败。
这里用假 transport 把那一跳固定打挂一次，把「抖动」和「负载」解耦。
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import re
import zipfile
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

from mineru.kit.router import RouterSettings, create_app
from mineru.parser import api_server
from task_test_utils import pending_files, task_url

HTML = b"<h1>Transport blip</h1><p>Same bytes must survive the retry.</p>"
_TASK_PATH = re.compile(r"^/v1/tasks/[^/]+$")


class _UploadTransport(httpx.AsyncBaseTransport):
    """控制 router→worker 上传那一跳的成败，其余请求原样交给真实 API。"""

    def __init__(self, worker: FastAPI, *, fail_always: bool = False) -> None:
        """包真实 ASGI transport，自己只记上传尝试次数与失败范围。"""
        self.transport = httpx.ASGITransport(app=worker)
        self.fail_always = fail_always
        self.upload_attempts = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """PUT 上传那一跳抛连接错误：默认只失败第一次，模拟服务端已关闭的空闲连接。"""
        if request.method == "PUT" and "/uploads/" in request.url.path:
            self.upload_attempts += 1
            if self.fail_always or self.upload_attempts == 1:
                raise httpx.ConnectError("server closed the connection before responding")
        return await self.transport.handle_async_request(request)

    async def aclose(self) -> None:
        """只关闭传输，应用由生命周期栈关闭。"""
        await self.transport.aclose()


class _LostResponseTransport(httpx.AsyncBaseTransport):
    """让第一次上传真实抵达 worker 后丢掉响应，固定「已落地但响应丢失」这个窗口。"""

    def __init__(self, worker: FastAPI) -> None:
        """包真实 ASGI transport，只观察第一次 PUT。"""
        self.transport = httpx.ASGITransport(app=worker)
        self.upload_attempts = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """第一次 PUT 先让 worker 收下字节，再按响应丢失抛传输错误。"""
        if request.method == "PUT" and "/uploads/" in request.url.path:
            self.upload_attempts += 1
            if self.upload_attempts == 1:
                accepted = await self.transport.handle_async_request(request)
                assert accepted.status_code == 200, accepted.status_code
                raise httpx.ReadError("response lost after the worker accepted the bytes")
        return await self.transport.handle_async_request(request)

    async def aclose(self) -> None:
        """只关闭传输，应用由生命周期栈关闭。"""
        await self.transport.aclose()


class _ReadyPollTransport(httpx.AsyncBaseTransport):
    """只让「等待上传就绪」的那次轮询失败一次，其余请求原样交给真实 API。"""

    def __init__(self, worker: FastAPI) -> None:
        """包真实 ASGI transport，只记任务快照轮询的次数。"""
        self.transport = httpx.ASGITransport(app=worker)
        self.poll_attempts = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """第一次任务快照 GET 抛连接错误，模拟等待窗口里的连接抖动。"""
        if request.method == "GET" and _TASK_PATH.match(request.url.path):
            self.poll_attempts += 1
            if self.poll_attempts == 1:
                raise httpx.ConnectError("worker stopped responding while the upload was being accepted")
        return await self.transport.handle_async_request(request)

    async def aclose(self) -> None:
        """只关闭传输，应用由生命周期栈关闭。"""
        await self.transport.aclose()


@asynccontextmanager
async def _serving(worker: FastAPI, transport: _UploadTransport) -> AsyncIterator[tuple[httpx.AsyncClient, FastAPI]]:
    """在同一事件循环里启动真实解析 API 与单层 Router。"""
    router = create_app(
        RouterSettings(
            upstream_urls=("http://worker",),
            local_gpus="none",
            worker_refresh_interval_seconds=0,
            retention_seconds=3600,
        ),
        transport=transport,
    )
    async with AsyncExitStack() as stack:
        for app in (worker, router):
            await stack.enter_async_context(app.router.lifespan_context(app))
        client = await stack.enter_async_context(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=router), base_url="http://router")
        )
        yield client, router


async def _submit(client: httpx.AsyncClient) -> dict[str, Any]:
    """提交单文件清单，字节与哈希按真实契约声明。"""
    response = await client.post(
        "/v1/tasks",
        json={
            "tier": "flash",
            "files": [{"file_name": "input.html", "bytes": len(HTML), "sha256sum": hashlib.sha256(HTML).hexdigest()}],
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


async def _terminal(client: httpx.AsyncClient, task: dict[str, Any]) -> dict[str, Any]:
    """按公共链接等待终态，超时不允许测试永久挂起。"""
    async with asyncio.timeout(15):
        while True:
            response = await client.get(task_url(client, task))
            assert response.status_code == 200, response.text
            result = response.json()
            if result["status"] in {"completed", "partial", "failed", "canceled"}:
                return result
            await asyncio.sleep(0.01)


async def _check_download(client: httpx.AsyncClient, result: dict[str, Any]) -> None:
    """产物必须来自真实解析，重试不能发出被截断的字节。"""
    response = await client.get(result["files"][0].get("result_url"))
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert b"Transport blip" in archive.read("markdown.md")
        assert b"Same bytes must survive the retry." in archive.read("markdown.md")


def test_transient_upload_failure_does_not_fail_the_task(tmp_path: Path) -> None:
    """上传那一跳抖动一次时，任务要完成而不是被判 failed。"""

    async def scenario() -> None:
        """真实解析 API + 单层 Router，只让第一次内部上传抛连接错误。"""
        worker = api_server.create_app(upload_dir=str(tmp_path / "worker"), tiers=("flash",), retention_seconds=3600)
        transport = _UploadTransport(worker)
        async with _serving(worker, transport) as (client, _router):
            task = await _submit(client)
            response = await client.put(pending_files(task)[0]["upload"]["url"], content=HTML)
            assert response.status_code == 200, response.text
            result = await _terminal(client, task)
            assert result["status"] == "completed", result
            await _check_download(client, result)
            assert transport.upload_attempts >= 2, transport.upload_attempts

    asyncio.run(scenario())


def test_persistent_upload_failure_stays_bounded(tmp_path: Path) -> None:
    """每一跳都失败时重试必须有界，任务仍进入 failed，不能把客户端吊住。"""

    async def scenario() -> None:
        """transport 每次都抛连接错误，确认尝试次数正好是上限且终态是 failed。"""
        worker = api_server.create_app(upload_dir=str(tmp_path / "worker"), tiers=("flash",), retention_seconds=3600)
        transport = _UploadTransport(worker, fail_always=True)
        async with _serving(worker, transport) as (client, _router):
            task = await _submit(client)
            response = await client.put(pending_files(task)[0]["upload"]["url"], content=HTML)
            assert response.status_code == 200, response.text
            result = await _terminal(client, task)
            assert result["status"] == "failed", result
            assert transport.upload_attempts == 3, transport.upload_attempts

    asyncio.run(scenario())


def test_accepted_upload_is_not_resent_when_the_response_is_lost(tmp_path: Path) -> None:
    """worker 已收下字节而响应丢失时，只能查询确认，不能把同一份内容再写一遍。"""

    async def scenario() -> None:
        """第一次 PUT 真实抵达 worker 后丢掉响应，确认只发了一次。"""
        worker = api_server.create_app(upload_dir=str(tmp_path / "worker"), tiers=("flash",), retention_seconds=3600)
        transport = _LostResponseTransport(worker)
        async with _serving(worker, transport) as (client, _router):
            task = await _submit(client)
            response = await client.put(pending_files(task)[0]["upload"]["url"], content=HTML)
            assert response.status_code == 200, response.text
            result = await _terminal(client, task)
            assert result["status"] == "completed", result
            await _check_download(client, result)
            assert transport.upload_attempts == 1, transport.upload_attempts

    asyncio.run(scenario())


def test_transient_failure_while_waiting_for_ready_does_not_fail_the_task(tmp_path: Path) -> None:
    """等待上传就绪的轮询里抖一次时，任务同样要完成；等待窗口可以很长。"""

    async def scenario() -> None:
        """只让第一次任务快照轮询抛连接错误，确认提交继续而不是终止任务。"""
        worker = api_server.create_app(upload_dir=str(tmp_path / "worker"), tiers=("flash",), retention_seconds=3600)
        transport = _ReadyPollTransport(worker)
        async with _serving(worker, transport) as (client, _router):
            task = await _submit(client)
            response = await client.put(pending_files(task)[0]["upload"]["url"], content=HTML)
            assert response.status_code == 200, response.text
            result = await _terminal(client, task)
            assert result["status"] == "completed", result
            await _check_download(client, result)
            assert transport.poll_attempts >= 2, transport.poll_attempts

    asyncio.run(scenario())
