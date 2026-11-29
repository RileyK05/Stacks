//! Collaborative browser window (`stacks-browser`) with isolated storage and
//! an injected lightweight status + DOM automation harness.
//!
//! Security boundary: like `canvas-signin`, the `stacks-browser` label is omitted
//! from `src-tauri/capabilities/*.json`, so remote pages have zero Tauri IPC
//! access. Cookies stay in their own WebView profile (`stacks-browser` under
//! `app_local_data_dir`) and are only read on demand for the current origin.

use std::fmt::Write as _;
use std::net::IpAddr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};

use serde::{Deserialize, Serialize};
use tauri::webview::PageLoadEvent;
use tauri::{
    AppHandle, Emitter, EventTarget, Manager, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
    WindowEvent,
};

const LABEL: &str = "stacks-browser";
const DEFAULT_WIDTH: f64 = 1080.0;
const DEFAULT_HEIGHT: f64 = 800.0;
const MIN_WIDTH: f64 = 520.0;
const MIN_HEIGHT: f64 = 480.0;
static PAGE_REVISION: AtomicU64 = AtomicU64::new(0);

const HARNESS_JS: &str = r#"(function () {
  if (window.__stacksHarness) return;
  const state = { mode: 'watching', takeover: false };
  window.__stacksState = state;
  const host = document.createElement('div');
  const root = host.attachShadow({ mode: 'closed' });

  function renderPill() {
    if (!document.body) return;
    if (host.parentNode !== document.body) document.body.appendChild(host);
    const palette = {
      watching: { bg: '#1e293b', dot: '#38bdf8', text: 'Stacks · Watching' },
      driving: { bg: '#78350f', dot: '#fbbf24', text: 'Stacks is driving' },
      paused: { bg: '#064e3b', dot: '#34d399', text: 'Paused · You have control' },
    }[state.mode] || { bg: '#1e293b', dot: '#38bdf8', text: 'Stacks · Watching' };

    const pill = document.createElement('div');
    pill.style.cssText =
      'position:fixed;right:14px;bottom:14px;z-index:2147483647;' +
      'display:flex;align-items:center;gap:8px;padding:7px 12px;border-radius:9999px;' +
      'background:' + palette.bg + ';color:#f8fafc;font:600 12px/1.2 system-ui,sans-serif;' +
      'box-shadow:0 8px 24px rgba(0,0,0,.28);border:1px solid rgba(255,255,255,.16);';
    const dot = document.createElement('span');
    dot.style.cssText = 'width:8px;height:8px;border-radius:9999px;background:' + palette.dot + ';';
    pill.append(dot, palette.text);
    if (state.mode === 'driving') {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = 'Take Over';
      btn.style.cssText =
        'margin-left:4px;padding:3px 8px;border-radius:9999px;' +
        'border:1px solid rgba(255,255,255,.35);background:rgba(255,255,255,.14);color:#fff;' +
        'cursor:pointer;font:600 11px/1 system-ui,sans-serif;';
      btn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        state.mode = 'paused';
        state.takeover = true;
        renderPill();
      });
      pill.append(btn);
    }
    root.replaceChildren(pill);
  }

  function triggerHumanTakeover(ev) {
    if (!ev.isTrusted || state.mode !== 'driving') return;
    state.mode = 'paused';
    state.takeover = true;
    renderPill();
  }

  window.addEventListener('mousedown', triggerHumanTakeover, true);
  window.addEventListener('keydown', triggerHumanTakeover, true);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', renderPill, { once: true });
  } else {
    renderPill();
  }

  function isProtectedControl(el) {
    const label = [
      el.innerText || '',
      el.value || '',
      el.getAttribute && (el.getAttribute('aria-label') || ''),
      el.id || '',
      el.name || '',
    ].join(' ');
    return /\b(submit\s+(quiz|exam|test|assignment|answers?|attempt|for\s+grading)|finish\s+attempt|grade\s+now)\b/i.test(label);
  }

  function findTarget(selector, href) {
    if (selector) {
      try {
        const direct = document.querySelector(selector);
        if (direct) return direct;
      } catch (_) {}
    }
    if (href) {
      const anchors = Array.from(document.querySelectorAll('a[href]'));
      const matched = anchors.find((a) => a.href === href || a.getAttribute('href') === href);
      if (matched) return matched;
    }
    return null;
  }

  function flashRing(el, color) {
    const prev = el.style.outline;
    const prevOffset = el.style.outlineOffset;
    el.style.outline = '3px solid ' + color;
    el.style.outlineOffset = '2px';
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    setTimeout(() => {
      el.style.outline = prev;
      el.style.outlineOffset = prevOffset;
    }, 1800);
  }

  window.__stacksHarness = {
    setMode: function (mode) {
      state.mode = mode || 'watching';
      state.takeover = state.mode === 'paused';
      renderPill();
    },
    clickTarget: function (selector, href) {
      if (state.takeover) return;
      const el = findTarget(selector, href);
      if (!(el instanceof HTMLElement) || isProtectedControl(el)) return;
      flashRing(el, '#f59e0b');
      if (el.tagName === 'A' && el.target === '_blank') {
        el.target = '_self';
      }
      setTimeout(() => {
        if (!state.takeover && el.isConnected) el.click();
      }, 150);
    },
    typeTarget: function (selector, text) {
      if (state.takeover) return;
      const el = findTarget(selector, '');
      if (!(el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement)) return;
      if (el.disabled || el.readOnly || el.type === 'file' || isProtectedControl(el)) return;
      flashRing(el, '#f59e0b');
      el.focus();
      const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
      if (setter) setter.call(el, text);
      else el.value = text;
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
    },
    scrollPage: function (direction) {
      if (state.takeover) return;
      const delta = direction === 'up' ? -560 : 560;
      window.scrollBy({ top: delta, behavior: 'smooth' });
    },
    highlightQuote: function (quote) {
      if (!quote || !document.body) return;
      const target = quote.trim().replace(/\s+/g, ' ').toLowerCase();
      if (!target) return;
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
      while (walker.lastChild()) {}
      for (let node = walker.currentNode; node && node !== document.body; node = walker.previousNode()) {
        if (node.matches('script, style, template, noscript')) continue;
        const text = node.innerText;
        if (text && text.replace(/\s+/g, ' ').toLowerCase().includes(target) && node.getClientRects().length) {
          node.style.backgroundColor = 'rgba(251, 191, 36, 0.28)';
          flashRing(node, '#d97706');
          return;
        }
      }
    },
  };
})();"#;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BrowserWindowState {
    pub open: bool,
    pub url: String,
    pub page_revision: u64,
    pub cookie: Option<String>,
    pub pinned: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BrowserDomAction {
    pub kind: String,
    pub selector: Option<String>,
    pub href: Option<String>,
    pub value: Option<String>,
}

