// 舵機控制台的型別：scene.json 裡檢視器沒用到的 bodies／joints，以及伺服器 /api/state 的回應。
import type { Scene, Vec3 } from "../types";

export interface SceneBody {
  name: string;
  parent: string | null;
  joint: string | null;
}

export interface SceneJoint {
  name: string;
  body: string;
  parent_body: string | null;
  servo_id: number | null;
  position_mm: Vec3;
  axis: Vec3;
  range_rad: [number, number] | null;
}

export interface ConsoleScene extends Scene {
  bodies: SceneBody[];
  joints: SceneJoint[];
}

export interface ConsoleBuild {
  built_at: string;
  git_commit: string;
  repo_url: string;
  three_version: string;
}

export interface ConsoleBundle {
  scene: ConsoleScene;
  build: ConsoleBuild;
  /** 拆腿版的頁面才有（build_console.mjs --variant tracks）：履帶底盤的網格與要拿掉的 body。設計 v0／示意 */
  cart?: CartData;
}

/** pipeline 的 legless_cart.json（schema nous-duck/console-legless-cart@1）。 */
export interface CartData {
  schema: string;
  status: string;
  cut_bodies: string[];
  floor_y_mm: number;
  meshes: Scene["meshes"];
  parts: { id: string; zh: string; color: string; kind: "cart" | "belt" | "servo_box"; mesh: string }[];
  summary: { parts: number; triangles: number; bin_bytes: number };
}

export interface JointState {
  name: string;
  id: number;
  zh: string;
  group: "right_leg" | "left_leg" | "head" | "hip_locked";
  lo_deg: number;
  hi_deg: number;
  actual_deg: number | null;
  target_deg: number | null;
  cmd_deg: number | null;
  torque: boolean | null;
  temperature: number | null;
  voltage: number | null;
  load: number | null;
  kp: number | null;
  offset_deg: number;
  offset_saved_deg: number;
  current_ma: number | null;
  status: string[];
}

export interface PowerSummary {
  available: boolean;
  battery_v?: number;
  cell_v?: number;
  servo_v_min?: number;
  servo_v_max?: number;
  current_a?: number | null;
  power_w?: number | null;
  temp_max_c?: number | null;
  torque_on?: number;
  flagged?: number[];
}

export interface HistorySample {
  t: number;
  battery_v: number | null;
  v_min: number | null;
  v_max: number | null;
  current_a: number | null;
  power_w: number | null;
  temp_max_c: number | null;
  cpu_temp_c: number | null;
  throttled: number | null;
}

/** 電壓歷史的一格（voltage_log.py）；沒有讀值的時段沒有這一格 */
export interface VoltageRow {
  t: number;
  v: number;
  lo: number;
  hi: number;
  n: number;
  src: string;
  /** null＝不知道有沒有在充 */
  chg: boolean | null;
  /** Pi 欠壓旗標亮著的秒數 */
  uv: number;
}

export interface VoltageHistory {
  range: string;
  from: number;
  to: number;
  bin_s: number;
  keep_days: number;
  error: string | null;
  /** 現在讀不到電壓的原因 */
  why: string | null;
  /** 幾秒記一筆 */
  step_s: number;
  mock: boolean;
  latest: VoltageRow | null;
  /** 每天（鴨子本機日期）的最低、最高、有沒有充電紀錄 */
  days: { day: string; lo: number; hi: number; charged: boolean }[];
  rows: VoltageRow[];
}

/** 現在有沒有在充電（charge_log.charge_now）：`charging` 是 duckd 的判斷，null＝不知道 */
export interface ChargeNow {
  duckd: boolean;
  charging: boolean | null;
  why: string | null;
  /** 插座的讀值現在能不能用；不能用時 watts 是 null */
  usable: boolean;
  plug: string | null;
  watts: number | null;
  age_s: number | null;
}

/** 一次充電。wh 是牆上插座送出的電，不是充進電池的電 */
export interface ChargeSession {
  start: number;
  end: number;
  wh: number;
  max_w: number;
  v_start: number | null;
  v_end: number | null;
  ongoing: boolean;
  /** false＝開始（結束）那時沒有讀值，真正的時間不知道 */
  start_seen: boolean;
  end_seen: boolean;
  gap_s: number;
}

