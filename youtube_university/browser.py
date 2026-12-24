"""Headless Chrome wrapper built on Selenium.

Only one Chrome instance is created per process and it is reused by every
scraper (YouTube search, Open Library / Google Books page parsing). Call
:func:`get_browser` to get the shared instance and :func:`shutdown_browser`
when the app exits.
"""

from __future__ import annotations

import atexit
import os
import platform
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from bs4 import BeautifulSoup

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


class BrowserError(RuntimeError):
    """Raised when Chrome / ChromeDriver cannot be started or driven."""


# ---------------------------------------------------------------------------
# Chrome discovery
# ---------------------------------------------------------------------------

def find_chrome_binary() -> Optional[str]:
    """Best-effort location of an installed Chrome/Chromium/Edge binary."""
    env = os.environ.get("YTU_CHROME_BINARY") or os.environ.get("CHROME_PATH")
    if env and Path(env).is_file():
        return env

    system = platform.system()
    candidates: list[str] = []
    if system == "Windows":
        for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            candidates += [
                str(Path(base) / "Google/Chrome/Application/chrome.exe"),
                str(Path(base) / "Chromium/Application/chrome.exe"),
                str(Path(base) / "Microsoft/Edge/Application/msedge.exe"),
            ]
    elif system == "Darwin":
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                candidates.append(found)

    for cand in candidates:
        if cand and Path(cand).is_file():
            return cand
    return None


def chrome_available() -> bool:
    """True when a Chrome-family browser binary can be located."""
    if find_chrome_binary():
        return True
    try:
        import selenium  # noqa: F401  # Selenium Manager can download Chrome for Testing
        return True
    except ImportError:
        return False


# ---------------------------------------------------------------------------
# HeadlessBrowser
# ---------------------------------------------------------------------------

