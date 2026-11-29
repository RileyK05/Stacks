import { invoke, isTauri } from '@tauri-apps/api/core';
import { listen, type UnlistenFn } from '@tauri-apps/api/event';

export interface NativeBrowserState {
  open: boolean;
  url: string;
  pageRevision: number;
  cookie: string | null;
  pinned: boolean;
}

export interface NativeBrowserAction {
  kind: 'back' | 'forward' | 'reload' | 'click' | 'type' | 'scroll' | 'highlight' | 'set_mode';
  selector?: string | null;
  href?: string | null;
  value?: string | null;
}

const CLOSED_STATE: NativeBrowserState = {
  open: false,
  url: '',
  pageRevision: 0,
  cookie: null,
  pinned: false
};

export function nativeBrowserSupported(): boolean {
  return isTauri();
}

export async function openNativeBrowser(url: string): Promise<void> {
  if (!isTauri()) return;
  await invoke('browser_open', { url });
}

export async function navigateNativeBrowser(url: string): Promise<void> {
  if (!isTauri()) return;
  await invoke('browser_navigate', { url });
}

export async function getNativeBrowserState(cookieUrl?: string): Promise<NativeBrowserState> {
  if (!isTauri()) return CLOSED_STATE;
  return invoke<NativeBrowserState>('browser_state', { cookieUrl: cookieUrl ?? null });
}

export function onNativeBrowserChanged(callback: () => void): Promise<UnlistenFn> {
  return listen('browser-window-changed', callback, { target: 'main' });
}

export async function prepareNativeBrowserStep(url: string): Promise<string | null> {
  if (!isTauri()) return null;
  return invoke<string | null>('browser_prepare_step', { url });
}

export async function actInNativeBrowser(action: NativeBrowserAction): Promise<void> {
  if (!isTauri()) return;
  await invoke('browser_act', {
    action: {
      kind: action.kind,
      selector: action.selector ?? null,
      href: action.href ?? null,
      value: action.value ?? null
    }
  });
}

export async function pinNativeBrowser(pinned: boolean): Promise<void> {
  if (!isTauri()) return;
  await invoke('browser_pin', { pinned });
}

export async function closeNativeBrowser(): Promise<void> {
  if (!isTauri()) return;
  await invoke('browser_close');
}