export interface ChargeHistory {
  range: string;
  from: number;
  to: number;
  bin_s: number;
  error: string | null;
  mock: boolean;
  rows: { t: number; w: number; hi: number }[];
  /** 新的在前 */
  sessions: ChargeSession[];
  days: { day: string; wh: number }[];
}

export interface Alarm {
  key: string;
  level: "warn" | "stop";
  message: string;
}

export interface LogEvent {
  t: number;
  level: "info" | "warn" | "error";
  message: string;
}

export interface PoseItem {
  key: string;
  label: string;
  builtin: boolean;
}

export interface ImuState {
  ok: boolean;
  mock?: boolean;
  error?: string;
  euler_deg?: (number | null)[];
  accel?: (number | null)[];
  gyro?: (number | null)[];
  calibration?: number[];
  temperature_c?: number | null;
  /** "duckd"：由 duckd 提供（duckd 持有 BNO055，控制台不開 I2C） */
  via?: "duckd";
  age_s?: number | null;
}

export interface FeetState {
  ok: boolean;
  mock?: boolean;
  error?: string;
  left?: boolean;
  right?: boolean;
}

export interface PiState {
  throttled?: string | null;
  throttled_value?: number | null;
  volts?: Record<string, number | null>;
  arm_mhz?: number | null;
  throttled_flags?: string[];
  cpu_temp_c?: number | null;
  load?: number[] | null;
  mem_used_mb?: number | null;
  mem_total_mb?: number | null;
  uptime_s?: number | null;
}

export interface ConsoleState {
  ok: boolean;
  version: string;
  auth: boolean;
  mock: boolean;
  connected: boolean;
  estop: string | null;
  alarms: Alarm[];
  speed_deg: number;
  speed_choices: number[];
  kp_choices: number[];
  offsets_dirty: boolean;
  config_path: string;
  joints: JointState[];
  poses: PoseItem[];
  limits: { temp_warn_c: number; temp_stop_c: number; volt_warn_v: number; volt_stop_v: number; heartbeat_s: number };
  events: LogEvent[];
  imu: ImuState;
  /** 拆腿版沒有足底開關：沒有這個欄位 */
  feet?: FeetState;
  pi: PiState;
  power: PowerSummary;
  /** 經 duckd 操控的機體才有；舊版伺服器沒有 */
  charge?: ChargeNow;
  sounds: string[];
  /** 拆腿版：被車鎖住、要保持關扭力的關節（雙足是空的；舊版伺服器沒有這個欄位） */
  torque_locked?: string[];
  /** 拆腿履帶版：機體設定（雙足沒有這個欄位） */
  body?: {
    key: string;
    zh: string;
    /** 拆掉的 ID（髖也拆掉時包含 10、11、20、21） */
    removed_ids: number[];
    /** 四顆髖舵機的狀態（2026-12-27）；舊版伺服器沒有，等於 wired */
    hips?: "wired" | "unwired" | "removed";
    /** 還在身上、但沒有接線的 ID */
    unwired_ids?: number[];
  };
  /** 拆腿履帶版：驅動舵機 40／41 */
  tracks?: TracksState;
  /** 三種移動速度的設定（公分／秒，2026-12-27）。舊版伺服器沒有這一塊 */
  motion?: MotionState;
  /** 拆腿版「鴨子的家」的開關（2026-12-20）：只有開關，地圖內容只走 POST api/homebase。舊版伺服器、雙足沒有這一塊 */
  homebase?: { enabled: boolean; fixture: boolean; reason: string | null };
  /** 拆腿版「點地圖出發」（ADR-0030）：只有開關、在不在跑、階段，沒有座標 */
  navgo?: { enabled: boolean; running: boolean; phase: string | null };
  /** 和 duckd 交接匯流排（調校模式，2026-12-03）。舊版伺服器沒有這一塊 */
  handoff?: { enabled: boolean; required?: boolean; lent: boolean; last?: { step: string | null; ok: boolean | null; message: string } };
}

