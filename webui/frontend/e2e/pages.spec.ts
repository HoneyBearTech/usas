// Every page, signed in (the session flow.spec.ts left) and out: axe-core with real layout in each theme and
// accent palette, and the keyboard checks (Tab order, visible focus, no traps); then the phone layout's menu
// and the theme switch by keyboard.

import { readFileSync, writeFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import type { Browser, Page } from "@playwright/test";
import { checkAxe, checkKeyboard, env, post, retype, tabTo } from "./helpers";

// The pages the sidebar links to, and the account page; the run page from the flow is added below.
const PAGES = ["/", "/proxmox", "/ssh", "/defaults", "/servers", "/hardening", "/vms", "/updates", "/run", "/runs", "/account"];

// The themes as the server applies them (the usas_theme cookie writes <html data-theme>); "System" follows the
// browser, so it is checked with the browser preferring each.
const THEMES = [
  { name: "dark", scheme: "dark" },
  { name: "light", scheme: "light" },
  { name: "system", scheme: "light" },
  { name: "system", scheme: "dark" },
] as const;

// The accent palettes the UI offers. There is one, Ember (src/styles/tokens.css); a palette picker would list
// its palettes here, with how to choose one, and every check below would run with each.
const PALETTES = [{ name: "Ember", choose: async (_page: Page) => {} }];

async function runPage(page: Page): Promise<string> {
  const reply = await page.request.get("/api/runs", { headers: { "X-USAS-Page": "/runs" } });
  const { runs } = await reply.json() as { runs: { id: string }[] };
  expect(runs.length, "the flow's run is in the history").toBeGreaterThan(0);
  return `/runs/${runs[0].id}`;
}

async function settled(page: Page): Promise<void> {
  await page.locator("#main").waitFor();
  await expect(page.getByText("Loading…")).toHaveCount(0);
}

for (const theme of THEMES) {
  for (const palette of PALETTES) {
    test.describe(`${theme.name} theme${theme.name === "system" ? ` (browser prefers ${theme.scheme})` : ""}, ${palette.name}`, () => {
      test.use({ colorScheme: theme.scheme, reducedMotion: "reduce" });
      test.beforeEach(async ({ context, baseURL }) => {
        await context.addCookies([{ name: "usas_theme", value: theme.name, url: baseURL! }]);
      });

      test("axe-core on every page", async ({ page }) => {
        const pages = [...PAGES, await runPage(page)];
        for (const path of pages) {
          await page.goto(path);
          await settled(page);
          await palette.choose(page);
          await expect(page.locator("html")).toHaveAttribute("data-theme", theme.name);
          await checkAxe(page, path);
        }
      });

      test("axe-core on forms with errors and on the phone menu", async ({ page }) => {
        await page.goto("/proxmox");
        await settled(page);
        await palette.choose(page);
        const host = page.getByLabel("API host (required)", { exact: true });
        await tabTo(page, host);
        await retype(page, "not a host!");
        await page.keyboard.press("Enter");
        await expect(page.locator("#error-summary")).toBeFocused();
        await checkAxe(page, "/proxmox with an error");

        await page.setViewportSize({ width: 375, height: 812 });
        await page.goto("/servers");
        await settled(page);
        await page.getByRole("button", { name: "Menu" }).click();
        await checkAxe(page, "/servers at 375 pixels with the menu open");
      });

      test("axe-core signed out", async ({ browser, baseURL }) => {
        const page = await signedOut(browser, baseURL!, theme.name, theme.scheme);
        await palette.choose(page);
        await checkAxe(page, "/login");
        await page.context().close();
      });
    });
  }
}

async function signedOut(browser: Browser, baseURL: string, theme: string, scheme: "dark" | "light"): Promise<Page> {
  const context = await browser.newContext({ baseURL, colorScheme: scheme, reducedMotion: "reduce" });
  await context.addCookies([{ name: "usas_theme", value: theme, url: baseURL }]);
  const page = await context.newPage();
  await page.goto("/login");
  await settled(page);
  return page;
}

test.describe("keyboard", () => {
  test("every page: Tab order, visible focus, no traps", async ({ page }) => {
    for (const path of [...PAGES, await runPage(page)]) {
      const stops = await checkKeyboard(page, path);
      // The skip link comes first, then the sidebar, then the page.
      expect(stops[0].label, path).toContain("Skip to the content");
    }
  });

  test("the phone layout: the menu opens, Escape closes it and focus returns to the button", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await checkKeyboard(page, "/hardening");
    await page.goto("/hardening");
    await settled(page);
    const menu = page.getByRole("button", { name: "Menu" });
    await tabTo(page, menu);
    await expect(menu).toHaveAttribute("aria-expanded", "false");
    await page.keyboard.press("Enter");
    await expect(menu).toHaveAttribute("aria-expanded", "true");
    const nav = page.getByRole("navigation", { name: "Main" });
    await expect(nav).toBeVisible();
    await page.keyboard.press("Tab");
    await expect(nav.getByRole("link", { name: /Overview/ })).toBeFocused();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Escape");
    await expect(menu).toHaveAttribute("aria-expanded", "false");
    await expect(nav).toBeHidden();
    await expect(menu).toBeFocused();

    // Open again and walk through it: every link and control in the menu, then on to the page, and no trap.
    await page.keyboard.press("Enter");
    await expect(menu).toHaveAttribute("aria-expanded", "true");
    await tabTo(page, page.getByRole("button", { name: "Sign out" }));
    await page.keyboard.press("Tab");
    // Leaving the menu closes it, so it doesn't cover the page that focus moved to.
    await expect(menu).toHaveAttribute("aria-expanded", "false");
    await expect(page.locator("#main").locator(":focus")).toHaveCount(1);
  });

  test("the servers table: adding and removing a row keep focus in the table", async ({ page }) => {
    await page.goto("/servers");
    await settled(page);
    const add = page.getByRole("button", { name: "Add a row" });
    await tabTo(page, add);
    await page.keyboard.press("Enter");
    // Focus moves to the new row's first field.
    await expect(page.getByRole("textbox", { name: /, row 2$/ }).first()).toBeFocused();
    await tabTo(page, page.getByRole("button", { name: "Remove row 2" }));
    await page.keyboard.press("Enter");
    await expect(page.getByRole("status").filter({ hasText: "Row removed" })).toBeVisible();
    await expect(page.getByRole("textbox", { name: /, row 1$/ }).first()).toBeFocused();
  });

  test("the servers table: a server's node is picked from the cluster by keyboard", async ({ page }) => {
    await page.goto("/servers");
    await settled(page);
    // The flow's connection test listed the mock cluster's two nodes; empty is the node on the Proxmox page.
    const node = page.getByRole("combobox", { name: "Node, row 1" });
    await expect(node.locator("option")).toHaveText(["Default (pve-test)", "pve-test", "pve-test-2"]);
    await tabTo(page, node);
    await page.keyboard.type("pve-test-2"); // type-ahead picks the option, on every platform
    await expect(node).toHaveValue("pve-test-2");
    await expect(node).toBeFocused();
  });

  test("the servers table: DHCP by keyboard, and a network card the role would refuse is explained", async ({ page }) => {
    await page.goto("/servers");
    await settled(page);
    const mode = page.getByRole("combobox", { name: "Address, row 1" });
    await tabTo(page, mode);
    await page.keyboard.press("d");  // type-to-select: the same in every browser and platform
    await expect(mode).toHaveValue("dhcp");
    await tabTo(page, page.getByRole("textbox", { name: "Extra network cards, row 1" }));
    await retype(page, "vmbr1 vlan 9999 dhcp");
    await page.keyboard.press("Enter");
    // The summary takes focus and links to the field; nothing was saved.
    const summary = page.getByRole("alert").filter({ hasText: "vlan takes a VLAN tag 1-4094" });
    await expect(summary).toBeVisible();
    await expect(page.getByRole("textbox", { name: "Extra network cards, row 1" })).toHaveAttribute("aria-invalid", "true");
    await checkAxe(page, "/servers with a network card error");
  });

  test("the servers table: IPv6 static by keyboard, and an address without it is explained", async ({ page }) => {
    await page.goto("/servers");
    await settled(page);
    await tabTo(page, page.getByRole("textbox", { name: "IPv6 address, row 1" }));
    await retype(page, "2001:db8::10");
    await page.keyboard.press("Enter");
    // The Defaults page's IPv6 is none: the address needs static on the row.
    const summary = page.getByRole("alert").filter({ hasText: "needs IPv6 static" });
    await expect(summary).toBeVisible();
    await expect(page.getByRole("textbox", { name: "IPv6 address, row 1" })).toHaveAttribute("aria-invalid", "true");
    await checkAxe(page, "/servers with an IPv6 error");
    const mode = page.getByRole("combobox", { name: "IPv6, row 1" });
    await tabTo(page, mode);
    await page.keyboard.press("s");  // type-to-select, as for DHCP above
    await expect(mode).toHaveValue("static");
    await tabTo(page, page.getByRole("button", { name: "Save" }));
    await page.keyboard.press("Enter");
    await expect(page.getByRole("status").filter({ hasText: "Saved" })).toBeVisible();
  });

  test("the servers table: an extra disk the role would refuse is explained", async ({ page }) => {
    await page.goto("/servers");
    await settled(page);
    await tabTo(page, page.getByRole("textbox", { name: "Extra disks, row 1" }));
    await retype(page, "100 data /var/lib");
    await page.keyboard.press("Enter");
    const summary = page.getByRole("alert").filter({ hasText: "/var/lib is a system folder" });
    await expect(summary).toBeVisible();
    await expect(page.getByRole("textbox", { name: "Extra disks, row 1" })).toHaveAttribute("aria-invalid", "true");
    await checkAxe(page, "/servers with an extra disk error");
  });

  test("the servers table: a cloud image by keyboard, and an ISO storage without Import content is explained", async ({ page }) => {
    await page.goto("/servers");
    await settled(page);
    const os = page.getByRole("combobox", { name: "OS, row 1" });
    await tabTo(page, os);
    await page.keyboard.type("Debian 13"); // type-ahead picks the option, on every platform
    await expect(os).toHaveValue("debian-13");
    const method = page.getByRole("combobox", { name: "Install method, row 1" });
    await tabTo(page, method);
    await page.keyboard.type("Cloud");
    await expect(method).toHaveValue("cloud_image");
    await tabTo(page, page.getByRole("button", { name: "Save" }));
    await page.keyboard.press("Enter");
    // The flow's ISO storage is local, which the mock cluster lists without Import content: nothing is saved.
    const summary = page.locator("#error-summary");
    await expect(summary).toBeFocused();
    await expect(summary).toContainText("local doesn't allow Import content, which cloud images need");
    await expect(method).toHaveAttribute("aria-invalid", "true");
    await checkAxe(page, "/servers with an Import content error");
  });

  test("disk encryption by keyboard: a passphrase the role would refuse is explained, and nothing is saved", async ({ page }) => {
    await page.goto("/defaults");
    await settled(page);
    const encrypt = page.getByRole("checkbox", { name: "Encrypt the root disk" });
    await tabTo(page, encrypt);
    await page.keyboard.press("Space");
    await expect(encrypt).toBeChecked();
    const passphrase = page.getByLabel("Disk passphrase", { exact: true });
    await expect(passphrase).toHaveAttribute("type", "password");
    await tabTo(page, passphrase);
    await page.keyboard.type("too short");
    // Enter in this form previews the GitHub keys (its first button), so go to Save.
    await tabTo(page, page.getByRole("button", { name: "Save", exact: true }));
    await page.keyboard.press("Enter");
    const summary = page.locator("#error-summary");
    await expect(summary).toBeFocused();
    await expect(summary).toContainText("12 to 512 printable ASCII characters");
    await expect(passphrase).toHaveAttribute("aria-invalid", "true");
    await checkAxe(page, "/defaults with a disk passphrase error");
    // Refused: the page loaded again shows encryption still off and no passphrase saved.
    await page.reload();
    await settled(page);
    await expect(page.getByRole("checkbox", { name: "Encrypt the root disk" })).not.toBeChecked();
    await expect(page.locator("#f-vm_disk_passphrase-saved")).toHaveText("Not set yet.");
  });

  test("a switch set by hand in hosts.yml by keyboard: kept as written, or On or Off", async ({ page }) => {
    const file = `${env.dataDir()}/inventory/hosts.yml`;
    const original = readFileSync(file, "utf8");
    try {
      writeFileSync(file, original.replace(/^ {4}admin_sudo_nopasswd: .*\n/m, "")
        .replace(/^( {2}vars:\n)/m, "$1    admin_sudo_nopasswd: 'false'\n"));
      await page.goto("/hardening");
      await settled(page);
      const sudo = page.getByRole("combobox", { name: "Passwordless sudo for the admin user" });
      await expect(sudo).toHaveValue("as-written");
      await expect(sudo.locator("option")).toHaveText(["As written: false (the playbooks read it as off)", "On", "Off"]);
      await expect(page.locator("#f-admin_sudo_nopasswd-note")).toContainText("As written keeps it as it is");
      await checkAxe(page, "/hardening with a switch set by hand");
      // Saved untouched, it stays as written.
      await tabTo(page, page.getByRole("button", { name: "Save", exact: true }));
      await page.keyboard.press("Enter");
      await expect(page.getByText("Saved the hardening settings.")).toBeVisible();
      expect(readFileSync(file, "utf8")).toContain("admin_sudo_nopasswd: 'false'");
      // On, by keyboard: a real true.
      const again = page.getByRole("combobox", { name: "Passwordless sudo for the admin user" });
      await tabTo(page, again);
      await page.keyboard.type("On");
      await expect(again).toHaveValue("true");
      await tabTo(page, page.getByRole("button", { name: "Save", exact: true }));
      await page.keyboard.press("Enter");
      await expect(page.getByRole("checkbox", { name: "Passwordless sudo for the admin user" })).toBeChecked();
      expect(readFileSync(file, "utf8")).toContain("admin_sudo_nopasswd: true");
    } finally {
      writeFileSync(file, original);
    }
  });

  test("a Kubernetes cluster by keyboard: its fields, a write-only token, a member and a check run", async ({ page }) => {
    await page.goto("/defaults");
    await settled(page);
    const clusters = page.getByRole("form", { name: "Kubernetes clusters" });
    await expect(clusters.getByText("No clusters yet.")).toBeVisible();
    await tabTo(page, clusters.getByRole("button", { name: "Add a cluster" }));
    await page.keyboard.press("Enter");
    await tabTo(page, clusters.getByLabel("Name (required)", { exact: true }));
    await page.keyboard.type("lab");
    await tabTo(page, clusters.getByRole("combobox", { name: "k3s version (required)" }));
    await page.keyboard.type("v1.36.5"); // type-ahead picks the release
    await expect(clusters.getByRole("combobox", { name: "k3s version (required)" })).toHaveValue("v1.36.5+k3s1");
    await tabTo(page, clusters.getByLabel("API address (VIP)", { exact: true }));
    await page.keyboard.type("10.10.10.99");
    // The packaged components are a group of checkboxes; servicelb is left out by default.
    const traefik = clusters.getByRole("checkbox", { name: "traefik" });
    await tabTo(page, traefik);
    await page.keyboard.press("Space");
    await expect(traefik).toBeChecked();
    await expect(clusters.getByRole("checkbox", { name: "servicelb" })).toBeChecked();
    const token = clusters.getByLabel("Server join token", { exact: true });
    await expect(token).toHaveAttribute("type", "password");
    await tabTo(page, token);
    await page.keyboard.type("short");
    await tabTo(page, clusters.getByRole("button", { name: "Save the clusters" }));
    await page.keyboard.press("Enter");
    // Refused, and the typed token is gone from the page.
    const summary = page.locator("#clusters-error-summary");
    await expect(summary).toBeFocused();
    await expect(summary).toContainText("Server join token isn't in the accepted format");
    await expect(token).toHaveValue("");
    await expect(token).toHaveAttribute("aria-invalid", "true");
    await checkAxe(page, "/defaults with a cluster error");
    await tabTo(page, clusters.getByRole("button", { name: "Save the clusters" }));
    await page.keyboard.press("Enter");
    await expect(page.getByRole("status").filter({ hasText: "Saved 1 cluster(s)." })).toBeVisible();

    // A token made by the server is shown once, and gone once hidden.
    const make = page.getByRole("button", { name: "Make a token and show it once" }).first();
    await tabTo(page, make);
    await page.keyboard.press("Enter");
    const shown = page.getByRole("heading", { name: "Server join token of lab" });
    await expect(shown).toBeVisible();
    const value = await page.locator(".token-once code.fp").textContent();
    expect(value).toMatch(/^[0-9a-f]{64}$/);
    await checkAxe(page, "/defaults with a token shown once");
    await checkKeyboard(page, "/defaults");
    await page.goto("/defaults");
    await settled(page);
    await expect(page.locator("body")).not.toContainText(value!);
    await expect(page.locator("#f-clusters-0-k8s_token-saved")).toHaveText("A token is saved. Leave this empty to keep it.");

    // The flow's server joins as a server; the Run page then offers the cluster's check runs.
    await page.goto("/servers");
    await settled(page);
    const cluster = page.getByRole("combobox", { name: "Kubernetes cluster, row 1" });
    await tabTo(page, cluster);
    await page.keyboard.type("lab");
    await expect(cluster).toHaveValue("lab");
    const role = page.getByRole("combobox", { name: "Kubernetes role, row 1" });
    await tabTo(page, role);
    await page.keyboard.type("server");
    await expect(role).toHaveValue("server");
    await tabTo(page, page.getByRole("button", { name: "Save", exact: true }));
    await page.keyboard.press("Enter");
    await expect(page.getByRole("status").filter({ hasText: "Saved 1 server(s)." })).toBeVisible();
    await page.goto("/run");
    await settled(page);
    const runs = page.getByRole("region", { name: "Kubernetes clusters" });
    await expect(runs).toContainText("Before a run it needs its agent join token (Defaults page).");
    await checkAxe(page, "/run with a cluster");
    await checkKeyboard(page, "/run");

    // Leave the flow's server and the settings as they were, for the tests after this one.
    await post(page, "/servers", { server_count: "1", "servers-0-name": "srv-01", "servers-0-ansible_host": "10.10.10.61",
      "servers-0-pve_vmid": "4061", "servers-0-firewall_ports": "443/tcp",
      // A column left out keeps its stored value: the membership is emptied.
      "servers-0-k8s_cluster": "", "servers-0-k8s_role": "none" });
    await post(page, "/clusters", { cluster_count: "0" });
  });

  test("the theme switch: arrow keys choose, the page follows at once", async ({ page }) => {
    await page.goto("/");
    await settled(page);
    const dark = page.getByRole("radio", { name: "Dark" });
    await tabTo(page, dark);
    await expect(dark).toBeChecked();
    await page.keyboard.press("ArrowRight");
    await expect(page.getByRole("radio", { name: "Light" })).toBeFocused();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await page.keyboard.press("ArrowRight");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "system");
    await page.keyboard.press("Escape");
    await expect(page.getByRole("radio", { name: "System" })).toBeFocused();
    await page.keyboard.press("ArrowLeft");
    await page.keyboard.press("ArrowLeft");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expect(dark).toBeFocused();
  });

  test("the UI offers only the accent palettes listed here", async ({ page }) => {
    await page.goto("/");
    await settled(page);
    // If a palette picker appears, add its palettes to PALETTES so every check runs with each of them.
    const pickers = page.getByRole("group", { name: /accent|palette|colour|color/i });
    expect(await pickers.count() > 0 ? await pickers.getByRole("radio").count() : 1).toBe(PALETTES.length);
  });
});
