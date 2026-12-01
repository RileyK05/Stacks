import { auth } from '$lib/api';
import { claimLocalState, clearLocalState } from '$lib/localState';

// Who is signed in, loaded once by the app layout. The session itself is an
// HttpOnly cookie the page can't read; `/api/auth/me` is how it finds out.

export interface Me {
  account_id: string;
  email: string;
  tier: string;
  email_verified: boolean;
}

let me = $state<Me | null>(null);

export function currentAccount(): Me | null {
  return me;
}

export async function loadAccount(): Promise<Me> {
  const { data } = await auth.GET('/me');
  // Another account's recents and unsaved edits may still be in this
  // browser. They are wiped before anything renders, and the page reloads so
  // nothing already read into memory survives either.
  if (claimLocalState(data!.account_id)) {
    location.reload();
    return new Promise<Me>(() => {});
  }
  me = data!;
  return me;
}

/** Ends the session here and on the server, then leaves through a full page
 * load, so no store keeps the previous account's data in memory. */
export async function signOut(): Promise<void> {
  try {
    await auth.POST('/logout');
  } catch {
    // The server session may already be gone; this browser still forgets it.
  } finally {
    await clearLocalState();
    me = null;
    location.assign('/login');
  }
}

/** The session ended elsewhere (a password change): forget this browser's
 * copy of the account. The caller leaves the page. */
export async function forgetAccount(): Promise<void> {
  await clearLocalState();
  me = null;
}
