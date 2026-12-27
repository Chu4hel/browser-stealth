"""Менеджер процессов Chromium поверх nodriver для пула браузерных процессов."""

from __future__ import annotations

import asyncio
import inspect
import shutil
import weakref
from pathlib import Path
from typing import Any
from uuid import uuid4

from browser_stealth.antidetect import get_browser_launch_args
from browser_stealth.antidetect.flags import FlagPolicy, sanitize_browser_args
from browser_stealth.fs import atomic_write
from browser_stealth.launchers._browser_paths import resolve_profile_dir
from browser_stealth.launchers._cdp_startup import pick_pending_browser, registered_browsers
from browser_stealth.launchers._nodriver_process import (
    close_nodriver_browser,
    force_kill_process,
)
from browser_stealth.launchers._nodriver_tabs import close_tab
from browser_stealth.launchers._session_storage import (
    _clear_profile_session_entries,
    _copy_session_entries,
    _remove_restore_marker,
    _remove_temp_session_dir,
    _rollback_owner_state,
    _sanitize_profile_state,
    _session_entries,
)
from browser_stealth.logging import get_logger as setup_logger
from browser_stealth.profiles.hygiene import is_profile_locked

logger = setup_logger(__name__)

_PRESERVED_SESSIONS_BACKUP_DIR = ".browser_stealth_preserved_sessions"
_RESTORE_IN_PROGRESS_MARKER = f"{_PRESERVED_SESSIONS_BACKUP_DIR}.restore_in_progress"
_INVALID_SNAPSHOT_MARKER = ".invalid"
_SESSION_OWNER_MARKER = ".browser_stealth_session_owner"


def _snapshot_is_invalid(snapshot_dir: Path) -> bool:
    """Проверяет, помечен ли снимок сессии недействительным."""
    return (snapshot_dir / _INVALID_SNAPSHOT_MARKER).exists()


def _mark_snapshot_invalid(snapshot_dir: Path) -> bool:
    """Помечает снимок сессии недействительным; возвращает успех записи маркера."""
    try:
        atomic_write(snapshot_dir / _INVALID_SNAPSHOT_MARKER, content="1")
        return True
    except OSError as exc:
        logger.warning(
            "Не удалось пометить резервную копию сессии '%s' недействительной: %s",
            snapshot_dir,
            exc,
        )
        return False


def _restore_snapshot_validity(markers: list[Path]) -> None:
    """Снимает пометку недействительности, выставленную текущим запуском."""
    for marker in markers:
        try:
            marker.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(
                "Не удалось вернуть снимок сессии '%s' в валидное состояние: %s",
                marker.parent,
                exc,
            )


def _invalidate_snapshot_for_launch(snapshot_dir: Path) -> Path | None:
    """Помечает существующий снимок недействительным на время запуска без сохранения.

    Returns:
        Путь к созданному маркеру недействительности или None, если снимка нет
        или он уже был помечен недействительным.

    Raises:
        OSError: Если существующий снимок не удалось пометить недействительным.
    """
    if not snapshot_dir.exists() or _snapshot_is_invalid(snapshot_dir):
        return None
    marker = snapshot_dir / _INVALID_SNAPSHOT_MARKER
    try:
        atomic_write(marker, content="1")
    except OSError as exc:
        logger.warning(
            "Не удалось пометить резервную копию сессии '%s' недействительной: %s",
            snapshot_dir,
            exc,
        )
        raise
    return marker


def _invalidate_preserved_sessions_for_launch(profile_path: Path) -> list[Path]:
    """Помечает существующие снимки недействительными до запуска без сохранения."""
    added: list[Path] = []
    try:
        for snapshot_name in (
            _PRESERVED_SESSIONS_BACKUP_DIR,
            f"{_PRESERVED_SESSIONS_BACKUP_DIR}.old",
        ):
            marker = _invalidate_snapshot_for_launch(profile_path / snapshot_name)
            if marker is not None:
                added.append(marker)
    except OSError:
        _restore_snapshot_validity(added)
        raise
    return added


