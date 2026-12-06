"""Генерация траектории WindMouse без браузера."""

from browser_stealth.humanize import WindMouseGenerator

generator = WindMouseGenerator(
    gravity=9.0,
    wind=3.0,
    max_step=12.0,
    target_area=8.0,
)
start = (100, 100)
end = (800, 500)

trajectory = generator.generate(start, end)
for x, y, delay in trajectory:
    assert 0 <= x <= 800
    assert 95 <= y <= 505
    assert delay >= 0

bounded = generator.generate(start, end, bounds=(100, 95, 800, 105))
assert all(100 <= x <= 800 and 95 <= y <= 105 for x, y, _ in bounded[:-1])
print(len(trajectory), len(bounded))
