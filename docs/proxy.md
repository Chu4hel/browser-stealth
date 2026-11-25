# Управление прокси (proxy)

Модуль `browser_stealth.proxy` предоставляет надежные средства для парсинга, валидации, кэширования и ротации прокси-серверов.

---

## 1. Парсинг строковых форматов (`parse_proxy`)

Поддерживает все распространенные форматы записи:
* URL: `http://user:pass@1.2.3.4:8080`, `socks5://1.2.3.4:1080`
* Колоночные: `1.2.3.4:8080:user:pass`, `user:pass:1.2.3.4:8080`
* Специфичные: `user:pass@1.2.3.4:8080`, `1.2.3.4:8080@user:pass`
* Простой host:port: `1.2.3.4:8080`

```python
from browser_stealth import parse_proxy

config = parse_proxy("1.2.3.4:8080:myuser:mypass")
print(config.protocol)  # "http"
print(config.host)  # "1.2.3.4"
print(config.port)  # 8080
print(config.url)  # "http://myuser:mypass@1.2.3.4:8080"
```

Ошибки парсинга не содержат исходную строку прокси или её фрагментов.
Диагностические URL и сообщения следует формировать через общие helpers:

```python
from browser_stealth import safe_message, safe_url

safe_url(config.url)  # без userinfo, fragment и чувствительных query-значений
safe_message(exc)  # best-effort маскирование известных секретов
```

Операционные `ProxyConfig.url`, `basic_auth_header`, `to_playwright()`, raw-значения
keyring, результаты resolver и cache намеренно сохраняют credentials — иначе
прокси перестанет работать. Маскирование применяется к диагностике и метаданным,
а не к соединению. Ошибки keyring в логах содержат только тип исключения, а сбой
маскирования возвращает `***`.

`RedactionPolicy`, `safe_url()` и `safe_message()` также доступны из
`browser_stealth.redaction`. Произвольный текст нельзя очистить от секретов со
стопроцентной гарантией: не включайте исходные credentials в сообщения.

---

## 2. Умный резолвер и зондирование (`SmartProxyResolver`)

Если прокси передан без явного указания протокола (например, `1.2.3.4:8080`), `SmartProxyResolver` выполняет быстрое активное TCP/HTTP зондирование (CONNECT / SOCKS5 handshake) и кэширует успешный протокол на диск:

```python
from browser_stealth.proxy.resolver import SmartProxyResolver

resolver = SmartProxyResolver()

# Автоматическое определение работающего протокола (HTTP vs SOCKS5)
working_url = await resolver.resolve("1.2.3.4:8080:user:pass")
print(working_url)  # "socks5://user:pass@1.2.3.4:8080"

# Проверка работоспособности и задержки (Health Check)
health = await resolver.check_health("http://1.2.3.4:8080")
if health.is_alive:
    print(f"Пинг: {health.latency_ms} мс")
```

---

## 3. Пул прокси с ротацией (`ProxyPool`)

Управление списком прокси с автоматической ротацией (Round-Robin, Random) и отслеживанием сбойных узлов:

```python
from browser_stealth import ProxyPool

pool = ProxyPool(
    proxies=[
        "http://proxy1.com:8080",
        "http://proxy2.com:8080",
    ],
    strategy="round_robin",
)

proxy = pool.get_next_proxy()
```

---

## 4. Защита локального CDP от системного прокси (`ensure_local_no_proxy`)

При включённом VPN или корпоративном прокси запросы к `127.0.0.1:<port>` могут
уйти через прокси и заблокировать nodriver. Функция гарантированно добавляет
loopback-адреса в обе переменные окружения:

```python
from browser_stealth import ensure_local_no_proxy

ensure_local_no_proxy()
# NO_PROXY=...,127.0.0.1,localhost,::1
# no_proxy=...,127.0.0.1,localhost,::1
```

`launch_nodriver()` и `ChromiumProcessManager.launch()` вызывают её
автоматически до поиска CDP-эндпоинта и запуска браузера. Существующие записи
`NO_PROXY` сохраняются, дубликаты не добавляются.
