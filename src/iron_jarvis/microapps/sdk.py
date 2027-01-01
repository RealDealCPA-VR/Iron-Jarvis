"""Sealed HTML srcdoc builder, offline Iron Jarvis theme, and ``window.jarvis`` SDK.

Every micro-app runs inside an opaque ``sandbox="allow-scripts"`` iframe with:
* Strict Content-Security-Policy meta tag (``connect-src 'none'``,
  ``form-action 'none'``, ``base-uri 'none'``, ``frame-ancestors 'self'``,
  ``img-src data: blob:``, ``script-src 'unsafe-inline'``,
  ``style-src 'unsafe-inline'``).
* Zero daemon bearer token, zero cookies, zero ``fetch``/``XMLHttpRequest``.
* Offline bundled Iron Jarvis CSS custom properties (``--ij-*``) and compact
  control/table styling.
* Frozen ``window.jarvis`` SDK bridged exclusively via ``window.parent.postMessage``.
"""

from __future__ import annotations

import re

MICROAPP_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; "
    "font-src data:; "
    "connect-src 'none'; "
    "form-action 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'self'"
)

_DOCTYPE_HTML_HEAD_RX = re.compile(
    r"^\s*(?:<!doctype\s+html[^>]*>\s*)?"
    r"(<html\b[^>]*>)\s*(<head\b[^>]*>)",
    re.IGNORECASE,
)
_DOCTYPE_HTML_ONLY_RX = re.compile(
    r"^\s*(?:<!doctype\s+html[^>]*>\s*)?(<html\b[^>]*>)",
    re.IGNORECASE,
)
_BASE_TAG_RX = re.compile(r"<base\b[^>]*>", re.IGNORECASE)


