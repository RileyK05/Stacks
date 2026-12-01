// What this browser keeps between visits: recently opened courses, panel
// layouts, the assistant panel's open thread, and unsaved-edit recovery
// (IndexedDB). All of it belongs to one account. A browser can be shared,
// so it is wiped on sign-out, and when a different account signs in on the
// same browser (the previous one may have closed the tab without signing
// out). The theme is a device preference and stays.
//
// Sign-out leaves a "signed out" marker where the owner was. A store can
// still write as the page unloads (an editor saving its draft on
// `pagehide`); whatever lands after the wipe then belongs to nobody, and the
// next sign-in wipes it before anything reads it.

export const OWNER_KEY = 'stacks.account';
export const SIGNED_OUT = '!signed-out';
const KEEP = new Set(['theme', OWNER_KEY]);
const RECOVERY_DB = 'stacks-artifact-recovery';
const DELETE_WAIT_MS = 1500;

export interface LocalStores {
  local: Storage;
  session: Storage;
  /** Resolves once the database is gone, or the browser gives up on it. */
  deleteDatabase: (name: string) => Promise<void>;
}

function deleteIndexedDb(name: string): Promise<void> {
  if (typeof indexedDB === 'undefined') return Promise.resolve();
  return new Promise((resolve) => {
    const request = indexedDB.deleteDatabase(name);
    request.onsuccess = request.onerror = request.onblocked = () => resolve();
    // A connection that never closes blocks the deletion; don't hold sign-out on it.
    setTimeout(resolve, DELETE_WAIT_MS);
  });
}

/** The browser's stores, or null where touching them throws (storage
 * blocked, an embedded third-party context) or they don't exist. */
function browserStores(): LocalStores | null {
  try {
    if (typeof localStorage === 'undefined' || typeof sessionStorage === 'undefined') return null;
    return { local: localStorage, session: sessionStorage, deleteDatabase: deleteIndexedDb };
  } catch {
    return null;
  }
}

function leftovers(stores: LocalStores): boolean {
  for (let index = 0; index < stores.local.length; index += 1) {
    const key = stores.local.key(index);
    if (key !== null && !KEEP.has(key)) return true;
  }
  return stores.session.length > 0;
}

function wipe(stores: LocalStores): Promise<void> {
  const doomed: string[] = [];
  for (let index = 0; index < stores.local.length; index += 1) {
    const key = stores.local.key(index);
    if (key !== null && !KEEP.has(key)) doomed.push(key);
  }
  for (const key of doomed) stores.local.removeItem(key);
  stores.session.clear();
  return stores.deleteDatabase(RECOVERY_DB);
}

/** Sign-out: wipe the account's state and mark the browser signed out.
 * Never throws; storage that can't be reached kept nothing either. */
export async function clearLocalState(stores: LocalStores | null = browserStores()): Promise<void> {
  if (!stores) return;
  try {
    stores.local.setItem(OWNER_KEY, SIGNED_OUT);
    await wipe(stores);
  } catch {
    // Storage disabled part-way: nothing more can be done from here.
  }
}

/** Call once the signed-in account is known, before anything reads local
 * state. Returns true when state from another account (or written after a
 * sign-out) was already loaded into this page, which then needs a reload. */
export function claimLocalState(accountId: string, stores: LocalStores | null = browserStores()): boolean {
  if (!stores) return false;
  try {
    const owner = stores.local.getItem(OWNER_KEY);
    if (owner === accountId) return false;
    const stale = owner !== null && leftovers(stores);
    if (owner !== null) void wipe(stores);
    stores.local.setItem(OWNER_KEY, accountId);
    return stale;
  } catch {
    return false;
  }
}
