/**
 * Light and dark themes. The active theme is the `data-theme` attribute on <html>, which
 * the colour tokens in globals.css key off. An inline script in the root layout sets it
 * before first paint, so a reload never flashes the wrong theme.
 */

import { useSyncExternalStore } from "react";

import { createBrowserStorage, STORAGE_KEYS, type KeyValueStore } from "./storage";

export type Theme = "light" | "dark";

/**
 * Runs in <head> before the body renders: the stored choice wins, otherwise the system
 * preference decides. Kept dependency free and wrapped in try/catch because it executes
 * outside React, where a thrown error would be unhandled.
 */
export const THEME_INIT_SCRIPT = `(function(){try{var t=localStorage.getItem(${JSON.stringify(
  STORAGE_KEYS.theme,
)});if(t!=="light"&&t!=="dark"){t=matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light"}document.documentElement.dataset.theme=t}catch(e){document.documentElement.dataset.theme="light"}})()`;

const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function readTheme(): Theme {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

export function setTheme(theme: Theme, storage: KeyValueStore = createBrowserStorage()): void {
  document.documentElement.dataset.theme = theme;
  storage.set(STORAGE_KEYS.theme, theme);
  for (const listener of listeners) {
    listener();
  }
}

/** The active theme. Renders as light on the server and corrects itself on hydration. */
export function useTheme(): Theme {
  return useSyncExternalStore(subscribe, readTheme, () => "light");
}
