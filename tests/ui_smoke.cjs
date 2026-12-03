// Browser test of the UI against a running local app, using the Edge installed on Windows.
//
//   node tests/ui_smoke.cjs <base-url> <user> <password> <screenshot-dir>
//
// Needs the "playwright-core" npm package (NODE_PATH may point to it). Sends one cheap
// chat question ("Hızlı" tier) and one correspondence message; the caller cleans up.
const { chromium } = require("playwright-core");
const path = require("path");

const [base, user, password, shots] = process.argv.slice(2);
const results = [];
const check = (name, ok, extra = "") => { results.push({ name, ok }); console.log(`${ok ? "PASS" : "FAIL"} ${name}${extra ? " — " + extra : ""}`); };

(async () => {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  const page = await browser.newPage({ viewport: { width: 1500, height: 950 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const shot = (name) => page.screenshot({ path: path.join(shots, name) });

  // login
  await page.goto(`${base}/giris`);
  await page.fill("input[name=name]", user);
  await page.fill("input[name=password]", password);
  await Promise.all([page.waitForURL(`${base}/`), page.click("button.primary")]);
  check("login", page.url() === `${base}/`);

  // ---------------------------------------------------------------- documents explorer
  await page.click("[data-view=belgeler]");
  await page.waitForSelector("#doc-rows tr");
  const total = await page.textContent("#docs-count");
  check("explorer shows documents", /\(\d+\)/.test(total), total);
  check("upload form hidden until asked for", await page.isHidden("#upload-box"));

  // upload through the form into a new folder
  await page.click("#upload-open");
  await page.fill("#upload-folder", "yuklemeler/ui-test");
  await page.setInputFiles("#upload-files", { name: "ui_yukleme.txt", mimeType: "text/plain", buffer: Buffer.from("UI yükleme testi") });
  await page.click("#upload-box button[type=submit]");
  await page.waitForFunction(() => document.querySelector("#upload-status").textContent.startsWith("✓"), null, { timeout: 30000 });
  const uploadedRow = await page.textContent("#doc-rows");
  const folderVisible = await page.isVisible('[data-folder="yuklemeler/ui-test"]');
  check("upload into a new folder shows the file", uploadedRow.includes("ui yukleme") && folderVisible,
        `row: ${uploadedRow.replace(/\s+/g, " ").trim().slice(0, 80)} | folder in tree: ${folderVisible} | crumb: ${await page.textContent("#folder-path")}`);
  await page.click("#upload-cancel");
  await page.click('[data-folder="drive/Deliller"] .tree-name');
  await page.waitForSelector('[data-folder="drive/Deliller/Video"]');
  await page.click('[data-folder="drive/Deliller/Video"] .tree-name');
  await page.click('[data-folder="drive/Deliller/Video/Evin_Pislikleri"] .tree-name');
  let rows = await page.locator("#doc-rows tr").count();
  check("folder filter", rows > 20 && rows < 40, `${rows} rows in Evin_Pislikleri`);
  await page.selectOption("#doc-kind", "video");
  rows = await page.locator("#doc-rows tr").count();
  check("kind filter (video)", rows === 18, `${rows} videos`);
  await page.selectOption("#doc-sort", "size-desc");
  const firstSize = await page.textContent("#doc-rows tr:first-child td:nth-child(5)");
  check("sort by size", /MB/.test(firstSize) && parseFloat(firstSize) > 300, firstSize);
  await page.fill("#doc-search", "IMG 2629");
  rows = await page.locator("#doc-rows tr").count();
  check("search", rows === 1, `${rows} result`);
  await shot("1_belgeler.png");

  // video plays (MOV remuxed to MP4)
  await page.click("#doc-rows tr:first-child");
  await page.waitForSelector("#panel video.player");
  const playable = await page.waitForFunction(() => {
    const v = document.querySelector("#panel video.player");
    return v && v.readyState >= 1 ? { duration: v.duration, w: v.videoWidth } : false;
  }, null, { timeout: 120000 }).then((h) => h.jsonValue()).catch(() => null);
  check("video loads in browser", !!playable && playable.duration > 1, JSON.stringify(playable));
  await page.evaluate(() => { const v = document.querySelector("#panel video.player"); v.currentTime = Math.min(5, v.duration / 2); });
  const seeked = await page.waitForFunction(() => document.querySelector("#panel video.player").currentTime > 1, null, { timeout: 30000 })
    .then(() => true).catch(() => false);
  check("video seeking", seeked);
  check("folder tree steps aside while a file is open", await page.isHidden("#folder-tree"));
  await shot("2_video.png");
  await page.click("#panel-close");

  // ---------------------------------------------------------------- guide + back button
  await page.click("#show-guide");
  await page.waitForSelector("#panel .guide .cite[data-b]");
  await page.click("#panel .guide .cite[data-b]");
  await page.waitForFunction(() => document.querySelector("#panel-title").textContent.startsWith("B"));
  check("back button shown after opening a file from the guide", await page.isVisible("#panel-back"));
  await page.click("#panel-back");
  const titleAfterBack = await page.textContent("#panel-title");
  check("back returns to the guide", titleAfterBack === "Delil rehberi" && await page.isVisible("#panel .guide"), titleAfterBack);
  await shot("3_rehber_geri.png");
  await page.click("#panel-close");
  check("close hides the panel", await page.isHidden("#panel"));

  // ---------------------------------------------------------------- correspondence
  await page.click("[data-view=yazisma]");
  await page.waitForSelector("#mail-composer");
  await page.fill("#mail-input", "UI testi: lütfen Eylül bordrosunu yükleyin.");
  await page.selectOption("#mail-kind", "talep");
  await page.setInputFiles("#mail-files", { name: "ui_test_ek.txt", mimeType: "text/plain", buffer: Buffer.from("UI test eki") });
  await page.click("#mail-composer button.primary");
  await page.waitForSelector(".letter.request .pill.open");
  const letterText = await page.textContent(".letter.request:last-of-type .text");
  check("request sent with attachment", letterText.includes("UI testi") && await page.locator(".letter.request:last-of-type .files .cite").count() === 1);
  await page.click(".letter.request:last-of-type [data-to=tamam]");
  await page.waitForSelector(".letter.request:last-of-type .pill.done");
  check("request marked done", true);
  await shot("4_yazisma.png");

  // ---------------------------------------------------------------- chat: steps collapsed
  await page.click("[data-view=sohbet]");
  await page.selectOption("#mode", "hizli");
  await page.fill("#input", "Kira sözleşmesinde depozito ne kadar?");
  await page.click("#send");
  await page.waitForSelector(".msg.assistant:last-child .body");  // bubble appears once the chat is created
  await page.waitForFunction(() => {
    const body = document.querySelector(".msg.assistant:last-child .body");
    return body && !body.classList.contains("typing");
  }, null, { timeout: 120000 });
  const steps = page.locator(".msg.assistant:last-child details.steps");
  const collapsed = !(await steps.evaluate((d) => d.open));
  const summary = await steps.locator("summary").textContent();
  const answer = await page.textContent(".msg.assistant:last-child .body");
  check("steps collapsed by default", collapsed && /Araştırma: \d+ adım/.test(summary), summary.trim());
  await steps.locator("summary").click();
  const listed = await steps.locator("ol li").count();
  check("steps expand into a numbered list", listed >= 1, `${listed} steps`);
  check("answer shown", /3\.840/.test(answer), answer.slice(0, 120));
  await shot("5_sohbet_adimlar.png");

  check("no JavaScript errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  const failed = results.filter((r) => !r.ok).length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
