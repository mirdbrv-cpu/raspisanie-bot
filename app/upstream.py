"""HTTP-клиент к сайту колледжа с защитой от нестабильного VPN."""
from __future__ import annotations

import logging
import socket
import threading
import time
from dataclasses import dataclass
from urllib.parse import urljoin

import requests
import urllib3

try:
    from curl_cffi import requests as cffi_requests
except Exception:  # pragma: no cover
    cffi_requests = None

from .config import Settings

log = logging.getLogger(__name__)

BOM_AND_SPACES = "\ufeff \t\r\n"


class UpstreamError(RuntimeError):
    """Сайт недоступен или ответил ошибкой, и кэша тоже нет."""


@dataclass(frozen=True)
class PingResult:
    ok: bool
    checked_at: float
    detail: str


class UpstreamClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        if settings.force_ipv4:
            _force_ipv4()

        self.session = requests.Session()
        self.session.trust_env = settings.trust_env_proxy
        self.session.headers.update(
            {
                "User-Agent": "RaspisosProxy/1.0 (Android schedule mirror)",
                "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "ru-RU,ru;q=0.9",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
                "Connection": "close",
            }
        )
        # Не даём urllib3 самому ретраить — у нас собственный бюджет времени.
        adapter = requests.adapters.HTTPAdapter(max_retries=0)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

        self.proxies = (
            {"http": settings.upstream_proxy, "https": settings.upstream_proxy}
            if settings.upstream_proxy
            else None
        )

        self._breaker_lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None

        self._ping_lock = threading.Lock()
        self._ping_cache: PingResult | None = None

    # --- circuit breaker ---

    def _breaker_allows(self) -> bool:
        with self._breaker_lock:
            if self._opened_at is None:
                return True
            if time.monotonic() - self._opened_at >= self.settings.circuit_cooldown:
                # Полуоткрытое состояние: пропускаем одну пробу.
                self._opened_at = None
                self._failures = 0
                return True
            return False

    def _record_success(self) -> None:
        with self._breaker_lock:
            self._failures = 0
            self._opened_at = None

    def _record_failure(self) -> None:
        with self._breaker_lock:
            self._failures += 1
            if self._failures >= self.settings.circuit_failures:
                self._opened_at = time.monotonic()
                log.warning("Circuit breaker opened after %s failures", self._failures)

    # --- запросы ---

    def post_form(self, path: str, data: dict[str, str]) -> str:
        """POST-форма с дедлайном, ретраями и перебором зеркал."""
        settings = self.settings
        if not self._breaker_allows():
            raise UpstreamError("Сайт колледжа временно недоступен (circuit open)")

        deadline = time.monotonic() + settings.request_budget
        last_error: Exception | None = None
        attempts = 0

        for attempt in range(max(1, settings.retries)):
            for base in settings.base_urls:
                remaining = deadline - time.monotonic()
                if remaining <= 1.0:
                    break
                attempts += 1
                url = urljoin(base, path)
                try:
                    response = self.session.post(
                        url,
                        data=data,
                        timeout=(
                            min(settings.connect_timeout, remaining),
                            min(settings.read_timeout, remaining),
                        ),
                        proxies=self.proxies,
                    )
                except requests.RequestException as exc:
                    last_error = exc
                    log.info("Upstream %s failed: %s", url, exc)
                    continue

                if response.status_code in (200, 204):
                    self._record_success()
                    return response.text

                if response.status_code >= 500 and not _meaningful(response.text):
                    # Сайт отвечает 500 + BOM на воскресенье/пустой день.
                    self._record_success()
                    return ""

                last_error = UpstreamError(f"{url} -> HTTP {response.status_code}")
                log.info("Upstream %s returned %s", url, response.status_code)

            # Пауза перед следующей попыткой, но не дольше дедлайна.
            if attempt + 1 < max(1, settings.retries):
                pause = min(0.4 * (2 ** attempt), max(0.0, deadline - time.monotonic() - 1))
                if pause > 0:
                    time.sleep(pause)

        # Попытка через curl_cffi (другой TLS-стек/имперсонация браузера).
        text = self._post_form_via_cffi(path, data, deadline)
        if text is not None:
            self._record_success()
            return text

        # Последний шанс: публичный relay (если прямой доступ к сайту заблокирован).
        relay = self._post_form_via_relay(path, data, deadline)
        if relay is not None:
            self._record_success()
            return relay

        self._record_failure()
        raise UpstreamError(
            f"Не удалось получить данные с сайта колледжа после {attempts} попыток"
        ) from last_error

    def _post_form_via_cffi(self, path: str, data: dict[str, str], deadline: float) -> str | None:
        """Запасной путь через curl_cffi, если он установлен."""
        if cffi_requests is None:
            return None
        for base in self.settings.base_urls[:2]:
            remaining = deadline - time.monotonic()
            if remaining <= 2.0:
                return None
            url = urljoin(base, path)
            try:
                resp = cffi_requests.post(
                    url,
                    data=data,
                    impersonate="chrome",
                    timeout=min(15.0, remaining),
                    headers={
                        "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
                        "Accept-Language": "ru-RU,ru;q=0.9",
                    },
                )
            except Exception as exc:
                log.info("curl_cffi upstream %s failed: %s", url, exc)
                continue
            if resp.status_code in (200, 204):
                log.info("Upstream получен через curl_cffi для %s", url)
                return resp.text
            if resp.status_code >= 500 and not _meaningful(resp.text):
                return ""
            log.info("curl_cffi upstream %s returned %s", url, resp.status_code)
        return None

    def _post_form_via_relay(self, path: str, data: dict[str, str], deadline: float) -> str | None:
        """Запасной путь через публичный relay, когда прямой доступ недоступен."""
        templates = [
            "https://api.allorigins.win/raw?url={url}",
            "https://api.codetabs.com/v1/proxy?quest={url}",
            "https://corsproxy.io/?url={url}",
            "https://thingproxy.freeboard.io/fetch/{url_raw}",
        ]
        for base in self.settings.base_urls[:2]:  # только https источники
            target = urljoin(base, path)
            for tpl in templates:
                remaining = deadline - time.monotonic()
                if remaining <= 2.0:
                    return None
                relay_url = tpl.format(
                    url=requests.utils.quote(target, safe=""),
                    url_raw=target,
                )
                try:
                    resp = requests.post(
                        relay_url,
                        data=data,
                        timeout=(min(6.0, remaining), min(15.0, remaining)),
                        headers={
                            "User-Agent": self.session.headers.get("User-Agent", "RaspisosProxy/1.0"),
                            "Accept": "*/*",
                        },
                    )
                except requests.RequestException as exc:
                    log.info("Relay %s failed: %s", relay_url, exc)
                    continue
                if resp.status_code in (200, 204) and _meaningful(resp.text):
                    log.info("Upstream получен через relay для %s", target)
                    return resp.text
                if resp.status_code in (200, 204):
                    return resp.text
        return None

    def ping(self) -> PingResult:
        """Лёгкая проверка доступности сайта (кэшируется на 30 секунд)."""
        with self._ping_lock:
            now = time.time()
            if self._ping_cache and now - self._ping_cache.checked_at < 30:
                return self._ping_cache

            detail = "ok"
            ok = False
            for base in self.settings.base_urls:
                try:
                    response = self.session.get(
                        base,
                        timeout=(
                            self.settings.connect_timeout,
                            min(8.0, self.settings.read_timeout),
                        ),
                        proxies=self.proxies,
                        allow_redirects=True,
                    )
                    if response.status_code < 500:
                        ok = True
                        detail = f"HTTP {response.status_code}"
                        break
                    detail = f"HTTP {response.status_code}"
                except requests.RequestException as exc:
                    detail = type(exc).__name__

            result = PingResult(ok=ok, checked_at=now, detail=detail)
            self._ping_cache = result
            return result

    def close(self) -> None:
        self.session.close()


def _meaningful(text: str) -> bool:
    return bool((text or "").strip(BOM_AND_SPACES))


def _force_ipv4() -> None:
    """VPN-туннели часто отдают сломанный IPv6 — ходим только по IPv4."""

    def only_ipv4() -> int:  # pragma: no cover - простой адаптер
        return socket.AF_INET

    urllib3.util.connection.allowed_gai_family = only_ipv4
