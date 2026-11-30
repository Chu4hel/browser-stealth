"""Приватный реестр session-bound ElementRef и vision-снимков."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from browser_stealth.locators.models import ElementRef, LocatorSpec, VisionMatchSource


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


class SessionTargetRegistry:
    """Изолированный реестр живых ссылок, принадлежащий одной BrowserSession."""

    def __init__(self, session_id: str) -> None:
        """Создаёт пустой реестр для указанной сессии."""
        self.session_id = session_id
        self._entries: dict[str, RegisteredTargetEntry] = {}
        self._vision_captures: dict[str, VisionMatchSource] = {}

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
        )
        self._entries[ref.ref_id] = entry
        return entry

    def get(self, ref_id: str) -> RegisteredTargetEntry | None:
        """Возвращает запись по ref_id или None.

        Args:
            ref_id: Идентификатор ссылки на элемент.

        Returns:
            Запись ``RegisteredTargetEntry`` или ``None``, если не найдена.
        """
        return self._entries.get(ref_id)

    def register_vision_capture(self, source: VisionMatchSource) -> str:
        """Регистрирует снимок viewport, сделанный resolver-ом, и возвращает capture_id.

        Args:
            source: Метаданные источника vision-снимка.

        Returns:
            Сгенерированный идентификатор снимка ``capture_id``.
        """
        capture_id = uuid4().hex
        bound = source.model_copy(update={"capture_id": capture_id})
        self._vision_captures[capture_id] = bound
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
            self._entries.pop(ref_id, None)
        stale_captures = [
            cid for cid, src in self._vision_captures.items() if src.document_key == target_key
        ]
        for cid in stale_captures:
            self._vision_captures.pop(cid, None)

    def clear(self) -> None:
        """Полностью очищает реестр при закрытии или detach сессии."""
        self._entries.clear()
        self._vision_captures.clear()


__all__ = ["RegisteredTargetEntry", "SessionTargetRegistry"]
