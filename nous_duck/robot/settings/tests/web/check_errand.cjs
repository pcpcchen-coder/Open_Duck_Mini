// 「叫人起床」預約頁的無頭瀏覽器檢查（ADR-0035），對**假的 duckd**（tests/fake_errands.py，mock；不會出發）。
// check_settings.cjs 會呼叫 checkErrand()；也可以單獨跑（約 30 秒）：
//   PYTHON=<python> node nous_duck/robot/settings/tests/web/check_errand.cjs [輸出截圖的目錄]
// 驗證層級：無頭瀏覽器＋假 duckd。不是實機。
const path = require("node:path");
const fs = require("node:fs");
const net = require("node:net");

// t：{ browser, ok, until, run, freePort, work, outDir, robot, external, consoleErrors }
async function checkErrand(t) {
  const { browser, ok, until, run, freePort, work, outDir, robot, external, consoleErrors } = t;
  const port = await freePort(), base = `http://127.0.0.1:${port}`, dir = path.join(work, "settings-er"), sock = path.join(work, "er.sock");
  const startDuckd = () => run("fakeduckd-er", path.join(robot, "settings"), ["tests/fake_duckd_moves.py", "--socket", sock, "--settings-dir", dir], {});
  let duckd = startDuckd();
  run("settings-er", path.join(robot, "settings"), ["-m", "duck_settings", "--dir", dir, "--bind", "127.0.0.1", "--port", String(port), "--display-name", "duck-sim（模擬）"], { DUCKD_SOCKET: sock });
  const get = async (p) => (await fetch(base + p)).json();
  const ctl = (req) => new Promise((resolve, reject) => { const c = net.createConnection(sock, () => c.write(JSON.stringify(req) + "\n")); let b = ""; c.on("data", (d) => { b += d; if (b.includes("\n")) { c.end(); resolve(JSON.parse(b)); } }); c.on("error", reject); });
  ok("預約：設定頁連上假的 duckd", await until(async () => (await get("/api/errand_status")).supported));
  const open = async (viewport, mobile) => {
    const p = await browser.newPage({ viewport, locale: "zh-TW", isMobile: !!mobile, hasTouch: !!mobile, deviceScaleFactor: mobile ? 2 : 1 });
    p.on("pageerror", (e) => consoleErrors.push(String(e)));
    p.on("request", (r) => { const u = r.url(); if (!u.startsWith(base) && !u.startsWith("data:")) external.push(u); });
    await p.goto(base + "/"); await p.waitForSelector("#errand-save:not([disabled])");
    return p;
  };
  const p = await open({ width: 1280, height: 900 });
  const text = (sel) => p.locator(sel).innerText();
  const items = () => p.locator("#errand-list [data-errand]");
  const local = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const plus = (n) => { const d = new Date(); d.setDate(d.getDate() + n); return local(d); };
  const fill = async (place, date, time) => { await p.selectOption("#errand-place", place); await p.fill("#errand-date", date); await p.fill("#errand-time", time); };

  ok("預約：排在走路後面，階段一寫明只提醒、不出發", (await p.locator("main > section").nth(1).getAttribute("id")) === "sec-errand" && /只提醒、不出發/.test(await text("#errand-phase-text")));
  ok("預約：標明是模擬的 duckd", /模擬/.test(await text("#errand-phase")));
  ok("預約：預設日期是鴨子的明天", (await p.inputValue("#errand-date")) === plus(1), await p.inputValue("#errand-date"));
  ok("預約：寫明叫完會留在房間、要留燈", /留在房間/.test(await text("#errand-form")) && /留一盞燈/.test(await text("#errand-form")));
  await p.click("#errand-save");
  ok("預約：沒選地點不送出", /請選地點/.test(await text("#errand-err")) && (await items().count()) === 0);
  await fill("room_a", plus(2), "07:00");
  await p.waitForTimeout(3500);  // 過一次輪詢：正在填的內容不能被清掉
  ok("預約：輪詢不清掉正在填的內容", (await p.inputValue("#errand-place")) === "room_a" && (await p.inputValue("#errand-date")) === plus(2) && (await p.inputValue("#errand-time")) === "07:00");
  await p.click("#errand-save");
  ok("預約：設好就列出來，通知沒送到照實寫，而且仍是有效", await until(async () => (await items().count()) === 1)
    && /有效/.test(await text("#errand-list")) && /通知還沒送到 Mac/.test(await text("#errand-list")) && /只提醒、不出發/.test(await text("#errand-list")), await text("#errand-list"));
  await fill("room_a", plus(2), "07:00"); await p.click("#errand-save");
  ok("預約：重複由 duckd 擋下，頁面顯示它的回覆", await until(async () => /已經有一張預約/.test(await text("#errand-err"))) && (await items().count()) === 1);
  await fill("room_b", plus(2), "07:05"); await p.click("#errand-save");
  ok("預約：太近只提醒，照樣設好", await until(async () => /可能會錯過/.test(await text("#errand-note"))) && (await items().count()) === 2);
  await fill("room_b", plus(60), "07:00"); await p.click("#errand-save");
  ok("預約：太遠由 duckd 擋下", await until(async () => /太久以後/.test(await text("#errand-err"))));
  await items().nth(1).getByRole("button", { name: "修改" }).click();
  ok("預約：修改時帶入原本的內容", (await p.inputValue("#errand-place")) === "room_b" && (await p.inputValue("#errand-time")) === "07:05" && /修改預約/.test(await text("#errand-form-title")));
  await p.fill("#errand-time", "09:30"); await p.click("#errand-save");
  ok("預約：修改＝作廢舊的、建立新的", await until(async () => /09:30/.test(await text("#errand-list"))) && (await items().count()) === 2 && !/07:05/.test(await text("#errand-list")) && (await p.locator("#errand-ended tr").count()) === 1);
  await items().nth(1).getByRole("button", { name: "取消" }).click();
  ok("預約：取消不用確認", await until(async () => (await items().count()) === 1) && (await p.locator("#errand-ended tr").count()) === 2);

  // 有人看著走的紀錄
  await ctl({ cmd: "errand-test", do: "add_run", args: ["room_b"] });
  const trips = p.locator("#errand-trips [data-trip]");
  ok("走過的紀錄：沒回答的列出來", await until(async () => (await trips.count()) === 1) && /還沒回答/.test(await trips.first().innerText()));
  await trips.first().getByRole("button", { name: "順利", exact: true }).click();
  ok("走過的紀錄：順利加一趟", await until(async () => /room_b：連續順利 3／5/.test(await text("#errand-trips")) && /已回答：順利/.test(await text("#errand-trips"))), await text("#errand-trips"));
  await trips.first().getByRole("button", { name: "不順利" }).click();
  ok("走過的紀錄：按錯可以改，不順利歸零", await until(async () => /room_b：連續順利 0／5/.test(await text("#errand-trips")) && /已回答：不順利/.test(await text("#errand-trips"))));
  await p.reload(); await p.waitForSelector("#errand-save:not([disabled])");
  ok("走過的紀錄：重新整理後，最近一趟的回答還在", await until(async () => (await trips.count()) === 1 && /已回答：不順利（按錯可以改）/.test(await trips.first().innerText())));
  await trips.first().getByRole("button", { name: "順利", exact: true }).click();
  ok("走過的紀錄：重新整理後還能改", await until(async () => /room_b：連續順利 3／5/.test(await text("#errand-trips")) && /已回答：順利/.test(await text("#errand-trips"))));
  await ctl({ cmd: "errand-test", do: "add_run", args: ["room_b"] }); await ctl({ cmd: "errand-test", do: "add_run", args: ["room_b"] });
  ok("走過的紀錄：不是最近一趟的，先說回答後不能改", await until(async () => (await trips.count()) === 2) && /回答後不能再改/.test(await trips.nth(0).innerText()) && !/不能再改/.test(await trips.nth(1).innerText()));
  await p.locator("#errand-trips-card").screenshot({ path: path.join(outDir, "errand-trips.png") });
  await trips.nth(0).getByRole("button", { name: "不順利" }).click();
  await until(async () => (await trips.count()) === 1);
  await ctl({ cmd: "errand-test", do: "add_run", args: ["room_a", true, false] });
  const ta = trips.filter({ hasText: "room_a" }), tb = trips.filter({ hasText: "room_b" });
  ok("走過的紀錄：沒有人看著的，不給按順利，並說明按不順利不能改回來", await until(async () => /沒有人看著，不算進連續順利/.test(await ta.innerText())) && /不能改回來/.test(await ta.innerText()) && (await ta.getByRole("button").count()) === 1);
  await ctl({ cmd: "errand-test", do: "add_run", args: ["room_b", false] });
  ok("走過的紀錄：沒跑完的寫不算順利，沒有按鈕", await until(async () => /沒有跑完，不算順利/.test(await text("#errand-trips"))) && (await tb.last().getByRole("button").count()) === 0);

  // 「沒人在場」總開關
  ok("總開關：預設關，每一項前提的狀態與會不會擋都列出來", (await text("#errand-unatt-chip")) === "關" && /沒成立・不能開/.test(await text('[data-check="tilt_stop"]'))
    && /成立[^]*最後確認/.test(await text('[data-check="box_stop"]')) && /讀不到・可以開/.test(await text('[data-check="mac_notice"]')), await text("#errand-unatt"));
  await p.click("#errand-unatt-on");
  ok("總開關：會擋的沒成立，duckd 拒絕並說是哪幾項", await until(async () => /打不開.*傾角停車.*行駛中喊停會停/.test(await text("#errand-unatt"))) && (await text("#errand-unatt-chip")) === "關");
  await p.locator("#sec-errand").screenshot({ path: path.join(outDir, "errand-desktop.png") });
  await ctl({ cmd: "errand-test", do: "pass_blockers" });
  await until(async () => !/沒成立/.test(await text('[data-check="tilt_stop"]')));
  await p.click("#errand-unatt-on");
  ok("總開關：可以開但沒成立的，先列後果，還沒送出", /不會跳出通知/.test(await text("#errand-ask")) && (await get("/api/errand_status")).unattended.enabled === false);
  await p.locator("#errand-unatt").screenshot({ path: path.join(outDir, "errand-ask.png") });
  await p.click("#errand-ask-no");
  ok("總開關：按先不要就沒事", (await p.locator("#errand-ask").count()) === 0 && (await text("#errand-unatt-chip")) === "關");
  await p.click("#errand-unatt-on"); await p.click("#errand-ask-yes");
  ok("總開關：看過再按一次才打開；走順的房間寫會自己出發", await until(async () => (await text("#errand-unatt-chip")) === "開" && /會自己出發/.test(await text("#errand-list")) && /已經打開/.test(await text("#errand-phase-text"))), await text("#errand-list"));
  await p.selectOption("#errand-place", "room_b");
  ok("總開關：開著時，沒走順的房間仍寫只提醒", /只提醒、不出發/.test(await text("#errand-place-note")));
  await p.click("#errand-unatt-off");
  ok("總開關：關掉不用確認", await until(async () => (await text("#errand-unatt-chip")) === "關" && /只提醒、不出發/.test(await text("#errand-list"))));
  await p.click("#errand-unatt-on"); await p.click("#errand-ask-yes");
  await until(async () => (await text("#errand-unatt-chip")) === "開");
  await ctl({ cmd: "errand-test", do: "set_save_fails", args: [true] });
  await p.click("#errand-unatt-off");
  ok("總開關：關了但沒存好，說已經關了，不說沒有接受", await until(async () => /已經關了，但沒存進檔案/.test(await text("#errand-unatt-err")) && (await text("#errand-unatt-chip")) === "關"));
  await items().first().getByRole("button", { name: "取消" }).click();
  ok("預約：取消沒存好，說不會出發但還沒存好", await until(async () => /不會出發了，但取消還沒存進檔案/.test(await text("#errand-err"))));
  await ctl({ cmd: "errand-test", do: "set_save_fails", args: [false] });
  await p.click("#errand-unatt-on"); await p.click("#errand-ask-yes");
  ok("總開關：存得進去後，沒存好的說明收掉", await until(async () => (await text("#errand-unatt-chip")) === "開") && (await p.locator("#errand-unatt-err").count()) === 0);
  await ctl({ cmd: "errand-test", do: "duckd_turns_off" });
  ok("總開關：鴨子自己關掉時，寫出原因", await until(async () => /傾斜停車，鴨子自己關掉/.test(await text("#errand-unatt")) && (await text("#errand-unatt-chip")) === "關"));
  ok("變更紀錄看得到預約與開關，附來源 IP", await until(async () => { const s = await text("#sysbody"); return /127\.0\.0\.1.*新增叫人預約 .*room_a/.test(s) && /打開「沒人在場」：duckd 已照做/.test(s) && /打開「沒人在場」：duckd 沒有接受/.test(s); }, 8000));

  // 手機寬度
  const ph = await open({ width: 390, height: 844 }, true);
  await until(async () => (await ph.locator("#errand-list [data-errand]").count()) === 1);
  ok("預約：手機寬度沒有水平捲動", await ph.evaluate(() => document.documentElement.scrollWidth <= 391));
  await ph.locator("#sec-errand").screenshot({ path: path.join(outDir, "errand-phone.png") });
  await ph.close();

  await ctl({ cmd: "errand-test", do: "set_store_problem", args: ["store_unreadable"] });
  ok("預約檔讀不到：說讀不到，不顯示成沒有預約", await until(async () => /檔案讀不到/.test(await text("#errand-why"))) && !(await p.locator("#errand-list").isVisible()));
  await ctl({ cmd: "errand-test", do: "set_store_problem" });
  // 網路整個斷掉（請求沒有回應，也沒有錯誤）：不能一直留著舊的清單，送出的不能說失敗或成功
  await until(async () => p.locator("#errand-list").isVisible());
  const hang = () => {};
  await p.route("**/api/errand_cancel", hang);
  await items().first().getByRole("button", { name: "取消" }).click();
  await p.route("**/api/errand_status", hang);
  ok("請求卡住：清單與開關收起來，顯示讀不到", await until(async () => /讀不到預約.*沒有回應/.test(await text("#errand-why"))) && !(await p.locator("#errand-list").isVisible()) && !(await p.locator("#errand-unatt").isVisible()));
  ok("請求卡住：送出的寫不知道有沒有成功", await until(async () => /不知道有沒有成功/.test(await text("#toast"))));
  await p.unroute("**/api/errand_status", hang); await p.unroute("**/api/errand_cancel", hang);
  ok("連回來後清單重新出現，而且還能操作", await until(async () => (await items().count()) === 1 && await items().first().getByRole("button", { name: "取消" }).isEnabled()));
  // 舊版 duckd、duckd 不在：不留舊的清單
  fs.writeFileSync(sock + ".mode", "no_moves");
  ok("舊版 duckd：說還沒有預約功能，不顯示表單", await until(async () => /還沒有預約功能/.test(await text("#errand-why"))) && !(await p.locator("#errand-body").isVisible()));
  fs.writeFileSync(sock + ".mode", "ok");
  await until(async () => p.locator("#errand-body").isVisible());
  duckd.kill("SIGKILL");
  ok("duckd 不在：顯示讀不到、鴨子不會出發，清單與開關都收起來", await until(async () => /讀不到/.test(await text("#errand-why")) && /不會出發/.test(await text("#errand-why"))) && !(await p.locator("#errand-list").isVisible()) && !(await p.locator("#errand-unatt").isVisible()));
  await p.close();
}
module.exports = { checkErrand };

