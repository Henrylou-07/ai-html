import { describe, expect, it } from "vitest";
import { createUUID } from "./uuid";

describe("createUUID", () => {
  it("uses randomUUID when the browser exposes it", () => {
    expect(createUUID({ randomUUID: () => "browser-id" })).toBe("browser-id");
  });

  it("creates an RFC 4122 v4 UUID when randomUUID is unavailable", () => {
    const value = createUUID({ getRandomValues: (bytes) => bytes.fill(0) });
    expect(value).toBe("00000000-0000-4000-8000-000000000000");
  });

  it("still creates a valid UUID when Web Crypto is unavailable", () => {
    expect(createUUID(null)).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
    );
  });
});