def _remove_snapshot(snapshot_dir: Path) -> None:
    """Удаляет снимок сессии, предварительно помечая его недействительным.

    Raises:
        OSError: Если снимок не удалось ни удалить, ни пометить недействительным.
    """
    if not snapshot_dir.exists():
        return
    _mark_snapshot_invalid(snapshot_dir)
    try:
        shutil.rmtree(snapshot_dir)
    except OSError as exc:
        if not _snapshot_is_invalid(snapshot_dir):
            if not _mark_snapshot_invalid(snapshot_dir):
                raise OSError(
                    f"Не удалось удалить или пометить недействительным снимок сессии {snapshot_dir}"
                ) from exc
            return
        logger.warning("Не удалось удалить снимок сессии '%s': %s", snapshot_dir, exc)


def _recover_previous_backup(profile_path: Path) -> None:
    """Возвращает прежнюю резервную копию после прерывания между переименованиями.

    Raises:
        OSError: Если переименовать `.old` в основную резервную копию не удалось.
    """
    backup_dir = profile_path / _PRESERVED_SESSIONS_BACKUP_DIR
    old_dir = profile_path / f"{_PRESERVED_SESSIONS_BACKUP_DIR}.old"
    if old_dir.exists() and not backup_dir.exists():
        if _snapshot_is_invalid(old_dir):
            return
        try:
            old_dir.replace(backup_dir)
        except OSError as exc:
            logger.warning(
                "Не удалось восстановить прежнюю резервную копию сессии профиля '%s': %s",
                profile_path,
                exc,
            )
            raise


def _backup_preserved_sessions(profile_path: Path) -> None:
    """Атомарно сохраняет резервную копию сессии, не теряя прежнюю при ошибке."""
    if (profile_path / _RESTORE_IN_PROGRESS_MARKER).exists():
        logger.warning(
            "Восстановление сессии профиля '%s' не завершено; резервная копия не заменяется",
            profile_path,
        )
        return
    try:
        _recover_previous_backup(profile_path)
    except OSError:
        return
    backup_dir = profile_path / _PRESERVED_SESSIONS_BACKUP_DIR
    temp_dir = profile_path / f"{_PRESERVED_SESSIONS_BACKUP_DIR}.tmp"
    old_dir = profile_path / f"{_PRESERVED_SESSIONS_BACKUP_DIR}.old"
    try:
        entries = _session_entries(profile_path)
    except OSError as exc:
        logger.warning("Не удалось прочитать файлы сессии профиля '%s': %s", profile_path, exc)
        return
    if not entries:
        logger.warning("Не найдено файлов сессии для резервной копии профиля '%s'", profile_path)
        return
    if not _remove_temp_session_dir(profile_path, temp_dir):
        logger.warning(
            "Временный каталог снимка сессии '%s' не очищен; резервная копия не создаётся",
            profile_path,
        )
        return
    try:
        _copy_session_entries(profile_path, temp_dir, entries)
    except OSError as exc:
        logger.warning(
            "Не удалось создать резервную копию сессии профиля '%s': %s", profile_path, exc
        )
        _remove_temp_session_dir(profile_path, temp_dir)
        return
    try:
        if old_dir.exists():
            _remove_snapshot(old_dir)
        moved_old = False
        if backup_dir.exists():
            backup_dir.replace(old_dir)
            moved_old = True
        try:
            temp_dir.replace(backup_dir)
        except OSError:
            if moved_old and old_dir.exists() and not backup_dir.exists():
                try:
                    old_dir.replace(backup_dir)
                except OSError as restore_exc:
                    logger.warning(
                        "Не удалось вернуть прежнюю резервную копию сессии профиля '%s': %s",
                        profile_path,
                        restore_exc,
                    )
            raise
        if moved_old:
            try:
                _remove_snapshot(old_dir)
            except OSError as exc:
                logger.warning(
                    "Не удалось удалить прежнюю резервную копию сессии профиля '%s': %s",
                    profile_path,
                    exc,
                )
    except OSError as exc:
        logger.warning(
            "Не удалось заменить резервную копию сессии профиля '%s': %s", profile_path, exc
        )
        _remove_temp_session_dir(profile_path, temp_dir)


