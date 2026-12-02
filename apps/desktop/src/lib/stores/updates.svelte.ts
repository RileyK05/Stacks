/**
 * App updates: asks the shell whether a newer signed release is out and
 * installs it on request (src-tauri/src/updater.rs, docs/desktop-updates.md).
 *
 * A check contacts github.com, so it's a setting: on by default, at most
 * every few hours on its own, and off means Stacks only checks when you
 * click "Check for updates". Outside the desktop shell (the dev server in a
 * browser) there's nothing to update and every call is a no-op.
 */
import { invoke, isTauri } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import { parseTimestamp, shouldAutoCheck } from '$lib/utils/updates';

export type UpdateInfo = { version: string; current_version: string; notes: string | null };
export type UpdatePhase =
  | 'idle'
  | 'checking'
  | 'current'
  | 'available'
  | 'downloading'
  | 'installing'
  | 'error';

const AUTO_KEY = 'updates-auto';
const LAST_CHECK_KEY = 'updates-last-check';

function read(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function write(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // A disabled localStorage only means the setting won't persist.
  }
}

class Updates {
  phase = $state<UpdatePhase>('idle');
  info = $state<UpdateInfo | null>(null);
  downloaded = $state(0);
  total = $state<number | null>(null);
  error = $state('');
  /** Hidden for the rest of this launch ("Later"); shown again next launch. */
  dismissed = $state(false);
  auto = $state(read(AUTO_KEY) !== '0');
  readonly supported = typeof window !== 'undefined' && isTauri();

  /** The banner shows an update that's out, or one being installed. */
  get showBanner(): boolean {
    if (this.phase === 'downloading' || this.phase === 'installing') return true;
    return this.phase === 'available' && !this.dismissed;
  }

  setAuto(value: boolean): void {
    this.auto = value;
    write(AUTO_KEY, value ? '1' : '0');
  }

  /** On launch: checks quietly if it's on and due. Never shows an error. */
  async autoCheck(now = Date.now()): Promise<void> {
    if (!this.supported) return;
    if (!shouldAutoCheck(this.auto, parseTimestamp(read(LAST_CHECK_KEY)), now)) return;
    await this.check({ quiet: true });
  }

  async check({ quiet = false } = {}): Promise<UpdateInfo | null> {
    if (!this.supported || this.busy) return this.info;
    this.phase = 'checking';
    this.error = '';
    try {
      const info = await invoke<UpdateInfo | null>('update_check');
      write(LAST_CHECK_KEY, String(Date.now()));
      this.info = info;
      this.phase = info ? 'available' : 'current';
      return info;
    } catch (err) {
      // Offline or GitHub unreachable: a quiet check just tries next time.
      this.phase = quiet ? 'idle' : 'error';
      this.error = quiet ? '' : message(err);
      return null;
    }
  }

  /** Downloads, installs and restarts the app; returns only if that failed. */
  async install(): Promise<void> {
    if (!this.supported || this.busy) return;
    this.phase = 'downloading';
    this.downloaded = 0;
    this.total = null;
    this.error = '';
    const stop = await listen<{ downloaded: number; total: number | null }>(
      'update-progress',
      ({ payload }) => {
        this.downloaded = payload.downloaded;
        this.total = payload.total;
        if (payload.total && payload.downloaded >= payload.total) this.phase = 'installing';
      }
    );
    try {
      await invoke('update_install');
    } catch (err) {
      this.phase = 'error';
      this.error = message(err);
    } finally {
      stop();
    }
  }

  get busy(): boolean {
    return this.phase === 'checking' || this.phase === 'downloading' || this.phase === 'installing';
  }
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export const updates = new Updates();
