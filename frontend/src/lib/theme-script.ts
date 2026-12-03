import { STORAGE_KEYS } from "./storage";

/**
 * Runs in <head> before the body renders: the stored choice wins, otherwise the system
 * preference decides. Kept dependency free and wrapped in try/catch because it executes
 * outside React, where a thrown error would be unhandled.
 */
export const THEME_INIT_SCRIPT = `(function(){try{var t=localStorage.getItem(${JSON.stringify(
  STORAGE_KEYS.theme,
)});if(t!=="light"&&t!=="dark"){t=matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light"}document.documentElement.dataset.theme=t}catch(e){document.documentElement.dataset.theme="light"}})()`;