def escape_html_attr(raw: str) -> str:
    """Escape HTML attribute characters including angle brackets and quotes."""
    return (
        str(raw or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def escape_html_text(raw: str) -> str:
    """Escape HTML text node characters including angle brackets."""
    return (
        str(raw or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


_THEME_CSS = """
:root, [data-ij-theme="dark"] {
  --ij-bg: #0c0d10;
  --ij-surface: #15171c;
  --ij-border: rgba(255, 255, 255, 0.10);
  --ij-fg: #eceef2;
  --ij-muted: #98a0ae;
  --ij-accent: #5ea0ff;
  --ij-success: #34d399;
  --ij-warn: #fbbf24;
  --ij-danger: #f87171;
  color-scheme: dark;
}
[data-ij-theme="light"] {
  --ij-bg: #f7f8fa;
  --ij-surface: #ffffff;
  --ij-border: rgba(15, 23, 42, 0.12);
  --ij-fg: #111827;
  --ij-muted: #64748b;
  --ij-accent: #2563eb;
  --ij-success: #059669;
  --ij-warn: #d97706;
  --ij-danger: #dc2626;
  color-scheme: light;
}
*, *::before, *::after { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  background: var(--ij-bg);
  color: var(--ij-fg);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
  font-size: 13px;
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
}
body { padding: 14px 16px; }
h1, h2, h3, h4 { margin: 0 0 8px; font-weight: 600; color: var(--ij-fg); }
h1 { font-size: 17px; }
h2 { font-size: 15px; }
h3 { font-size: 13px; }
p { margin: 0 0 8px; }
small, .muted { color: var(--ij-muted); }
.card, .ij-card {
  background: var(--ij-surface);
  border: 1px solid var(--ij-border);
  border-radius: 10px;
  padding: 12px 14px;
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
  background: var(--ij-surface);
  border: 1px solid var(--ij-border);
  border-radius: 8px;
  overflow: hidden;
}
th, td {
  text-align: left;
  padding: 7px 10px;
  border-bottom: 1px solid var(--ij-border);
  vertical-align: top;
}
th {
  font-weight: 600;
  color: var(--ij-muted);
  font-size: 11.5px;
  background: rgba(127, 127, 127, 0.06);
}
tr:last-child td { border-bottom: none; }
button, .ij-btn {
  appearance: none;
  border: 1px solid var(--ij-border);
  background: var(--ij-surface);
  color: var(--ij-fg);
  border-radius: 7px;
  padding: 5px 10px;
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background 120ms ease, border-color 120ms ease;
}
button:hover, .ij-btn:hover { border-color: var(--ij-accent); }
button:disabled, .ij-btn:disabled { opacity: 0.5; cursor: not-allowed; }
button.primary, .ij-btn-primary {
  background: var(--ij-accent);
  border-color: var(--ij-accent);
  color: #ffffff;
}
input, select, textarea {
  font: inherit;
  font-size: 12.5px;
  color: var(--ij-fg);
  background: var(--ij-bg);
  border: 1px solid var(--ij-border);
  border-radius: 7px;
  padding: 5px 9px;
}
input:focus, select:focus, textarea:focus {
  outline: 2px solid var(--ij-accent);
  outline-offset: -1px;
}
.badge, .ij-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 500;
  border: 1px solid var(--ij-border);
  background: rgba(127, 127, 127, 0.08);
}
""".strip()


_SDK_JS = """
(function () {
  "use strict";
  var seq = 0;
  var pending = Object.create(null);
  var TIMEOUT_MS = 120000;

  function nextId() {
    seq += 1;
    return "ij_" + seq + "_" + Math.random().toString(36).slice(2, 8);
  }

  function postToHost(payload) {
    if (window.parent && window.parent !== window) {
      window.parent.postMessage(payload, "*");
    }
  }

  function request(payload) {
    return new Promise(function (resolve, reject) {
      var id = nextId();
      payload.id = id;
      var timer = setTimeout(function () {
        if (pending[id]) {
          delete pending[id];
          reject(new Error("Request timed out waiting for host response."));
        }
      }, TIMEOUT_MS);
      pending[id] = {
        resolve: function (val) {
          clearTimeout(timer);
          resolve(val);
        },
        reject: function (err) {
          clearTimeout(timer);
          reject(err);
        }
      };
      postToHost(payload);
    });
  }

  window.addEventListener("message", function (ev) {
    if (ev.source !== window.parent) return;
    var msg = ev.data;
    if (!msg || typeof msg !== "object" || msg.type !== "jarvis:answer") return;
    var id = msg.id;
    if (id == null || !pending[id]) return;
    var entry = pending[id];
    delete pending[id];
    entry.resolve(msg);
  });

  function read(tool, args) {
    var cleanTool = typeof tool === "string" ? tool : "";
    var cleanArgs = args && typeof args === "object" && !Array.isArray(args) ? args : {};
    return request({
      type: "jarvis:read",
      tool: cleanTool,
      args: cleanArgs
    }).then(function (msg) {
      return {
        ok: Boolean(msg.ok),
        output: typeof msg.output === "string" ? msg.output : "",
        error: typeof msg.error === "string" ? msg.error : "",
        data: msg.data === undefined ? null : msg.data
      };
    });
  }

  function propose(tool, args, summary) {
    var cleanTool = typeof tool === "string" ? tool : "";
    var cleanArgs = args && typeof args === "object" && !Array.isArray(args) ? args : {};
    var cleanSummary = typeof summary === "string" ? summary : "";
    return request({
      type: "jarvis:propose",
      tool: cleanTool,
      args: cleanArgs,
      summary: cleanSummary
    }).then(function (msg) {
      return {
        ok: Boolean(msg.ok),
        decision: typeof msg.decision === "string" ? msg.decision : (msg.ok ? "approve" : "decline"),
        output: typeof msg.output === "string" ? msg.output : "",
        error: typeof msg.error === "string" ? msg.error : "",
        data: msg.data === undefined ? null : msg.data
      };
    });
  }

  var stateApi = Object.freeze({
    get: function () {
      return request({ type: "jarvis:state:get" }).then(function (msg) {
        if (!msg.ok) {
          throw new Error(msg.error || "Could not load view state.");
        }
        var val = msg.state !== undefined ? msg.state : msg.data;
        return val && typeof val === "object" ? val : {};
      });
    },
    set: function (patch) {
      var cleanPatch = patch && typeof patch === "object" && !Array.isArray(patch) ? patch : {};
      return request({
        type: "jarvis:state:set",
        patch: cleanPatch
      }).then(function (msg) {
        if (!msg.ok) {
          throw new Error(msg.error || "Could not save view state.");
        }
        var val = msg.state !== undefined ? msg.state : msg.data;
        return val && typeof val === "object" ? val : {};
      });
    }
  });

  function sendToChat(summary, data) {
    postToHost({
      type: "jarvis:sendToChat",
      summary: typeof summary === "string" ? summary : String(summary || ""),
      data: data === undefined ? null : data
    });
  }

  var sdk = Object.freeze({
    read: read,
    propose: propose,
    state: stateApi,
    sendToChat: sendToChat
  });

  Object.defineProperty(window, "jarvis", {
    value: sdk,
    writable: false,
    configurable: false
  });
})();
""".strip()


def build_sealed_srcdoc(
    html: str,
    *,
    title: str = "Interactive view",
    theme: str = "dark",
    csp: str = MICROAPP_CSP,
) -> str:
    """Wrap *html* in a strict CSP sealed srcdoc with bundled theme CSS and ``window.jarvis``.

    Security invariants:
    * Angle brackets and attribute quotes are escaped in both ``csp`` and ``title``.
    * ``<meta http-equiv="Content-Security-Policy">`` is injected as the very
      first directive in ``<head>`` so no script can execute before CSP applies.
    * ``<base>`` tags in untrusted HTML are stripped (in addition to ``base-uri 'none'``).
    * No daemon bearer token, cookie, ``fetch``, or ``XMLHttpRequest`` is used.
    """
    norm_theme = "light" if str(theme or "").strip().lower() == "light" else "dark"
    safe_csp = escape_html_attr(csp or MICROAPP_CSP)
    safe_title = escape_html_text(title or "Interactive view")
    head_prelude = (
        '<meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{safe_csp}">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{safe_title}</title>"
        f'<style data-ij-theme-bundle="1">{_THEME_CSS}</style>'
        f'<script data-ij-sdk="1">{_SDK_JS}</script>'
    )

    body_src = _BASE_TAG_RX.sub("", str(html or ""))

    m_head = _DOCTYPE_HTML_HEAD_RX.match(body_src)
    if m_head:
        html_tag = m_head.group(1)
        head_tag = m_head.group(2)
        if "data-ij-theme=" not in html_tag.lower():
            html_tag = html_tag[:-1] + f' data-ij-theme="{norm_theme}">'
        rest = body_src[m_head.end():]
        return f"<!DOCTYPE html>\n{html_tag}\n{head_tag}\n{head_prelude}\n{rest}"

    m_html = _DOCTYPE_HTML_ONLY_RX.match(body_src)
    if m_html:
        html_tag = m_html.group(1)
        if "data-ij-theme=" not in html_tag.lower():
            html_tag = html_tag[:-1] + f' data-ij-theme="{norm_theme}">'
        rest = body_src[m_html.end():]
        return f"<!DOCTYPE html>\n{html_tag}\n<head>\n{head_prelude}\n</head>\n{rest}"

    return (
        "<!DOCTYPE html>\n"
        f'<html lang="en" data-ij-theme="{norm_theme}">\n'
        f"<head>\n{head_prelude}\n</head>\n"
        f"<body>\n{body_src}\n</body>\n"
        "</html>"
    )


__all__ = [
    "MICROAPP_CSP",
    "build_sealed_srcdoc",
    "escape_html_attr",
    "escape_html_text",
]
