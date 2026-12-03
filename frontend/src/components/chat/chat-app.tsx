"use client";

import { CircleAlert, X } from "lucide-react";
import { Tooltip } from "radix-ui";
import { useEffect, useRef } from "react";

import { VoiceMode } from "@/components/voice/voice-dock";
import { Inspector, INSPECTOR_TITLE_ID } from "@/components/drawer/inspector";
import { Button } from "@/components/ui/button";
import { selectIsBusy } from "@/state/store";

import { Composer } from "./composer";
import { Conversation } from "./conversation";
import { EmptyState } from "./empty-state";
import { Header } from "./header";
import { ChatStoreProvider, useChat } from "./store-context";

function Banner() {
  const banner = useChat((state) => state.conversation.banner);
  const configError = useChat((state) => state.configError);
  const dismiss = useChat((state) => state.dismissBanner);
  const message = banner?.message ?? configError;
  if (!message) {
    return null;
  }
  return (
    <div role="alert" className="flex items-center gap-2 border-b border-danger/30 bg-danger-soft px-4 py-2 text-xs">
      <CircleAlert aria-hidden className="size-4 shrink-0 text-danger" />
      <p className="min-w-0 flex-1 text-fg">{message}</p>
      {banner ? (
        <Button variant="ghost" size="icon-sm" aria-label="Dismiss message" onClick={dismiss}>
          <X aria-hidden />
        </Button>
      ) : null}
    </div>
  );
}

function Console() {
  const init = useChat((state) => state.init);
  const customer = useChat((state) => state.conversation.customer);
  const degraded = useChat((state) => state.conversation.degraded);
  const busy = useChat(selectIsBusy);
  const drawerOpen = useChat((state) => state.drawer.open);
  const setDrawerOpen = useChat((state) => state.setDrawerOpen);
  const newConversation = useChat((state) => state.newConversation);
  const send = useChat((state) => state.send);
  const stop = useChat((state) => state.stop);
  const toggle = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    void init();
  }, [init]);

  const toggleDrawer = () => {
    if (drawerOpen) {
      setDrawerOpen(false);
      toggle.current?.focus();
      return;
    }
    setDrawerOpen(true);
    // The docked drawer is not modal, so focus is moved into it by hand once it has rendered.
    requestAnimationFrame(() => document.getElementById(INSPECTOR_TITLE_ID)?.focus());
  };

  const closeDrawer = () => {
    setDrawerOpen(false);
    toggle.current?.focus();
  };

  return (
    <Tooltip.Provider delayDuration={400}>
      <div className="flex h-dvh min-h-0 flex-col">
        <Header
          customer={customer}
          degraded={degraded}
          drawerOpen={drawerOpen}
          drawerToggleRef={toggle}
          onToggleDrawer={toggleDrawer}
          onNewConversation={newConversation}
        />
        <Banner />
        <div className="flex min-h-0 flex-1">
          <main className="flex min-w-0 flex-1 flex-col">
            <Conversation empty={<EmptyState />} />
            <VoiceMode>
              {({ toggle, dock, voice }) => (
                <Composer
                  // A spoken reply outlasts its stream: the stop button stays until it ends.
                  busy={busy || (voice.on && (voice.model.state === "thinking" || voice.model.state === "speaking"))}
                  onSend={(text) => void send(text)}
                  onStop={() => (voice.on ? voice.stop() : void stop())}
                  voiceSlot={toggle}
                  voiceDock={dock}
                />
              )}
            </VoiceMode>
          </main>
          <Inspector open={drawerOpen} onClose={closeDrawer} />
        </div>
      </div>
    </Tooltip.Provider>
  );
}

/** The whole console: header, conversation, composer with voice mode, and the observability drawer. */
export function ChatApp() {
  return (
    <ChatStoreProvider>
      <Console />
    </ChatStoreProvider>
  );
}
