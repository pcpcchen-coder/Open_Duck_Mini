// 鏡頭分區的無頭瀏覽器檢查。對象是 mock：tests/camera_ready.py 把項目換成「已經接好」的樣子，不是真的鏡頭服務。
// 用法：NODE_PATH=... PYTHON=... node check_camera.cjs [截圖資料夾]
const { spawn } = require("node:child_process"), fs = require("node:fs"), os = require("node:os"), path = require("node:path");
const { chromium } = require("playwright");
const ROOT = path.resolve(__dirname, "../.."), shots = process.argv[2], PORT = Number(process.env.CAMERA_PORT || 18397);
let failed = 0;
const ok = (name, pass, extra) => { console.log((pass ? "✓ " : "✗ ") + name + (pass || extra === undefined ? "" : " → " + extra)); if (!pass) failed++; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, ms = 8000) { const end = Date.now() + ms; for (;;) { if (await fn()) return true; if (Date.now() > end) return false; await sleep(150); } }

(async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "duck-camera-"));
  const server = spawn(process.env.PYTHON || "python3", [path.join(ROOT, "tests/camera_ready.py"), dir, String(PORT)], { stdio: ["ignore", "pipe", "inherit"] });
  let browser;
  try {
    const pid = Number(await new Promise((res, rej) => { server.stdout.once("data", (d) => res(String(d))); server.once("exit", () => rej(new Error("設定頁沒有起來"))); }));
    fs.mkdirSync(path.join(dir, "applied"), { recursive: true });
    const report = (service, values) => fs.writeFileSync(path.join(dir, "applied", service + ".json"), JSON.stringify({ service, pid, values }));
    const live = (doc) => fs.writeFileSync(path.join(dir, "camera-live.json"), JSON.stringify({ v: 1, at: Date.now() / 1000, ...doc }));
    const stored = () => { try { return JSON.parse(fs.readFileSync(path.join(dir, "settings.json"), "utf8")).values; } catch (e) { return {}; } };
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 1100, height: 1500 } });
    const jsErrors = []; page.on("pageerror", (e) => jsErrors.push(e.message));
    await page.goto("http://127.0.0.1:" + PORT + "/");
    const card = (key) => page.locator('[id="card-' + key + '"]');
    const text = (key) => card(key).innerText();
    const SW = 'input[role="switch"]';
    await card("camera.photo").waitFor();

    ok("沒有回報：寫「不知道」，不畫成關", /目前 不知道/.test(await text("camera.photo")) && (await card("camera.photo").locator(SW).count()) === 0, await text("camera.photo"));
    ok("沒有回報：兩個方向都能選", (await card("camera.photo").getByText("設成開").isEnabled()) && (await card("camera.photo").getByText("設成關").isEnabled()));
    ok("即時狀態沒有檔案時寫讀不到", /讀不到/.test(await page.locator("#camera-live").innerText()));
    ok("還沒接的開關停用，寫明看不到現在開或關", /規劃中/.test(await text("camera.tags")) && /看不到/.test(await text("camera.tags")) && (await card("camera.tags").locator("button").count()) === 0);
    ok("張數寫明不是使用者的決定", /不是你的決定/.test(await text("camera.photo_per_talk")));

    report("duck-camera", { "camera.photo": true, "camera.photo_idle_s": 30, "camera.photo_open_max_s": 120 });
    report("duckd", { "camera.photo": true, "camera.photo_per_talk": 20 });
    live({ camera: "off", doing: "none", why: "沒有人在用", calibration: "missing" });
    ok("沒寫進設定檔時顯示服務回報的「開」，不用重新整理", await until(async () => /目前 開/.test(await text("camera.photo")) && /啟動參數/.test(await text("camera.photo")) && await card("camera.photo").locator(SW).isChecked()));
    ok("即時狀態：關著與原因", await until(async () => /鏡頭 關著[\s\S]*沒有人在用/.test(await page.locator("#camera-live").innerText())));
    if (shots) {
      await page.locator("#sec-camera").evaluate((e) => window.scrollTo(0, e.getBoundingClientRect().top + scrollY - document.querySelector("header").getBoundingClientRect().height - 12));
      live({ camera: "off", doing: "none", why: "沒有人在用", calibration: "missing" }); await sleep(2500);
      await page.screenshot({ path: path.join(shots, "camera-section.png") });
    }
    ok("沒有拿「設定被別的地方改過」嚇人", (await page.getByText("設定被別的地方改過了").count()) === 0);

    await card("camera.photo").getByText("把現在的值存進設定").click();
    await page.click("#save");
    ok("和現在一樣的值也存得進去", await until(async () => stored()["camera.photo"] === true && /已生效/.test(await text("camera.photo"))), await text("camera.photo"));
    await until(async () => !(await page.locator("#savebar").getAttribute("class")).includes(" on"));
    await card("camera.photo").locator(SW).uncheck({ force: true });
    await page.click("#save");
    ok("關掉：存進設定檔，服務還沒套用前不寫已生效", await until(async () => stored()["camera.photo"] === false && /目前 關/.test(await text("camera.photo")) && !/已生效/.test(await text("camera.photo"))));
    report("duck-camera", { "camera.photo": false });
    ok("只有一個服務套用還不算", await until(async () => /等 duckd 套用/.test(await text("camera.photo"))), await text("camera.photo"));
    report("duckd", { "camera.photo": false });
    ok("兩個都套用才寫已生效", await until(async () => /已生效/.test(await text("camera.photo"))));

    // 設定檔沒寫、服務其實開著：直接關掉也要送得出去（原本會被當成沒改）
    fs.rmSync(path.join(dir, "settings.json"));
    report("duck-camera", { "camera.photo": true }); report("duckd", { "camera.photo": true });
    ok("設定檔不見了就回到服務回報的值", await until(async () => /目前 開/.test(await text("camera.photo"))));
    await until(async () => await card("camera.photo").locator(SW).isChecked());
    await card("camera.photo").locator(SW).uncheck({ force: true });
    await page.click("#save");
    ok("沒寫進設定檔時也關得掉", await until(async () => stored()["camera.photo"] === false));

    fs.writeFileSync(path.join(dir, "settings.json"), JSON.stringify({ schema_version: 1, revision: 50, values: { "camera.photo": "yes" } }));
    ok("寫壞的值當成關並說明", await until(async () => /值不合格，現在當成「關」/.test(await text("camera.photo"))), await text("camera.photo"));
    ok("沒有 JavaScript 錯誤", jsErrors.length === 0, jsErrors.join("；"));
  } finally {
    if (browser) await browser.close();
    server.removeAllListeners("exit"); server.kill();
    fs.rmSync(dir, { recursive: true, force: true });
  }
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
