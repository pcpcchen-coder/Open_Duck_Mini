# ADR-0021：用說的改設定與叫表情（語音辨識詞、方向規則、回讀）

- 狀態：草案（Proposed）。§2 的 5 條方向規則**使用者 2026-12-04 確認**（在整合線說：「語音改設定的方向規則，照你定的預設走」）；§7 是 E 線在這 5 條之內的細部做法：第 1～3 點使用者 2026-12-04 確認（「照 E 線的做法」），第 4～6 點還沒有個別問過使用者
- 日期：2026-12-04
- 相關：[ADR-0006](ADR-0006-privacy-settings.md)（隱私只能收緊）、[ADR-0019](ADR-0019-duck-settings-page.md)（設定頁與設定的單一來源）、[ADR-0001](ADR-0001-duck-role-in-nous.md)（Nous 只送意圖）、
  [語音動作提案](../../nous_adapter/docs/voice-move-mapping-proposal.md)（「說法 → 動作」的做法與字元規則）、
  [提案 e-settings-over-duck-link](../../protocol/proposals/e-settings-over-duck-link.md)（2026-11-26 的「只收緊」提案，本 ADR 取代它）

## 1. 背景

使用者 2026-12-04 在整合線說：

> 有些設定幫我跟互動語音直接連接，之前有做過轉頭了．但是，像是 "小聲一點" 對應上 "喇叭音量調小" 這類的設定！幫我在設定網頁的各個設定項目旁邊，多加上這個 "語音辨識詞" 這樣我之後就可以跟鴨子對話改設定，例如說，眼睛給我愛心！！

具名動作已經有一套「說法 → 動作」：設定頁存說法（`moves.json`）、duckd 用 `hello.moves` 送給 Nous、模型照說法呼叫 `gesture`。這次往外擴大到**設定**與**眼睛表情**。

語音辨識（把聲音變文字、比對說法）在 Nous 端，鴨子只提供「哪幾句話 → 哪一項、哪個方向」與執行、回讀。

## 2. 決定：方向規則

5 條方向規則由整合線依 ADR-0006 擬定，使用者 2026-12-04 確認（「語音改設定的方向規則，照你定的預設走」）。每一項設定能不能用語音改、能往哪個方向，寫在 `robot/settings/duck_settings/voice.py` 的 `RULES`（**唯一**來源；測試核對下面的規則）。方向有四種：`down`（調小）、`up`（調大）、`off`（關掉）、`on`（打開）。

| 類別 | 語音能做的 | 這一版的項目 |
|---|---|---|
| 1. 隱私設定（`privacy.*`） | 只能收緊（ADR-0006 §3） | 讀取聲源方向、常駐喚醒聆聽：只能關 |
| 2. 安全門檻與上限 | 只能調小 | 提示音音量上限、頭部最高角速度、頭部活動範圍、對話小動作幅度 |
| 3. 會讓舵機動、或會用到麥克風／鏡頭的功能 | 只能關，不能開 | 對話時讓頭出力、聽聲轉頭、具名動作、對話時的頭部小動作、說話時點頭、喚醒詞 |
| 4. 機體量測值、規劃中／硬體未到 | 不能用語音改，頁面寫明原因 | 休息姿勢、麥克風校正、夜間音量上限、看著說話的人… |
| 5. 其他偏好 | 可以調大、調小、開、關 | 喇叭音量、提示音音量、提示音靜音、對話提示音、眼睛亮度、眼睛外環亮度 |

另外**這一版不開放**（頁面寫明「不能用語音改」與原因，見 §7）：各軸上下限、選項類（enum，例如喚醒詞選哪一句、各對話狀態用哪個表情）、聽聲轉頭門檻與其他進階調校參數。

### 2.1 數字怎麼調

- 一次調一格（`step`）：喇叭音量 10%、提示音音量 0.05、提示音上限 0.05、眼睛亮度 0.1、外環亮度 0.1、頭部角速度 5°/s、活動範圍 5°、小動作幅度 0.2。
- Nous 也可以直接給目標值（`value`），但要和方向一致（`down` 的值要比現在小）。
- **超出範圍就拒絕，不夾限**（ADR-0019 §2.1）。例如喇叭音量 95% 時說「大聲一點」，+10 會超過 100%，回 `out_of_range`，`detail` 寫明現在的值與範圍；Nous 可以照實告訴使用者，或問了之後改送 `value: 100`。

### 2.2 寫入與紀錄

