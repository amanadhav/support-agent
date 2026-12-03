import { describe, expect, it } from "vitest";

import { bargeIn, isEcho, isStopCommand, soundsAlike, withoutLeadingEcho } from "./echo-guard";

const SPOKEN = "For Pro charges, the full refund window is 30 calendar days from the charge date.";

describe("echo guard with misheard speech", () => {
  it("matches words the recogniser distorts", () => {
    expect(soundsAlike("bro", "pro")).toBe(true);
    expect(soundsAlike("charging", "charges")).toBe(true);
    expect(soundsAlike("hear", "refund")).toBe(false);
    expect(soundsAlike("me", "be")).toBe(false);
  });

  it("treats a misheard start of the reply as echo, not as the customer", () => {
    expect(isEcho("for bro", SPOKEN)).toBe(true);
    expect(isEcho("for bro charging", SPOKEN)).toBe(true);
    expect(bargeIn("for bro charging", SPOKEN, 3)).toBe("none");
    expect(bargeIn("for bro charging the full refund window is 30 calendar days", SPOKEN, 3)).toBe("none");
  });

  it("still lets the customer cut in", () => {
    expect(bargeIn("for bro can you hear me", SPOKEN, 3)).toBe("speech");
    expect(bargeIn("actually how long do refunds take", SPOKEN, 3)).toBe("speech");
    expect(bargeIn("for pro charges the full refund window is actually how long do refunds take", SPOKEN, 3)).toBe(
      "speech",
    );
    expect(bargeIn("excuse me", SPOKEN, 3)).toBe("speech");
  });

  it("stops on a stop word without treating it as a question", () => {
    expect(bargeIn("for bro charging stop", SPOKEN, 3)).toBe("command");
    expect(bargeIn("okay wait", SPOKEN, 3)).toBe("command");
    expect(bargeIn("wait what about the team plan", SPOKEN, 3)).toBe("speech");
    expect(isStopCommand("Stop, please.")).toBe(true);
    expect(isStopCommand("stop my subscription")).toBe(false);
  });

  it("drops the reply's own words from the start of what is sent", () => {
    expect(withoutLeadingEcho("For bro can you hear me", SPOKEN)).toBe("can you hear me");
    expect(withoutLeadingEcho("for bro charging", SPOKEN)).toBe("");
    expect(withoutLeadingEcho("How long do refunds take?", SPOKEN)).toBe("How long do refunds take?");
  });
});