def _restore_preserved_sessions_if_needed(profile_path: Path) -> None:
    """Восстанавливает сессию из резервной копии, если рабочих файлов нет.

    Raises:
        OSError: Если скопировать сессию не удалось; частично восстановленные файлы
            удаляются, ошибка передаётся вызывающему коду.
    """
    _recover_previous_backup(profile_path)
    backup_dir = profile_path / _PRESERVED_SESSIONS_BACKUP_DIR
    restore_marker = profile_path / _RESTORE_IN_PROGRESS_MARKER
    if restore_marker.exists():
        _clear_profile_session_entries(profile_path)
    if _snapshot_is_invalid(backup_dir):
        logger.warning(
            "Резервная копия сессии профиля '%s' помечена недействительной; восстановление пропущено",
            profile_path,
        )
        _remove_restore_marker(profile_path, restore_marker)
        return
    if not backup_dir.is_dir():
        _remove_restore_marker(profile_path, restore_marker)
        return
    if _session_entries(profile_path):
        return
    entries = _session_entries(backup_dir)
    if not entries:
        _remove_restore_marker(profile_path, restore_marker)
        return
    temp_dir = profile_path / f"{_PRESERVED_SESSIONS_BACKUP_DIR}.restore"
    if not _remove_temp_session_dir(profile_path, temp_dir):
        logger.warning("Временный каталог восстановления сессии '%s' не очищен", profile_path)
        raise OSError(f"Не удалось очистить временный каталог восстановления сессии {temp_dir}")
    try:
        _copy_session_entries(backup_dir, temp_dir, entries)
        atomic_write(restore_marker, content="1")
        _copy_session_entries(temp_dir, profile_path, entries)
    except OSError as exc:
        try:
            _clear_profile_session_entries(profile_path)
        except OSError:
            pass
        logger.warning(
            "Не удалось восстановить сессию профиля '%s' из резервной копии: %s",
            profile_path,
            exc,
        )
        raise
    else:
        _remove_restore_marker(profile_path, restore_marker)
    finally:
        _remove_temp_session_dir(profile_path, temp_dir)


def _remove_preserved_sessions_backup(profile_path: Path) -> None:
    """Удаляет или инвалидирует все снимки и временные копии сессии профиля.

    Raises:
        OSError: Если снимок или признак восстановления не удалось удалить или
            пометить недействительным.
    """
    for suffix in ("", ".old", ".tmp", ".restore"):
        _remove_snapshot(profile_path / f"{_PRESERVED_SESSIONS_BACKUP_DIR}{suffix}")
    _remove_restore_marker(profile_path, profile_path / _RESTORE_IN_PROGRESS_MARKER)


