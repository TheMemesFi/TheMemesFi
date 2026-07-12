import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

export async function expectNoBlockingAccessibilityViolations(page: Page) {
  const violations = (await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze()).violations.filter(({ impact }) => impact === "critical" || impact === "serious");

  expect(violations, "serious or critical WCAG violations").toEqual([]);
}

export { expect, test };