if (require.main === module) {
  const os = require("node:os");
  const { spawn } = require("node:child_process");
  const { chromium } = require("playwright");
  const robot = path.resolve(__dirname, "..", "..", ".."), outDir = path.resolve(process.argv[2] || path.join(robot, "settings", "dist", "screens"));
  fs.mkdirSync(outDir, { recursive: true });
  const work = fs.mkdtempSync(path.join(fs.existsSync("/tmp") ? "/tmp" : os.tmpdir(), "ducks-")), procs = [], external = [], consoleErrors = [];
  let failed = false;
  const ok = (name, cond, detail) => { console.log((cond ? "✓ " : "✗ ") + name + (!cond && detail !== undefined ? "  → " + JSON.stringify(detail) : "")); if (!cond) failed = true; };
  const until = async (fn, ms = 15000, step = 150) => { const end = Date.now() + ms; for (;;) { let v; try { v = await fn(); } catch (e) { v = false; } if (v) return v; if (Date.now() > end) return false; await new Promise((r) => setTimeout(r, step)); } };
  const freePort = () => new Promise((resolve) => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const q = s.address().port; s.close(() => resolve(q)); }); });
  const run = (name, cwd, args, env) => { const log = fs.openSync(path.join(work, name + ".log"), "w"); const c = spawn(process.env.PYTHON || "python3", args, { cwd, env: { ...process.env, PYTHONUNBUFFERED: "1", ...env }, stdio: ["ignore", log, log] }); procs.push(c); return c; };
  (async () => {
    const browser = await chromium.launch();
    await checkErrand({ browser, ok, until, run, freePort, work, outDir, robot, external, consoleErrors });
    ok("沒有外部請求、沒有頁面錯誤", !external.length && !consoleErrors.length, { external, consoleErrors });
    await browser.close();
  })().catch((e) => { console.error(e); failed = true; }).finally(() => { procs.forEach((c) => c.kill("SIGKILL")); fs.rmSync(work, { recursive: true, force: true }); process.exit(failed ? 1 : 0); });
}
