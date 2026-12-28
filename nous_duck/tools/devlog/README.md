# tools/devlog：開發日誌網頁產生器

狀態：**可用**（單元測試；用 repo 本身的 git 歷史產生過）。

把 repo 的 git 歷史、驗證紀錄、ADR、每日觀察與學生重建路徑，組成一個單一 HTML 的互動開發日誌：[`docs/devlog/index.html`](../../docs/devlog/index.html)。說明與每日觀察的寫法見 [`docs/devlog/README.md`](../../docs/devlog/README.md)。

| 檔案 | 用途 |
|---|---|
| [`build_devlog.py`](build_devlog.py) | 產生器（只用標準函式庫） |
| [`template.html`](template.html) | 網頁樣板（CSS、JavaScript）；產生器把資料以 JSON 塞進 `<script id="devlog-data">` |
| [`tests/`](tests/) | 單元測試 |

## 用法

在 repo 根目錄：

```bash
git fetch origin v2
python3 nous_duck/tools/devlog/build_devlog.py            # 讀 origin/v2（沒有就讀 HEAD），寫出 docs/devlog/index.html
python3 nous_duck/tools/devlog/build_devlog.py --check    # 只檢查引用的檔案存在，不寫檔
python3 nous_duck/tools/devlog/build_devlog.py --ref HEAD # 指定 ref
python3 -m pytest nous_duck/tools/devlog/tests
```

需要完整的 git 歷史（淺層 clone 要先 `git fetch --unshallow`）。

## 資料怎麼來

| 網頁上的東西 | 來源 |
|---|---|
| PR（日期、標題、分支、commit、檔案） | `git log --first-parent` 上的合併 commit。支援 GitHub 預設的「Merge pull request #N from …」與早期的「Merge pull request #N: 標題」 |
| 模組 | 依檔案路徑分類（`MODULES`），取改到最多檔案的那個；只改文件才算「文件與紀錄」 |
| 類型 | PR 標題的 Conventional Commits 前綴 |
| 開發線 | 分支名稱 `claude/duck-<字母>-…` |
| 驗證紀錄的層級 | 紀錄裡的「驗證層級：」欄；沒有就用 `docs/validation/README.md` 索引表的「層級」欄；都沒有就顯示「紀錄裡沒寫」 |
| ADR／README 的狀態 | 行首的「狀態：」欄；沒有就留空，不猜 |
| 重建路徑、里程碑 | `docs/devlog/rebuild_path.json`（手寫） |
| FB 發文 | 每日觀察裡 `## FB 發文對照` 表格：第一欄的日期時間、第二欄的進度、最後一欄的 facebook.com 連結 |
| 背景技術 | `docs/tech_background.md`：`## 1. …` 這種帶編號的標題是領域，`## 更新紀錄` 表格的每一列是更新（日期、補了什麼、PR 三欄；同一天的以越下面為越新） |
| 每日觀察 | `docs/devlog/daily/*.md`，用內建的極簡 Markdown 轉換（標題、段落、清單、表格、連結、程式碼） |

產生器會檢查：重建路徑、里程碑、每日觀察引用的 repo 內檔案都存在；背景技術文件存在，而且讀得到領域標題與更新紀錄的每一列。有一項不符就失敗（結束碼 1），不寫出網頁。

## 隱私

只輸出 commit 標題、日期、分支名稱、檔案路徑。不輸出作者姓名、email 或 commit 內文（PR 合併 commit 只取內文第一行當標題）。
