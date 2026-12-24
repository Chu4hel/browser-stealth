"""Приватный реестр session-bound ElementRef и vision-снимков."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from browser_stealth.locators.models import ElementRef, LocatorSpec, VisionMatchSource

_DEFAULT_MAX_ENTRIES = 512
_DEFAULT_TTL_SECONDS = 300.0


async def _await_dispose(awaitable: Any) -> None:
    """Дожидается завершения асинхронного dispose, подавляя ошибки освобождения."""
    try:
        await awaitable
    except Exception:
        pass


@dataclass(frozen=True, slots=True)
class RegisteredTargetEntry:
    """Внутренняя запись о разрешённом элементе внутри владеющей BrowserSession."""

    ref: ElementRef
    spec: LocatorSpec | None
    resolved_by: str
    healed: bool
    strategy_id: str
    frame_path: tuple[str, ...]
    document_key: str
    generation: int
    handle: Any | None = None
    created_at: float = field(default_factory=time.monotonic)


class SessionTargetRegistry:
    """Изолированный реестр живых ссылок, принадлежащий одной BrowserSession."""

    def __init__(
        self,
        session_id: str,
        *,
        max_entries: int = _DEFAULT_MAX_ENTRIES,
        ttl_seconds: float | None = _DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Создаёт пустой реестр для указанной сессии.

        Args:
            session_id: Идентификатор сессии-владельца.
            max_entries: Максимальное число хранимых записей (``<= 0`` — без лимита).
            ttl_seconds: Время жизни записи в секундах (``None`` — без TTL).
            clock: Функция монотонного времени для расчёта TTL.
        """
        self.session_id = session_id
        self._entries: dict[str, RegisteredTargetEntry] = {}
        self._vision_captures: dict[str, VisionMatchSource] = {}
        self._vision_capture_times: dict[str, float] = {}
        self._max_entries = max_entries
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._pending_tasks: set[Any] = set()

    def _is_expired(self, entry: RegisteredTargetEntry) -> bool:
        if self._ttl_seconds is None:
            return False
        return (self._clock() - entry.created_at) > self._ttl_seconds

    def _dispose_handle(self, handle: Any) -> None:
        """Освобождает backend handle: async dispose ставится в очередь, sync — вызывается сразу."""
        if handle is None or isinstance(handle, dict):
            return
        dispose = getattr(handle, "dispose", None)
        if not callable(dispose):
            return
        try:
            result = dispose()
        except Exception:
            return
        if not inspect.isawaitable(result):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            try:
                asyncio.run(_await_dispose(result))
            except Exception:
                pass
            return
        task = loop.create_task(_await_dispose(result))
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    def _prune_locked(self) -> None:
        """Удаляет просроченные записи и освобождает их handles."""
        stale = [ref_id for ref_id, entry in self._entries.items() if self._is_expired(entry)]
        for ref_id in stale:
            entry = self._entries.pop(ref_id, None)
            if entry is not None:
                self._dispose_handle(entry.handle)
        if self._ttl_seconds is not None:
            now = self._clock()
            stale_captures = [
                cid
                for cid, created in self._vision_capture_times.items()
                if (now - created) > self._ttl_seconds
            ]
            for cid in stale_captures:
                self._vision_capture_times.pop(cid, None)
                self._vision_captures.pop(cid, None)

    def _enforce_limit_locked(self) -> None:
        if self._max_entries <= 0:
            return
        while len(self._entries) > self._max_entries:
            oldest_id = min(self._entries, key=lambda rid: self._entries[rid].created_at)
            entry = self._entries.pop(oldest_id, None)
            if entry is not None:
                self._dispose_handle(entry.handle)
        while len(self._vision_captures) > self._max_entries:
            oldest_cid = min(
                self._vision_captures,
                key=lambda cid: self._vision_capture_times.get(cid, 0.0),
            )
            self._vision_captures.pop(oldest_cid, None)
            self._vision_capture_times.pop(oldest_cid, None)

    def register(
        self,
        *,
        ref: ElementRef,
        spec: LocatorSpec | None,
        resolved_by: str,
        healed: bool,
        strategy_id: str,
        frame_path: tuple[str, ...],
        document_key: str,
        generation: int,
        handle: Any | None = None,
    ) -> RegisteredTargetEntry:
        """Сохраняет привязку ElementRef к настоящему spec/handle внутри сессии.

        Args:
            ref: Ссылка на элемент.
            spec: Спецификация локатора или ``None`` для vision-поиска.
            resolved_by: Идентификатор стратегии, разрешившей элемент.
            healed: Признак срабатывания самовосстановления.
            strategy_id: Внутренний идентификатор стратегии.
            frame_path: Путь фреймов до элемента.
            document_key: Ключ документа, в котором найден элемент.
            generation: Поколение сессии/документа.
            handle: Нативный handle элемента при наличии.

        Returns:
            Созданная запись ``RegisteredTargetEntry``.
        """
        self._prune_locked()
        entry = RegisteredTargetEntry(
            ref=ref,
            spec=spec,
            resolved_by=resolved_by,
            healed=healed,
            strategy_id=strategy_id,
            frame_path=frame_path,
            document_key=document_key,
            generation=generation,
            handle=handle,
            created_at=self._clock(),
        )
        self._entries[ref.ref_id] = entry
        self._enforce_limit_locked()
        return entry

    def get(self, ref_id: str) -> RegisteredTargetEntry | None:
        """Возвращает запись по ref_id или None.

        Args:
            ref_id: Идентификатор ссылки на элемент.

        Returns:
            Запись ``RegisteredTargetEntry`` или ``None``, если не найдена или просрочена.
        """
        entry = self._entries.get(ref_id)
        if entry is None:
            return None
        if self._is_expired(entry):
            self._entries.pop(ref_id, None)
            self._dispose_handle(entry.handle)
            return None
        return entry

    def register_vision_capture(self, source: VisionMatchSource) -> str:
        """Регистрирует снимок viewport, сделанный resolver-ом, и возвращает capture_id.

        Args:
            source: Метаданные источника vision-снимка.

        Returns:
            Сгенерированный идентификатор снимка ``capture_id``.
        """
        self._prune_locked()
        capture_id = uuid4().hex
        bound = source.model_copy(update={"capture_id": capture_id})
        self._vision_captures[capture_id] = bound
        self._vision_capture_times[capture_id] = self._clock()
        self._enforce_limit_locked()
        return capture_id

    def get_vision_capture(self, capture_id: str) -> VisionMatchSource | None:
        """Возвращает источник ранее зарегистрированного vision-снимка.

        Args:
            capture_id: Идентификатор ранее зарегистрированного снимка.

        Returns:
            Объект ``VisionMatchSource`` или ``None``, если снимок не найден.
        """
        return self._vision_captures.get(capture_id)

    def invalidate_target(self, target_key: str) -> None:
        """Удаляет все записи, относящиеся к указанному target_key.

        Args:
            target_key: Ключ цели (вкладки/документа), подлежащей инвалидации.
        """
        stale_ids = [
            ref_id for ref_id, entry in self._entries.items() if entry.ref.target_key == target_key
        ]
        for ref_id in stale_ids:
            entry = self._entries.pop(ref_id, None)
            if entry is not None:
                self._dispose_handle(entry.handle)
        stale_captures = [
            cid for cid, src in self._vision_captures.items() if src.document_key == target_key
        ]
        for cid in stale_captures:
            self._vision_captures.pop(cid, None)
            self._vision_capture_times.pop(cid, None)

    def clear(self) -> None:
        """Полностью очищает реестр при закрытии или detach сессии."""
        for entry in list(self._entries.values()):
            self._dispose_handle(entry.handle)
        self._entries.clear()
        self._vision_captures.clear()
        self._vision_capture_times.clear()


__all__ = ["RegisteredTargetEntry", "SessionTargetRegistry"]
