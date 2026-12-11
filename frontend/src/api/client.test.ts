// F-01: the API client - one place for every backend call. Run: npm test
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, approverToken } from "./client";

function reply(status: number, body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => vi.unstubAllGlobals());

describe("api client", () => {
  it("calls /api with JSON and returns the parsed body", async () => {
    const fetchMock = vi.fn(() => reply(200, { status: "ok" }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(api.health()).resolves.toEqual({ status: "ok" });
    expect(fetchMock).toHaveBeenCalledWith("/api/health", expect.objectContaining({
      headers: { "Content-Type": "application/json" },
    }));
  });

  it("sends a decision as a JSON POST body", async () => {
    const fetchMock = vi.fn((_url: string, _init?: RequestInit) => reply(200, {}));
    vi.stubGlobal("fetch", fetchMock);
    await api.decide("apr_1", { decision: "approve", confirm_irreversible: true });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/approvals/apr_1/decision");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ decision: "approve", confirm_irreversible: true });
  });

  it("turns a FastAPI error into a readable message with its status", async () => {
    vi.stubGlobal("fetch", vi.fn(() => reply(409, { detail: "Confirm that this cannot be undone." })));
    const err = await api.health().catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(409);
    expect(err.message).toBe("Confirm that this cannot be undone.");
  });

  it("shows the first validation message, without 'Value error,'", async () => {
    vi.stubGlobal("fetch", vi.fn(() => reply(422, { detail: [{ msg: "Value error, must be between 0 and 1" }] })));
    const err = await api.health().catch((e) => e);
    expect(err.message).toBe("must be between 0 and 1");
  });

  it("says plainly when the backend is not running", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    const err = await api.health().catch((e) => e);
    expect(err.status).toBe(0);
    expect(err.message).toMatch(/not reachable/);
  });
  it("sends the approver token with a decision once one is entered, and reads the 401 reason", async () => {
    const mem = new Map<string, string>();
    vi.stubGlobal("sessionStorage", { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => mem.set(k, v),
      removeItem: (k: string) => mem.delete(k) });
    const fetchMock = vi.fn(() => Promise.resolve(new Response(JSON.stringify({ detail: "Enter the approver token to approve or reject." }),
      { status: 401, headers: { "Content-Type": "application/json", "X-Approver-Error": "approver_token_required" } })));
    vi.stubGlobal("fetch", fetchMock);
    const err = await api.decide("apr_1", { decision: "reject" }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(401);
    expect((err as ApiError).code).toBe("approver_token_required");
    approverToken.set("s3cret");
    await api.decide("apr_1", { decision: "reject" }).catch(() => undefined);
    const [, init] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(init.headers).toEqual({ "Content-Type": "application/json", "X-Approver-Token": "s3cret" });
  });
});