export interface WheelState {
  id: number;
  side: "left" | "right";
  zh: string;
  mode: number | null;
  torque: boolean | null;
  ok: boolean;
  speed_steps: number | null;
  speed_mps: number | null;
  rpm: number | null;
  load_pct: number | null;
  current_ma: number | null;
  temperature: number | null;
  voltage: number | null;
  status: string[];
}

export interface Feature {
  ok: boolean;
  /** 不能用的原因（給人看）；能用是 null */
  reason: string | null;
}

/** 「操控」頁每個功能能不能用（伺服器依 duckd 的版本、連線、調校模式判斷） */
export interface Features {
  drive: Feature;
  turn: Feature;
  heading: Feature;
  head: Feature;
  expressions: Feature;
  imu: Feature;
}

/** duckd drive-status 的航向欄位（ADR-0027 §2.5，A2 之後才有） */
export interface HeadingState {
  ok: boolean;
  required: boolean;
  reason: string | null;
  reason_text: string | null;
  age_s: number | null;
  yaw_deg: number | null;
  rate_avg: number | null;
  bias_ready: boolean;
  bias: number | null;
  bias_updates: number;
  scale: number | null;
  scale_source: string;
  calibration: string | null;
  source: string | null;
  errors: number | null;
}

export interface TurnState {
  active: boolean;
  turn_id: string;
  target_deg: number;
  turned_deg: number;
  remaining_deg: number;
  result: string | null;
  detail: string;
  timeout_s: number;
  max_rate: number;
}

export type HeadJoint = "neck_pitch" | "head_pitch" | "head_yaw" | "head_roll";

/** duckd status.head（A2 之後才有） */
export interface HeadState {
  /** 讀不到時 null */
  actual_deg: Partial<Record<HeadJoint, number>> | null;
  /** 頭沒出力時 null */
  goal_deg: Partial<Record<HeadJoint, number>> | null;
  owner: string;
  hold_until_s: number | null;
  bounds_deg: Partial<Record<HeadJoint, [number, number]>>;
  max_speed_deg_s: number;
  /** duckd 自動接手的狀態（A2b） */
  auto_engage?: string | null;
  /** 看路請求（A 線 #295；ADR-0029 §2.1）；舊版 duckd 沒有 */
  look?: HeadLook | null;
}

/** duckd status.head.look：導航的看路請求 */
export interface HeadLook {
  requested: boolean;
  active: boolean;
  source: string | null;
  target_deg: Partial<Record<HeadJoint, number>>;
  at_pose: boolean | null;
  tol_deg: number;
  /** 有請求但被擋：estop／rest／parked／relaxed／conversation／gesture／tracking／local */
  blocked: string | null;
  expires_in_s: number | null;
  /** 上一次看路請求結束：rise＝抬回對話姿勢；rise_veto＝安全原因不抬 */
  last: { at: number; why: string; rise: boolean; rise_veto: string | null; seconds: number } | null;
}

export interface ExpressionItem {
  id: string;
  name_zh: string;
  sound: string | null;
  nous_allowed: boolean;
}

export interface ExpressResult {
  name: string;
  t: number;
  eyes: { ok: boolean; seconds: number | null; panel: string | null };
  /** played：true＝有播、false＝沒播（reason）、null＝不知道 */
  sound: { requested: boolean; sound?: string | null; cue_sent?: boolean; played: boolean | null; reason: string | null; waited_ms?: number | null };
}

/** 開車擁有權（duckd #258，ADR-0028 §2.3 第 3 點）：operator＝人（控制台、duckd-ctl），mission＝導航 */
export interface DriveOwner {
  source: "operator" | "mission" | string;
  since_s: number;
  until_s: number;
  turn_id: string | null;
  /** "stop"＝人按停之後的保留期（duckd #263）：沒有在開車，導航這段時間不能重新開 */
  hold?: string | null;
}

/** 鴨子燈（duckd light.py）：on 是 duckd 回讀的腳位狀態，讀不到是 null；不是「按了什麼」。鴨子沒有感測器知道燈真的亮了 */
export interface LightState {
  ok: boolean;
  reason: string | null;
  on: boolean | null;
  mock: boolean;
  problem: string | null;
  last: { requested: boolean; result: "confirmed" | "unconfirmed" | "refused" | "failed" | "unknown"; cause: string | null; text: string; t: number } | null;
}

