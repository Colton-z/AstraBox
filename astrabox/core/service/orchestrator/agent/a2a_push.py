"""A2A task webhooks with per-environment destinations and recoverable delivery."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from typing import TYPE_CHECKING, Any

from a2a.types import a2a_pb2 as a2a
from a2a.utils.errors import (
    InvalidParamsError, PushNotificationNotSupportedError, TaskNotFoundError,
)
from a2a.utils.task import decode_page_token, encode_page_token, validate_page_size
from google.protobuf.json_format import MessageToDict, ParseDict
from starlette.exceptions import HTTPException

from astrabox.common.logger.logger_factory import get_logger
from astrabox.common.utils.user_context import UserContext
from astrabox.config.settings import get_settings
from astrabox.core.service.environment_access import can_enter_environment
from astrabox.core.service.orchestrator.agent.a2a_delivery import destination, headers_for, post_update
from astrabox.persistence.repository.a2a_push_repository import A2APushRepository
from astrabox.providers.secret_store import EncryptedCollectionSecretStore
from astrabox.seams.secrets import secret_store_for_name

if TYPE_CHECKING:
    from astrabox.core.service.orchestrator.agent.agent_a2a_service import AgentA2AService

logger = get_logger(__name__)
_KEY = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._~-]{0,127}")
_CONCURRENCY = 8
_MAX_FAILURES = 8


def _store() -> EncryptedCollectionSecretStore:
    store = secret_store_for_name(None)
    if not isinstance(store, EncryptedCollectionSecretStore):
        raise PushNotificationNotSupportedError(message="The configured store cannot seal callbacks")
    return store


def _public(config: a2a.TaskPushNotificationConfig) -> a2a.TaskPushNotificationConfig:
    """A read capability never discloses webhook credentials or the verification token."""
    public = a2a.TaskPushNotificationConfig()
    public.CopyFrom(config)
    public.ClearField("token")
    if public.HasField("authentication"):
        public.authentication.ClearField("credentials")
    return public


class A2APushService:
    def __init__(self, tasks: AgentA2AService) -> None:
        self._tasks = tasks
        self._worker: asyncio.Task[None] | None = None
        self.repo = A2APushRepository(get_settings().environment_name)

    @property
    def enabled(self) -> bool:
        settings = get_settings()
        return bool(
            settings.a2a_push_urls and settings.background_execution_enabled
            and isinstance(secret_store_for_name(None), EncryptedCollectionSecretStore)
        )

    def _scope(self, task_id: str) -> str:
        return f"a2a-push/{self.repo.environment}/{task_id}"

    def validate(self, config: a2a.TaskPushNotificationConfig, *, inline: bool) -> None:
        if not self.enabled:
            raise PushNotificationNotSupportedError
        if config.tenant or (inline and config.task_id) or (not inline and not config.task_id):
            raise InvalidParamsError(message="Specify taskId only for a standalone notification configuration")
        if config.id and not _KEY.fullmatch(config.id):
            raise InvalidParamsError(message="Invalid notification configuration id")
        destination(config)
        headers_for(config)

    async def _check(self, user: UserContext, agent_id: str, task_id: str, *, write: bool = False) -> None:
        if not self.enabled:
            raise PushNotificationNotSupportedError
        await self._tasks._authorize(user, agent_id, write=write)
        row = await self._tasks._reference(user, agent_id, task_id)
        await self._tasks._session(user, agent_id, str(row.get("session_id") or ""))

    async def _open(self, row: dict[str, Any]) -> tuple[a2a.TaskPushNotificationConfig, frozenset[str]]:
        value = await _store().unseal(
            scope=self._scope(row["task_id"]), key=row["config_id"], sealed=row["sealed_config"],
        )
        data = json.loads(value)
        config = ParseDict(data["config"], a2a.TaskPushNotificationConfig())
        return config, frozenset(data["extensions"])

    async def create(
        self, user: UserContext, agent_id: str, config: a2a.TaskPushNotificationConfig, *,
        extensions: frozenset[str] = frozenset(), inline_task: str = "", message_id: str = "",
    ) -> a2a.TaskPushNotificationConfig:
        self.validate(config, inline=bool(inline_task))
        task_id = inline_task or config.task_id
        await self._check(user, agent_id, task_id, write=True)
        # The delivery worker intentionally cannot inherit an administrator role.
        await self._tasks._authorize(UserContext(user.user_id, org_id=user.org_id), agent_id)
        saved = a2a.TaskPushNotificationConfig()
        saved.CopyFrom(config)
        saved.task_id = task_id
        if not saved.id:
            saved.id = uuid.uuid5(uuid.NAMESPACE_URL, task_id + "/" + message_id).hex if inline_task else uuid.uuid4().hex
        sealed = await _store().seal(
            scope=self._scope(task_id), key=saved.id,
            value=json.dumps({"config": MessageToDict(saved), "extensions": sorted(extensions)}),
        )
        stored = await self.repo.create(task_id, saved.id, sealed)
        if stored is None:
            raise InvalidParamsError(message="Task unavailable or limit of 32 notification configurations reached")
        if stored != sealed:
            previous, active = await self._open({
                "task_id": task_id, "config_id": saved.id, "sealed_config": stored,
            })
            if saved != previous or active != extensions:
                raise InvalidParamsError(message="Notification configuration id is already in use")
        return _public(saved)

    async def get(
        self, user: UserContext, agent_id: str, params: a2a.GetTaskPushNotificationConfigRequest,
    ) -> a2a.TaskPushNotificationConfig:
        await self._check(user, agent_id, params.task_id)
        row = await self.repo.get(params.task_id, params.id) if _KEY.fullmatch(params.id) else None
        if row is None:
            raise TaskNotFoundError
        config, _ = await self._open(row)
        return _public(config)

    async def page(
        self, user: UserContext, agent_id: str, params: a2a.ListTaskPushNotificationConfigsRequest,
    ) -> a2a.ListTaskPushNotificationConfigsResponse:
        await self._check(user, agent_id, params.task_id)
        size = params.page_size or 50
        validate_page_size(size)
        after = ""
        if params.page_token:
            after = decode_page_token(params.page_token)
            if not _KEY.fullmatch(after) or encode_page_token(after) != params.page_token:
                raise InvalidParamsError(message="Invalid notification page token")
        rows = await self.repo.page(params.task_id, after, size + 1)
        result = a2a.ListTaskPushNotificationConfigsResponse()
        for row in rows[:size]:
            config, _ = await self._open(row)
            result.configs.append(_public(config))
        if len(rows) > size:
            result.next_page_token = encode_page_token(rows[size - 1]["config_id"])
        return result

    async def delete(
        self, user: UserContext, agent_id: str, params: a2a.DeleteTaskPushNotificationConfigRequest,
    ) -> None:
        await self._check(user, agent_id, params.task_id, write=True)
        if not _KEY.fullmatch(params.id):
            raise InvalidParamsError(message="Invalid notification configuration id")
        await self.repo.remove(params.task_id, params.id)

    def start(self) -> None:
        if self.enabled and (self._worker is None or self._worker.done()):
            self._worker = self._tasks._platform._spawn_background_task(
                self._loop(), name="a2a-task-notifications",
            )

    async def _loop(self) -> None:
        while True:
            try:
                if await self.scan() == _CONCURRENCY:
                    continue
            except Exception as exc:
                logger.warning("A2A notification scan failed kind=%s", type(exc).__name__)
            await asyncio.sleep(2)

    async def scan(self) -> int:
        if not self.enabled:
            return 0
        rows = await self.repo.claim(_CONCURRENCY)
        async with asyncio.TaskGroup() as group:
            for row in rows:
                group.create_task(self._deliver(row))
        return len(rows)

    async def _deliver(self, row: dict[str, Any]) -> None:
        from astrabox.core.service.orchestrator.agent.agent_a2a_service import _TERMINAL

        digest, failures, delay = row["last_digest"], 0, None
        try:
            async with asyncio.timeout(40):
                config, extensions = await self._open(row)
                user = UserContext(row["user_id"], org_id=row["org_id"])
                if not await can_enter_environment(user, operation="A2A notification"):
                    raise TaskNotFoundError
                task = await self._tasks.get(
                    user, row["agent_id"], a2a.GetTaskRequest(id=row["task_id"], history_length=0),
                    extensions=extensions,
                )
                # Send a current snapshot on registration and on change, never the input history.
                body = json.dumps(
                    MessageToDict(a2a.StreamResponse(task=task)), sort_keys=True, separators=(",", ":"),
                ).encode()
                current = hashlib.sha256(body).hexdigest()
                if current != digest:
                    if not await self.repo.held(row):
                        return
                    if not await post_update(config, body):
                        raise RuntimeError("Notification not acknowledged")
                    digest = current
                if task.status.state not in _TERMINAL:
                    delay = 2
        except (TaskNotFoundError, HTTPException, InvalidParamsError):
            # Stop on task deletion, access revocation or a disallowed destination.
            pass
        except Exception as exc:
            failures = row["failures"] + 1
            if failures < _MAX_FAILURES:
                delay = min(300, 2 ** failures)
            logger.warning("A2A notification attempt failed kind=%s count=%d", type(exc).__name__, failures)
        await self.repo.settle(row, digest=digest, failures=failures, delay=delay)
