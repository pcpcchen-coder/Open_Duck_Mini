# 對話裡拍一張：兩端接線測試

在 Mac 上把鴨子端和 Nous 端的真程式接起來，跑「你看到什麼」的整條路。結果見[驗證紀錄](../../docs/validation/photo-e2e-mac-2026-12-26.md)。

| 真的程式 | 假的（mock） |
|---|---|
| duckd 行程（`--photo`）、本機插座、WebSocket 連線 | 身體是 `--body mock` |
| 鏡頭服務的 `CameraService`、`PhotoTaker` | 鏡頭畫面是合成的；青色環用時間模擬，沒有經過 `uvc.py` 的檢查 |
| AIOS 的 hub、`app.duck.see`、`app.duck.camera`、`CodexResponses` | 看圖的後端是固定回答，不連 OpenAI |
| — | 喚醒詞、`presence` 由測試送出，沒有語音 |

```bash
AIOS=~/AIOS/prototype/ambient-shell PY_DUCKD=<裝好 duckd 依賴的 python> PY_CAM=<裝好 perception 依賴的 python> ./run.sh
```

- AIOS 要有 `node_modules`，版本要有 `server/duck/see/see.ts`（`7cf644c` 之後）。路徑請指向開發用的 checkout。
- 埠號都是隨機的，設定與家目錄都是暫存的，不會碰到正在跑的 Nous 或 `~/duck`。
- 沒有放進 CI：需要另一個 repo。
