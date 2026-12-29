# browser-stealth 🥷

> Библиотека браузерного антидетекта нового поколения, биомеханической эмуляции поведения человека (**WindMouse**), управления сессиями и профилями для **nodriver**, **Playwright**, **Selenium**, **Camoufox**, **WebDriver BiDi** и **fingerprint-chromium**.

---

## Ключевые возможности

* **Управляемые браузерные сессии (`session`)**:
  * Единый фасад `BrowserSession` для **nodriver**, **Playwright**, **Selenium**, **Camoufox** и **WebDriver BiDi**.
  * Режимы `launch`, `attach` и `auto` (поиск активного CDP-эндпоинта профиля без лишнего перезапуска).
  * Перехватчики навигации (`add_route_guard`), кэшируемый `status()`, проверка связи `refresh()` и детерминированный cleanup с диагностикой (`cleanup_complete`, `cleanup_issues`).
* **Кросс-движковый антидетект и нативные сборки (`antidetect`, `launchers`, `bidi`)**:
  * Скрытие признаков автоматизации (`navigator.webdriver`, флаги automation CDP), чистые трассировки стека V8 и защита Web Workers.
  * Согласованный спуфинг WebGL, Canvas (субпиксельный детерминированный шум), AudioContext, WebRTC, `userAgentMetadata` / заголовков `Sec-Ch-Ua*`, Touch API, гироскопа, буфера обмена и мобильных профилей.
  * План применения (`AntidetectPlan`, `build_antidetect_plan`) и политика фильтрации неподдерживаемых флагов Chromium (`FlagPolicy`, `sanitize_browser_args`).
  * Встроенная поддержка **Camoufox** (`launch_camoufox`) и **fingerprint-chromium** (автопоиск, автоустановщик `install_fingerprint_chromium` и генерация флагов `build_fingerprint_chromium_args`).
  * Поддержка **WebDriver BiDi**: внедрение preload-скриптов (`script.addPreloadScript`) поверх WebSocket.
* **Биомеханика поведения человека (`humanize`)**:
  * Алгоритмы движения курсора **WindMouse** и кривых Безье (`async_move_mouse`), визуализация и трекинг `VirtualCursor`.
  * Адаптивный ввод текста (`async_type_text`) с естественными паузами, опечатками, ошибками раскладки и быстрой вставкой при превышении `paste_threshold`.
  * Высокоуровневые целевые действия (`human_click`, `human_type`, `human_hover`, `human_drag`, `human_scroll_to`) с `hit_test`-предохранителями и фильтрацией по видимости.
  * Мобильные сенсорные жесты (`async_touch_tap`, `async_touch_swipe`).
  * Органический прогрев профилей (`ProfileWarmer`, `SyncProfileWarmer`), автообработка нативных JS-диалогов (`enable_auto_dialog_handler`), обход модальных окон согласия (`dismiss_overlays`, `OverlayPolicy`), ожидание готовности страницы (`wait_for_page_ready`) и интеграция с Cloudflare Turnstile (`detect_cf_turnstile`, `solve_cf_turnstile`).
* **Синтез цифровой личности (`fingerprint`)**:
  * Детерминированная генерация аппаратных профилей по `session_seed` (`FingerprintSynthesizer`).
  * Централизованная база актуальных версий Chrome (до Chrome 159) и полуавтоматическое обновление.
  * Опциональная интеграция с байесовской ML-моделью `browserforge` (1.x и 2.x).
* **Профили и портативное шифрование (`profiles`, `crypto`)**:
  * `ProfileManager`, `ProfileRegistry` с lease-блокировками (`ProfileLease`), стратегии ротации и автоматическая санитизация crash-состояний профилей.
  * Портативный экспорт/импорт профилей в ZIP-архивах с честным манифестом (`PortabilityManifest`, `ImportPolicy`).
  * Независимое версионированное шифрование `BSENC1` (`AES-256-GCM` + `scrypt` / `pbkdf2` / `argon2id`) в модуле `browser_stealth.crypto`.
