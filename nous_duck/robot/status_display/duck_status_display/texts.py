"""螢幕上會出現的所有固定字串（ADR-0025 §2.6）。

畫面上的字只有兩種來源：這裡的字串，和數字（電壓、溫度、dBm、IP）。字型檔只收這些字串用到的字，
字表外的字畫不出來；`tests/test_glyphs.py` 檢查每一個字串都畫得出來、而且一行不超過 120 px。
改了這裡要重新產生字型子集：`python tools/make_glyphs.py --unifont <unifont_all-17.0.05.hex>`。

**不放**：對話文字、人名、地點、鏡頭或麥克風的內容。對話只有狀態名稱（和眼睛表情透露的一樣多）。
"""
from __future__ import annotations

PAGE_TITLES = {"power": "電源", "temp": "溫度", "net": "連線", "state": "狀態"}
ALERT_TITLE = {"warn": "注意", "bad": "危險"}
MOVING_TITLE = "走路中"
MOVING_LINES = ("螢幕暫停更新", "讀值看設定頁")
TEST_TITLE = "測試畫面"
TEST_LINES = ("四邊都要看得到", "", "")

#: 每頁的項目名稱（一行開頭）
LABEL = {
    "servo": "舵機", "pi_power": "Pi供電", "pi": "Pi", "throttle": "降頻", "wifi": "WiFi", "ip": "IP", "nous": "Nous",
    "talk": "對話", "head": "頭", "walk": "走路",
}

#: 舵機電壓、溫度、Pi 溫度的等級
LEVEL = {"ok": "正常", "warn": "偏高", "bad": "過高"}
VOLT_LEVEL = {"ok": "正常", "warn": "偏低", "bad": "過低"}

NO_READING = "沒有讀值"
UNKNOWN = "不知道"
NONE = "沒有"

#: 為什麼沒有舵機讀值（電源頁第 3 行）。照 duckd 回報，不猜
NO_READING_REASON = {
    "duckd_down": "duckd連不上",
    "lent_console": "借給控制台",
    "walking": "走路交接中",
    "relaxed": "頭沒出力",
    "resting": "頭正在放下",
    "engaged_no_read": "這一刻沒讀到",
    "not_engaged": "沒接手匯流排",
}

#: Pi 供電（get_throttled 的電壓位元）
POWER = {"ok": "正常", "now": "電壓不足", "since_boot": "曾經不足", "unknown": "不知道"}
#: Pi 降頻（get_throttled 的降頻、溫度位元）
THROTTLE = {"ok": "沒有", "now": "正在降頻", "since_boot": "曾經降頻", "unknown": "不知道"}

NOUS = {True: "已連上", False: "沒連上", None: "不知道"}
IP_HIDDEN = "已隱藏"

#: duckd 的 presence（和設定頁 sysinfo 的 PRESENCE_LABEL 同義，字數配合螢幕）
PRESENCE = {"idle": "待機", "wake": "剛喚醒", "listening": "聆聽中", "thinking": "思考中", "speaking": "說話中",
            "working": "工作中", "error": "錯誤", "sleeping": "睡覺"}

#: duckd hold_watch.state（和設定頁 status.HEAD_STATE 對應）
HEAD = {"active": "出力中", "parked": "停放", "resting": "放下中", "relaxed": "休息", "off": "沒出力"}

#: duckd walk-status 的 state（ADR-0022）；unsupported＝duckd 沒用 --legs 或模擬身體
WALK = {"idle": "沒有", "preparing": "準備中", "launching": "啟動中", "walking": "走路中", "finishing": "結束中",
        "reclaiming": "收回中", "failed": "上次失敗", "unsupported": "沒啟用"}

#: 插播的每一行（數字另外接在後面）
ALERT = {
    "servo_v": "舵機電壓",
    "servo_t": "舵機溫度",
    "pi_t": "Pi溫度",
    "pi_power": "Pi電壓不足",
    "pi_throttle": "Pi正在降頻",
    "duckd_down": "duckd連不上",
    "servo_comm": "舵機通訊失敗",
    "servo_overheat": "舵機過熱",
    "low_voltage": "舵機電壓過低",
    "estop_latched": "緊急停止中",
    "estop": "緊急停止中",
    "fallen": "跌倒",
    "other_fault": "其他故障",
    "more": "還有{n}項",
}


def all_fixed_strings() -> list[str]:
    """所有固定字串（產生字型子集與測試用）。"""
    out: list[str] = [*PAGE_TITLES.values(), *ALERT_TITLE.values(), MOVING_TITLE, *MOVING_LINES, TEST_TITLE, *TEST_LINES,
                      *LABEL.values(), *LEVEL.values(), *VOLT_LEVEL.values(), NO_READING, UNKNOWN, NONE,
                      *NO_READING_REASON.values(), *POWER.values(), *THROTTLE.values(), *NOUS.values(), IP_HIDDEN,
                      *PRESENCE.values(), *HEAD.values(), *WALK.values(), *ALERT.values()]
    return out


#: 數字與 IP 會用到的字元
ASCII = "".join(chr(c) for c in range(0x20, 0x7F))
EXTRA = "°／"