class ChromiumProcessManager:
    """Управляет жизненным циклом процесса Chromium через nodriver, сетевым окружением и сессиями."""

    def __init__(self) -> None:
        """Инициализирует менеджер процессов."""
        self._preserved_profiles: set[Path] = set()
        self._preserved_browsers: set[int] = set()
        self._launch_tokens: dict[Path, str] = {}
        self._browser_launch_tokens: dict[int, str] = {}
        self._known_browsers: dict[int, weakref.ReferenceType[Any]] = {}
        self._known_browsers_strong: dict[int, Any] = {}

    def _remember_known_browser(self, browser: Any) -> None:
        """Запоминает браузер без сильного удержания до его сборки."""
        key = id(browser)

        def _forget(ref: weakref.ReferenceType[Any]) -> None:
            if self._known_browsers.get(key) is ref:
                self._known_browsers.pop(key, None)

        try:
            self._known_browsers[key] = weakref.ref(browser, _forget)
        except TypeError:
            self._known_browsers_strong[key] = browser

    def _is_known_browser(self, browser: Any) -> bool:
        """Проверяет, что объект браузера уже регистрировался менеджером."""
        if browser is None:
            return False
        key = id(browser)
        ref = self._known_browsers.get(key)
        if ref is not None:
            return ref() is browser
        return self._known_browsers_strong.get(key) is browser

    def _owns_profile(self, profile_path: Path, *, token: str | None = None) -> bool:
        """Проверяет, что профиль всё ещё принадлежит этому запуску менеджера."""
        expected = token if token is not None else self._launch_tokens.get(profile_path)
        if expected is None:
            return True
        marker = profile_path / _SESSION_OWNER_MARKER
        try:
            return marker.read_text(encoding="utf-8").strip() == expected
        except OSError:
            return False

    async def launch(
        self,
        profile_path: Path | str,
        headless: bool = False,
        proxy_server: str | None = None,
        profile_name: str | None = None,
        tunnel_cls: type | None = None,
        extra_args: list[str] | None = None,
        browser_executable_path: Path | str | None = None,
        sandbox: bool = True,
        flag_policy: FlagPolicy | str = FlagPolicy.SANITIZE,
        preserve_session_tabs: bool = False,
    ) -> tuple[Any, Any | None]:
        """Запускает процесс Chromium через nodriver с изоляцией профиля и поддержкой прокси.

        Args:
            profile_path: Путь к директории пользовательских данных Chromium (user-data-dir).
            headless: Флаг запуска браузера в фоновом (headless) режиме.
            proxy_server: Строка подключения к прокси (URL или host:port[:user:pass]).
            profile_name: Человекочитаемое имя профиля для информационного логирования.
            tunnel_cls: Опциональный класс создания прокси-туннеля (по умолчанию AsyncProxyTunnel).
            extra_args: Дополнительные флаги командной строки браузера.
            browser_executable_path: Пользовательский путь к бинарнику Chromium.
            sandbox: Использовать ли песочницу Chrome (по умолчанию True).
            flag_policy: Политика обработки неподдерживаемых флагов Chromium.
                По умолчанию опасные флаги удаляются с предупреждением в лог.
            preserve_session_tabs: Не удалять сохранённые вкладки прошлой сессии и не
                закрывать дополнительные вкладки при запуске (для ручного режима).

        Returns:
            Кортеж из (nodriver.Browser, AsyncProxyTunnel | None).
        """
        from browser_stealth.launchers import nodriver as _nd

        _nd.ensure_local_no_proxy()
        p_path = resolve_profile_dir(profile_path).resolve()
        user_data_str = str(p_path)
        if browser_executable_path is None:
            browser_executable_path = _nd.discover_browser_executable()

        recommended_args = get_browser_launch_args()
        excluded_args = {"--disable-blink-features=AutomationControlled", "--no-sandbox"}
        if preserve_session_tabs:
            excluded_args.add("--restore-last-session=false")
        browser_args: list[str] = [arg for arg in recommended_args if arg not in excluded_args]

        startup_flags = [
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if not preserve_session_tabs:
            startup_flags.append("--restore-last-session=false")
        for flag in startup_flags:
            if flag not in browser_args:
                browser_args.append(flag)

        if not headless and "--start-maximized" not in browser_args:
            browser_args.append("--start-maximized")

        if extra_args:
            for e_arg in extra_args:
                if e_arg not in browser_args:
                    browser_args.append(e_arg)

        browser_args = sanitize_browser_args(browser_args, policy=flag_policy)

        proxy_tunnel = None
        if proxy_server:
            from browser_stealth.proxy.tunnel import setup_browser_proxy

            proxy_tunnel = await setup_browser_proxy(
                proxy=proxy_server,
                browser_args=browser_args,
                purpose=profile_name or p_path.name,
                fail_on_dead=False,
                tunnel_cls=tunnel_cls,
            )

        if is_profile_locked(p_path):
            if proxy_tunnel is not None:
                try:
                    await proxy_tunnel.stop()
                except Exception:
                    pass
            raise RuntimeError(
                f"Каталог профиля '{p_path}' заблокирован существующим процессом Chromium; "
                "повторный запуск запрещён"
            )
        marker_path = p_path / _SESSION_OWNER_MARKER
        previous_marker: str | None = None
        try:
            if marker_path.exists():
                previous_marker = marker_path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.debug("Не удалось прочитать прежний маркер владельца профиля: %s", exc)
        previous_launch_token = self._launch_tokens.get(p_path)
        owner_token = uuid4().hex
        profile_sanitized = False
        invalidated_snapshot_markers: list[Path] = []
        uc = _nd._get_nodriver_module()
        known_browsers = registered_browsers(uc)
        browser: Any | None = None
        try:
            atomic_write(marker_path, content=owner_token)
            self._launch_tokens[p_path] = owner_token

            if preserve_session_tabs:
                _restore_preserved_sessions_if_needed(p_path)
            else:
                invalidated_snapshot_markers = _invalidate_preserved_sessions_for_launch(p_path)
            _sanitize_profile_state(p_path, preserve_session_tabs=preserve_session_tabs)
            profile_sanitized = True

            logger.info(
                "Запуск Chromium через nodriver (профиль: %s, headless=%s)...",
                profile_name or p_path.name,
                headless,
            )
            start_kwargs: dict[str, Any] = {
                "user_data_dir": user_data_str,
                "headless": headless,
                "browser_args": browser_args,
                "sandbox": sandbox,
            }
            if browser_executable_path is not None:
                start_kwargs["browser_executable_path"] = str(browser_executable_path)

            browser = await uc.start(**start_kwargs)
            self._browser_launch_tokens[id(browser)] = owner_token
            self._remember_known_browser(browser)

            for _ in range(15):
                try:
                    if hasattr(browser, "update_targets") and callable(browser.update_targets):
                        await browser.update_targets()
                    tabs = getattr(browser, "tabs", None)
                    if isinstance(tabs, list) and len(tabs) > 0:
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.1)

            if not preserve_session_tabs:
                current_tabs = [t for t in getattr(browser, "tabs", []) if hasattr(t, "close")]
                if len(current_tabs) > 1:
                    logger.info(
                        "Обнаружено %d открытых вкладок при запуске. Очистка старых сессионных вкладок...",
                        len(current_tabs),
                    )
                    for extra_tab in current_tabs[1:]:
                        await close_tab(extra_tab, timeout=3.0)

            still_owner = self._owns_profile(p_path, token=owner_token)
            if preserve_session_tabs:
                if still_owner:
                    self._preserved_profiles.add(p_path)
                self._preserved_browsers.add(id(browser))
            else:
                if still_owner:
                    self._preserved_profiles.discard(p_path)
                    try:
                        _remove_preserved_sessions_backup(p_path)
                    except OSError as exc:
                        logger.warning(
                            "Не удалось удалить резервную копию сессии профиля '%s': %s",
                            p_path,
                            exc,
                        )
                self._preserved_browsers.discard(id(browser))
            return browser, proxy_tunnel
        except BaseException:
            try:
                try:
                    pending = browser
                    if pending is None:
                        pending = pick_pending_browser(uc, known_browsers)
                    if pending is not None:
                        try:
                            await close_nodriver_browser(
                                pending,
                                timeout=5.0,
                                force_kill_fn=force_kill_process,
                            )
                        except Exception as exc:
                            logger.debug("Ошибка очистки незавершённого запуска Chromium: %s", exc)
                finally:
                    if browser is not None:
                        browser_id = id(browser)
                        self._known_browsers.pop(browser_id, None)
                        self._known_browsers_strong.pop(browser_id, None)
                        self._preserved_browsers.discard(browser_id)
                        self._browser_launch_tokens.pop(browser_id, None)
                    owns_profile = self._owns_profile(p_path, token=owner_token)
                    if owns_profile:
                        _restore_snapshot_validity(invalidated_snapshot_markers)
                        if profile_sanitized:
                            if is_profile_locked(p_path):
                                logger.info(
                                    "Профиль '%s' занят другим процессом; пропуск пост-санитизации",
                                    p_path,
                                )
                            else:
                                _sanitize_profile_state(
                                    p_path,
                                    preserve_session_tabs=preserve_session_tabs,
                                )
                                if preserve_session_tabs:
                                    _backup_preserved_sessions(p_path)
                    _rollback_owner_state(
                        self._launch_tokens,
                        p_path,
                        marker_path,
                        owner_token,
                        previous_marker,
                        previous_launch_token,
                    )
            finally:
                if proxy_tunnel is not None:
                    try:
                        await proxy_tunnel.stop()
                    except Exception:
                        pass
            raise

    async def stop(
        self,
        browser: Any | None,
        proxy_tunnel: Any | None = None,
        profile_path: Path | str | None = None,
        *,
        preserve_session_tabs: bool = False,
    ) -> None:
        """Корректно завершает работу процесса Chromium и сопутствующего прокси-туннеля.

        Args:
            browser: Активный экземпляр nodriver Browser.
            proxy_tunnel: Активный туннель прокси (если использовался).
            profile_path: Директория профиля для пост-санитизации состояния краша.
            preserve_session_tabs: Не удалять сохранённые вкладки сессии при остановке.
        """
        p_path = (
            resolve_profile_dir(profile_path, create=False).resolve()
            if profile_path is not None
            else None
        )
        preserve_sessions = (
            preserve_session_tabs
            or (p_path is not None and p_path in self._preserved_profiles)
            or (browser is not None and id(browser) in self._preserved_browsers)
        )
        browser_token = (
            self._browser_launch_tokens.get(id(browser)) if browser is not None else None
        )
        known_browser = self._is_known_browser(browser)
        if browser is not None:
            logger.info("Закрытие сеанса Chromium...")
            try:
                if hasattr(browser, "aclose") and callable(browser.aclose):
                    try:
                        await asyncio.wait_for(browser.aclose(), timeout=2.0)
                    except Exception:
                        pass

                stop_fn = getattr(browser, "stop", None)
                if callable(stop_fn):
                    stop_fn()

                proc = getattr(browser, "_process", None)
                if proc is not None:
                    wait_fn = getattr(proc, "wait", None)
                    if callable(wait_fn):
                        try:
                            wait_result = wait_fn()
                            if inspect.isawaitable(wait_result):
                                await asyncio.wait_for(wait_result, timeout=2.0)
                        except Exception:
                            pass
                    for pipe in (
                        getattr(proc, "stdin", None),
                        getattr(proc, "stdout", None),
                        getattr(proc, "stderr", None),
                    ):
                        if pipe is not None and hasattr(pipe, "close"):
                            try:
                                pipe.close()
                            except Exception:
                                pass
                    transport = getattr(proc, "_transport", None)
                    if transport is not None and hasattr(transport, "close"):
                        try:
                            transport.close()
                        except Exception:
                            pass

                await close_nodriver_browser(
                    browser,
                    timeout=2.0,
                    force_kill_fn=force_kill_process,
                )
            except Exception as exc:
                logger.debug("Ошибка при закрытии браузера: %s", exc)
                proc = getattr(browser, "_process", None)
                pid = getattr(proc, "pid", None)
                if isinstance(pid, int) and not isinstance(pid, bool):
                    await force_kill_process(proc, pid)
            finally:
                owns_profile = False
                if p_path is not None:
                    if browser_token is not None:
                        owns_profile = self._owns_profile(p_path, token=browser_token)
                    elif not known_browser:
                        owns_profile = self._owns_profile(p_path)
                save_deferred = False
                if owns_profile and p_path is not None:
                    if is_profile_locked(p_path):
                        logger.info(
                            "Профиль '%s' занят другим процессом; пропуск пост-санитизации",
                            p_path,
                        )
                        save_deferred = preserve_sessions
                    else:
                        _sanitize_profile_state(
                            p_path,
                            preserve_session_tabs=preserve_sessions,
                        )
                        if preserve_sessions:
                            _backup_preserved_sessions(p_path)
                elif p_path is not None:
                    logger.info(
                        "Профиль '%s' уже передан другому запуску; пропуск пост-санитизации",
                        p_path,
                    )
                if browser is not None and not save_deferred:
                    self._preserved_browsers.discard(id(browser))
                    self._browser_launch_tokens.pop(id(browser), None)
                    if (
                        p_path is not None
                        and browser_token is not None
                        and self._launch_tokens.get(p_path) == browser_token
                    ):
                        self._launch_tokens.pop(p_path, None)
                await asyncio.sleep(0.1)

        if proxy_tunnel is not None:
            logger.info("Остановка туннеля аутентификации прокси...")
            try:
                await proxy_tunnel.stop()
            except Exception as exc:
                logger.debug("Ошибка остановки прокси-туннеля: %s", exc)


__all__ = ["ChromiumProcessManager"]
