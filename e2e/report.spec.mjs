import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { pathToFileURL } from "node:url";
import { OUT } from "./make-reports.mjs";

const open = (page, name) => page.goto(pathToFileURL(`${OUT}/${name}.html`).href);

for (const name of ["leaky", "clean", "reveal"]) {
  for (const width of [1280, 390]) {
    test(`${name} report at ${width}px is accessible and does not scroll sideways`, async ({ page }) => {
      const requests = [];
      const problems = [];
      page.on("request", (r) => requests.push(r.url()));
      page.on("console", (m) => problems.push(m.text()));
      page.on("pageerror", (e) => problems.push(String(e)));
      await page.setViewportSize({ width, height: 800 });
      await open(page, name);
      for (const summary of await page.locator("summary").all()) await summary.click();
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow).toBe(0);
      const { violations } = await new AxeBuilder({ page }).analyze();
      expect(violations).toEqual([]);
      expect(requests.filter((url) => !url.startsWith("file:"))).toEqual([]);
      expect(problems).toEqual([]);
    });
  }
}

test("a frame leads to its file with the keyboard alone", async ({ page }) => {
  await open(page, "leaky");
  await page.keyboard.press("Tab");
  const frame = page.locator(":focus");
  await expect(frame).toHaveAccessibleName("File 1 review");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/#file-1$/);
  await expect(page.locator("#file-1")).toBeInViewport();
});

test("a finding opens to show its files, masked", async ({ page }) => {
  await open(page, "leaky");
  const finding = page.locator(".problem", { hasText: "contains a telephone number" });
  await finding.locator("summary").focus();
  await page.keyboard.press("Enter");
  await expect(finding.locator("li").first()).toContainText("••• (12 characters)");
  await expect(page.locator("body")).not.toContainText(/Quillfeather|48210937|SUBJ|IM00/);
});

test("reveal shows values and says so", async ({ page }) => {
  await open(page, "reveal");
  await expect(page.locator(".reveal")).toContainText("identifiers in full");
  await expect(page.locator("body")).toContainText("Quillfeather^Marta");
});

test("the clean report claims no more than was checked", async ({ page }) => {
  await open(page, "clean");
  await expect(page.locator("h1")).toHaveText("No residue found by the checks that ran.");
  await expect(page.locator("body")).toContainText("images whose pixels were not looked at");
  await expect(page.locator("footer")).toContainText("not a statement of compliance");
});