* **Сетевая инфраструктура и GeoIP (`proxy`)**:
  * Парсинг колоночных и URL-прокси, `ProxyPool` со скорингом задержки, ротацией и health-check, `SmartProxyResolver` с дисковым кэшем.
  * Динамическое расширение Chrome для прокси-аутентификации и локальный TCP/SOCKS5-туннель (`AsyncProxyTunnel`).
  * Онлайн GeoIP-выравнивание прокси (`resolve_proxy_geo_online`, `align_proxy_with_antidetect`) с параллельным опросом нескольких провайдеров и кэшированием.
* **Инспекция, локаторы, капчи и формы (`inspect`, `locators`, `captcha`, `forms`)**:
  * Семантические снимки страницы для ИИ-агентов, MHTML-снапшоты (`capture_page_snapshot_mhtml`), дерево фреймов, каскадный поиск (`async_find_cascade`), аудит селекторов и сбор контекста ошибок (`collect_page_failure_context`).
  * `ElementResolver` со стратегиями поиска и vision-локаторами (`VisionProvider`, `VisualQuery`).
  * Детекторы капчи (`detect_hh_captcha`, `detect_image_captcha`, `wait_for_manual_captcha_resolution`) и работа с формами (`extract_form_questions`, `fill_form`).
* **Действие с наблюдением результата (`expect`)**:
  * `change()` снимает отпечаток страницы, выполняет действие и быстро следит за DOM (`MutationObserver` плюс кадры), возвращая `{changed, what, transient, duration_ms}` для агентского цикла.
  * Отклики длиной 250–300 мс (класс `verify-button-wrong` и подобные) не теряются: откат фиксируется как `transient=True` с реальной длительностью, навигация — как `navigation`.
* **Конкурентность, безопасность логов и тестирование (`concurrency`, `redaction`, `testing`)**:
  * `WorkerPool`, `TabPool`, `RateLimiter`, `IdleReaper`, персистентные и Redis-очереди задач.
  * Secret-safe редактирование URL, сообщений и структур (`RedactionPolicy`, `redact`, `safe_url`, `safe_message`).
  * Локальный mock-сервер, `DomRecorder`, snapshot-рекордер и pytest-фикстуры для автономного тестирования без реального браузера.

---

## Что нового в 0.6.0

* Автоустановщик и автопоиск сборки **fingerprint-chromium** (`install_fingerprint_chromium`, `discover_fingerprint_chromium_executable`, `build_fingerprint_chromium_args`).
* Кэшируемый онлайн-GeoIP-резолвер прокси `resolve_proxy_geo_online` (опрос нескольких провайдеров, выбор большинством голосов) и офлайн-фолбэк `infer_proxy_geo`.
* Переопределение User-Agent через CDP передаёт `userAgentMetadata`, поэтому заголовки `Sec-Ch-Ua*` согласованы с `navigator.userAgentData`.
* Автообработка нативных JS-диалогов — `enable_auto_dialog_handler` (Playwright и nodriver).
* Версии Chrome централизованы и актуализированы до 159; обновляются скриптом `scripts/update_chrome_versions.py`.

## Установка

Требуется **Python 3.11+**. Базовое ядро (`pydantic`, `chutils>=4.0.0,<4.2.0`) устанавливается без тяжёлых браузерных зависимостей. Ограничение `chutils<4.2.0` связано с тем, что в 4.2.0 fallback `TLSAsyncClient`/`TLSSession` не передаёт `default_headers` (User-Agent, Cookie) на абсолютные URL.

```bash
uv add browser-stealth
# или
pip install browser-stealth
```

Установка с поддержкой нужных движков и подсистем:

```bash
uv add "browser-stealth[playwright]"   # Для Playwright
uv add "browser-stealth[nodriver]"     # Для nodriver
uv add "browser-stealth[selenium]"     # Для Selenium
uv add "browser-stealth[camoufox]"     # Для Camoufox (патченный Firefox)
uv add "browser-stealth[bidi]"         # Для протокола WebDriver BiDi (websockets)
uv add "browser-stealth[crypto]"       # Для модуля crypto (cryptography)
uv add "browser-stealth[fingerprint]"  # Для интеграции с browserforge
uv add "browser-stealth[redis]"        # Для Redis-очередей задач
uv add "browser-stealth[testing]"      # Для pytest-фикстур и mock-инфраструктуры
uv add "browser-stealth[all]"          # Все компоненты сразу
```

---

## Быстрый старт

### 1. Управляемая сессия (`BrowserSession`)

Рекомендуемый способ работы с жизненным циклом браузера (единый интерфейс для `nodriver`, `playwright`, `selenium`, `camoufox`, `bidi`):

```python
import asyncio
from browser_stealth import BrowserSession, NavigationRequest, RouteDecision


async def guard_navigation(request: NavigationRequest) -> RouteDecision:
    if "blocked.example" in request.url:
        return RouteDecision.deny("Домен запрещён политикой")
    return RouteDecision.allow()


async def main() -> None:
    async with BrowserSession.open(
        provider="nodriver",
        mode="auto",
        profile_dir="profiles/account-1",
        close_timeout=5.0,
    ) as session:
        await session.add_route_guard(guard_navigation)
        await session.goto("https://example.com")
        status = await session.status()
        print(status.state, status.connection_mode)


if __name__ == "__main__":
    asyncio.run(main())
```

### 2. Прямой запуск `nodriver` (Zero-Footprint)

```python
import asyncio
from browser_stealth import AntidetectConfig, launch_nodriver


async def main() -> None:
    config = AntidetectConfig.preset_stealth_nodriver(
        session_seed="user_account_42",
    )
    async with launch_nodriver(config=config, headless=False) as browser:
        page = await browser.get("https://bot.sannysoft.com")
        await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
```

### 3. Человекоподобные движения мыши (WindMouse) и ввод текста

```python
from browser_stealth.humanize import async_move_mouse, async_type_text


async def interact(tab) -> None:
    # Плавное биомеханическое перемещение мыши в координаты (450, 320) по модели WindMouse
    await async_move_mouse(tab, x=450, y=320, algorithm="windmouse")
    # Ввод текста с естественными задержками и опечатками
    await async_type_text(tab, "#search-input", "browser antidetect python")
```

### 4. Интеграция с Playwright

```python
import asyncio
from playwright.async_api import async_playwright
from browser_stealth import AntidetectConfig, apply_antidetect_playwright


async def main() -> None:
    config = AntidetectConfig.preset_aggressive(
        webgl_vendor="Google Inc. (NVIDIA)",
        webgl_renderer="ANGLE (NVIDIA, GeForce RTX 4080 Direct3D11)",
    )
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            context = await browser.new_context()
            await apply_antidetect_playwright(context, config=config)
            page = await context.new_page()
            await page.goto("https://example.com")
            print(await page.title())
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
```

---

## Документация

Подробные руководства и запускаемые примеры находятся в каталоге [`docs/`](docs/index.md):

* [Быстрый старт](docs/quickstart.md)
* [Биомеханика и действия (`humanize`)](docs/humanize.md)
* [Антидетект и маскировка (`antidetect`)](docs/antidetect.md)
* [WebDriver BiDi (`bidi`)](docs/bidi.md)
* [Инспекция страницы (`inspect`)](docs/inspection.md)
* [Конкурентность и пулы (`concurrency`)](docs/concurrency.md)
* [Портативное шифрование (`crypto`)](docs/crypto.md)
* [Менеджер профилей (`profiles`)](docs/profiles.md)
* [Управление прокси (`proxy`)](docs/proxy.md)
* [Синтез цифровой личности (`fingerprint`)](docs/fingerprint.md)
* [Автотестирование и моки (`testing`)](docs/testing.md)

---

## Лицензия

Распространяется под лицензией [MIT](LICENSE).