fn is_forbidden_ip(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => {
            v4.is_private() || v4.is_loopback() || v4.is_link_local() || v4.is_unspecified()
        }
        IpAddr::V6(v6) => {
            let first = v6.segments()[0];
            v6.is_loopback()
                || v6.is_unspecified()
                || (first & 0xfe00) == 0xfc00
                || (first & 0xffc0) == 0xfe80
        }
    }
}

pub(crate) fn validate_browser_url(raw: &str) -> Result<Url, String> {
    let trimmed = raw.trim();
    let url = Url::parse(trimmed).map_err(|_| format!("{trimmed:?} is not a web address."))?;
    if !matches!(url.scheme(), "http" | "https") {
        return Err("Only http:// and https:// addresses are allowed in Stacks Browser.".into());
    }
    let host = url
        .host_str()
        .ok_or_else(|| "The web address has no host name.".to_string())?
        .to_ascii_lowercase();
    if matches!(
        host.as_str(),
        "localhost" | "localhost.localdomain" | "metadata.google.internal"
    ) || host.ends_with(".local")
        || host.ends_with(".internal")
        || host.ends_with(".localhost")
    {
        return Err("Local network and metadata addresses cannot be opened here.".into());
    }
    if let Ok(ip) = host.trim_matches(['[', ']']).parse::<IpAddr>() {
        if is_forbidden_ip(ip) {
            return Err("Private and loopback IP addresses cannot be opened here.".into());
        }
    }
    Ok(url)
}

