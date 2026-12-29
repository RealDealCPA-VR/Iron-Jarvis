"""Browser implementations for the Computer-Use subsystem.

* :class:`FakeBrowser` — a fully deterministic, offline browser over an in-memory
  page map. Used by every test; never touches the network. Records navigations,
  clicks, and typed values; raises :class:`UnknownSelector` for unmatched
  selectors so the harness's retry/recovery path is exercised.

* :class:`PlaywrightBrowser` — the real browser. It launches an **isolated
  incognito context** (``browser.new_context()``), targets elements DOM/a11y-first
  (``get_by_role`` / ``get_by_label`` / ``get_by_text`` / css), and only ever
  produces pixels through :meth:`screenshot`. Playwright is imported LAZILY inside
  the methods so importing this module (and running the offline test-suite) never
  requires a browser binary. It is constructed but never launched in tests.
"""

from __future__ import annotations

import asyncio
from typing import Any

from .base import (
    Page,
    PolicyDenied,
    Selector,
    UnknownSelector,
    match_element,
)


# --------------------------------------------------------------------------- #
# FakeBrowser
# --------------------------------------------------------------------------- #


class FakeBrowser:
    """Deterministic in-memory browser implementing the :class:`Browser` protocol.

    ``pages`` maps ``url -> {"text": str, "a11y": [{role, name, ...}],
    "fields": [{selector, type, ...}]}``. An a11y node may carry a ``"navigate"``
    key; clicking it moves to that URL (simulating a link/button).
    """

    def __init__(self, pages: dict[str, dict[str, Any]] | None = None) -> None:
        self.pages: dict[str, dict[str, Any]] = dict(pages or {})
        self.current_url: str | None = None
        self.navigations: list[str] = []
        self.clicks: list[dict[str, Any]] = []
        self.typed: list[dict[str, Any]] = []
        self.screenshots = 0
        self.closed = False

    # -- helpers ------------------------------------------------------------
    def _page_dict(self, url: str | None) -> dict[str, Any]:
        return self.pages.get(url or "", {})

    def _a11y_nodes(self, url: str | None) -> list[dict[str, Any]]:
        """Merge declared a11y nodes with field nodes (so types are visible)."""
        data = self._page_dict(url)
        nodes: list[dict[str, Any]] = list(data.get("a11y", []))
        for f in data.get("fields", []):
            nodes.append(
                {
                    "role": f.get("role", "textbox"),
                    "name": f.get("name") or f.get("label") or f.get("selector", ""),
                    "type": f.get("type", "text"),
                    "css": f.get("selector"),
                    "selector": f.get("selector"),
                    "field": True,
                }
            )
        return nodes

    def _build_page(self, url: str | None) -> Page:
        data = self._page_dict(url)
        return Page(
            url=url or "",
            a11y_tree=self._a11y_nodes(url),
            text=str(data.get("text", "")),
        )

    def _find(self, selector: Selector, *, fields_only: bool = False) -> dict[str, Any] | None:
        for node in self._a11y_nodes(self.current_url):
            if fields_only and not node.get("field"):
                continue
            if match_element(selector, node):
                return node
        return None

    # -- Browser protocol ---------------------------------------------------
    async def navigate(self, url: str) -> Page:
        self.navigations.append(url)
        # v1.515.0 (second review B7): a page entry may carry ``"redirect"``,
        # the address the site sends the browser on to (a real ``goto``
        # follows it), so the tools' check of where it LANDED can be driven.
        landed = url
        for _hop in range(5):
            target = self._page_dict(landed).get("redirect")
            if not target:
                break
            landed = str(target)
        self.current_url = landed
        return self._build_page(landed)

    async def click(self, selector: Selector, *, fallback: bool = False) -> Page:
        node = self._find(selector)
        if node is None:
            raise UnknownSelector(f"no element for {selector.describe()}")
        self.clicks.append({"selector": selector.describe(), "fallback": fallback})
        target = node.get("navigate")
        if target:
            return await self.navigate(str(target))
        return self._build_page(self.current_url)

    async def type(self, selector: Selector, value: str) -> Page:
        node = self._find(selector)
        if node is None:
            raise UnknownSelector(f"no field for {selector.describe()}")
        self.typed.append(
            {
                "selector": selector.describe(),
                "value": value,
                "type": node.get("type", "text"),
            }
        )
        return self._build_page(self.current_url)

    async def extract(self, selector: Selector) -> str:
        node = self._find(selector)
        if node is None:
            raise UnknownSelector(f"no element for {selector.describe()}")
        return str(node.get("text") or node.get("name") or "")

    async def read(self) -> Page:
        return self._build_page(self.current_url)

    async def screenshot(self) -> bytes:
        self.screenshots += 1
        return f"PNG-FAKE::{self.current_url or ''}::{self.screenshots}".encode("utf-8")

    async def aclose(self) -> None:
        self.closed = True


