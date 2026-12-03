// Browser test of the profile page against a running local app (Edge installed on Windows).
//
//   node tests/ui_profile.cjs <base-url> <user> <password> <screenshot-dir>
//
// Changes the test user's profile and password (back again at the end); no AI calls.
const { chromium } = require("playwright-core");
const path = require("path");

const [base, user, password, shots] = process.argv.slice(2);
const results = [];
const check = (name, ok, extra = "") => { results.push({ name, ok }); console.log(`${ok ? "PASS" : "FAIL"} ${name}${extra ? " — " + extra : ""}`); };

async function login(page, pw) {
  await page.goto(`${base}/giris`);
  await page.fill("input[name=name]", user);
  await page.fill("input[name=password]", pw);
  await Promise.all([page.waitForURL(`${base}/`), page.click("button.primary")]);
}

async function changePassword(page, current, next) {
  await page.fill("#password-form [name=current]", current);
  await page.fill("#password-form [name=new]", next);
  await page.fill("#password-form [name=repeat]", next);
  await page.click("#password-form button[type=submit]");
  await page.waitForFunction(() => !["", "…"].includes(document.querySelector("#password-status").textContent), null, { timeout: 15000 });
  return page.textContent("#password-status");
}

(async () => {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  const page = await browser.newPage({ viewport: { width: 1500, height: 950 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const shot = (name) => page.screenshot({ path: path.join(shots, name) });

  await login(page, password);
  check("login", page.url() === `${base}/`);
  await page.waitForFunction(() => document.querySelector("#user-name").textContent.length > 2);

  // sidebar name opens the profile
  await page.click("#user-name");
  await page.waitForSelector("#view-profil:not([hidden])");
  const login_ = await page.textContent("#profile-login");
  check("profile opens from the sidebar name", login_.includes(user), login_);
  check("URL is #profil", page.url().endsWith("#profil"));
  await page.waitForSelector("#my-activity tbody tr");
  const firstEvent = await page.textContent("#my-activity tbody tr td:nth-child(2)");
  check("own activity listed (latest = login)", firstEvent.includes("Giriş"), firstEvent);

  // invalid phone: field error, nothing saved
  await page.fill("#profile-form [name=display_name]", "UI Test Avukat");
  await page.fill("#profile-form [name=title]", "Avukat");
  await page.fill("#profile-form [name=phone]", "0553 111 22 33");
  await page.click("#profile-form button[type=submit]");
  await page.waitForFunction(() => document.querySelector('[data-err="phone"]').textContent.length > 0);
  check("invalid phone shows a field error", (await page.textContent('[data-err="phone"]')).includes("+"));
  await shot("profil-hata.png");

  // valid input: saved, normalised, sidebar updated
  await page.fill("#profile-form [name=phone]", "+90 553 111 22 33");
  await page.click("#profile-form button[type=submit]");
  await page.waitForFunction(() => document.querySelector("#profile-status").textContent.includes("Kaydedildi"));
  check("saved", true);
  check("phone normalised", (await page.inputValue("#profile-form [name=phone]")) === "+905531112233");
  const side = await page.textContent("#user-name");
  check("sidebar shows the display name", side.includes("UI Test Avukat") && side.includes("Avukat"), side);
  check("field error cleared", (await page.textContent('[data-err="phone"]')) === "");
  await page.waitForFunction(() => document.querySelector("#my-activity tbody").textContent.includes("Profil güncellendi"));
  check("update shows in own activity", true);
  await shot("profil.png");

  // survives a reload (and #profil opens directly)
  await page.reload();
  await page.waitForSelector("#view-profil:not([hidden])");
  await page.waitForFunction(() => document.querySelector("#profile-form [name=display_name]").value !== "");
  check("profile persists after reload", (await page.inputValue("#profile-form [name=display_name]")) === "UI Test Avukat");

  // password: wrong current is refused, right one works, login with the new one
  const temp = password + "-yeni";
  check("wrong current password refused", (await changePassword(page, "yanlis-sifre", temp)).includes("yanlış"));
  check("password changed", (await changePassword(page, password, temp)).includes("✓"));
  check("password fields cleared", (await page.inputValue("#password-form [name=current]")) === "");
  await page.click(".user-row form button");
  await login(page, temp);
  check("login with the new password", page.url() === `${base}/`);
  await page.goto(`${base}/#profil`);
  await page.waitForSelector("#view-profil:not([hidden])");
  check("password restored", (await changePassword(page, temp, password)).includes("✓"));

  // other views still fine with the new names
  await page.click("[data-view=yazisma]");
  await page.waitForSelector("#letters");
  const waText = await page.textContent("#wa-buttons");
  check("WhatsApp buttons use display names", !/\bhilal\b|\babdulkadir\b/.test(waText), waText.trim() || "(none)");
  await shot("yazisma.png");

  check("no JavaScript errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  const failed = results.filter((r) => !r.ok).length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})();