- duckd 收到 `settings_change` 後用來源 **`duck_link`** 呼叫儲存層 `Store.apply`（ADR-0019 §2.5 早就留了這個來源）。儲存層的規則會再擋一次：隱私不能放寬、量測值不能改、跨項目規則。
- 每次都記進 `changes.jsonl`：時間、來源 `duck_link`、哪一項從什麼改成什麼、`note: "voice down"`。
- 設定頁每一項多一個標記「上次用語音改・時間」（照變更紀錄裡最後一次改這一項的來源），變更紀錄寫「Nous（用語音改）」。
- 說法表本身（`voice.json`）只能由人在設定頁或鴨子本機改；Nous 不能改自己的說法表。

## 3. 決定：語音辨識詞的格式

存在 `~/duck/settings/voice.json`，和 `moves.json` 一樣有歷史版本（`history/voice-NNNNNN.json`，留 20 份）與變更紀錄（key 是 `voice.<設定>.<方向>`、`voice.expr.<表情>`）：

```json
{"schema_version": 1, "revision": 3,
 "settings": {"audio.speaker_volume": {"down": ["小聲一點", "太大聲了"], "up": ["大聲一點"]}},
 "expressions": {"love": ["眼睛給我愛心", "愛心眼"]}}
```

- 每個方向、每個表情 0～8 句（0＝使用者清掉了；那個方向仍然可以用，只是沒有指定說法）。
- 每句 1～20 字，字元規則和語音動作**同一份**（`TEXT_PATTERN`，單一來源 [`protocol/examples/move-text.json`](../../protocol/examples/move-text.json)）：這些字會進到給模型看的工具說明，設定頁又是區網開放沒有密碼。
- **同一句不能同時對到兩件事**：兩個項目、同一項的兩個方向、兩個表情，或語音動作的說法（比對時忽略大小寫與空白）。設定頁兩邊存檔時都互相檢查。
- 不合格就**整批拒絕**並說明是哪一項、哪一句。讀檔永遠不丟例外：壞的那一項退回內建預設，原因寫進 `problems`。
- 檔案裡沒有的項目用內建預設（例如喇叭音量「調小」：小聲一點、太大聲了、音量調小）。
- 表情只能是 Nous 可以叫的社交表情（`schema.SOCIAL_EXPRESSIONS`）；代表鴨子實際狀態的（沒電、充電、在聽、在說）不能用說的叫（誠實規則）。

## 4. 決定：協定（不升版號）

照具名動作的做法，只用「選填、新增」，不放進 `capabilities`，`protocol_version` 維持 `"0.1"`：

- **`hello.voice_settings`**（鴨子才有、可省略）：能用語音改的項目，每項 `key`、`label`（短名稱，符合 `move_text`）、`type`（`bool`／`number`）、數字的 `min`／`max`／`step`／`unit`、`directions: [{direction, phrases}]`。**不帶目前的值**（要值用 `settings_get`）。
- **`hello.voice_expressions`**（鴨子才有、可省略）：有說法、而且鴨子現在叫得出來的表情，`[{name, label, phrases}]`；`name` 也在 `hello.expressions` 裡，用原本的 `express` 指令叫（建議 `duration_s: 5`）。
- 說法表或語音動作改了就**重送 `hello`**（和 `hello.moves` 一樣）。
- 新指令 **`settings_change`**（`params: {key, direction, value?}`）與 **`settings_get`**（`params: {keys?}`，省略＝`voice_settings` 的全部）。沒有 `source` 欄位：來源由鴨子決定，Nous 不能自稱本機。
- 新的 ack `reason`：**`not_allowed`**（方向不允許，例如「語音只能關不能開」、項目不開放語音）。隱私項目往寬的方向回 **`privacy`**；超出範圍回 `out_of_range`；沒有這一項回 `unknown_name`；規劃中回 `unsupported`。

舊的一端：不認得的 hello 欄位忽略；舊的 Nous 不會送新指令；舊的 duckd 收到新指令會因為 schema 不認得而回 `invalid`。

## 5. 決定：回報語意（照 AIOS 的 ToolResult）

| 情況 | ToolResult |
|---|---|
| ack `rejected`（被規則擋下） | `rejected`，原因照 `reason`／`detail` 告訴使用者（例如「語音只能關不能開」「隱私只能收緊」） |
| ack `accepted`，之後 `settings_get` 讀到 `value` 是新值、而且 `effective: true` | `confirmed` |
| ack `accepted`，但等了 `check_after_s`（2 秒）回讀還是 `effective: false`（例如要重啟 duckd 的角速度、服務沒在跑） | `unconfirmed`，`effect` 說原因 |
| 沒收到 ack、逾時、斷線 | `unknown`，不能推定沒改 |