# --------------------------------------------------------------------------- #
# PlaywrightBrowser (real; lazy import; isolated context)
# --------------------------------------------------------------------------- #


class PlaywrightBrowser:
    """Real browser over Playwright, launched in an isolated incognito context.

    Constructed cheaply; the browser is launched on first use. ALL of Playwright
    is imported lazily inside methods, so importing this module never pulls in the
    browser binaries — the offline test-suite constructs but never launches it.
    """

    def __init__(
        self,
        *,
        headless: bool = True,
        browser_name: str = "chromium",
        user_agent: str | None = None,
    ) -> None:
        self.headless = headless
        self.browser_name = browser_name
        self.user_agent = user_agent
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._last_snapshot: Page | None = None

    # -- lifecycle ----------------------------------------------------------
    async def _ensure(self) -> Any:
        """Lazily launch the browser + an isolated incognito context."""
        if self._page is not None:
            return self._page
        from playwright.async_api import async_playwright  # lazy: no binaries on import

        self._pw = await async_playwright().start()
        launcher = getattr(self._pw, self.browser_name)
        self._browser = await launcher.launch(headless=self.headless)
        # Isolation: a fresh, disposable incognito context (no shared cookies).
        ctx_kwargs: dict[str, Any] = {}
        if self.user_agent:
            ctx_kwargs["user_agent"] = self.user_agent
        self._context = await self._browser.new_context(**ctx_kwargs)
        self._page = await self._context.new_page()
        return self._page

    # -- DOM/a11y-first locator selection -----------------------------------
    def _locator(self, page: Any, selector: Selector) -> Any:
        return locator_for(page, selector)

    async def _snapshot(self, page: Any) -> Page:
        async def _read_text() -> str:
            try:
                return await page.inner_text("body")
            except Exception:  # noqa: BLE001
                return ""

        async def _read_a11y() -> list[dict[str, Any]]:
            try:
                tree = await page.accessibility.snapshot() or {}
                return _flatten_a11y(tree)
            except Exception:  # noqa: BLE001
                return []

        # Run the three independent DOM/a11y reads concurrently in one phase
        # instead of 3 sequential CDP round-trips.
        text, a11y, fields = await asyncio.gather(
            _read_text(),
            _read_a11y(),
            self._field_nodes(page),
        )
        # Enrich with real form-control field nodes so policy.classify's
        # field-type / autocomplete layer (passwords, payment, PII) has real
        # data to inspect — the bare a11y snapshot carries only {role, name}.
        a11y.extend(fields)
        snap = Page(url=page.url, a11y_tree=a11y, text=text)
        self._last_snapshot = snap
        return snap

    async def _field_nodes(self, page: Any) -> list[dict[str, Any]]:
        """Query form controls and emit field nodes mirroring ``FakeBrowser``.

        Each node is ``{role, name, type, autocomplete, css, selector, field}``
        so :meth:`ComputerUsePolicy.classify` sees the DOM ``type`` /
        ``autocomplete`` of a control even when the agent selected it via a
        non-credential-y css selector.

        Uses a single ``page.evaluate`` CDP round-trip (6*N -> 1) whenever
        available, falling back to ``query_selector_all`` only for minimal
        test doubles without ``evaluate``.
        """
        evaluate = getattr(page, "evaluate", None)
        if callable(evaluate):
            try:
                raw = await evaluate(_FIELD_NODES_JS)
                if isinstance(raw, list):
                    return [dict(item) for item in raw if isinstance(item, dict)]
                return []
            except Exception:  # noqa: BLE001
                return []
        nodes: list[dict[str, Any]] = []
        try:
            elements = await page.query_selector_all("input, select, textarea")
        except Exception:  # noqa: BLE001
            return nodes
        for el in elements or []:
            try:
                el_type = await el.get_attribute("type")
                autocomplete = await el.get_attribute("autocomplete")
                el_id = await el.get_attribute("id")
                el_name = await el.get_attribute("name")
                placeholder = await el.get_attribute("placeholder")
                aria_label = await el.get_attribute("aria-label")
            except Exception:  # noqa: BLE001
                continue
            # Build a stable css selector preferring #id then [name="..."].
            if el_id:
                css: str | None = f"#{el_id}"
            elif el_name:
                css = f'[name="{el_name}"]'
            else:
                css = None
            name = aria_label or placeholder or el_name or el_id or ""
            nodes.append(
                {
                    "role": "textbox",
                    "name": name,
                    "type": (el_type or "text"),
                    "autocomplete": (autocomplete or ""),
                    "css": css,
                    "selector": css,
                    "field": True,
                }
            )
        return nodes

    async def current_url(self) -> str:
        """O(1) active page URL without triggering a full DOM/a11y snapshot."""
        if self._page is None:
            return ""
        return str(getattr(self._page, "url", "") or "")

    # -- Browser protocol ---------------------------------------------------
    async def navigate(self, url: str) -> Page:
        page = await self._ensure()
        await page.goto(url)
        return await self._snapshot(page)

    async def click(self, selector: Selector, *, fallback: bool = False) -> Page:
        page = await self._ensure()
        if fallback:
            # Labelled fallback: bounding-box / pixel click via the located element.
            box = await self._locator(page, selector).bounding_box()
            if box:
                await page.mouse.click(
                    box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                )
            else:
                await self._locator(page, selector).click()
        else:
            await self._locator(page, selector).click()
        return await self._snapshot(page)

    async def _probe_live_target(self, locator: Any) -> dict[str, Any] | None:
        """C13-C3: Probe the live DOM node's type/autocomplete/label attributes
        before filling so a CSS selector or post-snapshot DOM mutation cannot
        silently type into a password/payment field."""
        evaluate = getattr(locator, "evaluate", None)
        if not callable(evaluate):
            return None
        try:
            raw = await evaluate(_LIVE_FIELD_ATTRS_JS)
            return dict(raw) if isinstance(raw, dict) else None
        except Exception:  # noqa: BLE001 — minimal test doubles or detached nodes
            return None

    @staticmethod
    def _attrs_sensitive(attrs: dict[str, Any] | None) -> bool:
        if not attrs:
            return False
        from .policy import (
            _OTP_AUTOCOMPLETE,
            _PASSWORD_AUTOCOMPLETE,
            _PASSWORD_FIELD_TYPES,
            _PASSWORD_WORDS,
            _PAYMENT_AUTOCOMPLETE,
            _PAYMENT_FIELD_TYPES,
            _PAYMENT_WORDS,
            _PII_WORDS,
        )

        ftype = str(attrs.get("type") or "").strip().lower()
        ac_tokens = set(str(attrs.get("autocomplete") or "").strip().lower().split())
        if ftype in _PASSWORD_FIELD_TYPES or ftype in _PAYMENT_FIELD_TYPES:
            return True
        if (
            ac_tokens & (_PASSWORD_AUTOCOMPLETE | _OTP_AUTOCOMPLETE | _PAYMENT_AUTOCOMPLETE)
            or any(tok.startswith("cc-") for tok in ac_tokens)
        ):
            return True
        raw_hay = " ".join(
            str(attrs.get(k) or "")
            for k in ("name", "id", "ariaLabel", "placeholder", "autocomplete", "label", "title")
        ).lower()
        norm_hay = raw_hay.replace("_", " ").replace("-", " ")
        hay = f"{raw_hay} {norm_hay}"
        if any(w in hay for w in (*_PASSWORD_WORDS, *_PAYMENT_WORDS, *_PII_WORDS)):
            return True
        return False

    async def type(
        self,
        selector: Selector,
        value: str,
        *,
        allow_sensitive: bool = False,
    ) -> Page:
        page = await self._ensure()
        locator = self._locator(page, selector)
        if not allow_sensitive:
            live_attrs = await self._probe_live_target(locator)
            if live_attrs is None:
                # C20-C10: fail closed when live DOM target attributes cannot be
                # verified (detached/cross-origin frame or evaluate failure).
                raise PolicyDenied(
                    "refused typing into an unverified field without explicit approval"
                )
            if self._attrs_sensitive(live_attrs):
                # C14-C11: fail closed whenever allow_sensitive is False and the
                # live DOM target is a password/2FA/payment/PII field — regardless
                # of whether a prior snapshot matched or missed this selector.
                raise PolicyDenied(
                    "refused typing into a sensitive field without explicit approval"
                )
        await locator.fill(value)
        return await self._snapshot(page)

    async def extract(self, selector: Selector) -> str:
        page = await self._ensure()
        return await self._locator(page, selector).inner_text()

    async def read(self) -> Page:
        page = await self._ensure()
        return await self._snapshot(page)

    async def screenshot(self) -> bytes:
        page = await self._ensure()
        return await page.screenshot()

    async def aclose(self) -> None:
        if self._context is not None:
            await self._context.close()
        if self._browser is not None:
            await self._browser.close()
        if self._pw is not None:
            await self._pw.stop()
        self._pw = self._browser = self._context = self._page = None


