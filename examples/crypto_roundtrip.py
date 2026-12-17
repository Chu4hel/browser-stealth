"""Шифрование, инспекция и строгая расшифровка строки."""

from browser_stealth import decrypt_portable, encrypt_portable, inspect_portable_envelope

seed = "profile-a"
token = encrypt_portable('{"cookies": []}', seed=seed)
info = inspect_portable_envelope(token)
assert info is not None
print(info.version, info.kdf, info.cipher, info.supported)

data = decrypt_portable(token, seed=seed)
plain = decrypt_portable(token, seed=seed, raise_on_error=True)
assert data == plain == '{"cookies": []}'
