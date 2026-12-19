import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("server-only", () => ({}));

const { getAdminIdentityForRouteHandler } = vi.hoisted(() => ({
  getAdminIdentityForRouteHandler: vi.fn(),
}));
vi.mock("@/lib/adminSession", () => ({ getAdminIdentityForRouteHandler }));

import { POST } from "./route";

const ADMIN_IDENTITY = { id: "staging-admin", email: "admin@example.com" };

function upload(): NextRequest {
  // jsdom's FormData and File do not round-trip through Request.formData(), so
  // the parsed upload is stubbed and the backend reply is what the test checks.
  const request = new NextRequest(
    new Request("http://localhost/api/admin/cards/import", {
      method: "POST",
      headers: { origin: "http://localhost", "sec-fetch-site": "same-origin" },
    }),
  );
  const form = { get: () => null } as unknown as FormData;
  Object.defineProperty(request, "formData", { value: async () => form });
  return request;
}

describe("/api/admin/cards/import", () => {
  const originalFetch = global.fetch;
  const originalToken = process.env.ADMIN_TOKEN;

  beforeEach(() => {
    getAdminIdentityForRouteHandler.mockReset();
    getAdminIdentityForRouteHandler.mockResolvedValue(ADMIN_IDENTITY);
    process.env.ADMIN_TOKEN = "server-side-secret";
    vi.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    global.fetch = originalFetch;
    process.env.ADMIN_TOKEN = originalToken;
    vi.restoreAllMocks();
  });

  it("returns 401 and never calls fetch when there is no admin session", async () => {
    getAdminIdentityForRouteHandler.mockResolvedValue(null);
    const fetchSpy = vi.fn();
    global.fetch = fetchSpy;
    const res = await POST(upload());
    expect(res.status).toBe(401);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("returns only error and backend_status when the backend reply is not JSON", async () => {
    global.fetch = vi.fn().mockResolvedValue(
      new Response("<html>Internal detail: db=10.0.0.5</html>", { status: 500 }),
    );
    const res = await POST(upload());
    const body = await res.json();
    expect(body).toEqual({ error: "Invalid JSON from backend API", backend_status: 500 });
    expect(JSON.stringify(body)).not.toContain("10.0.0.5");
  });
});
