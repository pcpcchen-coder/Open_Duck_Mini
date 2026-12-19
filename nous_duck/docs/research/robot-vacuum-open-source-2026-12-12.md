# 掃地機器人的開源專案可以借什麼（查資料的整理，2026-12-12）

> **這份只是查資料的整理：沒有實作、沒有模擬、沒有實機。** 沒有改任何程式或 ADR，要不要採用任何一項都由使用者決定。
>
> 標記：**〔查到〕** 是網路上查到的，網址附在句尾；**〔推論〕** 是 C 線自己的推論；**〔不確定〕** 表示查不到或來源互相矛盾。
> 查詢時間 2026-12-12，主要來自搜尋摘要與少數直接讀到的頁面；價格、維護狀態會變，採用前要再看一次原始頁面。
> 只摘要，不複製別人的程式或文件。GPL 授權的程式**不能**抄進本 repo，只能看做法自己重寫。

背景：拆腿版的鴨子等於坐在一台小型履帶底盤上，問題和掃地機器人很像：回充、里程計加陀螺儀、碰撞與懸崖感測、便宜的 2D 光達。整合線先前憑記憶列過幾點，這裡逐一查證。

## 0. 先講結論（〔推論〕）

1. **回充最值得借的是「判斷接上」和「重試」的做法，不是整套導引硬體。** 對照 #202 的模擬：拆掉扶手第一次就進 159／160，有扶手 79／160。瓶頸是扶手每邊 10.3 mm 的間隙，不是導航演算法。
2. **定位：掃地機器人與 ROS 的標準做法就是「距離用輪子、轉角用陀螺儀」，和 duck_nav 的設計一致。** 履帶滑移轉向有學術文獻，但沒查到可以直接用的小型開源實作。最要緊的仍是把陀螺儀接進 duckd。
3. **安全感測效益最高的是懸崖（落差）偵測**。我們目前只有地圖禁區，ADR-0002／0005 也早就建議加朝前下方的 ToF。其次是卡住偵測：履帶空轉時編碼器對照陀螺儀，只要改軟體。
4. **2D 光達可以列為之後的選項，但現在不急。** 便宜的型號約 70～100 美元、約 50～110 g、約 1 W。代價是定位要換成掃描比對，Pi 4 上的負擔也沒有可靠數字；標籤定位還沒在實機驗證前，先不換。

## 1. 代表性的開源專案與開放規格

