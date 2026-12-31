# 鴨子手冊

狀態：**可用（2026-12-31 第一版）**。網頁由程式產生；功能狀態依 repo 的紀錄整理，不是即時讀鴨子。

給使用者查：鴨子**現在會什麼、怎麼叫它做、設定在哪、以前決定過什麼、有沒有做過**。一個搜尋框同時找功能、設定、決定和合併過的 PR。每天做了什麼看[開發日誌](../devlog/README.md)。

「心智圖」分頁用同一份資料畫：鴨子 → 分類 → 功能 → 等使用者的事、決定、設定。可以展開、收起、拖曳、縮放；搜尋、狀態與部位篩選都會套用。不用另外維護。

| 檔案 | 內容 | 怎麼來的 |
|---|---|---|
| [`index.html`](index.html) | 手冊網頁（單一 HTML、可離線開啟） | `build_handbook.py` 產生，**不要手改** |
| [`features.json`](features.json) | 功能、決定、等使用者的事 | 手寫 |

設定不在這裡維護：產生器直接讀 [`settings/duck_settings/schema.py`](../../robot/settings/duck_settings/schema.py)。

## 怎麼更新

```bash
python3 nous_duck/tools/handbook/build_handbook.py --check   # 只檢查
python3 nous_duck/tools/handbook/build_handbook.py           # 寫出 index.html
python3 -m pytest -q nous_duck/tools/handbook/tests
```

產生器會列出兩種還沒整理的東西，網頁上也看得到：

- **沒歸到功能的設定**：在對應功能的 `s` 加上設定代號（可以用 `*`）。
- **`reviewed_through` 之後合併的 PR**：逐一看完、改好功能說明後，把這個數字往前推。

引用的檔案、設定、ADR 或功能代號不存在，產生器會失敗，不寫出網頁。

## `features.json` 的欄位

| 欄位 | 意思 |
|---|---|
| `st` | 狀態。`use` 現在能用：在真的鴨子或它的網頁上用過，有紀錄。`try` 裝了，還沒驗過（或還不穩定）。`off` 寫好，關著（或還沒裝上）。`plan` 設計中。`drop` 停用 |
| `what`、`how`、`limit` | 做什麼、怎麼用、要知道的限制。用使用者的話寫，不寫程式名稱 |
| `s` | 相關設定的代號 |
| `kw` | 搜尋用的其他說法 |
| `overrides` | 紀錄裡看到、和預設不同或特別確認過的設定值，要附日期與出處 |
| `decisions` | 使用者決定過的事：`yes` 決定做、`no` 決定不做、`change` 改過 |
| `todo` | 等使用者的事：`decide` 要決定、`do` 要動手或在場 |

**沒有實機紀錄的，不能寫成「現在能用」。**推測的原因要寫明是推測。不寫家人姓名與房間資料。
