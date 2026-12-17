"""Статическая проверка опасных флагов Chromium без запуска браузера."""

from browser_stealth import (
    UnsupportedBrowserFlagError,
    find_unsupported_flags,
    raise_for_unsupported_flags,
)

flags = ["--no-first-run", "--enable-automation"]
violations = find_unsupported_flags(flags)
for violation in violations:
    print(violation.argument, violation.rule.reason)

try:
    raise_for_unsupported_flags(flags)
except UnsupportedBrowserFlagError as exc:
    print(exc.flags)
