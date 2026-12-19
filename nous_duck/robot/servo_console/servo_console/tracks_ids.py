"""拆腿版履帶驅動舵機的**預設** ID（40 左、41 右）。

實際用哪兩顆看這台車的校正檔（`duck_tracks.calibration`，`~/duck/tracks_calibration.json`）；
沒有校正檔時用這組 ID 讀，但履帶不出力（方向未校正）。
獨立成一個檔案，是為了雙足模式不必載入 duck_tracks（tracks.py 會載入）。
"""
LEFT_ID, RIGHT_ID = 40, 41
DRIVE_IDS = (LEFT_ID, RIGHT_ID)
