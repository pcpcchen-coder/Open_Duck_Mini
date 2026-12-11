"""拆腿版履帶驅動舵機的 ID（和 duckd/tracks.py 的 LEFT_ID、RIGHT_ID 相同：40 左、41 右）。

獨立成一個檔案，是為了雙足模式不必載入 duck_tracks（tracks.py 會載入）。
"""
LEFT_ID, RIGHT_ID = 40, 41
DRIVE_IDS = (LEFT_ID, RIGHT_ID)
