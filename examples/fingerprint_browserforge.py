"""Генерация отпечатка через опционального BrowserForge провайдера."""

from browser_stealth.fingerprint.external import BrowserForgeProvider

provider = BrowserForgeProvider(browser="chrome", os="windows")
profile = provider.generate(seed="stable_seed_123")

print(profile.user_agent)
print(profile.webgl.vendor)
