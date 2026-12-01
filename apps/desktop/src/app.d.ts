// See https://svelte.dev/docs/kit/types#app.d.ts
declare global {
  namespace App {
    /** The place a page keeps for Back/Forward (`$lib/utils/navigation`). */
    interface PageState {
      tab?: string;
      chat?: string | null;
      ask?: string | null;
      q?: string;
    }
  }
}

export {};
