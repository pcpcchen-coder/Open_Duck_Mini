> [繁體中文](f-projector.md) | [English](f-projector.en.md)

# 協定提案（F 線）：`show`、`show_off`——把畫面投影在地面上

狀態：**欄位已寫進 schema 與 [README](../README.md#把畫面投影在地面上2026-12-30不升版號)，以 README 為準**；這裡只留給 Nous 端的介面。duckd 端接好了（預設關，只有單元測試），Nous 端還沒做。日期：2026-12-30。設計與理由見 [ADR-0040](../../docs/adr/ADR-0040-floor-projector.md)。

照[版本規則](../README.md#版本規則什麼時候可以不升版號2026-12-21-寫明)只新增，`protocol_version` 維持 `"0.1"`。

## 1～5. 欄位

移到 [README 的投影一節](../README.md#把畫面投影在地面上2026-12-30不升版號)。和 2026-12-30 早上的提案不同的地方（B 線與整合線看過後改的）：

- `state.projector` 加 `request_id`、`power_off_failed`。
- `show_off` 的 `ack`：本來就關著帶 `applied.on: false`，否則由後續的 `state` 確認。
- `cause` 加 `unsupported_char`、`renderer_missing`、`font_missing`、`bad_content`。
- 字數用 Unicode code point，附兩端共用的範例。

## 6. 給 B 線的工具介面

Nous 端另外一個旗標，預設關。名稱沿用現有工具的格式。

| 工具 | effect | 參數 |
|---|---|---|
| `app.duck.show` | reversible_write | `kind`、`title`、`lines`、`icon`；圖片由程式放進去，**不讓模型自己寫 base64** |
| `app.duck.show_off` | reversible_write | 沒有 |

| 狀態 | 什麼時候 |
|---|---|
| `confirmed` | `show`：收到 `show_result` 的 `ok: true`。`show_off`：`ack` 帶 `applied.on: false`、`state.projector.on` 變成 `false`，或收到 `show_ended`。`data` 要註明「畫面已送出，光有沒有照到地上不知道」 |
| `refused` | `ack` 是 `rejected`，或鴨子沒帶 `hello.projector` |
| `failed` | `show_result` 的 `ok: false`；或沒有連線、指令沒送出 |
| `unconfirmed` | 有 `accepted`，但沒等到結果：暖機比 Nous 願意等的久（最多約 50 秒）、逾時或斷線。之後看 `state.projector` |
| `unknown` | 送出了，沒等到 `ack` |

- `lines` 在工具裡是用換行分隔的字串（Nous 的參數不支援陣列），送出前由程式拆開。
- 工具說明要寫：不要用 emoji，要圖案用 `icon`；字數上限照 `hello.projector.card`。
- `state.projector.power_off_failed` 是 `true` 時，只能說「畫面關了，但投影機電源沒關掉」。
- `mock: true` 時要說是模擬。
- **可以說**「我把畫面送到投影機了」，**不能說**「已經照在地上了」。
- 圖片從哪裡來（使用者給的、產生的、鴨子拍的）由 B 線決定。鴨子拍的照片有自己的規則（ADR-0039），不能因為多了這條路就放寬。

## 7. 隱私

- 兩端都不把 `title`、`lines`、`jpeg_b64` 寫進檔案、log 或 trace，只記種類、大小、秒數。
- 格式驗證失敗只能記欄位名稱與規則，**不能帶欄位的值**，兩端都要有測試。
