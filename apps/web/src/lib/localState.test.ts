import assert from 'node:assert/strict';
import { test } from 'node:test';
import { claimLocalState, clearLocalState, OWNER_KEY, SIGNED_OUT, type LocalStores } from './localState';

class MemoryStorage implements Storage {
  private items = new Map<string, string>();
  get length(): number {
    return this.items.size;
  }
  clear(): void {
    this.items.clear();
  }
  getItem(key: string): string | null {
    return this.items.get(key) ?? null;
  }
  key(index: number): string | null {
    return [...this.items.keys()][index] ?? null;
  }
  removeItem(key: string): void {
    this.items.delete(key);
  }
  setItem(key: string, value: string): void {
    this.items.set(key, value);
  }
}

function stores(): LocalStores & { dropped: string[] } {
  const dropped: string[] = [];
  return {
    local: new MemoryStorage(),
    session: new MemoryStorage(),
    deleteDatabase: async (name) => {
      dropped.push(name);
    },
    dropped
  };
}

test('signing out wipes everything this browser kept, except the theme', async () => {
  const s = stores();
  s.local.setItem('theme', 'dark');
  s.local.setItem('stacks.recent-courses', '[{"id":"c1","name":"BIOL 201"}]');
  s.local.setItem('stacks-panel:c1', '{}');
  s.local.setItem(OWNER_KEY, 'account-a');
  s.session.setItem('stacks.assistant-dock', '{"open":true}');
  await clearLocalState(s);
  assert.equal(s.local.getItem('theme'), 'dark');
  assert.equal(s.local.getItem(OWNER_KEY), SIGNED_OUT);
  assert.equal(s.local.length, 2);
  assert.equal(s.session.length, 0);
  assert.deepEqual(s.dropped, ['stacks-artifact-recovery']);
});

test('the first account on a browser keeps what was there', () => {
  const s = stores();
  s.local.setItem('stacks.recent-courses', '[]');
  assert.equal(claimLocalState('account-a', s), false);
  assert.equal(s.local.getItem(OWNER_KEY), 'account-a');
  assert.equal(s.local.getItem('stacks.recent-courses'), '[]');
});

test('the same account returning keeps its state', () => {
  const s = stores();
  claimLocalState('account-a', s);
  s.local.setItem('stacks.recent-courses', '[{"id":"c1"}]');
  assert.equal(claimLocalState('account-a', s), false);
  assert.equal(s.local.getItem('stacks.recent-courses'), '[{"id":"c1"}]');
  assert.deepEqual(s.dropped, []);
});

test('a different account never sees the previous account’s leftovers', () => {
  const s = stores();
  claimLocalState('account-a', s);
  s.local.setItem('stacks.recent-courses', '[{"id":"c1","name":"Private course"}]');
  s.session.setItem('stacks.assistant-dock', '{"threadId":"t1"}');
  assert.equal(claimLocalState('account-b', s), true, 'the page read them already, so it reloads');
  assert.equal(s.local.getItem('stacks.recent-courses'), null);
  assert.equal(s.session.length, 0);
  assert.equal(s.local.getItem(OWNER_KEY), 'account-b');
  assert.deepEqual(s.dropped, ['stacks-artifact-recovery']);
});

test('a write that lands after sign-out is wiped at the next sign-in', async () => {
  const s = stores();
  claimLocalState('account-a', s);
  await clearLocalState(s);
  // An editor's unload handler saves its draft after the wipe.
  s.local.setItem('stacks-panel:c1', '{"tabs":["private"]}');
  assert.equal(claimLocalState('account-b', s), true);
  assert.equal(s.local.getItem('stacks-panel:c1'), null);
  assert.equal(s.dropped.length, 2, 'the recovery database is dropped again');
});

test('after a clean sign-out the next sign-in needs no reload', async () => {
  const s = stores();
  claimLocalState('account-a', s);
  await clearLocalState(s);
  assert.equal(claimLocalState('account-a', s), false);
  assert.equal(s.local.getItem(OWNER_KEY), 'account-a');
});

test('storage that throws is treated as storage that kept nothing', async () => {
  const blocked = {
    get local(): Storage {
      throw new DOMException('blocked', 'SecurityError');
    },
    get session(): Storage {
      throw new DOMException('blocked', 'SecurityError');
    },
    deleteDatabase: async () => {}
  } as LocalStores;
  await clearLocalState(blocked);
  assert.equal(claimLocalState('account-a', blocked), false);
});
