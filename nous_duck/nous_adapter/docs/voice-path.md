> [繁體中文](voice-path.md) | [English](voice-path.en.md)

# 語音路徑：Nous 的聲音怎麼到鴨子、鴨子怎麼聽

狀態：**使用者 2026-11-26 決定走路線 2（鴨子的 Pi 上跑 Chromium 開 Nous 頁面），見 §8。** Nous 端的改動在 AIOS 的 PR（[pcpcchen-coder/AIOS#158](https://github.com/pcpcchen-coder/AIOS/pull/158)，旗標預設關閉、未合併）；**還沒有任何人用真的麥克風、喇叭與語音模型跑過。** 日期：2026-11-25；2026-11-26 兩次更新（§7、§8）。§2～§5 是決定之前的比較，保留當紀錄。

這份文件把 AIOS 的現況（事實）與鴨子現在的硬體對起來，回答四個問題：現在最短可行的對話路徑、麥克風陣列到貨後怎麼變、哪些要 AIOS 改、哪些能在鴨子端做。

- **事實**：從 AIOS commit `c85307861f7562803fb3776407493da49cdc8a83` 的程式碼唯讀查到的，附 `檔案:行號`（相對於 `prototype/ambient-shell/`）。完整清單在 [`aios-integration-plan.md` §2](aios-integration-plan.md#2-查到的事實影響設計的部分)。
- **建議**：本文件的判斷，一律標「建議」。
- **未驗證**：沒有實際跑過或量過的事，一律標「未驗證」。這份文件裡沒有任何一項經過試聽——夜間規則不讓喇叭出聲。

相關決策：[ADR-0003](../../docs/adr/ADR-0003-mobile-terminal-wake-and-find.md)（路線 A／B）、[ADR-0010](../../docs/adr/ADR-0010-duck-voice.md)（語音鏈、變聲、本機音效）。

## 1. 決定設計的五個事實

| # | 事實 | 出處 |
|---|---|---|
| 1 | 兩條即時語音路徑都是**瀏覽器頁面直接用 WebRTC 連雲端模型**：麥克風在頁面取得，助理的聲音是頁面收到的遠端音軌。核心只代轉 SDP，有時另握一條控制用的 WebSocket | `src/realtime.ts`、`src/live-voice.ts`、`server/realtime.ts:558`、`server/live-route.ts:31` |
| 2 | 助理的聲音**只在開始這通對話的頁面**播放（`new Audio()`＋`srcObject`） | `src/main.ts:815-846` |
| 3 | 核心**從不處理原始音訊**，也沒有任何把助理語音送到非瀏覽器裝置的路徑（沒有 PCM／RTP 轉送、沒有 TTS 存檔） | 全 `server/` 搜尋；唯一的例外是 voice-relay 在 Mac 上呼叫 `say` |
| 4 | 輸出裝置用瀏覽器的 `setSinkId` 選；偏好是**全域一份**，不分終端 | `src/audio-devices.ts:105-125`、`server/app.ts:326` |
| 5 | 喚醒詞在頁面裡跑（sherpa-onnx wasm），每個頁面用自己的麥克風；關鍵詞是「Hello Nous」「Hey Nous」 | `shared/wake-runtime.json`、`src/audio/` |

補充一點：ADR-0010 §1 寫「即時語音由 Mac 核心接雲端即時語音模型」。依事實 1，接雲端模型的是**頁面**，核心不經手音訊。這不影響 ADR-0010 的決定（變聲放在 Pi 的系統音訊層），反而是它的理由：聲音只會出現在播放的那台機器上，要改聲音只能在那裡改。

直接的後果：**要讓 Nous 的聲音從鴨子的喇叭出來，而且不在 AIOS 新增音訊管線，唯一的作法是讓「擁有這通對話的頁面」跑在鴨子的 Pi 4 上**——也就是 ADR-0003 的路線 A。路線 B（原生終端程式）需要 AIOS 核心新增整套音訊收送，現在一行都沒有。

## 2. 現在（鴨子只有 USB 喇叭、沒有麥克風）

鴨子聽不到。對話只能在有麥克風的地方發生。三種作法：

### 2.1 作法 0：在 Mac 對話，鴨子做動作（建議先做這個）

```text
人 ──說話──► Mac 的麥克風 ──► Mac 上的 Nous 頁面 ⇄ 雲端模型
                                   │ 聲音：Mac 的喇叭
                                   │ 工具呼叫：app.duck.look／gesture／…
                                   ▼
                    Nous 核心 ── duck-link ──► 鴨子（頭部動作、之後的眼睛）
                    presence（聽／想／說）──────► 鴨子跟著做動作
```

- 聲音從 **Mac** 出來，不是鴨子。要誠實說：這時候是「Nous 在說話、鴨子在旁邊跟著動」，不是「鴨子在說話」。
- 需要 AIOS 的批次 D1（`/duck-link`）、D2（`duck` adapter）、D4a（`presence` 的粗略來源）。**不需要任何新硬體。**
- 本 repo 這一端已經完成並對 mock 鴨子測過：hub、DuckAdapter、PresenceDriver（[`../README.md`](../README.md)）。
- 鴨子端的本機音效（ADR-0010 §6）可以先做，不依賴 Nous。

### 2.2 作法 1：把 Mac 的聲音轉送到鴨子的喇叭（未驗證，不建議當主路線）

想法：讓鴨子的 Pi 變成 Mac 看得到的一個音訊輸出裝置，Mac 上的 Nous 頁面用現有的「選擇聲音輸出裝置」選它。這樣不用改 AIOS，麥克風仍然是 Mac 的。

- 可能的技術：AirPlay 接收端、藍牙喇叭模式、網路音訊（PipeWire／PulseAudio 的網路 sink）。**都沒有試過**。
- 要驗證的事：
  - Chromium 的 `setSinkId` 列不列得出那個裝置（事實 4 只說明它用瀏覽器的裝置清單，沒有說網路裝置會出現）。
  - 延遲。對話用的聲音晚到會讓人以為沒反應，也會讓 Mac 麥克風的回音消除失效（聲音從另一個房間的鴨子出來，Mac 的麥克風可能收得到）。AirPlay 這類協定通常有刻意的緩衝；實際數字**沒有量**。
  - AIOS 的 rpi4 文件寫 Pi 的藍牙「尚未支援」（`terminals/rpi4/README.en.md:217`），指的是 Pi 當終端時接藍牙裝置，不是這個用法，但表示這一塊沒有人驗證過。
- 人要對著 Mac 說話、聲音卻從鴨子出來，鴨子不在 Mac 旁邊時就不成立。
- 結論（建議）：只值得當「麥克風到貨前想先聽聽鴨子的聲音」的實驗，不投入成主路線。

### 2.3 作法 2：先在鴨子上接一支現成的 USB 麥克風，直接走路線 A（建議的最短「鴨子說話」路徑）

AIOS 的 rpi4 終端就是「Pi 4＋USB 麥克風＋喇叭＋Chromium」。鴨子的 Pi 4 接上任何一支 USB 麥克風（例如 rpi4 終端用的那一支），就滿足同樣的條件：

```text
人 ──說話──► 鴨子上的 USB 麥克風 ──► 鴨子 Pi 4 的 Chromium（Nous 頁面，?terminal=<鴨子 ID>）⇄ 雲端模型
                                          │ 聲音：Pi 的音訊輸出 → duck_voice（變聲）→ USB 喇叭
                                          │ HTTP／SSE 經 SSH 通道 → Mac 的 Nous 核心（工具、記憶、設定）
```

- **AIOS 可以完全不改**：終端 ID 只是網址參數（規則 `/^[a-z0-9][a-z0-9-]{0,31}$/`，`shared/terminal.ts:12`）。
- 要做的在鴨子這邊：一份給鴨子用的終端套件（參考 `terminals/rpi4/`：通道、kiosk、開機啟動），差別是鴨子沒有螢幕、終端 ID 不同。
- **未驗證、要先做 spike 的事**（ADR-0003 §2.1 已經列為 spike）：
  - 沒有螢幕時怎麼跑 Chromium（rpi4 套件靠桌面工作階段自動啟動；無螢幕要虛擬顯示或 headless，headless 模式下取得麥克風與自動播放是否正常**不知道**）。
  - Pi 4（2 GB）同時跑 Chromium、duckd、之後的導航，CPU 與記憶體夠不夠。
  - 回音消除：一般 USB 麥克風沒有硬體 AEC，只能靠 Chromium 的 `echoCancellation`；喇叭和麥克風都在鴨子身上、距離很近，效果要實測。
  - 舵機噪音下的收音品質。
  - 輸出裝置偏好是全域一份（事實 4）：Mac 上選的裝置 ID 在 Pi 上不存在。rpi4 終端現在怎麼處理這件事沒有查清楚，要在 spike 確認。
- 這個作法裡 `presence` 的來源就在鴨子自己的 Pi 上（頁面知道完整的聽／想／說），但頁面的 CSP 是 `connect-src 'self'`（`server/page-headers.ts:11`），**不能直接連 duckd**；還是要經核心（批次 D4b：頁面回報 phase → 核心 → hub → 鴨子）。

## 3. 麥克風陣列接上後（ADR-0005：標準版 reSpeaker XVF3800，裝在頭上）

路線 A 不變，換掉收音與播放的硬體：

| 項目 | 變化 | 在哪裡做 |
|---|---|---|
| 收音 | 換成麥克風陣列，硬體做回音消除、波束成形、降噪 | 鴨子（硬體＋系統音訊層） |
| 播放 | 喇叭改由陣列的輸出驅動，讓回音消除的參考訊號就是實際播出的聲音（ADR-0010 §4）；陣列是否用自己的播放訊號當參考**要到貨驗證** | 鴨子 |
| 聲源方向（DOA） | 從陣列的 USB 控制介面讀，**不經過頁面**。頁面的收音在聲道數不是 1、2、4、6 時只留第 1 聲道（`spike/wake/direction/logic.ts:31-35`），所以頁面拿不到方向，也不該靠它 | 鴨子（`robot/audio/`），結果以 duck-link 事件 `wake_word` 的 `data` 回報 |
| 喚醒詞 | 鴨子的喚醒詞預設是「Hey 鴨子」、可以改（ADR-0003 §3，2026-11-26 決定）。兩個作法：(a) 沿用頁面的喚醒（Pi 上的 Chromium 自己偵測；AIOS 現在的關鍵詞只有「Hello Nous」「Hey Nous」，要加「Hey 鴨子」得改 AIOS 的喚醒設定）；(b) 鴨子本機原生偵測（`robot/audio/`） | (a) 不用改 AIOS；(b) 偵測在鴨子，但「叫醒後開始一通對話」要 AIOS 配合（見 §4） |
| 多裝置仲裁 | Mac、rpi4、鴨子同時聽到同一句話只回應一次 | AIOS（批次 D6） |
| 找人 | 喚醒 → DOA → 轉身 → 找臉（ADR-0003 §4） | 鴨子本機；Nous 只下 `find_person` |

AIOS 的喚醒方向 spike（`spike/wake/direction/`）量的是不同角度的喚醒成功率，**不是**聲源方向估計；AIOS 沒有 DOA 的程式可以重用。DOA 的讀法 ADR-0003 §4 指定沿用 FamilyRecorder。

## 4. 哪些要 AIOS 改、哪些在鴨子端做

| 能力 | 鴨子端（本 repo，`robot/`） | Nous 端（本 repo，`nous_adapter/`，之後搬進 AIOS） | AIOS 核心／頁面要新增的 |
|---|---|---|---|
| Nous 用語音叫鴨子做動作 | duckd 執行並回報 | DuckAdapter、hub（**已完成，對 mock 測過**） | D1、D2 |
| 鴨子跟著對話狀態做動作 | `presence` 編排 | PresenceDriver（**已完成，對 mock 測過**） | D4a（粗略）、D4b（準確） |
| Nous 的聲音從鴨子出來 | 終端套件、音訊輸出鏈、變聲 | — | 最少不用改（路線 A）；輸出裝置偏好可能要分終端 |
| 鴨子聽人說話 | 麥克風、回音消除 | — | 同上 |
| 說話時跟著音量動 | **建議在鴨子上量自己正在播的聲音**（音訊層的監聽），不經網路 | `presence` 只送狀態 | 不用（若採這個建議）。否則要頁面回報音量 |
| 鴨子自己的喚醒詞 | 本機偵測（原生）或頁面偵測 | DuckTerminal 轉 `wake_word` 事件（入口已有） | D6：喚醒關鍵詞依終端設定、仲裁；核心收到鴨子的喚醒事件後怎麼開始一通屬於鴨子頁面的對話——**現況沒有這條路** |
| Nous 透過鴨子主動開口 | 播放 | — | D7：把對話指定到某台終端，**可行性未查證** |
| 變聲、本機音效、隱私與音量閘門 | 全部在鴨子（ADR-0010 §3、§6、§7） | — | 不用 |
| 連不上 Nous 時的聲音 | 預錄提示（ADR-0010 §6） | — | 不用 |

## 5. 建議的順序

1. **作法 0**：AIOS 批次 D1、D2、D4a。用現在的硬體就能看到「跟 Nous 對話時鴨子有反應、能叫它轉頭點頭」。
2. **路線 A 的 spike**（不用等麥克風陣列）：在鴨子的 Pi 4 上，接一支 USB 麥克風，無螢幕跑 Nous 頁面，量 CPU、記憶體、延遲、回音。這是 ADR-0003 §2.1 本來就要做的 spike；結果決定走路線 A 還是 B。**要有人在場，而且會出聲**，不能在夜間做。
3. spike 通過 → 鴨子的終端套件、AIOS 批次 D4b（準確的 `presence`）。
4. 麥克風陣列到貨 → 換收音與播放、DOA、鴨子自己的喚醒詞（D6）。
5. D7（指定終端、主動開口）最後，等前面的使用經驗再決定要不要做。

spike 不通過（Pi 4 跑不動 Chromium，或無螢幕拿不到麥克風）的退路是路線 B，代價是 AIOS 核心要新增音訊收送，工作量大，要另寫 ADR。

## 6. 需要使用者決定或在場的事

- 要不要先接一支 USB 麥克風做路線 A 的 spike（建議要）；用哪一支。
- 試聽與音量（會出聲，白天、有人在場）。
- 鴨子的終端 ID（喚醒詞已定：預設「Hey 鴨子」，ADR-0003 §3）。
- 作法 1（把 Mac 的聲音轉送到鴨子）要不要花時間試。

## 7. 2026-11-26 更新

依修訂後的 ADR 與當天的進度，上面各節要這樣讀：

| 項目 | 更新 |
|---|---|
| 麥克風 | 使用者決定用**標準版** reSpeaker XVF3800 USB 4-Mic Array（USB VID `0x2886`、PID `0x001A`），**裝在頭上**（ADR-0005 §2.3.1）。本文件原本寫的「Flex 版、裝在身體上」作廢。2026-11-26 檢查時還沒接上 Pi |
| DOA | 陣列在頭上，所以讀到的聲源角度是**相對於頭**，要加上頭部目前的轉角才是相對身體的方向。這一段由 A 線在鴨子本機做（`track sound`），不經過 Nous |
| 喚醒詞 | 預設「Hey 鴨子」，可以改（ADR-0003 §3）。Nous 這一端還沒有對應的實作 |
| 作法 0（在 Mac 對話、鴨子做動作） | AIOS 的批次 D1、D2、D4a **已經在 AIOS 的分支 `claude/duck-link` 實作並開了 PR**（旗標 `NOUS_DUCK` 預設關閉；fixture 測試與對 duckd 模擬身體的本機檢查，沒有實機、沒有真實語音）。見 [`aios-integration-plan.md` §0](aios-integration-plan.md#0-2026-11-26-更新d1d2d4a-已在-aios-分支實作) |
| 路線 A 的 spike | 準備工作（Pi 上無螢幕跑 Chromium 的腳本與量測）見 [`../../robot/deploy/pi4/terminal/`](../../robot/deploy/pi4/terminal/) 與[驗證紀錄](../../docs/validation/duck-terminal-spike-2026-11-26.md)。真正連 Nous、出聲的那一步**等你**在場 |
| `speaking` | AIOS 這一批的 presence 只有 `wake`／`thinking`／`listening`／`working`／`error`／`idle`，**沒有 `speaking`**（核心不知道模型正在說話）。說話時的點頭要等頁面回報 phase（D4b），或由鴨子自己量正在播的聲音（§4 的建議） |

## 8. 2026-11-26 的決定：路線 2

使用者的決定（2026-11-26，原話）：

- 「我要路線2」——鴨子的 Raspberry Pi 上跑 Chromium 開 Nous 頁面（`?terminal=duck`），對話的收音、播放、和雲端模型的連線都在那個頁面；鴨子的喚醒叫頁面開始對話。
- 「喚醒詞要用另一個，先用 “Hello 鴨子” & "hey 鴨子"」——鴨子本機偵測這兩個詞。Nous 自己的「Hello Nous」「Hey Nous」不改。

計費方式（走哪條即時語音路徑）使用者沒有說明，這裡不推定；路線 2 兩條都能用。

### 8.1 整條路

```text
人：「Hey 鴨子」
  └► 鴨子的音訊服務（D 線，Pi 上原生）：本機喚醒詞偵測
        └► duckd（A 線）──duck-link 事件 wake_word──► Nous 核心（AIOS，NOUS_DUCK=on）
                                                        └► SSE voice.request（一次性權杖）
                                                              └► Pi 上的 Chromium：Nous 頁面 ?terminal=duck
                                                                    ├► 以 wake_word 開始即時語音（麥克風、喇叭都在這個頁面）
                                                                    │     ⇅ WebRTC，直接連雲端模型
                                                                    └► 每次狀態改變回報核心：聽／想／說
Nous 核心 ──duck-link presence（wake／listening／thinking／speaking／idle）──► duckd：頭與眼睛
模型呼叫 app.duck.look／gesture… ──► Nous 核心 ──duck-link 指令──► duckd
```

### 8.2 各段在哪裡、做到哪

| 段 | 誰的 | 狀態（2026-11-26） |
|---|---|---|
| 本機喚醒詞（「Hello 鴨子」「Hey 鴨子」） | D 線 `robot/audio/` | 進行中（D 線） |
| 喚醒 → duck-link 的 `wake_word` 事件 | D 線通知 duckd、duckd（A 線）送事件 | **還沒接**：D 線的服務有把狀態丟給 duckd 的選項，duckd 那一端還沒做。這一段沒通之前，鴨子的喚醒到不了 Nous **2026-11-27 更新（A 線）**：duckd 這一段已接上（分支 `claude/duckd-wake-relay`），Pi 上用手動觸發、不出力測過；沒有真人喚醒、沒有對真的 Nous。見[紀錄](../../docs/validation/duckd-wake-relay-2026-11-27.md) |
| 核心收到 `wake_word` → 請頁面開始對話；頁面回報聽／想／說 → `presence` | B 線，在 AIOS | 程式完成，PR 待審（[pcpcchen-coder/AIOS#158](https://github.com/pcpcchen-coder/AIOS/pull/158)）。伺服器端有 fixture 測試；**頁面端沒有在瀏覽器裡跑過** |
| Pi 上無螢幕跑 Chromium 開 Nous 頁面 | B 線 `robot/deploy/pi4/terminal/` | 腳本有了（`run_nous_terminal.sh`）；只量過「不連 Nous、不出聲、沒有麥克風」的情況 |
| 頭與眼睛跟著 `presence` | A 線 duckd | 實機頭部已有人眼確認（T1）；`speaking` 以前沒有來源，這次才有 |
| 用說的叫鴨子做動作（`app.duck.*`） | B 線，已在 AIOS main | 沒有用真實語音試過 |

2026-11-29 現況（上表是 2026-11-26 寫的）：

- 本機喚醒詞、喚醒 → `wake_word`、核心請頁面開始對話、Pi 上的 Chromium 終端：**都接好並在實機上用過**（2026-11-27 第一次對話，[驗證紀錄](../../docs/validation/duck-first-voice-call-2026-11-27.md)），並且開機常駐。
- 頭與眼睛跟著 `presence`：頭要出力得開設定頁的「對話時讓頭出力」（duckd 自動接手，ADR-0014 補充 §A）；對話中會轉向說話的人（§E）。
- 說話點頭：2026-11-29 起由 AIOS 送 `speech_level`（AIOS#159），實機確認頭會跟著點；見 [`speech-level-proposal.md`](speech-level-proposal.md)。
- 用說的叫鴨子做動作（`app.duck.*`）：工具已註冊，但 2026-11-29 讀 duckd 計數時還沒有收過動作指令。

### 8.3 鴨子終端的頁面和一般終端不同的地方

- **只由鴨子的喚醒開始對話。** 這個頁面不啟動頁面內建的喚醒聆聽（就算 Nous 開了 `NOUS_WAKE`），所以不會因為有人說「Hey Nous」而開始，也不會和鴨子的喚醒偵測搶麥克風。
- 鴨子的喚醒不需要 `NOUS_WAKE=on`：核心對每一次 `wake_word` 事件發一個一次性權杖，頁面帶著它開始，核心才把這通當成喚醒開始。
- 既有的限速照樣適用：喚醒開始的對話每 60 秒最多 3 次。
- 喚醒後 5 秒沒有人說話，這通自己結束。
- 頁面把聽／想／說回報給核心，所以鴨子有真的「說話中」。

### 8.4 還沒解決、要實測才知道的事

這些以前都沒有驗證過。D 線 2026-11-26 深夜回覆了在 Pi 上量到的結果（沒有出聲、沒有連 Nous），下表標「D 線實測」的是他們量的，B 線沒有重跑；其餘仍然沒有驗證。

| 問題 | 現況與打算 |
|---|---|
| 麥克風誰拿 | **用 ALSA 共享擷取（dsnoop），D 線實測可行。** D 線的設定檔 `nous_duck/robot/audio/alsa/duck-audio.conf`（Pi 上是 `~/duck/voice/alsa/duck-audio.conf`）定義共用裝置 `duck_mic`（XVF3800 的兩個聲道原樣，16 kHz）；不改 `~/.asoundrc`、不改 `/etc`，只對 Chromium 行程用環境變數載入。`run_nous_terminal.sh` 加了 `--alsa-config`、`--mic`、`--speaker` 三個選項。D 線實測（headless、只列裝置的探測）：`getUserMedia` 成功、音軌是 live，同時喚醒偵測照常讀同一支麥克風。不要直接開 `hw:Array`。**還沒有在真的通話裡用過** |
| 喚醒到開始收音的延遲 | 事件 → 核心 → SSE → 頁面開始 → WebRTC 連線，沒有量過。這段時間說的話頁面聽不到 |
| 喇叭 | Chromium 播到 ALSA 預設輸出。第一版先直接播（**不經變聲與閘門**）；要變聲得多一段 loopback，之後再做。這和 ADR-0010「鴨子的音色＝Nous 的聲音加變聲」有落差，要你知道 |
| 回音消除 | 第一版只靠 Chromium 的軟體回音消除，**沒有實測夠不夠**。喇叭（CD002，48 kHz）和麥克風（XVF3800，16 kHz）是兩張時脈不同的卡，D 線沒有可靠的純設定作法把播出的聲音餵給 XVF3800 當參考。D 線實測：用程式把同一段聲音同時送給 XVF3800 時，處理後聲道的回授從 −19 dBFS 降到 −52～−58 dBFS，所以之後值得做（例如把喇叭改接 XVF3800 的輸出） |
| 鴨子自己的聲音觸發喚醒 | D 線的喚醒服務在 `127.0.0.1:8794` 收 UDP 的 `presence`；不是 `idle` 時不偵測（30 秒沒更新就當結束）。沒有人送的話，退路是叫醒後固定 8 秒不偵測。**誰來送還沒定**：B 線建議由 duckd 轉送（它本來就從 duck-link 收到 `presence`，終端腳本不知道通話階段），要 A 線決定。D 線實測：喇叭播的合成語音經空氣回到麥克風，15 句裡喚醒引擎只回報 1 句，風險低但不是零 **2026-11-27 更新（A 線）**：由 duckd 轉送（每次 presence 改變就送、每 5 秒重送），Pi 上用真的喚醒服務手動觸發確認對話中不會再送出喚醒。見[紀錄](../../docs/validation/duckd-wake-relay-2026-11-27.md) |
| 即時語音的同意與麥克風權限 | 存在那個 Chromium 設定檔裡，鴨子沒有螢幕可以按。要從 Mac 用 DevTools 連過去按一次（`run_nous_terminal.sh --debug-port`），步驟在 [`voice-test.md` §7](voice-test.md#7-路線-2鴨子當語音終端說hey-鴨子開始對話) |
| Pi 4（2 GB）的負載 | D 線實測（頁面閒置、麥克風開著、沒有通話）：喚醒偵測約佔一顆核心的 16～17%，Chromium 約 6%、PSS 約 440 MB，可用記憶體最低 1301 MB，52 °C。**通話中的負載還沒有數字**：探測腳本在通話模式會加 `--disable-audio-output`，那會讓 Chromium 列不到任何輸入裝置，所以要等真的通話才量得到 |
| 喚醒事件怎麼到 duck-link | D 線的喚醒服務偵測到後，用 UDP 送到 duckd 的感知埠 `127.0.0.1:8793`（`kind: "wake_word"`，帶 `keyword_id`）。**duckd 現在會忽略這個 kind**；要 A 線補上「收到就發 duck-link 的 `wake_word` 事件」。這一段接上之前，鴨子叫不醒頁面 **2026-11-27 更新（A 線）**：已補上；連不上 Nous 時 duckd 丟掉喚醒、不補送。見[紀錄](../../docs/validation/duckd-wake-relay-2026-11-27.md) |
| 隱私開關 | 通話時麥克風的聲音由瀏覽器直接送到雲端，不經鴨子的音訊服務。設定頁的「常駐喚醒聆聽」關掉時頁面不會被叫醒，但已經開始的通話要靠結束通話來停 |

### 8.5 原生音訊通道 `/duck-voice` 的去向

決定之前，B 線做了一條原生的 PCM 通道（鴨子端收音播放、Nous 端接語音後端），和 D 線的狀態機互通過。路線 2 的對話不走它，所以**沒有併進 `v2`**：留在分支 `claude/duck-b-voice-channel`（已推送，沒有 PR），當成實驗紀錄。之後如果要讓對話的聲音經過鴨子的變聲與閘門、或不想在 Pi 上跑瀏覽器，再回來看它；那條路需要 AIOS 核心自己和語音模型講音訊。
