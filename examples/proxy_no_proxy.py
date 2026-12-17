"""Защита loopback-адресов от системного прокси."""

from browser_stealth import ensure_local_no_proxy

ensure_local_no_proxy()
# NO_PROXY и no_proxy теперь содержат 127.0.0.1, localhost и ::1.
