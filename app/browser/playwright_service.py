"""Controlled Playwright browser session lifecycle manager."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

from app.core.exceptions import PortalConnectionError

logger = logging.getLogger("apc_system.browser")


class PlaywrightService:
    """Manages Playwright browser, context, and page lifecycle with session persistence."""

    def __init__(
        self,
        headless: bool = False,
        storage_state_path: Optional[Path] = None,
        timeout_ms: int = 30_000,
    ) -> None:
        self.headless = headless
        self.storage_state_path = storage_state_path
        self.timeout_ms = timeout_ms
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None

    @property
    def page(self) -> Page:
        if self._page is None:
            raise PortalConnectionError("Browser page is not initialized. Call start() first.")
        return self._page

    @property
    def context(self) -> BrowserContext:
        if self._context is None:
            raise PortalConnectionError("Browser context is not initialized. Call start() first.")
        return self._context

    def start(self) -> Page:
        """Start Playwright and open a controlled Chromium browser session."""
        if self._page is not None:
            return self._page

        logger.info("Starting Playwright Chromium (headless=%s).", self.headless)
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(
            headless=self.headless,
            args=["--disable-blink-features=AutomationControlled"],
        )

        context_kwargs: dict = {
            "viewport": {"width": 1366, "height": 840},
            "accept_downloads": True,
        }
        if self.storage_state_path and self.storage_state_path.exists():
            context_kwargs["storage_state"] = str(self.storage_state_path)

        self._context = self._browser.new_context(**context_kwargs)
        self._context.set_default_timeout(self.timeout_ms)
        self._page = self._context.new_page()
        return self._page

    def save_session_state(self) -> None:
        """Persist authenticated cookies/localStorage to storage_state_path."""
        if self._context and self.storage_state_path:
            self.storage_state_path.parent.mkdir(parents=True, exist_ok=True)
            self._context.storage_state(path=str(self.storage_state_path))
            logger.info("Saved browser session state.")

    def stop(self) -> None:
        """Cleanly close page, context, browser, and Playwright."""
        for resource in (self._context, self._browser):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    pass
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None
        logger.info("Playwright session closed.")