| 專案 | 是什麼 | 授權 | 維護狀態 | 來源 |
|---|---|---|---|---|
| **oomwoo**（makerspet） | 自己組的掃地機器人：3D 列印、Raspberry Pi CM4／CM5 跑 ROS 2、2D 光達、Nav2；安全相關控制放在另一顆微控制器，不靠 Linux | 程式 Apache-2.0；硬體授權「TBD」 | 〔查到〕README 標「Active development」，並寫明「還不能組，只能先跑模擬」。充電座在規劃清單上，沒有細節 | [README](https://raw.githubusercontent.com/makerspet/oomwoo/main/README.md)、[ARCHITECTURE](https://raw.githubusercontent.com/makerspet/oomwoo/main/docs/ARCHITECTURE.md)、[報導](https://www.tomshardware.com/3d-printing/maker-kicks-off-oomwoo-an-open-source-robot-vacuum-you-can-3d-print-and-build-yourself) |
| **Valetudo** | **換掉原廠雲端**，讓市售掃地機只在本地端運作；自述「不是自製韌體」，導航仍是原廠韌體 | Apache-2.0；README 自述治理模式是「Freeware with source available」 | 〔查到〕官網持續更新 | [README](https://raw.githubusercontent.com/Hypfer/Valetudo/master/README.md)、[官網](https://valetudo.cloud/pages/general/why-valetudo.html) |
| **iRobot Create 3**（開放的 ROS 2 介面，不是開源韌體） | 教育用底盤：紅外線回充座、碰撞、懸崖、輪子離地、被抱起偵測都用 ROS 2 topic／action 開放 | 介面文件公開；〔推論〕沒查到韌體原始碼 | 〔查到〕文件涵蓋 Humble 之後 | [docking](https://iroboteducation.github.io/create3_docs/api/docking)、[hazards](https://iroboteducation.github.io/create3_docs/api/hazards) |
| **Roomba Open Interface**（規格） | 舊款 Roomba 的序列埠指令規格，有回充、充電狀態、感測器封包 | 規格 PDF 公開 | 〔不確定〕舊規格，新款是否還支援沒查 | [600 系列 OI spec](https://anrg.usc.edu/ee579/spring2016/Roomba/iRobot_Roomba_600_Open_Interface_Spec.pdf) |
| **Kobuki／TurtleBot 2**（kobuki_auto_docking） | 開放的底盤＋三顆紅外線發射器的回充座與自動回充程式 | 〔查到〕ROS 2 Humble 套件標 BSD；〔不確定〕底層 kobuki_dock_drive 的授權沒查到 | 〔查到〕Humble 仍有套件 | [docking 說明](https://kobuki.readthedocs.io/en/devel/docking.html)、[ROS wiki](https://wiki.ros.org/kobuki/Tutorials/Automatic%20Docking)、[Humble 套件](https://docs.ros.org/en/humble/p/kobuki_auto_docking/) |
| **Nav2 docking server**（opennav_docking） | ROS 2 Nav2 的通用回充框架：預備點、偵測（可接 AprilTag）、接近控制器、判斷接上／充電、重試、退出 | 〔不確定〕讀到的頁面沒寫授權 | 〔查到〕Jazzy、Kilted 有文件 | [README（Jazzy）](https://api.nav2.org/nav2-jazzy/html/md_nav2_docking_README.html)、[ROSCon 2024 簡報](https://roscon.ros.org/2024/talks/On_Use_of_Nav2_Docking.pdf) |
| **OpenMower** | 改裝市售割草機（RTK GPS＋Raspberry Pi）；不是掃地機，但「改裝底盤、自己回充」的問題類似 | 〔查到〕各 repo 授權不同，軟體「大多 GPL 或 MIT」，文件 CC BY-NC-SA 4.0。**GPL 部分不能抄** | 〔查到〕回充列在待辦的狀態機裡 | [GitHub](https://github.com/ClemensElflein/OpenMower) |
| **CleanIt** | 用 Rust 寫給 Roomba 的自主軟體 | 〔不確定〕沒查授權 | 〔查到〕README 自述開發中 | [GitHub](https://github.com/Sollimann/CleanIt) |
| **awesome-vacuum** | 掃地機器人開源軟硬體清單 | — | — | [清單](https://GitHub.com/awesome-vacuum) |

整合線先前的說法：「Valetudo 是換掉原廠雲端，不是導航程式庫」**正確**〔查到〕；「整套 ROS 2 加 Nav2 太重」**沒有查到可以下結論的數字**〔不確定〕，見 §5。

## 2. 回充

### 2.1 它們怎麼做

| 項目 | Create 3 | Kobuki | Nav2 docking | Roomba（OI） |
|---|---|---|---|---|
| 遠距離導引 | 〔查到〕座發出幾種紅外線訊號，機器人兩顆接收器收，發布在 `/ir_opcode`；訊號名稱頁面上沒寫 | 〔查到〕三顆紅外線發射器把座前分成左、中、右，各分近和遠，共 6 區 | 〔查到〕先走到地圖上的「預備點」（`SimpleChargingDock` 預設座前 0.7 m） | 〔查到〕回到大概的區域後找座的紅外線 |
| 最後一段 | 〔查到〕Dock action：在附近找座、對準、「小心地開上」座；離太遠就失敗 | 〔查到〕依收到的區域轉向，對準中央訊號後直走進座（大學簡報描述）；〔不確定〕官方頁面這段寫「Todo」 | 〔查到〕用偵測到的座位姿（可接 AprilTag）＋螺旋型的平順控制器，邊看邊靠近 | 〔不確定〕 |
| 判斷接上 | 〔查到〕`dock_status` 回報「看得到座」「已接上」；用什麼判斷沒寫 | 〔不確定〕 | 〔查到〕二選一：輪子速度與出力判斷「頂住不動」，或位姿離目標小於門檻（預設 0.05 m） | 〔推論〕OI 有充電來源的感測封包，可以知道是不是接在座上 |
| 判斷充電 | 〔不確定〕 | 〔不確定〕 | 〔查到〕電池電流大於門檻（預設 0.5）才算在充 | 同上 |
| 重試 | 〔不確定〕 | 〔不確定〕 | 〔查到〕預設最多 3 次，每次退回預備點重來 | 〔查到〕專利描述一串有優先順序的回充行為，包括重試、碰到就沿著走等（[專利](https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/8380350)） |
| 退出 | 〔查到〕後退出座，再轉 180° | — | 〔查到〕退回預備點；充電停止且到了預備點才算成功 | — |

觸點的做法（彈簧頂針、彈片、形狀）這次**沒有查到**具體資料〔不確定〕。

### 2.2 對照我們的充電座

現況：倒退進兩支扶手中間，V 形座＋4 支彈簧頂針，靠背貼 AprilTag（ID 0）；導航用充電訊號判斷接上（模擬裡是 mock）。

| 做法 | 我們現在 | 能不能讓「第一次就進」變多 | 要改什麼 |
|---|---|---|---|
| 預備點＋視覺對位（Nav2 的做法） | **已經是這樣**：1.25 m 的對位線，看 AprilTag 修正 | 〔推論〕不會再多：#202 模擬裡進 V 形座的偏差已在 ±25 mm 內，失敗都是卡在扶手 | — |
| 「頂住不動」或「位姿到了」判斷接上，再用充電電流確認 | 只看充電訊號 | 〔推論〕不會讓第一次就進變多，但能**分清楚**「沒接上」和「接上了但沒在充」，重試判斷更準 | 只改導航與 duckd：編碼器在轉、陀螺儀和標籤沒動＝頂住了（也就是 #202 留下的「卡住偵測」） |
| 紅外線三區導引（Kobuki、Create 3） | 沒有；用 AprilTag 取代 | 〔推論〕幫助小：最後 0.25 m 要求約 ±8 mm、±1°，紅外線分區給的是方向，不是公釐級位置 | 要改硬體（座加發射器、鴨子加接收器），不建議 |
| 拆掉扶手（只靠 V 形座） | **2026-12-12 使用者決定：第一次回充測試先拆**（2026-12-13 改成裝著扶手，見 [tracks-narrow-dock-sim-2026-12-13](../validation/tracks-narrow-dock-sim-2026-12-13.md)）。拆掉後只靠 V 形座導正，車尾壓上去會不會被導正沒有模擬到，實機第一次要有人看著 | 〔查到：#202 模擬〕159／160 對 79／160 | 只動硬體（拆下來），導航設定檔不用改 |
| 扶手前緣加導角或加寬 | 使用者決定先用原本的扶手；第一次回充測試先拆掉扶手（2026-12-12，範圍只限第一次）。2026-12-13 改成第一次就裝著扶手；加寬沒有決定 | 〔查到：tracks-nav-sim-2026-12-11 的推算〕間隙 20 mm 時第一次不碰 157／160 | 要改硬體 |
| 量 `yaw_eff`（台架） | 還沒量（2026-12-19 實機量到原地轉約 61 %，木地板、0.5 rad/s、三次；原本寫 63 % 是沒套陀螺儀比例係數 0.972；設定檔還沒重產） | 〔查到：#202 模擬〕有扶手時 79 → 111／160 | 只改設定檔（量到後重產反應表） |

〔推論〕要讓「第一次就進」變多，**有效的是硬體（扶手）與量 `yaw_eff`**；借掃地機器人的導航做法，主要是讓「判斷接上」更可靠。

## 3. 定位：里程計加陀螺儀

〔查到〕ROS robot_localization 文件對平面輪式機器人的標準配法：輪子給前進速度，陀螺儀給轉速；非全向的機器人不融合側向速度；兩個來源都給航向時，其中一個改用差分或把變異數放大，避免濾波器在兩者之間擺盪（[設定說明](https://docs.ros.org/en/rolling/p/robot_localization/configuring_robot_localization.html)）。另一個實例只融合陀螺儀的轉速與航向加上輪子速度，不用加速度計，因為振動太大（[論文](https://arxiv.org/pdf/2403.11784)）。

對照 duck_nav〔推論〕：`Localizer` 是同一類的 EKF：距離來自 `applied_cmd`（履帶上換成編碼器），轉角來自 `gyro_z`，沒有陀螺儀時才用反應表推；沒用加速度計；標籤是絕對位置的修正。**做法和標準配法一致，不需要搬 robot_localization**（它是 ROS 套件，我們沒用 ROS）。可以借的是調參經驗：轉角只信一個來源、側向速度直接當 0 並給小變異數。

履帶滑移轉向〔查到〕：學術上常用「瞬時旋轉中心（ICR）」近似履帶與地面的作用，再用 EKF 線上估計（例如 [Penn State 的 ICR 線上估計](https://pure.psu.edu/en/publications/model-based-prediction-of-skid-steer-robot-kinematics-using-onlin/)、[2025 年 Sensors 期刊用 GPS＋IMU 估 13.6 噸履帶車的 ICR](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC12300937/)、[滑移補償里程](https://link.springer.com/doi/10.1186/s40648-017-0095-1)）。〔不確定〕沒查到小型室內履帶車能直接用的開源實作。

〔推論〕#202 的 `yaw_eff` 就是最簡化的 ICR 模型（左右對稱、旋轉中心在質心）。有陀螺儀之後轉角不靠它，它只影響「預測要轉多久」，台架量一次就夠，不需要線上估計。

## 4. 安全感測

| 感測 | 掃地機器人怎麼做 | 我們現在 | 要加什麼 |
|---|---|---|---|
| 碰撞（保險桿） | 〔查到〕Create 3：前方保險桿偵測接觸，預設開著「碰到就退」的反射；另有前方紅外線近距離強度（[hazards](https://iroboteducation.github.io/create3_docs/api/hazards)、[reflexes](https://iroboteducation.github.io/create3_docs/api/reflexes)） | 只有雙目深度看前方（規劃中），沒有接觸感測 | 〔推論〕車頭加一片可動的保險桿壓兩顆微動開關；零件便宜，但要改車頭外殼 |
| 懸崖（落差） | 〔查到〕Create 3 用懸崖感測器偵測洞與台階，預設開著反射 | **只有地圖禁區**；ADR-0002 §4.1、ADR-0005 建議加朝前下方的多區塊 ToF（例如 VL53L5CX 一類），未決定 | 〔推論〕一顆朝前下方的 ToF，或車頭左右各一顆單點 ToF／紅外線反射感測器；不靠光線、不靠地圖 |
| 輪子離地（被抱起） | 〔查到〕Create 3 有輪子離地感測，並綜合多個感測成「被抱起」狀態（`kidnap_status`） | 雙足時靠足底開關；拆腿後沒有 | 〔推論〕履帶張緊擺臂加微動開關；或用 IMU 的垂直加速度與傾角判斷（不加零件，改 duckd） |
| 卡住 | 〔查到〕Nav2 docking 用輪子速度與出力判斷「頂住不動」；Create 3 有「倒退受限」（BACKUP_LIMIT）這類危險類型 | #202 的待辦：履帶空轉時編碼器還在轉 | 〔推論〕不加零件：編碼器在轉、但陀螺儀與標籤都沒動就判定卡住；舵機有電流回讀的話也可用 |

〔推論〕效益排序：

1. **懸崖（落差）**：掉下樓梯是唯一會摔壞整台的情況；地圖禁區只在定位正確時有效（#202 模擬裡沒有陀螺儀時，定位誤差曾到 1.49 m）。
2. **卡住**：只改軟體，也是回充判斷「頂住了」要用的同一個訊號。
3. **被抱起**：用 IMU，只改軟體。
4. **保險桿**：要改車頭外殼；室內低速（0.12 m/s），撞到的後果比掉下去輕。

## 5. 2D 光達

| 型號 | 價格 | 重量 | 耗電 | 來源 |
|---|---|---|---|---|
| Slamtec RPLIDAR C1 | 約 69～80 美元 | 110 g | 5 V、約 1.15 W（230 mA） | 〔查到〕[Slamtec 規格](https://www.slamtec.com/en/C1/Spec)、[Waveshare](https://www.waveshare.com/rplidar-c1.htm)、[DFRobot](https://www.dfrobot.com/product-2803.html)；量程 0.05～12 m、10 Hz |
| LDRobot LD19 | 約 100 美元上下（通路差很多） | 47 g | 5 V、約 0.9 W（180 mA） | 〔查到〕[Waveshare](https://www.waveshare.com/product/dtof-lidar-ld19.htm)；〔不確定〕另有資料寫 1.45 W／290 mA |
| LDRobot LD06 | 約 69～99 美元 | 約 45 g〔不確定〕 | 〔不確定〕 | 〔查到〕[awesome-2d-lidars 清單](https://www.github.com/kaiaai/awesome-2d-lidars)（清單自己說內容可能有錯） |

- **裝在哪裡**〔推論〕：要 360° 不被擋，通常裝在車頂最高處；我們的車頂坐著鴨子。可行的是裝在鴨子身體前方低處（後方會被鴨子和履帶擋掉），或頭頂（會跟著轉頭，要換座標）。都要改外殼，也會改變質心。
- **Pi 4 跑不跑得動**〔查到〕：沒有可靠的 Pi 4 數字。有人在 Pi 4 上同時跑模擬、視覺化與 slam_toolbox，四核心接近滿載，但主要負擔是模擬和視覺化；有人在 Pi 5 上跑完整 slam_toolbox＋Nav2 約 65% CPU（[討論串](https://groups.google.com/g/hbrobotics/c/Rrh5IJ3zsAU)）。〔不確定〕我們的 Pi 4 已經要跑步態、安全、感知（雙目、AprilTag），加 SLAM 的負擔要實測。
- **和貼標籤比**〔推論〕：

| 項目 | 標籤（現在） | 2D 光達 |
|---|---|---|
| 佈置環境 | 要貼標籤 | 不用 |
| 暗處 | 要補光（ADR-0002） | 不受影響 |
| 定位 | 看得到標籤時好 | 掃描比對，牆多的地方好 |
| 擋路判斷 | 另外靠雙目深度 | 同一個感測器看四周 |
| 軟體 | duck_nav 已在模擬裡能用 | 定位要大改成掃描比對 |
| 隱私 | 鏡頭影像（不寫檔） | 2D 掃描本身就是平面圖資料，要照 CLAUDE.md 隱私規則（不進 repo） |

〔推論〕值得列為之後的選項（「暗處」與「不想貼標籤」），前提是先在實機上證明標籤定位不夠用；現在換會把剛完成的導航與模擬推倒重來。

## 6. 不適合搬的東西

| 東西 | 為什麼（〔推論〕，除非另外標） |
|---|---|
| 整套 ROS 2＋Nav2 | 我們不是 ROS 系統（duck_nav 只依賴 numpy，鴨子與 Nous 只走 duck-link）；導入要改架構與部署，Pi 4 的負擔沒有數字（§5）。Nav2 docking 的**狀態機設計**可以參考，不用搬程式 |
| Valetudo | 它換的是市售掃地機的雲端，我們沒有市售韌體可換〔查到：自述不是自製韌體〕 |
| 紅外線三區回充（Kobuki、Create 3） | 精度是方向等級，我們最後一段要公釐級；要同時改座與鴨子；我們已用 AprilTag 做同樣的事 |
| 隨機或沿邊清掃行為 | 我們的任務是「到某個房間」，不是覆蓋整個地板 |
| OpenMower 的程式 | 部分是 GPL〔查到〕，不能抄；定位靠戶外 RTK GPS，室內用不到 |
| 吸塵、邊刷、集塵站 | 和鴨子無關 |
| 商用回充座的專利做法 | 〔查到〕iRobot 有回充行為的專利；只參考公開概念，不照抄具體設計 |

## 7. 建議與要使用者決定的問題

> 2026-12-12 更新：四題使用者都回了（經整合線轉達），決定寫在各題後面。

建議〔推論〕：

1. **落差偵測升為優先**：拆腿後車身低、速度慢，但掉下樓梯一樣會摔壞；ADR-0002、0005 早就建議 ToF，查到的掃地機器人做法也一致。
2. **卡住偵測、被抱起偵測、回充的「頂住了」判斷共用同一組訊號**（編碼器對照陀螺儀與 IMU），等陀螺儀接進 duckd 時一起做（A 線），不加零件。
3. **回充先不加紅外線**；照 #202，第一次就進主要看扶手決定與 `yaw_eff` 量測。
4. **2D 光達列為「之後的選項」**，等標籤定位在實機驗證過再評估。

要使用者決定：

1. 要不要加落差感測器？要的話用一顆朝前下方的多區塊 ToF，還是車頭左右各一顆單點感測器？裝在履帶車頭還是鴨子身上？
   **2026-12-12 使用者決定：先不加**（是「先不加」，不是永遠不加；要不要再評估由使用者提）。落差在那之前只靠地圖禁區，所以陀螺儀接進 duckd 之前的實機測試，要遠離樓梯和落差，或用實體擋板（#202 模擬裡沒有陀螺儀時定位誤差曾到 1.49 m）。
2. 要不要加實體保險桿（要改車頭外殼），還是先靠軟體的卡住偵測？
   **2026-12-12 使用者決定：先不加保險桿，靠軟體的卡住偵測**（排在陀螺儀接進 duckd 之後）。
3. 2D 光達要不要列入路線圖的「之後評估」？
   **2026-12-12 使用者決定：列入路線圖的「之後評估」**（等標籤定位在實機驗證過）。
4. 回充的「判斷接上」要不要改成「頂住了＋充電電流」兩段（只改軟體，排在陀螺儀之後）？
   **2026-12-12 使用者決定：改成兩段**，只改軟體，排在陀螺儀接進 duckd 之後；現在還沒實作。

## 來源

- oomwoo：<https://raw.githubusercontent.com/makerspet/oomwoo/main/README.md>、<https://raw.githubusercontent.com/makerspet/oomwoo/main/docs/ARCHITECTURE.md>、<https://www.tomshardware.com/3d-printing/maker-kicks-off-oomwoo-an-open-source-robot-vacuum-you-can-3d-print-and-build-yourself>
- Valetudo：<https://raw.githubusercontent.com/Hypfer/Valetudo/master/README.md>、<https://valetudo.cloud/pages/general/why-valetudo.html>
- iRobot Create 3：<https://iroboteducation.github.io/create3_docs/api/docking>、<https://iroboteducation.github.io/create3_docs/api/hazards>、<https://iroboteducation.github.io/create3_docs/api/reflexes>
- Roomba Open Interface：<https://anrg.usc.edu/ee579/spring2016/Roomba/iRobot_Roomba_600_Open_Interface_Spec.pdf>
- Kobuki：<https://kobuki.readthedocs.io/en/devel/docking.html>、<https://wiki.ros.org/kobuki/Tutorials/Automatic%20Docking>、<https://docs.ros.org/en/humble/p/kobuki_auto_docking/>、<https://tams.informatik.uni-hamburg.de/lectures/2017ss/seminar/oberseminar/doc/KoljaPoreski-Apriltag_Docking.pdf>
- Nav2 docking：<https://api.nav2.org/nav2-jazzy/html/md_nav2_docking_README.html>、<https://roscon.ros.org/2024/talks/On_Use_of_Nav2_Docking.pdf>
- OpenMower：<https://github.com/ClemensElflein/OpenMower>
- CleanIt：<https://github.com/Sollimann/CleanIt>；awesome-vacuum：<https://GitHub.com/awesome-vacuum>
- robot_localization：<https://docs.ros.org/en/rolling/p/robot_localization/configuring_robot_localization.html>；ForzaETH：<https://arxiv.org/pdf/2403.11784>
- 履帶滑移轉向：<https://pure.psu.edu/en/publications/model-based-prediction-of-skid-steer-robot-kinematics-using-onlin/>、<https://www.ncbi.nlm.nih.gov/pmc/articles/PMC12300937/>、<https://link.springer.com/doi/10.1186/s40648-017-0095-1>
- 光達：<https://www.slamtec.com/en/C1/Spec>、<https://www.waveshare.com/rplidar-c1.htm>、<https://www.dfrobot.com/product-2803.html>、<https://www.waveshare.com/product/dtof-lidar-ld19.htm>、<https://www.github.com/kaiaai/awesome-2d-lidars>
- SLAM 負擔：<https://groups.google.com/g/hbrobotics/c/Rrh5IJ3zsAU>、<https://joss.theoj.org/papers/10.21105/joss.02783.pdf>
- iRobot 回充專利（只參考概念）：<https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/8380350>
