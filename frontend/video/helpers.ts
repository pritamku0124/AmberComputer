// Shared by the video recorders (record.rec.ts = 90 s promo, demo.demo.ts = 5-minute demo):
// a visible cursor + click ripple (headless browsers draw no mouse), smooth clicks, captions, job helpers.
import type { Locator, Page } from "@playwright/test";

export const OVERLAY = () => {
  const add = () => {
    if (document.getElementById("__cursor")) return;
    const c = document.createElement("div");
    c.id = "__cursor";
    c.innerHTML = `<svg width="30" height="30" viewBox="0 0 24 24"><path d="M4 2l15 9-6.5 1.6L9.8 19z" fill="#fff"
      stroke="#111318" stroke-width="1.4" stroke-linejoin="round"/></svg>`;
    Object.assign(c.style, { position: "fixed", left: "-50px", top: "-50px", zIndex: "2147483647",
      pointerEvents: "none", transform: "translate(-4px,-2px)", filter: "drop-shadow(0 2px 4px rgba(0,0,0,.6))" });
    document.body.appendChild(c);
    addEventListener("mousemove", (e) => { c.style.left = e.clientX + "px"; c.style.top = e.clientY + "px"; }, true);
    addEventListener("mousedown", (e) => {
      const r = document.createElement("div");
      Object.assign(r.style, { position: "fixed", left: e.clientX - 22 + "px", top: e.clientY - 22 + "px",
        width: "44px", height: "44px", borderRadius: "50%", border: "3px solid #f59e0b", zIndex: "2147483646",
        pointerEvents: "none", transition: "transform .5s ease, opacity .5s ease" });
      document.body.appendChild(r);
      requestAnimationFrame(() => { r.style.transform = "scale(1.8)"; r.style.opacity = "0"; });
      setTimeout(() => r.remove(), 600);
    }, true);
  };
  if (document.body) add(); else addEventListener("DOMContentLoaded", add);
};

export const cursor = { x: 960, y: 540 };
export async function moveTo(page: Page, x: number, y: number, ms = 700) {
  const steps = Math.max(8, Math.round(ms / 16));
  const from = { ...cursor };
  for (let i = 1; i <= steps; i++) {
    const t = i / steps, e = t < .5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2; // ease in-out
    await page.mouse.move(from.x + (x - from.x) * e, from.y + (y - from.y) * e);
    await page.waitForTimeout(16);
  }
  cursor.x = x; cursor.y = y;
}
/** The app keeps a live-update stream open, so "network idle" never comes: wait for the page, then a moment. */
export async function settle(page: Page) {
  await page.waitForLoadState("domcontentloaded");
  await page.waitForTimeout(900);
}
export async function click(page: Page, target: Locator, ms = 700) {
  for (let attempt = 1; ; attempt++) { // React may re-render the element between finding and clicking it
    try {
      await target.waitFor({ state: "visible" });
      await target.scrollIntoViewIfNeeded();
      const b = (await target.boundingBox())!;
      await moveTo(page, b.x + b.width / 2, b.y + b.height / 2, attempt === 1 ? ms : 150);
      await page.waitForTimeout(150);
      await target.click();
      return;
    } catch (e) {
      if (attempt >= 4) throw e;
      await page.waitForTimeout(300);
    }
  }
}
export async function caption(page: Page, text: string) {
  await page.evaluate((t) => {
    document.getElementById("__cap")?.remove();
    const d = document.createElement("div");
    d.id = "__cap";
    d.innerHTML = `<span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:#f59e0b;
      margin-right:16px;vertical-align:middle"></span>${t}`;
    Object.assign(d.style, { position: "fixed", left: "50%", bottom: "64px", transform: "translate(-50%, 20px)",
      opacity: "0", zIndex: "2147483645", pointerEvents: "none", padding: "20px 34px", borderRadius: "16px",
      background: "rgba(17,19,24,.92)", border: "1px solid #343843", color: "#f3f4f6",
      font: "600 34px 'Inter','Segoe UI',system-ui,sans-serif", letterSpacing: "-.01em",
      boxShadow: "0 20px 60px rgba(0,0,0,.55)", transition: "all .5s cubic-bezier(.2,.8,.2,1)" });
    document.body.appendChild(d);
    requestAnimationFrame(() => { d.style.opacity = "1"; d.style.transform = "translate(-50%, 0)"; });
  }, text);
}

export async function jobStatus(page: Page, id: string): Promise<string> {
  return (await (await page.request.get(`/api/jobs/${id}`)).json()).status;
}
export async function waitFor(page: Page, id: string, statuses: string[], max = 60_000) {
  const end = Date.now() + max;
  while (Date.now() < end) {
    if (statuses.includes(await jobStatus(page, id))) return;
    await page.waitForTimeout(400);
  }
  throw new Error(`job ${id} never reached ${statuses}`);
}
/** Approve everything waiting (off-camera part of the flow - it is cut out of the video). */
export async function approveAll(page: Page) {
  await page.goto("/approvals");
  for (let i = 0; i < 20; i++) {
    await settle(page);
    const cont = page.getByRole("button", { name: "Continue", exact: true }).first();
    const approve = page.getByRole("button", { name: "Approve", exact: true }).first();
    if (await cont.isVisible()) await cont.click();
    else if (await approve.isVisible()) {
      await approve.click();
      const ok = page.getByRole("checkbox", { name: /I have checked the details/ });
      if (await ok.isVisible()) { await ok.check(); await page.getByRole("button", { name: "Confirm & approve" }).click(); }
    } else return;
    await page.waitForTimeout(300);
  }
}
