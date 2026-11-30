import { auth } from '$lib/api';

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
  me = data!;
  return me;
}

export function forgetAccount(): void {
  me = null;
}