pub(crate) fn js_string_literal(value: &str) -> String {
    let mut out = String::with_capacity(value.len() + 2);
    out.push('"');
    for ch in value.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '<' => out.push_str("\\u003c"),
            '>' => out.push_str("\\u003e"),
            '&' => out.push_str("\\u0026"),
            c if (c as u32) < 0x20 || c == '\u{2028}' || c == '\u{2029}' => {
                let _ = write!(out, "\\u{{{:x}}}", c as u32);
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

pub(crate) fn build_action_script(action: &BrowserDomAction) -> Result<String, String> {
    let selector = js_string_literal(action.selector.as_deref().unwrap_or(""));
    let href = js_string_literal(action.href.as_deref().unwrap_or(""));
    let value = js_string_literal(action.value.as_deref().unwrap_or(""));
    match action.kind.as_str() {
        "back" => Ok("window.history.back();".into()),
        "forward" => Ok("window.history.forward();".into()),
        "reload" => Ok("window.location.reload();".into()),
        "click" => Ok(format!(
            "window.__stacksHarness && window.__stacksHarness.clickTarget({selector}, {href});"
        )),
        "type" => Ok(format!(
            "window.__stacksHarness && window.__stacksHarness.typeTarget({selector}, {value});"
        )),
        "scroll" => Ok(format!(
            "window.__stacksHarness && window.__stacksHarness.scrollPage({value});"
        )),
        "highlight" => Ok(format!(
            "window.__stacksHarness && window.__stacksHarness.highlightQuote({value});"
        )),
        "set_mode" => Ok(format!(
            "window.__stacksHarness && window.__stacksHarness.setMode({value});"
        )),
        other => Err(format!("Unsupported browser action: {other}")),
    }
}

fn read_window_state(
    window: &WebviewWindow,
    cookie_url: Option<Url>,
) -> Result<BrowserWindowState, String> {
    let current_url = window.url().map_err(|err| err.to_string())?;
    let pinned = window.is_always_on_top().unwrap_or(false);
    let cookie = cookie_header(window, &current_url, cookie_url);
    Ok(BrowserWindowState {
        open: true,
        url: current_url.to_string(),
        page_revision: PAGE_REVISION.load(Ordering::Relaxed),
        cookie,
        pinned,
    })
}

fn cookie_header(
    window: &WebviewWindow,
    current_url: &Url,
    cookie_url: Option<Url>,
) -> Option<String> {
    cookie_url
        .filter(|url| url.origin() == current_url.origin())
        .and_then(|url| window.cookies_for_url(url).ok())
        .and_then(|cookies| {
            let mut header = String::new();
            for cookie in cookies {
                if !header.is_empty() {
                    header.push_str("; ");
                }
                let _ = write!(header, "{}={}", cookie.name(), cookie.value());
            }
            (!header.is_empty()).then_some(header)
        })
}

fn notify_browser_changed(app: &AppHandle) {
    let _ = app.emit_to(
        EventTarget::webview_window("main"),
        "browser-window-changed",
        (),
    );
}

fn bring_forward(window: &WebviewWindow) -> Result<(), String> {
    window.show().map_err(|err| err.to_string())?;
    window.unminimize().map_err(|err| err.to_string())?;
    window.set_focus().map_err(|err| err.to_string())
}

#[tauri::command]
pub async fn browser_open(app: AppHandle, url: String) -> Result<(), String> {
    static OPEN_LOCK: OnceLock<Mutex<()>> = OnceLock::new();
    let _guard = OPEN_LOCK
        .get_or_init(|| Mutex::new(()))
        .lock()
        .map_err(|err| err.to_string())?;

    if let Some(window) = app.get_webview_window(LABEL) {
        return bring_forward(&window);
    }

    let target = validate_browser_url(&url)?;
    let profile = app
        .path()
        .app_local_data_dir()
        .map_err(|err| err.to_string())?
        .join("stacks-browser");
    let window = WebviewWindowBuilder::new(&app, LABEL, WebviewUrl::External(target))
        .title("Stacks Browser")
        .inner_size(DEFAULT_WIDTH, DEFAULT_HEIGHT)
        .min_inner_size(MIN_WIDTH, MIN_HEIGHT)
        .center()
        .resizable(true)
        .data_directory(profile)
        .initialization_script(HARNESS_JS)
        .on_page_load(|window, payload| {
            if payload.event() == PageLoadEvent::Finished {
                PAGE_REVISION.fetch_add(1, Ordering::Relaxed);
                notify_browser_changed(window.app_handle());
            }
        })
        .build()
        .map_err(|err| err.to_string())?;
    let app = app.clone();
    window.on_window_event(move |event| {
        if matches!(event, WindowEvent::Destroyed) {
            notify_browser_changed(&app);
        }
    });
    bring_forward(&window)
}

#[tauri::command]
pub async fn browser_navigate(app: AppHandle, url: String) -> Result<(), String> {
    let target = validate_browser_url(&url)?;
    let window = app
        .get_webview_window(LABEL)
        .ok_or_else(|| "Open the Stacks Browser window first.".to_string())?;
    window.navigate(target).map_err(|err| err.to_string())
}

#[tauri::command]
pub async fn browser_state(
    app: AppHandle,
    cookie_url: Option<String>,
) -> Result<BrowserWindowState, String> {
    let Some(window) = app.get_webview_window(LABEL) else {
        return Ok(BrowserWindowState {
            open: false,
            url: String::new(),
            page_revision: 0,
            cookie: None,
            pinned: false,
        });
    };
    let cookie_url = cookie_url
        .as_deref()
        .map(validate_browser_url)
        .transpose()?;
    read_window_state(&window, cookie_url)
}

#[tauri::command]
pub async fn browser_prepare_step(app: AppHandle, url: String) -> Result<Option<String>, String> {
    let target = validate_browser_url(&url)?;
    let window = app
        .get_webview_window(LABEL)
        .ok_or_else(|| "Open the Stacks Browser window first.".to_string())?;
    let current_url = window.url().map_err(|err| err.to_string())?;
    window
        .eval("window.__stacksHarness?.setMode('driving');")
        .map_err(|err| err.to_string())?;
    Ok(cookie_header(&window, &current_url, Some(target)))
}

#[tauri::command]
pub async fn browser_act(app: AppHandle, action: BrowserDomAction) -> Result<(), String> {
    let window = app
        .get_webview_window(LABEL)
        .ok_or_else(|| "Open the Stacks Browser window first.".to_string())?;
    let script = build_action_script(&action)?;
    window.eval(&script).map_err(|err| err.to_string())
}

#[tauri::command]
pub async fn browser_pin(app: AppHandle, pinned: bool) -> Result<(), String> {
    let window = app
        .get_webview_window(LABEL)
        .ok_or_else(|| "Open the Stacks Browser window first.".to_string())?;
    window
        .set_always_on_top(pinned)
        .map_err(|err| err.to_string())
}

#[tauri::command]
pub async fn browser_close(app: AppHandle) -> Result<(), String> {
    if let Some(window) = app.get_webview_window(LABEL) {
        window.close().map_err(|err| err.to_string())?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{build_action_script, js_string_literal, validate_browser_url, BrowserDomAction};

    #[test]
    fn validates_public_web_urls_only() {
        assert!(validate_browser_url("https://en.wikipedia.org/wiki/Cell_(biology)").is_ok());
        assert!(validate_browser_url("http://arxiv.org/abs/2401.00001").is_ok());
        assert!(validate_browser_url("file:///etc/passwd").is_err());
        assert!(validate_browser_url("javascript:alert(1)").is_err());
        assert!(validate_browser_url("http://localhost:8080").is_err());
        assert!(validate_browser_url("http://127.0.0.1:8000").is_err());
        assert!(validate_browser_url("http://169.254.169.254/latest").is_err());
        assert!(validate_browser_url("http://10.0.0.5/").is_err());
    }

    #[test]
    fn escapes_js_strings_and_builds_harness_scripts() {
        assert_eq!(
            js_string_literal(r#"a"b<c>\n"#),
            r#""a\"b\u003cc\u003e\\n""#
        );
        let script = build_action_script(&BrowserDomAction {
            kind: "click".into(),
            selector: Some(r#"[id="btn"]"#.into()),
            href: Some("https://example.edu/next".into()),
            value: None,
        })
        .unwrap();
        assert!(script.contains("clickTarget"));
        assert!(script.contains("https://example.edu/next"));
        assert!(build_action_script(&BrowserDomAction {
            kind: "unknown".into(),
            selector: None,
            href: None,
            value: None,
        })
        .is_err());
    }
}