export interface TracksState {
  /** "duckd"：經 duckd 操控（--tracks-via-duckd）；"service"：沒有經 duckd，只在調校模式讀履帶狀態 */
  via?: "duckd" | "service";
  read_only?: boolean;
  /** 經 duckd 時：控制台借著匯流排（調校／維修模式） */
  service?: boolean;
  features?: Features;
  heading?: HeadingState | null;
  applied?: { vx: number; yaw: number } | null;
  turn?: TurnState | null;
  yaw_max_body?: number | null;
  rate_saturated?: boolean | null;
  vx_yielded?: boolean | null;
  vx_requested?: number | null;
  head?: HeadState | null;
  presence?: string | null;
  /** 醒著時段（duckd status.awake，A 線 #301，ADR-0031）；舊版 duckd 沒有 → null */
  awake?: AwakeState | null;
  /** 電池預警等級與門檻（設定頁 eyes.low_battery_warn_v）；舊版 duckd 沒有 → null */
  battery_alert?: { level: string | null; warn_v: number | null } | null;
  eyes?: { expression: string | null; expression_source?: string | null; expression_until_s?: number | null; panel?: string | null; fps_actual?: number | null } | null;
  expressions?: ExpressionItem[];
  last_express?: ExpressResult | null;
  /** auto_engaged：這一次頭本來沒出力或停放，duckd 照對話的方式自動接手（A2b） */
  last_look?: { goal_deg: Record<string, number>; clamped: boolean; reach_s: number; hold_s: number; auto_engaged?: boolean | null } | null;
  /** 沒有經 duckd 的控制台沒有這個欄位 */
  light?: LightState;
  mock_duckd?: boolean;
  /** 現在誰在開車；null＝沒有人。owner_known＝false：舊版 duckd 沒有這個欄位，頁面不顯示 */
  owner?: DriveOwner | null;
  owner_known?: boolean;
  preempted_count?: number | null;
  last_preempted?: { source: string; by: string | null; t: number } | null;
  /** 上一次停止是誰（source null＝緊急停止） */
  /** cause：行駛中低電壓停車時是 "low_voltage"（A 線 #288；source 是 null） */
  last_stop?: { source: string | null; why: string; t: number; cause?: string | null } | null;
  /** 行駛中低電壓停車（A 線 #288）：停車後 hold_s 內任何來源都不能出發 */
  low_voltage?: {
    stop_v: number;
    confirm: number;
    hold_s: number;
    consecutive: number;
    hold_remaining_s: number | null;
    last_trip: { t: number; threshold_v: number; consecutive: number; readings: { id: number; voltage: number }[]; why: string } | null;
  } | null;
  /** 假 duckd 的模擬導航（mock，真的 duckd 沒有） */
  mock_mission?: { running: boolean; remaining_s: number | null; restart_in_s: number | null; last: { result: string; detail?: string | null } | null; note: string } | null;
  /** 經 duckd 時：duckd 的履帶與頭部狀態 */
  duckd?: { state: string | null; engaged: boolean | null; parked: boolean | null; auto_engage: string | null; bus_lent: boolean };
  available: boolean;
  reason: string | null;
  wheels: WheelState[];
  drive: {
    cmd_vx: number;
    cmd_yaw: number;
    left_mps: number;
    right_mps: number;
    stopped: boolean;
    deadman: boolean;
    clamped: boolean;
    estop: string | null;
    pending_torque_off: boolean;
  };
  limits: {
    speed_mps: number;
    speed_choices_mps: number[];
    yaw_max_rad_s: number;
    accel_mps2: number;
    decel_mps2: number;
    deadman_s: number;
    track_width_m: number;
    temp_warn_c: number;
    temp_stop_c: number;
    volt_stop_v: number;
    stall_current_a: number;
  };
  warnings: string[];
  unverified: string;
  /** 這台車的履帶校正（~/duck/tracks_calibration.json）。舊版伺服器沒有這個欄位 */
  calibration?: TracksCalibration;
}

