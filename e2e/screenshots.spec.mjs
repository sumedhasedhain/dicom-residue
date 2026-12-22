import { test } from "@playwright/test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { OUT } from "./make-reports.mjs";

const target = (name) => fileURLToPath(new URL(`../docs/screenshots/${name}.png`, import.meta.url));

test("screenshots", async ({ page }) => {
  const open = (name) => page.goto(pathToFileURL(`${OUT}/${name}.html`).href);
  await page.setViewportSize({ width: 1280, height: 860 });
  await open("leaky");
  await page.screenshot({ path: target("report") });
  const finding = page.locator(".finding", { hasText: "ImageComments" });
  for (const summary of await finding.locator("summary").all()) await summary.click();
  await page.evaluate((top) => scrollTo(0, top - 160), await finding.evaluate((e) => e.offsetTop));
  await page.screenshot({ path: target("finding-open") });
  await open("clean");
  await page.screenshot({ path: target("clean-export"), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await open("leaky");
  await page.screenshot({ path: target("mobile-390") });
});
