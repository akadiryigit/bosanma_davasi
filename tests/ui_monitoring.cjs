// Browser test of the monitoring page (/izleme) in the Edge installed on Windows.
//
//   node tests/ui_monitoring.cjs <base-url> <admin-user> <password> <screenshot-dir>
//
// The user must be in ADMIN_USERS. Makes one failed login on purpose (to see it in the access log).
const { chromium } = require("playwright-core");
const path = require("path");

const [base, user, password, shots] = process.argv.slice(2);
const results = [];
const check = (name, ok, extra = "") => { results.push(ok); console.log(`${ok ? "PASS" : "FAIL"} ${name}${extra ? " — " + extra : ""}`); };

(async () => {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));

  // a failed attempt first, then the real login
  await page.goto(`${base}/giris`);
  await page.fill("input[name=name]", user);
  await page.fill("input[name=password]", "kesinlikle-yanlis-sifre");
  await Promise.all([page.waitForURL(/hata=1/), page.click("button.primary")]);
  await page.fill("input[name=name]", user);
  await page.fill("input[name=password]", password);
  await Promise.all([page.waitForURL(`${base}/`), page.click("button.primary")]);

  // sidebar link is visible for an admin
  check("monitoring link visible for admin", await page.isVisible("#monitoring-link"));

  await page.goto(`${base}/izleme`);
  await page.waitForSelector("#tiles .tile");
  check("six stat tiles", await page.locator("#tiles .tile").count() === 6);
  const failedTile = await page.textContent("#tiles .tile:last-child");
  check("failed login shows on the security tile", /hatalı deneme/.test(failedTile) && /⚠/.test(failedTile), failedTile.replace(/\s+/g, " "));
  check("cost chart rendered", await page.locator("#cost-chart svg .col").count() === 30);
  check("legend present", await page.locator("#cost-legend .key").count() >= 1);
  // hover a day that has cost, if any
  const cols = page.locator("#cost-chart .col");
  let hovered = false;
  for (let i = 29; i >= 0 && !hovered; i--) {
    if (await cols.nth(i).locator("path, rect:not(.hit)").count()) {
      await cols.nth(i).locator(".hit").hover();
      hovered = await page.isVisible("#tooltip");
    }
  }
  check("tooltip on hover", hovered, hovered ? (await page.textContent("#tooltip")).replace(/\s+/g, " ").slice(0, 90) : "no day with cost");
  await page.click('#period [data-p="today"]');
  check("period switch", await page.isVisible('#period [data-p="today"].on'));
  await page.click(".table-view summary");
  check("table view", await page.locator("#cost-table table").count() === 1);
  await page.screenshot({ path: path.join(shots, "m1_genel.png"), fullPage: true });

  // AI requests tab
  await page.click('[data-tab="istekler"]');
  await page.waitForSelector("#t-rows tr");
  const before = await page.textContent("#t-count");
  await page.selectOption("#t-status", "error");
  await page.waitForFunction((b) => document.querySelector("#t-count").textContent !== b, before);
  const errorRows = await page.locator("#t-rows tr").allTextContents();
  check("status filter (errors only)", errorRows.every((t) => /Hata|Kayıt yok/.test(t)), `${errorRows.length} rows`);
  await page.selectOption("#t-status", "");
  await page.waitForFunction((b) => document.querySelector("#t-count").textContent === b, before);
  await page.click("#t-rows tr.click");
  await page.waitForSelector("#t-detail .span");
  check("trace detail with spans", await page.locator("#t-detail .span").count() >= 1);
  await page.screenshot({ path: path.join(shots, "m2_istekler.png"), fullPage: false });

  // access log tab
  await page.click('[data-tab="erisim"]');
  await page.waitForSelector("#a-rows tr");
  const log = await page.textContent("#a-rows");
  check("access log lists the failed and the successful login", /Hatalı giriş denemesi/.test(log) && /Giriş/.test(log));
  await page.selectOption("#a-event", "giris_hatali");
  await page.waitForFunction(() => [...document.querySelectorAll("#a-rows tr")].every((r) => /Hatalı giriş|Kayıt yok/.test(r.textContent)));
  check("event filter", true);
  const ipCell = await page.textContent("#a-rows tr:first-child td:nth-child(5)");
  check("IP address recorded", /\d+\.\d+\.\d+\.\d+/.test(ipCell), ipCell);
  await page.screenshot({ path: path.join(shots, "m3_erisim.png"), fullPage: false });

  // system tab
  await page.click('[data-tab="sistem"]');
  await page.waitForSelector("#system .meter");
  const sys = await page.textContent("#system");
  check("system tab: disk, content, users", /boş/.test(sys) && /WhatsApp mesajı/.test(sys) && /Yönetici/.test(sys));
  await page.screenshot({ path: path.join(shots, "m4_sistem.png"), fullPage: true });

  check("no JavaScript errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  const failed = results.filter((r) => !r).length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
