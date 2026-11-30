"""Контракт vision-провайдера и валидация результатов распознавания."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from browser_stealth.locators.models import VisionMatch, VisionMatchSource, VisualQuery

DEFAULT_VISION_CONFIDENCE_THRESHOLD: float = 0.5


@runtime_checkable
class VisionProvider(Protocol):
    """Асинхронный протокол внешнего vision-провайдера."""

    async def locate(self, image: bytes, query: VisualQuery) -> list[VisionMatch]:
        """Возвращает список совпадений по переданному изображению и запросу.

        Args:
            image: Байты снимка экрана (например, PNG).
            query: Визуальный запрос для поиска на изображении.

        Returns:
            Список найденных совпадений ``VisionMatch``.
        """
        ...


def bind_vision_match(match: VisionMatch, source: VisionMatchSource) -> VisionMatch:
    """Привязывает минимальный VisionMatch к источнику снимка, если он не привязан.

    Args:
        match: Совпадение, возвращённое vision-провайдером.
        source: Метаданные источника снимка экрана.

    Returns:
        Исходный ``VisionMatch`` или его копия с заполненным ``source``.
    """
    if match.source is not None:
        return match
    return match.model_copy(update={"source": source})


def validate_vision_source(
    match: VisionMatch,
    *,
    expected_frame_path: tuple[str, ...],
    expected_document_key: str | None,
    expected_generation: int | None,
) -> bool:
    """Проверяет, что VisionMatch привязан к текущим frame, документу и generation.

    Args:
        match: Проверяемое визуальное совпадение.
        expected_frame_path: Ожидаемый путь фреймов.
        expected_document_key: Ожидаемый ключ документа или ``None``.
        expected_generation: Ожидаемое поколение документа или ``None``.

    Returns:
        ``True``, если источник валиден и соответствует ожиданиям.
    """
    src = match.source
    if src is None:
        return False
    if src.frame_path != expected_frame_path:
        return False
    if expected_document_key is not None and src.document_key != expected_document_key:
        return False
    if expected_generation is not None and src.generation != expected_generation:
        return False
    return True


__all__ = [
    "DEFAULT_VISION_CONFIDENCE_THRESHOLD",
    "VisionProvider",
    "bind_vision_match",
    "validate_vision_source",
]
