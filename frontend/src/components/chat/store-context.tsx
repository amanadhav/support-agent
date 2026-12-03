"use client";

import { createContext, useContext, useState, type ReactNode } from "react";
import { useStore } from "zustand";

import { getApiClient } from "@/lib/api";
import { createBrowserStorage } from "@/lib/storage";
import { createChatStore, type ChatStore, type ChatStoreApi } from "@/state/store";

const DESKTOP_DRAWER_QUERY = "(min-width: 1024px)";

const StoreContext = createContext<ChatStoreApi | null>(null);

/** Phones start with the drawer closed. A stored choice wins everywhere else. */
function drawerStartsOpen(preference: boolean | null): boolean {
  if (preference !== null) {
    return preference && window.matchMedia(DESKTOP_DRAWER_QUERY).matches;
  }
  return false;
}

function createBrowserStore(): ChatStoreApi {
  return createChatStore({
    api: getApiClient(),
    storage: createBrowserStorage(),
    drawerStartsOpen,
    onSkipped: (reason) => console.warn(`Skipped a stream frame: ${reason}`),
  });
}

/** Owns the chat store for the page. Pass a store to inject one (tests). */
export function ChatStoreProvider({ children, store }: { children: ReactNode; store?: ChatStoreApi }) {
  const [created] = useState(() => store ?? createBrowserStore());
  return <StoreContext value={created}>{children}</StoreContext>;
}

export function useChatStoreApi(): ChatStoreApi {
  const store = useContext(StoreContext);
  if (store === null) {
    throw new Error("useChat must be used inside ChatStoreProvider");
  }
  return store;
}

export function useChat<T>(selector: (state: ChatStore) => T): T {
  return useStore(useChatStoreApi(), selector);
}