export interface TracksCalibration {
  calibrated: boolean;
  path: string;
  left_id: number;
  right_id: number;
  /** 未校正時是 null（不顯示預設的猜測值） */
  left_sign: number | null;
  right_sign: number | null;
  source: string | null;
  /** 不能開車的原因；已校正是 null */
  reason: string | null;
}

// ---------------------------------------------------------------- 鴨子的家（duck_nav.homebase，C 線）
// 欄位照 C 線定稿（共用筆記 C-homebase-interface-2026-12-20.md、PR #267、ADR-0028 §2.7）。規則都在 duck_nav，頁面只畫與顯示。
/** [x, y, yaw]：公尺、公尺、弧度（地圖座標，x 往右、y 往上、yaw 0＝朝 +x、逆時針） */
export type Pose = [number, number, number];
export type Rect = [number, number, number, number];

/** errors／warnings：message 是中文，照顯示 */
export interface HomeMsg {
  code: string;
  message: string;
  detail?: { place?: string; why?: string } & Record<string, unknown>;
}

export interface HomeGeometry {
  map_version?: string;
  synthetic?: boolean;
  bounds: Rect;
  grid?: { resolution_m: number; origin: [number, number]; width: number; height: number; encoding: string; rows: string[] };
  rooms: { id: string; rect: Rect }[];
  doors: { id: string; center: [number, number]; width_m: number; axis: "x" | "y" }[];
  /** 禁區、樓梯；沒掃到的區域也在這裡（kind no_go、id 以 unknown_ 開頭） */
  zones: { id: string; kind: string; rect: Rect }[];
  places: { id: string; room?: string; pose: number[] }[];
  dock_size_m?: { depth: number; half_width: number; start_gap: number };
}

/** 目前存著的鴨子的家（地圖旁的覆蓋檔） */
export interface HomeSaved {
  /** 背板貼牆的那一點與鴨子停好時面向的方向 */
  dock_wall: Pose;
  start: Pose;
  home_spot: Pose;
  updated_at?: string;
  dock_outline?: number[][];
}

export interface HomeShow {
  ok: boolean;
  mock?: boolean;
  geometry: HomeGeometry;
  home: HomeSaved | null;
  home_file?: string;
  warnings?: HomeMsg[];
}

export interface HomeCheck {
  ok: boolean;
  mock?: boolean;
  dock_wall: Pose | null;
  dock_outline: number[][];
  start: Pose | null;
  home_spot: Pose | null;
  reachable: Record<string, boolean>;
  errors: HomeMsg[];
  warnings: HomeMsg[];
  /** set：寫完讀回比對一致才是 true */
  written?: boolean;
  /** set：和原本的位置不同 */
  changed?: boolean;
  home_file?: string;
}

export interface HomeReply<T> {
  ok: boolean;
  op: string;
  fixture: boolean;
  result: T;
}