_LIVE_FIELD_ATTRS_JS = """(el) => {
  const parts = [];
  if (el.labels && el.labels.length) {
    for (const lb of el.labels) {
      const t = ((lb && (lb.innerText || lb.textContent)) || '').trim();
      if (t && !parts.includes(t)) parts.push(t);
    }
  }
  const anc = typeof el.closest === 'function' ? el.closest('label') : null;
  if (anc) {
    const t = (anc.innerText || anc.textContent || '').trim();
    if (t && !parts.includes(t)) parts.push(t);
  }
  const labelledBy = (el.getAttribute('aria-labelledby') || '').trim();
  if (labelledBy && typeof document !== 'undefined' && document && typeof document.getElementById === 'function') {
    for (const refId of labelledBy.split(/\\s+/)) {
      const refEl = refId ? document.getElementById(refId) : null;
      const t = refEl ? (refEl.innerText || refEl.textContent || '').trim() : '';
      if (t && !parts.includes(t)) parts.push(t);
    }
  }
  return {
    type: el.getAttribute('type') || '',
    autocomplete: el.getAttribute('autocomplete') || '',
    name: el.getAttribute('name') || '',
    id: el.getAttribute('id') || '',
    ariaLabel: el.getAttribute('aria-label') || '',
    placeholder: el.getAttribute('placeholder') || '',
    label: parts.join(' '),
    title: el.getAttribute('title') || '',
  };
}"""

