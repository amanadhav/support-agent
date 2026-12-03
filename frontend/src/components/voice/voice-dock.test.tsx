import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { Composer } from "@/components/chat/composer";
import { ChatStoreProvider } from "@/components/chat/store-context";
import { TurnView } from "@/components/chat/turn-view";
import type { ApiClient } from "@/lib/api";
import { createMemoryStorage } from "@/lib/storage";
import { createChatStore } from "@/state/store";
import { replayFixture } from "@/state/testing";
import type { VoiceEnvironment } from "@/voice/environment";

import { VoiceMode } from "./voice-dock";

beforeEach(() => {
  // jsdom has no matchMedia, which the waveform uses for prefers-reduced-motion.
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  // jsdom has no canvas: the waveform then draws nothing.
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
});

class StubRecognition {
  continuous = false;
  interimResults = false;
  lang = "";
  onstart = null;
  onresult = null;
  onerror = null;
  onend = null;
  start = vi.fn();
  stop = vi.fn();
  abort = vi.fn();
}

function environment(overrides: Partial<VoiceEnvironment> = {}) {
  const track = { stop: vi.fn() };
  const close = vi.fn(async () => undefined);
  const env: VoiceEnvironment = {
    Recognition: StubRecognition,
    synth: { speak: vi.fn(), cancel: vi.fn(), getVoices: () => [] } as unknown as SpeechSynthesis,
    Utterance: class {} as unknown as typeof SpeechSynthesisUtterance,
    getUserMedia: async () => ({ getTracks: () => [track] }) as unknown as MediaStream,
    createAudioContext: () =>
      ({
        state: "running",
        createAnalyser: () => ({ getByteFrequencyData: vi.fn() }),
        createMediaStreamSource: () => ({ connect: vi.fn() }),
        close,
      }) as unknown as AudioContext,
    ...overrides,
  };
  return { env, track, close };
}

function renderComposer(env: VoiceEnvironment) {
  const store = createChatStore({ api: {} as ApiClient, storage: createMemoryStorage() });
  render(
    <ChatStoreProvider store={store}>
      <VoiceMode environment={env}>
        {({ toggle, dock }) => <Composer busy={false} onSend={vi.fn()} onStop={vi.fn()} voiceSlot={toggle} voiceDock={dock} />}
      </VoiceMode>
    </ChatStoreProvider>,
  );
}

describe("voice dock", () => {
  it("explains an unsupported browser inline and disables the toggle", async () => {
    renderComposer(environment({ Recognition: null }).env);
    const toggle = await screen.findByRole("button", { name: /not available in this browser/i });
    expect(toggle).toBeDisabled();
    expect(screen.getByTestId("voice-unsupported")).toHaveTextContent(/Chrome, Edge, or Safari/);
    expect(screen.queryByTestId("voice-dock")).not.toBeInTheDocument();
  });

  it("turns on with a state label, announces it, and releases the microphone when turned off", async () => {
    const user = userEvent.setup();
    const { env, track, close } = environment();
    renderComposer(env);

    const toggle = await screen.findByRole("button", { name: "Turn voice mode on" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    await user.click(toggle);

    const dock = await screen.findByTestId("voice-dock");
    expect(within(dock).getByTestId("voice-state")).toHaveTextContent("Listening");
    expect(screen.getByRole("status")).toHaveTextContent("Listening");
    expect(screen.getByRole("button", { name: "Turn voice mode off" })).toHaveAttribute("aria-pressed", "true");
    expect(within(dock).getByRole("button", { name: "Interrupt reply" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Turn voice mode off" }));
    expect(screen.queryByTestId("voice-dock")).not.toBeInTheDocument();
    expect(track.stop).toHaveBeenCalled();
    expect(close).toHaveBeenCalled();
    expect(screen.getByRole("status")).toHaveTextContent("Voice mode off");
  });

  it("is operable from the keyboard", async () => {
    const user = userEvent.setup();
    renderComposer(environment().env);
    const toggle = await screen.findByRole("button", { name: "Turn voice mode on" });
    toggle.focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByTestId("voice-dock")).toBeInTheDocument();
  });

  it("shows a permission error as an alert and lets the customer try again", async () => {
    const user = userEvent.setup();
    let allow = false;
    const { env } = environment({
      getUserMedia: async () => {
        if (!allow) {
          throw new DOMException("denied", "NotAllowedError");
        }
        return { getTracks: () => [] } as unknown as MediaStream;
      },
    });
    renderComposer(env);
    await user.click(await screen.findByRole("button", { name: "Turn voice mode on" }));
    expect(await screen.findByTestId("voice-error")).toHaveTextContent(/Microphone access is blocked/);
    expect(screen.getByRole("alert")).toBeInTheDocument();

    allow = true;
    await user.click(screen.getByRole("button", { name: "Turn voice mode on" }));
    expect(await screen.findByTestId("voice-dock")).toBeInTheDocument();
    expect(screen.queryByTestId("voice-error")).not.toBeInTheDocument();
  });

  it("releases the microphone when the component unmounts", async () => {
    const user = userEvent.setup();
    const { env, track } = environment();
    const store = createChatStore({ api: {} as ApiClient, storage: createMemoryStorage() });
    const view = render(
      <ChatStoreProvider store={store}>
        <VoiceMode environment={env}>{({ toggle }) => toggle}</VoiceMode>
      </ChatStoreProvider>,
    );
    await user.click(await screen.findByRole("button", { name: "Turn voice mode on" }));
    await act(async () => undefined);
    view.unmount();
    expect(track.stop).toHaveBeenCalled();
  });
});

describe("voice indicator in the transcript", () => {
  const turn = replayFixture("policy_answer").turns[0];

  function renderTurn(channel: "chat" | "voice") {
    if (!turn) {
      throw new Error("fixture produced no turn");
    }
    render(
      <TurnView
        turn={{ ...turn, channel }}
        pendingAction={null}
        resolvedActions={{}}
        busy={false}
        onDecide={vi.fn()}
        onRetry={vi.fn()}
        onInspect={vi.fn()}
      />,
    );
  }

  it("marks both sides of a voice exchange", () => {
    renderTurn("voice");
    expect(screen.getAllByTestId("voice-indicator")).toHaveLength(2);
    expect(screen.getAllByText("Voice message")).toHaveLength(2);
  });

  it("shows nothing extra for typed exchanges", () => {
    renderTurn("chat");
    expect(screen.queryByTestId("voice-indicator")).not.toBeInTheDocument();
  });
});
