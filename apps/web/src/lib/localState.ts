// What this browser keeps between visits: recently opened courses, panel
// layouts, the assistant panel's open thread, and unsaved-edit recovery
// (IndexedDB). All of it belongs to one account. A browser can be shared,
// so it is wiped on sign-out, and when a different account signs in on the
// same browser (the previous one may have closed the tab without signing
// out). The theme is a device preference and stays.

export const OWNER_KEY = 'stacks.account';
const KEEP = new Set(['theme']);
const RECOVERY_DB = 'stacks-artifact-recovery';

export interface LocalStores {
  local: Storage;
  session: Storage;
  deleteDatabase: (name: string) => void;
}

function browserStores(): LocalStores | null {
  if (typeof localStorage === 'undefined') return null;
  return {
    local: localStorage,
    session: sessionStorage,
    deleteDatabase: (name) => {
      if (typeof indexedDB !== 'undefined') indexedDB.deleteDatabase(name);
    }
  };
}

export function clearLocalState(stores: LocalStores | null = browserStores()): void {
  if (!stores) return;
  try {
    const doomed: string[] = [];
    for (let index = 0; index < stores.local.length; index += 1) {
      const key = stores.local.key(index);
      if (key !== null && !KEEP.has(key)) doomed.push(key);
    }
    for (const key of doomed) stores.local.removeItem(key);
    stores.session.clear();
    stores.deleteDatabase(RECOVERY_DB);
  } catch {
    // Storage can be disabled (private mode): then nothing was kept either.
  }
}

/** Call once the signed-in account is known. Returns true when another
 * account's leftovers were wiped, so the caller can drop in-memory copies. */
export function claimLocalState(accountId: string, stores: LocalStores | null = browserStores()): boolean {
  if (!stores) return false;
  try {
    const owner = stores.local.getItem(OWNER_KEY);
    if (owner === accountId) return false;
    const foreign = owner !== null;
    if (foreign) clearLocalState(stores);
    stores.local.setItem(OWNER_KEY, accountId);
    return foreign;
  } catch {
    return false;
  }
}
