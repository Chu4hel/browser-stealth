"""Оценка длительности человеко-подобного ввода текста."""

from browser_stealth import estimate_typing_duration

timeout = estimate_typing_duration("Купить авиабилеты онлайн") * 1.5
print(timeout)