// ---------------------------------------------------------------- 點地圖出發（ADR-0030 §6，duck_nav.tapgo 的格式）
/** 位姿：pose [x, y, yaw]、不確定度（m、rad）、來源 home｜mission_end｜user_set */
export interface GoStartPose {
  pose: number[];
  sigma_xy: number;
  sigma_yaw: number;
  source: string;
  updated_at?: string;
}
export interface GoCheck {
  ok: boolean;
  code: string | null;
  message: string;
  start?: GoStartPose | null;
  goal?: { at: number[]; yaw: number | null };
  path?: number[][];
  length_m?: number;
  doors?: string[];
  predicted_sigma_m?: number;
  predicted_time_s?: number;
  reach_m?: number | null;
  reach_at?: number[] | null;
  limit_sigma_m?: number;
  suggest?: number[] | null;
  pose_why?: string;
  mock?: boolean | null;
}
export interface GoPose {
  ok: boolean;
  known: boolean;
  pose?: number[];
  sigma_xy?: number;
  sigma_yaw?: number;
  source?: string;
  updated_at?: string;
  message?: string;
  code?: string;
  pose_why?: string;
  busy?: boolean;
  written?: boolean;
  mock?: boolean | null;
}
export interface GoProgress {
  phase: string | null;
  pose: number[] | null;
  sigma_xy: number | null;
  sigma_yaw: number | null;
  travel_m: number;
  remaining_m: number | null;
  t: number;
}
export interface GoResult {
  ok: boolean;
  code: string | null;
  reason?: string | null;
  cause?: string | null;
  message: string;
  pose: GoStartPose | null;
  travel_m?: number | null;
  final_yaw?: { ok: boolean; err_deg: number; tol_deg: number; fixes: number } | null;
  pose_written?: boolean | null;
  mission_id?: string | null;
}
export interface GoMission {
  id: number;
  at: number[];
  stage: "head_up" | "power" | "starting" | "running" | "done";
  started_at: number;
  head: { reason: string; reached: boolean | null; already?: boolean } | null;
  head_note: string | null;
  /** 續約抬頭時拿到 superseded（owner nav_look）：導航程式在看路 */
  head_look?: boolean;
  /** 結束後頭有沒有抬回（duckd look.last）；none＝這趟沒有看路請求；null＝舊版 duckd */
  head_end?: { state: "waiting" | "done" | "none" | "unknown"; rise?: boolean; rise_veto?: string | null; why?: string; veto_text?: string | null } | null;
  power: { filtered_v: number | null; filtered_v_age_s: number | null; throttled: number | null; min_v: number; throttled_history: boolean } | null;
  accepted: (GoCheck & { time_limit_s: number }) | null;
  progress: GoProgress | null;
  events: Record<string, unknown>[];
  result: GoResult | null;
  error: string | null;
  exit_code: number | null;
  stop_requested: string | null;
}
export interface GoStatus {
  running: boolean;
  mission: GoMission | null;
  stopped?: boolean;
  message?: string;
}

/** duckd status.awake（ADR-0031）：醒著時段頭閒置時抬到對話姿勢並東張西望 */
export interface AwakeState {
  enabled: boolean;
  period: "awake" | "rest";
  /** schedule＝照時段；clock_unsynced＝Pi 時鐘沒對時，當成休息 */
  reason: string;
  clock_synced: boolean | null;
  window: [string, string];
  /** talk＝醒著閒置（對話姿勢＋東張西望）；level＝照舊 */
  idle_pose: "talk" | "level";
  glance: { yaw_max_deg: number; pitch_max_deg: number; now_deg: { head_pitch: number; head_yaw: number } };
  /** 有沒有在充電座上充電；目前沒有量測，一律 null */
  docked_charging: boolean | null;
  /** 醒著時段整天抬頭（ADR-0031 第二版，A 線 #313）。veto：頭被放下（或等對話、看路、履帶結束後要放下）的原因 */
  all_day?: AwakeAllDay;
  /** 第一版（#301）的名字，只在充電座上整天抬頭；舊版 duckd 才有 */
  dock_all_day?: AwakeAllDay;
  /** 休息時段擋 Nous 的頭部指令（A 線 #315，ADR-0031 §2.7）；舊版 duckd 沒有 */
  rest_guard?: AwakeRestGuard;
  mock?: boolean;
}

export interface AwakeRestGuard {
  /** 休息時段而且不在本機喚醒的對話裡：Nous 的頭部指令被擋 */
  active: boolean;
  local_conversation: boolean;
  local_conversation_started_at: number | null;
  tail_s: number;
  /** 各種被擋的次數（duckd 啟動後）：auto_engage、look、gesture、track、presence_motion */
  blocked: Record<string, number>;
  last: { at: number; what: string; presence: string | null } | null;
}

export interface AwakeAllDay {
  wants: boolean;
  /** temperature／battery_warn／battery_critical／head_block:*；null＝沒有擋 */
  veto: string | null;
  engaged_s: number | null;
  /** 2026-12-27 起一律 null（沒有定時休息了），頁面不顯示 */
  break_remaining_s: number | null;
  last_rest: { at: number; why: string } | null;
}

export interface MotionState {
  /** false＝鴨子設定讀不到：只有搖桿能改，而且沒有存 */
  saved: boolean;
  items: { key: string; label: string; value: number; default: number; min: number; max: number; writable: boolean; why: string }[];
}
