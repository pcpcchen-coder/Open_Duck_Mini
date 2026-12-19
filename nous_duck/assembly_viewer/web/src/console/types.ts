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
  feet: FeetState;
  pi: PiState;
  power: PowerSummary;
  sounds: string[];
  /** 拆腿版：被車鎖住、要保持關扭力的關節（雙足是空的；舊版伺服器沒有這個欄位） */
  torque_locked?: string[];
  /** 拆腿履帶版：機體設定（雙足沒有這個欄位） */
  body?: { key: string; zh: string; removed_ids: number[] };
  /** 拆腿履帶版：驅動舵機 40／41 */
  tracks?: TracksState;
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

export interface TracksState {
  /** "duckd"：經 duckd 開車（--tracks-via-duckd），不用進入調校模式，開車時照常對話；沒有就是控制台借匯流排 */
  via?: "duckd";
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
