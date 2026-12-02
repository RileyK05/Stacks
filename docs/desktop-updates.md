# Desktop releases and updates

The desktop app ships in versions, not from every push: only when you
release one. Installed copies then update themselves.

## Releasing a version

1. `python -m scripts.set_version X.Y.Z`, and give the version its section
   in CHANGELOG.md (`tests/test_version.py` checks both).
2. Commit, push `main`, then tag and push the tag:
   `git tag vX.Y.Z && git push origin vX.Y.Z`.
3. `.github/workflows/release.yml` runs: the full CI gate on Windows, macOS
   and Linux, then each system builds its installers, then one job makes a
   **draft** release with every installer, the CHANGELOG section as notes,
   and `latest.json`.
4. Check the draft, then **publish** it. Installed copies only see an update
   once it's published.

Ordinary pushes and pull requests run the backend checks on Linux only,
without the desktop shell. To run the full set by hand: Actions → CI → Run workflow, tick
"all_platforms". Actions → Release → Run workflow builds installers as
workflow artifacts without releasing anything.

## How an installed app updates

```
app starts ──► GET github.com/RileyK05/Stacks/releases/latest/download/latest.json
                  │  (the newest *published* release; drafts don't count)
                  ▼
           newer version?  ── no ──► nothing happens
                  │ yes
                  ▼
   banner: "Stacks X.Y.Z is available"  [Later] [Restart to update]
                  │
                  ▼
   download this system's file ─► check its signature against the public
   key built into the app ─► stop the backend ─► install ─► restart
```

- **What's checked, and when.** On launch, at most every six hours, if
  "Check for updates automatically" is on (Settings → Updates, on by
  default). It asks github.com for the newest release; nothing about the
  library is sent. "Check for updates" checks right away.
- **Per system.** Windows installs from the NSIS installer itself (a
  progress window, no admin prompt: Stacks installs per user). macOS
  replaces the app from `Stacks_X.Y.Z_aarch64.app.tar.gz`. Linux updates
  the AppImage; the `.deb` can't update itself, so `.deb` users install the
  new one.
- **The library is untouched.** It lives in the data folder, not in the
  app's install folder, and migrations run as usual when the new backend
  starts.
- **Code:** `src-tauri/src/updater.rs` (check and install, as two commands;
  the webview gets no updater permissions of its own),
  `src/lib/stores/updates.svelte.ts`, `UpdateBanner.svelte`,
  `settings/UpdatesCard.svelte`. The release side:
  `scripts/build_desktop.py` (signs when the key is present, `--collect`),
  `scripts/updater_manifest.py` (writes `latest.json`).

## The signing key

Updates are signed with a minisign key pair made by `tauri signer generate`.
This is not Apple or Microsoft code signing: it's free, and it only proves
an update came from whoever holds the key, so a hijacked download can't
install itself.

- **Public key:** in `apps/desktop/src-tauri/tauri.conf.json`
  (`plugins.updater.pubkey`). Built into every copy.
- **Private key:** `~/.tauri/stacks-updater.key` on the machine that made it,
  encrypted with the password in `~/.tauri/stacks-updater.password`. The
  release workflow signs with two repository secrets,
  `TAURI_SIGNING_PRIVATE_KEY` and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`. A tag
  build fails if either is missing, so a release can never go out that
  installed copies can't verify.
- **The password isn't optional.** `tauri build` treats an empty password as
  "ask", and stops at a prompt nobody can answer; `build_desktop` refuses to
  start without one instead.

**Keep a copy of the private key and its password somewhere safe (a
password manager).**
If it's lost, installed copies refuse every update signed with a new key,
and everyone has to download a new version by hand once. If it leaks,
someone could sign an update: make a new key, release a version with the
new public key, and replace the secret.

To set or replace the secrets:

```powershell
Get-Content -Raw $HOME\.tauri\stacks-updater.key | gh secret set TAURI_SIGNING_PRIVATE_KEY --repo RileyK05/Stacks
Get-Content -Raw $HOME\.tauri\stacks-updater.password | gh secret set TAURI_SIGNING_PRIVATE_KEY_PASSWORD --repo RileyK05/Stacks
```

## Local builds

`python -m scripts.build_desktop` without the key builds unsigned
installers with no update files, fine for trying a build. With the key:

```powershell
$env:TAURI_SIGNING_PRIVATE_KEY = Get-Content -Raw $HOME\.tauri\stacks-updater.key
$env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = Get-Content -Raw $HOME\.tauri\stacks-updater.password
.venv/Scripts/python -m scripts.build_desktop --collect dist
```

Copies installed before updates existed (0.3.1 and earlier) have no
updater: they need the first version with it downloaded by hand once.
