/**
 * Minimal key-value storage. The browser implementation wraps localStorage and never
 * throws: private browsing modes and blocked storage degrade to "nothing is remembered".
 */

export interface KeyValueStore {
  get(key: string): string | null;
  set(key: string, value: string): void;
  remove(key: string): void;
}

export const STORAGE_KEYS = {
  sessionId: "nimbus.session_id",
  theme: "nimbus.theme",
  drawerOpen: "nimbus.drawer_open",
} as const;

export function createMemoryStorage(initial: Record<string, string> = {}): KeyValueStore {
  const values = new Map(Object.entries(initial));
  return {
    get: (key) => values.get(key) ?? null,
    set: (key, value) => {
      values.set(key, value);
    },
    remove: (key) => {
      values.delete(key);
    },
  };
}

export function createBrowserStorage(): KeyValueStore {
  const guarded = <T>(action: (storage: Storage) => T, fallback: T): T => {
    try {
      return typeof window === "undefined" ? fallback : action(window.localStorage);
    } catch {
      return fallback;
    }
  };
  return {
    get: (key) => guarded((storage) => storage.getItem(key), null),
    set: (key, value) => guarded((storage) => storage.setItem(key, value), undefined),
    remove: (key) => guarded((storage) => storage.removeItem(key), undefined),
  };
}