- `settings_change` 的 ack `accepted` **只表示「寫進設定檔了」**。`ack.data` 帶 `from`、`to`、`changed`、`apply`（`live`／`restart`）、ack 當下的 `effective`（通常還是 false）與 `check_after_s`。
- `effective` 和設定頁的「已生效」是同一套判斷：負責的服務自己回報它正在用這個值，而且那個行程還活著（`status.effects`）。
- 表情（`express`）照原本的規則：ack 之後 `state.expression` 讀到才算 `confirmed`。

## 6. 隱私與安全

- 改設定的指令不帶也不產生任何聲音或影像；變更紀錄只留在鴨子本機。
- 規則在鴨子端執行（資料產生處，ADR-0006 §4）：Nous 送什麼方向都一樣要過 `voice.plan_change` 與 `Store.apply` 兩關。
- 語音不能打開會讓舵機動或用到麥克風／鏡頭的功能：避免「別人在旁邊說一句話」或模型誤判就讓頭開始動、麥克風打開。
- 緊急停止、扭力、安全保護本身不在設定裡，語音也碰不到（ADR-0019 §2.6）。

## 7. E 線在 5 條規則之內的細部做法

第 1～3 點**使用者 2026-12-04 確認**（整合線轉達，原話：「照 E 線的做法」）；第 4～6 點還沒有個別問過使用者。

1. **各軸上下限不開放語音**（使用者 2026-12-04 確認）：規則 2 理論上可以收緊，但 28 項一軸一軸用說的不實用，而且改了要重啟。要的話之後可以加「頭轉的範圍小一點」這種一次收緊四軸的項目。
2. **選項類（enum）這一版不開放**（使用者 2026-12-04 確認）：例如「喚醒詞換成 Hey Duck」「睡覺時用想睡的眼睛」。要做的話每個選項都要有說法，格式要再定。
3. **喚醒詞與常駐喚醒聆聽可以用說的關掉，但沒有內建說法**（使用者 2026-12-04 確認）：用語音關掉之後就叫不醒鴨子，只能到設定頁打開。使用者要的話可以自己加說法。
4. **（還沒問過）頭部角速度、活動範圍要重啟 duckd 才生效**：用說的改了之後 Nous 只能回 `unconfirmed`（照實說「要重啟才會生效」）。要不要在這兩項乾脆不開放，請使用者決定。
5. **（還沒問過）超出範圍一律拒絕**（§2.1）：音量 95% 時說「大聲一點」會被拒絕，而不是調到 100%。這是 ADR-0019「不夾限」的延伸；如果使用者覺得這樣太死板，可以改成「到邊界就停在邊界並照實說」，但那就是夾限，要另外決定。
6. **（還沒問過）「提示音靜音」與「對話提示音」兩個方向都開放**：它們不讓舵機動、不開麥克風，算偏好。

## 8. 驗證層級

單元測試（`robot/settings/tests/test_voice.py`、`robot/duckd/tests/test_voice_settings.py`、`protocol/tests/test_schema.py`）、無頭瀏覽器對模擬服務（`robot/settings/tests/web/check_settings.cjs`，duckd 是模擬身體）。Nous／AIOS 端（B 線，2026-12-04）：對 TypeScript mock 鴨子的整合測試（`nous_adapter/tests/voice-settings.test.ts`，AIOS 的 `tests/duck-voice-settings.test.ts`）。**沒有實機語音測試**：沒有人真的對鴨子說過話來改設定。

## 9. 還沒做

- ~~Nous／AIOS 端（B 線）~~：2026-12-04 做了（這個 repo 的 `nous_adapter/`；AIOS pcpcchen-coder/AIOS#163，等使用者決定）。依 `hello.voice_settings` 動態產生工具說明、`app.duck.settings_change`／`app.duck.settings_get`、回讀確認。和 §5 的一個差別：ack `accepted` 之後的回讀沒有回覆或斷線，回 `unconfirmed`（ack 已經說寫進設定檔了，只是不知道有沒有生效），不是 `unknown`；`unknown` 只用在 `settings_change` 本身沒有 ack。
- 事件 `settings_changed`（讓 Nous 不必輪詢就知道設定被人改了）：這一版沒有，Nous 要回讀時用 `settings_get`。
- 實機：B 線接上之後在實機上用說的改喇叭音量、叫愛心眼，補驗證紀錄。