class HeadlessBrowser:
    """A reusable headless Chrome session with small scraping helpers."""

    def __init__(
        self,
        headless: bool = True,
        page_timeout: int = 40,
        block_images: bool = True,
        user_agent: str = DEFAULT_USER_AGENT,
    ):
        self.headless = headless
        self.page_timeout = max(5, int(page_timeout or 40))
        self.block_images = block_images
        self.user_agent = user_agent
        self._driver: Any = None
        self._lock = threading.RLock()

    # -- lifecycle ---------------------------------------------------------
    @property
    def is_started(self) -> bool:
        return self._driver is not None

    def _build_options(self) -> Any:
        from selenium.webdriver.chrome.options import Options

        options = Options()
        if self.headless:
            options.add_argument("--headless=new")
        for arg in (
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--mute-audio",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-sync",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-blink-features=AutomationControlled",
            "--lang=en-US",
            "--window-size=1400,1000",
            f"--user-agent={self.user_agent}",
        ):
            options.add_argument(arg)
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        if self.block_images:
            # Text-only pages load far faster; we never need page imagery.
            options.add_experimental_option(
                "prefs",
                {
                    "profile.managed_default_content_settings.images": 2,
                    "profile.default_content_setting_values.notifications": 2,
                },
            )
        options.page_load_strategy = "eager"
        return options

    def _spawn(self, options: Any) -> Any:
        from selenium import webdriver

        last_error: Optional[Exception] = None

        # 1) Selenium Manager (bundled with Selenium >= 4.6) figures out the driver.
        try:
            return webdriver.Chrome(options=options)
        except Exception as exc:  # pragma: no cover - depends on host
            last_error = exc

        # 2) Explicit Chrome binary + Selenium Manager.
        binary = find_chrome_binary()
        if binary:
            try:
                options.binary_location = binary
                return webdriver.Chrome(options=options)
            except Exception as exc:  # pragma: no cover
                last_error = exc

        # 3) webdriver-manager fallback (older Selenium setups).
        try:
            from selenium.webdriver.chrome.service import Service
            from webdriver_manager.chrome import ChromeDriverManager

            service = Service(ChromeDriverManager().install())
            if binary:
                options.binary_location = binary
            return webdriver.Chrome(service=service, options=options)
        except Exception as exc:  # pragma: no cover
            last_error = exc

        raise BrowserError(
            "Could not start headless Chrome. Make sure Google Chrome (or Edge/Chromium) "
            "is installed and that Selenium can reach the network to fetch a driver. "
            f"Underlying error: {last_error}"
        )

    def start(self) -> Any:
        """Start Chrome if needed and return the WebDriver."""
        with self._lock:
            if self._driver is not None:
                return self._driver
            options = self._build_options()
            driver = self._spawn(options)
            try:
                driver.set_page_load_timeout(self.page_timeout)
            except Exception:  # pragma: no cover
                pass
            try:
                driver.execute_cdp_cmd(
                    "Page.addScriptToEvaluateOnNewDocument",
                    {"source": "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"},
                )
            except Exception:  # pragma: no cover - older drivers
                pass
            self._driver = driver
            return driver

    def stop(self) -> None:
        with self._lock:
            driver, self._driver = self._driver, None
        if driver is not None:
            try:
                driver.quit()
            except Exception:  # pragma: no cover
                pass

    def restart(self) -> Any:
        self.stop()
        return self.start()

    def __enter__(self) -> "HeadlessBrowser":
        self.start()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.stop()

    def _driver_alive(self, driver: Any) -> bool:
        try:
            _ = driver.current_window_handle
            return True
        except Exception:
            return False

    def _ensure(self) -> Any:
        with self._lock:
            if self._driver is None:
                return self.start()
            if not self._driver_alive(self._driver):
                return self.restart()
            return self._driver

    # -- navigation --------------------------------------------------------
    def _accept_consent_if_needed(self, driver: Any) -> None:
        """Click through Google/YouTube cookie consent interstitials if shown."""
        try:
            url = driver.current_url or ""
        except Exception:
            return
        if "consent." not in url:
            return
        selectors = (
            "button[aria-label*='Accept']",
            "button[aria-label*='Reject']",
            "form button",
            "tp-yt-paper-button#accept",
        )
        for selector in selectors:
            try:
                elements = driver.find_elements("css selector", selector)
                if elements:
                    elements[0].click()
                    time.sleep(0.8)
                    return
            except Exception:
                continue

    def get(self, url: str) -> str:
        """Navigate to ``url`` and return the page source.

        Page-load timeouts are tolerated: single-page apps such as YouTube keep
        connections open, yet the DOM we need is already present.
        """
        from selenium.common.exceptions import TimeoutException, WebDriverException

        with self._lock:
            driver = self._ensure()
            try:
                driver.get(url)
            except TimeoutException:
                pass
            except WebDriverException as exc:
                # Session died mid-navigation: restart once and retry.
                driver = self.restart()
                try:
                    driver.get(url)
                except TimeoutException:
                    pass
                except WebDriverException as exc2:
                    raise BrowserError(f"Chrome could not load {url}: {exc2}") from exc
            self._accept_consent_if_needed(driver)
            return driver.page_source

    def get_soup(
        self,
        url: str,
        wait_for: Optional[str] = None,
        wait_timeout: int = 12,
        _retry: bool = True,
    ) -> BeautifulSoup:
        """Load ``url`` and return a parsed soup, optionally waiting for a CSS selector."""
        try:
            with self._lock:
                driver = self._ensure()
                try:
                    driver.get(url)
                except Exception:
                    pass  # inspect whatever loaded
                self._accept_consent_if_needed(driver)
                if wait_for:
                    try:
                        from selenium.webdriver.support.ui import WebDriverWait

                        WebDriverWait(driver, wait_timeout).until(
                            lambda d: d.find_elements("css selector", wait_for)
                        )
                    except Exception:
                        pass
                html = driver.page_source
        except BrowserError:
            if not _retry:
                raise
            # One automatic restart for stale sessions.
            self.restart()
            return self.get_soup(url, wait_for=wait_for, wait_timeout=wait_timeout, _retry=False)
        return BeautifulSoup(html, "html.parser")

    def get_initial_data(self, url: str, attempts: int = 6) -> dict:
        """Load a YouTube page and return its embedded ``ytInitialData`` JSON."""
        from .youtube_scraper import extract_yt_initial_data  # local import avoids a cycle

        with self._lock:
            driver = self._ensure()
            try:
                driver.get(url)
            except Exception:
                pass
            self._accept_consent_if_needed(driver)
            for attempt in range(max(1, attempts)):
                data = None
                try:
                    data = driver.execute_script("return window.ytInitialData || null;")
                except Exception:
                    data = None
                if isinstance(data, dict) and data:
                    return data
                try:
                    data = extract_yt_initial_data(driver.page_source)
                except Exception:
                    data = None
                if isinstance(data, dict) and data:
                    return data
                time.sleep(0.6 + 0.2 * attempt)
        raise BrowserError(f"YouTube did not return ytInitialData for {url}")

    def evaluate(self, script: str) -> Any:
        """Run JavaScript in the current page (helper for diagnostics/tests)."""
        with self._lock:
            return self._ensure().execute_script(script)


# ---------------------------------------------------------------------------
# Process-wide shared browser
# ---------------------------------------------------------------------------

_shared_browser: Optional[HeadlessBrowser] = None
_shared_lock = threading.RLock()


def get_browser(headless: bool = True, page_timeout: int = 40) -> HeadlessBrowser:
    """Return the shared :class:`HeadlessBrowser`, creating it on first use."""
    global _shared_browser
    with _shared_lock:
        if _shared_browser is None:
            _shared_browser = HeadlessBrowser(headless=headless, page_timeout=page_timeout)
        else:
            _shared_browser.headless = headless
            _shared_browser.page_timeout = max(5, int(page_timeout or 40))
        return _shared_browser


def shutdown_browser() -> None:
    """Quit the shared Chrome instance (safe to call repeatedly)."""
    global _shared_browser
    with _shared_lock:
        browser, _shared_browser = _shared_browser, None
    if browser is not None:
        browser.stop()


atexit.register(shutdown_browser)
