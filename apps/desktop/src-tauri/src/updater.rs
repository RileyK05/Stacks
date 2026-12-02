//! Updates: the app checks the newest published GitHub release for a newer
//! version and, when the user says so, installs it and restarts.
//!
//! The release's `latest.json` (scripts/updater_manifest.py) names the
//! version and each system's update file with its signature. The updater
//! plugin downloads the file and installs it only if the signature matches
//! the public key in tauri.conf.json, so a tampered download is refused
//! (docs/desktop-updates.md).
//!
//! The webview gets these two commands, not the plugin's own permissions:
//! it can ask "is there an update?" and "install it", nothing else (it can't
//! point the updater at another address or install an arbitrary file).

use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_updater::UpdaterExt;

use crate::library::BackendCell;

#[derive(Serialize)]
pub struct UpdateInfo {
    version: String,
    current_version: String,
    notes: Option<String>,
}

#[derive(Clone, Serialize)]
struct Progress {
    downloaded: u64,
    total: Option<u64>,
}

async fn find(app: &AppHandle) -> Result<Option<tauri_plugin_updater::Update>, String> {
    let updater = app.updater().map_err(|e| e.to_string())?;
    updater
        .check()
        .await
        .map_err(|e| format!("Couldn't check for updates: {e}"))
}

#[tauri::command]
pub async fn update_check(app: AppHandle) -> Result<Option<UpdateInfo>, String> {
    Ok(find(&app).await?.map(|update| UpdateInfo {
        version: update.version.clone(),
        current_version: update.current_version.clone(),
        notes: update.body.clone(),
    }))
}

/// Downloads the update (progress as `update-progress` events), then stops
/// the backend and installs. The backend goes down only after the download
/// is verified: until then the app keeps working. It has to go before the
/// install because the installer replaces its files, and Windows can't
/// overwrite a running program. On Windows the installer takes over and
/// relaunches the app itself; on macOS and Linux the app restarts here.
#[tauri::command]
pub async fn update_install(app: AppHandle) -> Result<(), String> {
    let update = find(&app)
        .await?
        .ok_or("Stacks is already up to date.")?;
    let mut downloaded = 0u64;
    let events = app.clone();
    let bytes = update
        .download(
            move |chunk, total| {
                downloaded += chunk as u64;
                let _ = events.emit("update-progress", Progress { downloaded, total });
            },
            || {},
        )
        .await
        .map_err(|e| format!("Couldn't download the update: {e}"))?;

    // Stopping waits for the backend to exit: off the async runtime.
    let stopping = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        if let Some(cell) = stopping.try_state::<BackendCell>() {
            if let Ok(backend) = cell.current() {
                backend.shutdown();
            }
        }
    })
    .await
    .map_err(|e| e.to_string())?;

    // On Windows a successful install ends this process here (the installer
    // relaunches the app). If installing fails, the version already
    // installed is still in place, and a restart brings its backend back.
    if let Err(error) = update.install(bytes) {
        eprintln!("installing the update failed: {error}");
    }
    app.restart();
}
