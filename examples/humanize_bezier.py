"""Генерация гладкой траектории Безье без браузера."""

from browser_stealth.humanize import BezierCurveGenerator

bezier = BezierCurveGenerator()
points = bezier.generate((50, 50), (600, 400), steps=35, deviation=50.0)

print(len(points), points[0], points[-1])
