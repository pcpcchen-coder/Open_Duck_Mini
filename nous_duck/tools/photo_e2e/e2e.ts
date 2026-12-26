// 對話裡拍一張（ADR-0039）的兩端接線測試。用 run.sh 執行，說明見 README.md。
// 真的：duckd 行程（模擬身體）、鏡頭服務的 CameraService 與 PhotoTaker、AIOS 的 hub、app.duck.see 工具、CodexResponses。
// 假的（mock）：鏡頭畫面是合成的，看圖的後端是固定回答；不連 OpenAI、不開鏡頭、不連鴨子。
import { spawn, type ChildProcess } from "node:child_process";
import { createHash } from "node:crypto";
import { createSocket } from "node:dgram";
import { appendFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
const A = process.env.AIOS!, S = process.env.SCR!, D = process.env.ROBOT!;
const G = process.env.GROUP!;
if (!process.env.AIOS || !process.env.SCR) throw new Error("用 run.sh 執行");
const imp = (p: string) => import(join(A, p));
const { DuckLinkHub } = await imp("server/duck/link.ts");
const { DuckSee } = await imp("server/duck/see/see.ts");
const { DuckAdapter } = await imp("server/integrations/adapters/duck.ts");
const { IntegrationDispatcher } = await imp("server/integrations/dispatcher.ts");
const { IntegrationRegistry } = await imp("server/integrations/registry.ts");
const { CodexResponses } = await imp("server/codex-responses.ts");
const { CodexAuth } = await imp("server/codex-auth.ts");
const { codexTurn, scriptedFetch, writeCredentials } = await imp("tests/fixtures/fake-chatgpt.ts");
const run = mkdtempSync("/tmp/dk-"); // UNIX socket 路徑要短
const home = join(run, "h"), settings = join(run, "s"); mkdirSync(home); mkdirSync(settings);
const ctlFile = join(run, "ctl.json"); const ctl = (o: object) => writeFileSync(ctlFile, JSON.stringify(o)); ctl({});
const privacy = (camera: boolean) => writeFileSync(join(settings, "settings.json"), JSON.stringify({ version: 1, values: { "privacy.camera": camera, "privacy.mode": "normal" } }));
privacy(true);
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const until = async (f: () => boolean, ms = 15000, what = "") => { const t = Date.now(); while (!f()) { if (Date.now() - t > ms) throw new Error("逾時：" + what); await sleep(20); } };
const logs: string[] = [], audit: unknown[] = [];
const hub = new DuckLinkHub({ port: 0, log: (l: string) => logs.push(l) });
const port = await hub.start();
const events: any[] = []; hub.onEvent((e: any) => events.push(e));
writeCredentials(join(run, "cred"));
const auth = new CodexAuth({ dir: join(run, "cred"), onChange() {}, log: (l: string) => logs.push(l), fetch: scriptedFetch(() => new Response("{}", { status: 500 })).fetch });
let backendOk = true; const shots: string[] = [];
const { fetch } = scriptedFetch((req: any) => {
  const img = /data:image\/jpeg;base64,([A-Za-z0-9+/=]+)/.exec(req.body)?.[1]; if (img) shots.push(img);
  return backendOk ? codexTurn({ text: "（假模型）畫面中間有一張臉。" }) : new Response("no", { status: 500 });
});
const responses = new CodexResponses(auth, { model: "fixture-model", clientVersion: "0.1.0", turnTimeoutMs: 20000, baseUrl: "https://chatgpt.fixture/backend-api/codex", fetch });
const see = new DuckSee({ link: hub, responses });
const registry = new IntegrationRegistry({ enabled: { has: () => true } });
registry.register(new DuckAdapter(hub, { see, log: (l: string) => logs.push(l) }));
const dispatcher = new IntegrationDispatcher(registry, { audit: (e: unknown) => audit.push(e) });
const results: string[] = [];
const call = async (tool: string, args = {}) => { const t = Date.now(); const r = await dispatcher.execute({ tool, args, route: "live", actor: "agent", sessionId: "s", page: "duck", signal: new AbortController().signal }); results.push(JSON.stringify(r)); return { ...r, ms: Date.now() - t }; };
const freeUdp = async () => { const s = createSocket("udp4"); await new Promise<void>((r) => s.bind(0, "127.0.0.1", r)); const p = s.address().port; s.close(); return p; };
const percept = await freeUdp(); const sock = join(run, "d.sock");
const env = { PATH: process.env.PATH!, HOME: home, DUCKD_SOCKET: sock, CAM_CTL: ctlFile, SETTINGS: settings, PYTHONUNBUFFERED: "1" };
const files = { duckd: join(S, `duckd-${G}.log`), cam: join(S, `cam-${G}.log`) }; for (const f of Object.values(files)) rmSync(f, { force: true });
const py = (name: keyof typeof files, cwd: string, args: string[], extra = {}) => { const c = spawn(process.env[name === "cam" ? "PY_CAM" : "PY_DUCKD"]!, args, { cwd, env: { ...env, ...extra } }); for (const s of [c.stdout, c.stderr]) s.on("data", (b) => appendFileSync(files[name], b)); return c; };
const startDuck = () => py("duckd", join(D, "duckd"), ["-m", "duckd", "--url", `ws://127.0.0.1:${port}/duck-link`, "--body", "mock", "--photo", "--no-eyes", "--voice-port", "0", "--percept-port", String(percept), "--ctl-socket", sock, "--body-profile-file", join(run, "none.json"), "--duck-config", join(run, "none2.json"), "--log-level", "DEBUG"]);
const startCam = () => py("cam", join(D, "perception"), [join(import.meta.dirname, "cam.py")], { PYTHONPATH: `${D}/perception:${D}/settings` });
const camLog = () => { try { return readFileSync(files.cam, "utf8"); } catch { return ""; } };
const count = (s: string) => camLog().split(s).length - 1;
let bad = 0;
const check = (name: string, r: any, want: { status: string; has?: string }) => { const ok = r.status === want.status && (!want.has || r.message.includes(want.has)); if (!ok) bad++; console.log(`${ok ? "PASS" : "FAIL"}\t${name}\t${r.status}\t${(r.ms / 1000).toFixed(1)}s\t${r.message}\t${JSON.stringify(r.data?.duck_reason ?? r.data?.cause ?? "")}`); };
const truth = (name: string, ok: boolean, note = "") => { if (!ok) bad++; console.log(`${ok ? "PASS" : "FAIL"}\t${name}\t${note}`); };
const presence = (state: string) => hub.sendCommand("presence", { state }, { ttlMs: 2000, ackTimeoutMs: 1500 });
const udp = createSocket("udp4");
const wake = async () => { const n = events.length; udp.send(JSON.stringify({ v: 1, kind: "wake_word", keyword_id: "HELLO_YAZI", doa_deg: null, t_ms: Math.round(performance.now()), mock: true }), percept, "127.0.0.1"); await until(() => events.slice(n).some((e) => e.event === "wake_word"), 5000, "wake"); await presence("listening"); };
const SEE = "app.duck.see", CAM = "app.duck.camera";
const kids: ChildProcess[] = []; const stopKid = async (c: ChildProcess) => { const done = new Promise((r) => c.once("exit", r)); c.kill("SIGTERM"); await Promise.race([done, sleep(5000)]); };
try {
  let duck = startDuck(); kids.push(duck);
  await until(() => hub.snapshot().hello != null, 20000, "duckd 連線");
  truth("hello 宣告 photo", hub.snapshot().hello.photo === true, `camera=${JSON.stringify(hub.snapshot().hello.capabilities?.camera)}`);
  let cam: ChildProcess | null = null;
  const camReady = () => until(() => (hub.snapshot().state as any)?.capabilities?.camera?.status === "mock", 12000, "鏡頭服務就緒");
  const cams = async () => { cam = startCam(); kids.push(cam); await camReady(); };
  await sleep(500);
  if (G === "a") {
    await wake(); check("鏡頭服務沒開", await call(SEE), { status: "refused", has: "找不到鏡頭" }); await presence("idle");
    await cams(); check("對話結束後問（沒叫喚醒詞）", await call(SEE), { status: "refused", has: "喚醒詞" });
    truth("沒叫喚醒詞時鏡頭沒開過", count("CAM open") === 0);
    await wake(); await presence("thinking");
    check("問：你看到什麼", await call(SEE, { question: "你看到什麼？" }), { status: "confirmed", has: "模擬" });
    check("追問", await call(SEE, { question: "左邊那個是什麼？" }), { status: "confirmed", has: "模擬" });
    truth("兩次是不同的照片，鏡頭只開一次", shots.length === 2 && shots[0] !== shots[1] && count("CAM open") === 1, `${shots.map((s) => Buffer.from(s, "base64").length)} bytes`);
    writeFileSync(join(S, "shot.jpg"), Buffer.from(shots[0]!, "base64"));
    const closes = count("CAM close"); await presence("idle"); await sleep(800); truth("對話結束，鏡頭自己關", count("CAM close") === closes + 1);
  } else if (G === "b") {
    await cams(); await wake();
    check("只打開鏡頭", await call(CAM, { action: "open" }), { status: "confirmed" }); truth("只打開時沒有送照片", shots.length === 0);
    const p1 = call(SEE); await sleep(100); check("上一張還沒好又問", await call(SEE), { status: "refused", has: "上一張" }); check("（上一張照樣完成）", await p1, { status: "confirmed" });
    backendOk = false; check("看圖後端失敗", await call(SEE), { status: "failed", has: "拍到了" }); backendOk = true;
    check("關掉鏡頭", await call(CAM, { action: "close" }), { status: "unconfirmed" }); await sleep(600); truth("說關掉，鏡頭真的關了", count("CAM close") === 1);
    ctl({ noise: 18 }); check("雜訊很大的照片", await call(SEE), { status: "confirmed" });
    truth("雜訊照片的大小", shots.length > 0, `${Buffer.from(shots.at(-1)!, "base64").length} bytes（上限 44000）`);
  } else if (G === "c") {
    await cams(); await wake();
    ctl({ fail: "eyes" }); check("眼睛螢幕沒亮", await call(SEE), { status: "refused", has: "眼睛螢幕" });
    ctl({ ring_s: 999 }); check("鏡頭一直沒準備好", await call(SEE), { status: "failed", has: "時間內" });
    const p2 = call(SEE); await sleep(1200); await hub.sendCommand("stop", {}, { ttlMs: 2000, ackTimeoutMs: 1500 }); check("拍到一半喊停", await p2, { status: "refused", has: "喊停" }); await sleep(600);
    ctl({}); privacy(false); await sleep(3500); check("隱私設定關鏡頭", await call(SEE), { status: "refused", has: "隱私" });
    privacy(true); await sleep(3500); check("隱私設定打開後恢復", await call(SEE), { status: "confirmed" });
  } else {
    await cams(); await wake();
    ctl({ ring_s: 999 }); const p3 = call(SEE); await sleep(1500); const k = new Promise((r) => duck.once("exit", r)); duck.kill("SIGKILL"); await k; check("拍到一半鴨子程式當掉", await p3, { status: "unknown" });
    ctl({}); await until(() => !hub.snapshot().connected, 5000, "斷線"); rmSync(sock, { force: true }); duck = startDuck(); kids.push(duck);
    await until(() => hub.snapshot().connected && hub.snapshot().hello?.photo === true, 15000, "重連"); await sleep(500); await camReady();
    await wake(); check("鴨子程式重啟後恢復", await call(SEE), { status: "confirmed" });
    ctl({ ring_s: 999 }); await call(CAM, { action: "close" }); await sleep(500); const p4 = call(SEE); await sleep(1500); cam!.kill("SIGKILL"); check("拍到一半鏡頭服務當掉", await p4, { status: "failed" });
  }
  await presence("idle"); if (cam && cam.exitCode === null && cam.signalCode === null) await stopKid(cam);
} catch (e) { bad++; console.log("ERROR", (e as Error).stack); } finally {
  for (const c of kids) if (c.exitCode === null && c.signalCode === null) await stopKid(c);
  udp.close(); await hub.stop();
}
const everything = { nous: logs.join("\n"), audit: JSON.stringify(audit), results: results.join("\n"), events: JSON.stringify([events, hub.snapshot()]), duckd: readFileSync(files.duckd, "utf8"), camera: camLog() };
for (const [k, text] of Object.entries(everything)) truth(`沒有照片內容：${k}`, !shots.some((s) => [0, 400, 4000, s.length - 60].some((i) => text.includes(s.slice(i, i + 40)))), `${text.length} 字`);
console.log("counters", JSON.stringify(hub.snapshot().counters), "失敗數", bad);
rmSync(run, { recursive: true, force: true }); process.exit(bad ? 1 : 0);