_FIELD_NODES_JS = """() => {
  const els = document.querySelectorAll('input, select, textarea');
  const out = [];
  for (const el of els) {
    const elType = el.getAttribute('type');
    const autocomplete = el.getAttribute('autocomplete');
    const elId = el.getAttribute('id');
    const elName = el.getAttribute('name');
    const placeholder = el.getAttribute('placeholder');
    const ariaLabel = el.getAttribute('aria-label');
    const title = el.getAttribute('title') || '';
    const labelParts = [];
    if (el.labels && el.labels.length) {
      for (const lb of el.labels) {
        const t = ((lb && (lb.innerText || lb.textContent)) || '').trim();
        if (t && !labelParts.includes(t)) labelParts.push(t);
      }
    }
    const anc = typeof el.closest === 'function' ? el.closest('label') : null;
    if (anc) {
      const t = (anc.innerText || anc.textContent || '').trim();
      if (t && !labelParts.includes(t)) labelParts.push(t);
    }
    const labelledBy = (el.getAttribute('aria-labelledby') || '').trim();
    if (labelledBy) {
      for (const refId of labelledBy.split(/\\s+/)) {
        const refEl = refId ? document.getElementById(refId) : null;
        const t = refEl ? (refEl.innerText || refEl.textContent || '').trim() : '';
        if (t && !labelParts.includes(t)) labelParts.push(t);
      }
    }
    const labelText = labelParts.join(' ');
    let css = null;
    if (elId) {
      css = '#' + elId;
    } else if (elName) {
      css = '[name="' + elName + '"]';
    }
    const name = ariaLabel || labelText || placeholder || title || elName || elId || '';
    out.push({
      role: 'textbox',
      name: name,
      type: elType || 'text',
      autocomplete: autocomplete || '',
      label: labelText,
      title: title,
      css: css,
      selector: css,
      field: true,
    });
  }
  return out;
}"""


def locator_for(page: Any, selector: Selector) -> Any:
    """THE DOM/a11y-first target rule: css, else role + accessible name,
    else an accessible label, else visible text. Lifted out of
    :class:`PlaywrightBrowser` (v1.376.0) so the IJ harness's agent browser
    (``harness/page_browser``) targets an element exactly as computer use
    does — one rule, never two that drift."""
    if selector.css:
        return page.locator(selector.css)
    if selector.role and selector.name:
        return page.get_by_role(selector.role, name=selector.name)
    if selector.name:
        # Prefer an accessible label, then visible text.
        return page.get_by_label(selector.name)
    if selector.text:
        return page.get_by_text(selector.text)
    raise UnknownSelector("empty selector")


def _flatten_a11y(node: dict[str, Any], out: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Flatten a Playwright accessibility snapshot into ``[{role, name}, ...]``."""
    out = [] if out is None else out
    if not isinstance(node, dict):
        return out
    role = node.get("role")
    if role:
        out.append({"role": role, "name": node.get("name", "")})
    for child in node.get("children", []) or []:
        _flatten_a11y(child, out)
    return out
