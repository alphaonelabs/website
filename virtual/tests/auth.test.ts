import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";
import {
  getToken,
  getUser,
  isAuthenticated,
  logout,
  requireAuth,
  storeAuth,
} from "../src/auth.ts";

function installBrowserMocks(pathname = "/world", search = "") {
  const storage = new Map<string, string>();
  (globalThis as unknown as Record<string, unknown>).localStorage = {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, val: string) => {
      storage.set(key, val);
    },
    removeItem: (key: string) => {
      storage.delete(key);
    },
  };
  (globalThis as unknown as Record<string, unknown>).window = {
    location: {
      pathname,
      search,
      href: `https://virtual.alphaonelabs.com${pathname}${search}`,
    },
  };
}

describe("virtual auth helpers", () => {
  beforeEach(() => {
    installBrowserMocks();
  });

  it("returns unauthenticated state when storage is empty", () => {
    assert.equal(getToken(), null);
    assert.equal(getUser(), null);
    assert.equal(isAuthenticated(), false);
  });

  it("stores and retrieves token and user profile", () => {
    storeAuth("jwt-abc-123", { id: 1, username: "alice", name: "Alice" });
    assert.equal(getToken(), "jwt-abc-123");
    assert.deepEqual(getUser(), { id: 1, username: "alice", name: "Alice" });
    assert.equal(isAuthenticated(), true);
  });

  it("returns null when stored user JSON is malformed", () => {
    (globalThis as unknown as { localStorage: Storage }).localStorage.setItem("edu_user", "{bad-json");
    assert.equal(getUser(), null);
  });

  it("logout clears stored credentials and redirects to login", () => {
    storeAuth("jwt-abc-123", { id: 1, username: "alice" });
    logout();
    assert.equal(getToken(), null);
    assert.equal(getUser(), null);
    assert.equal(
      (globalThis as unknown as { window: { location: { href: string } } }).window.location.href,
      "/login.html",
    );
  });

  it("requireAuth redirects unauthenticated visitors preserving next path", () => {
    installBrowserMocks("/classroom", "?room=math101");
    const allowed = requireAuth();
    assert.equal(allowed, false);
    assert.equal(
      (globalThis as unknown as { window: { location: { href: string } } }).window.location.href,
      "/login.html?next=%2Fclassroom%3Froom%3Dmath101",
    );
  });

  it("requireAuth returns true without redirecting when authenticated", () => {
    storeAuth("jwt-valid", { id: 42, username: "bob" });
    const allowed = requireAuth();
    assert.equal(allowed, true);
    assert.equal(
      (globalThis as unknown as { window: { location: { href: string } } }).window.location.href,
      "https://virtual.alphaonelabs.com/world",
    );
  });
});
