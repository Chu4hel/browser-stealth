"""Детерминированный процедурный синтез цифровой личности."""

from browser_stealth.fingerprint import FingerprintSynthesizer

synthesizer = FingerprintSynthesizer(mode="procedural")
profile = synthesizer.synthesize(seed="my_stable_seed_123")

print(profile.os)
print(profile.webgl.vendor)
print(profile.webgl.renderer)
print(profile.screen.width)
print(profile.screen.height)
print(profile.screen.avail_height)
