import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * API keys for other services, set on the website (Settings → Integrations → API keys) instead of the server's
 * environment. CI's stack sets none; everything saved here is removed again at the end, so the other specs still
 * see a server without keys.
 */

interface Keys {
  services: { id: string; name: string; configured: boolean; fields: { name: string; secret: boolean; source: string | null; value: string | null }[] }[];
}

const TOUCHED = ["jamendo_client_id", "audd_api_token", "acrcloud_host"];

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function keys(page: Page): Promise<Keys> {
  const response = await page.request.get("/api/v1/settings/service-keys");
  expect(response.ok(), "GET /settings/service-keys").toBeTruthy();
  return (await response.json()) as Keys;
}

test.describe("API keys for other services", () => {
  test("an administrator adds, replaces and removes keys under Settings → Integrations → API keys, and the services follow", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = await keys(page);
    const fields = before.services.flatMap((s) => s.fields);
    test.skip(
      TOUCHED.some((name) => fields.find((f) => f.name === name)?.source != null),
      "This server already has a Jamendo client ID, an AudD token or an ACRCloud host; they aren't touched.",
    );
    const token = `e2e-audd-${Date.now().toString(36)}-not-shown`;
    try {
      // The address lands on the section once it has loaded.
      await page.goto("/settings/integrations#api-keys");
      const section = page.locator("#api-keys");
      await expect(section.getByRole("heading", { name: "API keys", exact: true })).toBeInViewport();
      // Every service except the single sign-on secret (on its own page), each with its name.
      for (const s of before.services.filter((x) => x.id !== "oidc")) {
        await expect(section.getByTestId(`service-keys-${s.id}`).getByRole("heading", { name: s.name, exact: true })).toBeVisible();
      }
      await expect(section.getByTestId("service-keys-oidc")).toHaveCount(0);

      // A Jamendo client ID: the service is set up, and Music services no longer say "Not set up".
      const jamendo = section.getByTestId("service-keys-jamendo");
      const jamendoRow = page.getByTestId("music-services").getByTestId("music-provider").filter({ hasText: "Jamendo" }).first();
      await expect(jamendo.getByTestId("service-keys-status")).toHaveText("Not set up");
      await expect(jamendoRow).toContainText("Not set up");
      await jamendo.getByLabel("Client ID").fill("e2e-jamendo-client");
      await jamendo.getByRole("button", { name: "Save Jamendo keys" }).click();
      await expect(page.getByText("Jamendo client ID saved")).toBeVisible();
      await expect(jamendo.getByTestId("service-keys-status")).toHaveText("Set up");
      await expect(jamendo.getByLabel("Client ID")).toHaveValue("e2e-jamendo-client");
      await expect(jamendoRow).not.toContainText("Not set up");
      await expect(jamendoRow.getByRole("link", { name: "Add Jamendo API keys" })).toHaveCount(0);
      // Emptying the field removes it again (a client ID isn't secret, so it stays visible while saved).
      await jamendo.getByLabel("Client ID").fill("");
      await jamendo.getByRole("button", { name: "Save Jamendo keys" }).click();
      await expect(page.getByText("Jamendo client ID removed")).toBeVisible();
      await expect(jamendo.getByTestId("service-keys-status")).toHaveText("Not set up");
      await expect(jamendoRow).toContainText("Not set up");

      // An AudD token is a secret: once saved it shows as "Saved", with Replace and Remove, and is never sent back.
      const audd = section.getByTestId("service-keys-audd");
      await expect(audd.getByLabel("API token")).toHaveAttribute("type", "password");
      await audd.getByLabel("API token").fill(token);
      await audd.getByRole("button", { name: "Save AudD keys" }).click();
      await expect(page.getByText("AudD API token saved")).toBeVisible();
      await expect(audd.getByTestId("service-keys-status")).toHaveText("Set up");
      const saved = audd.getByRole("group", { name: "API token" });
      await expect(saved.getByTestId("service-key-saved")).toHaveText("Saved");
      await expect(saved.getByRole("button", { name: "Replace AudD API token" })).toBeVisible();
      await expect(saved.getByRole("button", { name: "Remove AudD API token" })).toBeVisible();
      expect(await page.content()).not.toContain(token);
      expect(JSON.stringify(await keys(page))).not.toContain(token);
      // Replace opens an empty input; Cancel keeps the saved token.
      await saved.getByRole("button", { name: "Replace AudD API token" }).click();
      await expect(audd.getByLabel("API token")).toHaveValue("");
      await audd.getByRole("button", { name: "Cancel replacing the AudD API token" }).click();
      await expect(audd.getByTestId("service-key-saved")).toBeVisible();
      // Remove asks first.
      await audd.getByRole("button", { name: "Remove AudD API token" }).click();
      const confirm = page.getByRole("alertdialog");
      await expect(confirm).toContainText("Remove the AudD API token?");
      await confirm.getByRole("button", { name: "Remove" }).click();
      await expect(page.getByText("AudD API token removed")).toBeVisible();
      await expect(audd.getByTestId("service-keys-status")).toHaveText("Not set up");
      await expect(audd.getByLabel("API token")).toHaveAttribute("type", "password");

      // A host that isn't ACRCloud's is refused, on the field (the toast doesn't repeat it).
      const acrcloud = section.getByTestId("service-keys-acrcloud");
      await acrcloud.getByLabel("Host").fill("example.com");
      await acrcloud.getByRole("button", { name: "Save ACRCloud keys" }).click();
      await expect(acrcloud.getByText(/host name like identify-eu-west-1\.acrcloud\.com/)).toBeVisible();
      await expect(acrcloud.getByLabel("Host")).toHaveAttribute("aria-invalid", "true");
      await expect(page.getByText("Check the highlighted fields.")).toBeVisible();
      const after = await keys(page);
      expect(after.services.find((s) => s.id === "acrcloud")?.fields.find((f) => f.name === "acrcloud_host")?.source ?? null).toBeNull();
    } finally {
      // Whatever happened above: the keys this test may have saved are removed.
      await page.request.put("/api/v1/settings/service-keys", { data: { values: Object.fromEntries(TOUCHED.map((name) => [name, null])) }, headers });
    }
  });
});
