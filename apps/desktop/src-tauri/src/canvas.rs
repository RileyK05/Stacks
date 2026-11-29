//! Signing in to Canvas without an access token.
//!
//! Schools can turn off personal access tokens. Canvas's own pages call its
//! REST API with the browser session instead, so Stacks does the same: it
//! opens the school's Canvas in a window of its own, the student signs in
//! there (SSO, two-factor, whatever the school uses; Stacks never sees the
//! password), and the shell then reads that window's Canvas cookies for the
//! backend's read-only client.
//!
//! The window shows a remote site, so it gets nothing of Stacks: its label
//! is in no capability file, so its page can call no command, and it keeps
//! its cookies in its own WebView2 profile (`canvas-signin` under the app's
//! local data), apart from the library window's. The profile persists, so a
//! later "sign in again" is often one click while the school's SSO session
//! lasts.

use tauri::{AppHandle, Manager, Url, WebviewUrl, WebviewWindowBuilder};

const LABEL: &str = "canvas-signin";

/// The Canvas site's origin, or why the address is refused. HTTPS only (a
/// session cookie must not travel in the clear); plain http is allowed for
/// localhost, for development.
fn canvas_origin(host: &str) -> Result<Url, String> {
    let url = Url::parse(host.trim()).map_err(|_| format!("{host:?} is not a web address"))?;
    let local = matches!(url.host_str(), Some("localhost" | "127.0.0.1"));
    if url.scheme() != "https" && !(url.scheme() == "http" && local) {
        return Err("Canvas must be reached over https".into());
    }
    if url.host_str().is_none() {
        return Err(format!("{host:?} has no host"));
    }
    let mut origin = url.clone();
    origin.set_path("/");
    origin.set_query(None);
    origin.set_fragment(None);
    Ok(origin)
}

/// Open (or bring forward) the sign-in window on the school's Canvas.
///
/// `async`: building a webview, or reading its cookies, from a synchronous
/// command deadlocks WebView2 on Windows (tauri-apps/wry#583).
#[tauri::command]
pub async fn canvas_sign_in(app: AppHandle, host: String) -> Result<(), String> {
    let origin = canvas_origin(&host)?;
    if let Some(window) = app.get_webview_window(LABEL) {
        window.navigate(origin).map_err(|error| error.to_string())?;
        window.unminimize().map_err(|error| error.to_string())?;
        return window.set_focus().map_err(|error| error.to_string());
    }
    let profile = app
        .path()
        .app_local_data_dir()
        .map_err(|error| error.to_string())?
        .join("canvas-signin");
    let window = WebviewWindowBuilder::new(&app, LABEL, WebviewUrl::External(origin))
        .title("Sign in to Canvas")
        .inner_size(980.0, 760.0)
        .min_inner_size(480.0, 520.0)
        .center()
        .data_directory(profile)
        .build()
        .map_err(|error| error.to_string())?;
    window.set_focus().map_err(|error| error.to_string())
}

/// The sign-in window's cookies for the Canvas site, as one `Cookie` header
/// value. The caller hands it to the backend, which checks it with Canvas
/// before keeping it.
#[tauri::command]
pub async fn canvas_session(app: AppHandle, host: String) -> Result<String, String> {
    let origin = canvas_origin(&host)?;
    let window = app
        .get_webview_window(LABEL)
        .ok_or_else(|| "Open the Canvas sign-in window first.".to_string())?;
    let cookies = window
        .cookies_for_url(origin)
        .map_err(|error| error.to_string())?;
    let header = cookies
        .iter()
        .map(|cookie| format!("{}={}", cookie.name(), cookie.value()))
        .collect::<Vec<_>>()
        .join("; ");
    if header.is_empty() {
        return Err("Canvas has not signed you in yet. Finish signing in, then try again.".into());
    }
    Ok(header)
}

#[tauri::command]
pub async fn close_canvas_sign_in(app: AppHandle) -> Result<(), String> {
    if let Some(window) = app.get_webview_window(LABEL) {
        window.close().map_err(|error| error.to_string())?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::canvas_origin;

    #[test]
    fn only_an_https_canvas_origin_is_accepted() {
        assert_eq!(
            canvas_origin("https://canvas.example.edu/courses/1?x=2").unwrap().as_str(),
            "https://canvas.example.edu/"
        );
        assert!(canvas_origin("http://localhost:3000").is_ok());
        assert!(canvas_origin("http://canvas.example.edu").is_err());
        assert!(canvas_origin("file:///C:/x").is_err());
        assert!(canvas_origin("canvas.example.edu").is_err());
    }
}
