// duck-link v0 的訊息型別（TypeScript 端的對照）。
// 唯一的契約是 ../../protocol/schemas/duck-link.v0.schema.json；這裡的型別只是方便寫程式，
// 收到與送出的訊息一律先過 schema 驗證（shared/validator.ts），不靠這些型別保證格式。

export const PROTOCOL_VERSION = "0.1";

export const DUCK_ACTIONS = [
  "status", "stop", "resume",
  "walk", "look", "track", "gesture",
  "express", "antennas", "sound", "presence",
  "where", "places", "mission_status",
  "settings_get", "settings_change",
  "go_to", "find_person", "return_home", "follow_me", "wait_here", "cancel_mission",
] as const;
export type DuckAction = (typeof DUCK_ACTIONS)[number];

export const PRESENCE_STATES = ["idle", "wake", "listening", "thinking", "speaking", "working", "error", "sleeping"] as const;
export type PresenceState = (typeof PRESENCE_STATES)[number];

export const ACK_REASONS = [
  "unsupported", "invalid", "expired", "out_of_range",
  "estop_latched", "fallen", "not_standing", "paused",
  "controller_active", "link_degraded", "busy_mission", "no_mission",
  "unknown_name", "privacy", "hardware_fault", "low_battery", "overheat", "not_localized", "internal", "not_allowed",
  // ADR-0032（2026-12-21，只新增、不升版號；protocol README「ack 原因」）
  "not_present", "voice_not_listening", "no_path", "forbidden", "too_far_distance", "too_far_uncertain",
  "dock_not_installed", "no_dock", "already_there", "cancelled",
] as const;
export type AckReason = (typeof ACK_REASONS)[number];

export const CAPABILITY_NAMES = ["walk", "head", "antennas", "eyes", "speaker", "microphone", "camera", "tracking_face", "tracking_sound", "navigation", "dock", "imu", "feet", "battery"] as const;
export type CapabilityName = (typeof CAPABILITY_NAMES)[number];
export type CapabilityStatus = "available" | "degraded" | "unsupported" | "mock";
export type Capabilities = Partial<Record<CapabilityName, { status: CapabilityStatus; reason?: string }>>;

interface Base {
  protocol_version: typeof PROTOCOL_VERSION;
  sent_at_ms: number;
}

export interface DuckMove {
  name: string;
  label: string;
  phrases: string[];
}

/** DUCK-6（Nous Duck ADR-0021）：用說的改設定。方向：數字 down／up、開關 off／on。 */
export const VOICE_DIRECTIONS = ["down", "up", "off", "on"] as const;
export type VoiceDirection = (typeof VOICE_DIRECTIONS)[number];

/** hello.voice_settings 的一項：能用語音改的設定、允許的方向與使用者設定的說法。不帶目前的值（要值用 settings_get）。 */
export interface VoiceSetting {
  key: string;
  label: string;
  type: "bool" | "number";
  min?: number;
  max?: number;
  step?: number;
  unit?: string;
  directions: { direction: VoiceDirection; phrases: string[] }[];
}

/** hello.voice_expressions 的一項：有說法、而且鴨子現在叫得出來的表情（用 express 叫，建議 duration_s 5）。 */
export interface VoiceExpression {
  name: string;
  label: string;
  phrases: string[];
}

export interface HelloMessage extends Base {
  type: "hello";
  role: "duck" | "nous";
  software: string;
  duck_id?: string;
  mock?: boolean;
  capabilities?: Capabilities;
  gestures?: string[];
  /** DUCK-4：鴨子設定頁的具名動作（名稱與使用者會說的話；角度與時間留在鴨子）。也列在 gestures，用 gesture 執行。 */
  moves?: DuckMove[];
  expressions?: string[];
  sounds?: string[];
  /** DUCK-6：能用語音改的設定（ADR-0021）。說法表改了鴨子會重送 hello。 */
  voice_settings?: VoiceSetting[];
  /** DUCK-6：表情的說法（例如 眼睛給我愛心 → love）。 */
  voice_expressions?: VoiceExpression[];
  /** 說話時可以依那句話的情緒換的表情（express 帶 until: speech_end，Nous Duck ADR-0023）。沒有這個欄位的鴨子不收 until。 */
  speech_emotions?: string[];
  /**
   * 喚醒後等人開口的秒數（整數 10～60，2026-12-04）。鴨子送：使用者在設定頁設的值（改了約 1 秒內重送 hello）。
   * Nous 送：它現在在用的值（回讀）；收到不同值後從下一次喚醒開始用，並重送自己的 hello。沒帶＝Nous 不支援。
   */
  wake_silence_s?: number;
  /**
   * 每次對話最長多久（整數秒，600～3600、60 的倍數，2026-12-29）。從通話連上算起，計時與結束都是 Nous 做的。
   * 鴨子送：使用者在設定頁設的值（改了約 1 秒內重送 hello）；沒帶＝Nous 照自己的設定。
   * Nous 送：它現在對鴨子終端的通話實際採用的值（回讀）；收到不同值後從下一通開始用，並重送自己的 hello。沒帶＝Nous 不支援。
   */
  max_call_s?: number;
}

export interface HeartbeatMessage extends Base {
  type: "heartbeat";
  seq: number;
  echo_of?: number;
}

export interface CommandMessage extends Base {
  type: "command";
  request_id: string;
  action: DuckAction;
  ttl_ms: number;
  params?: Record<string, unknown>;
}

export interface AckMessage extends Base {
  type: "ack";
  request_id: string;
  status: "accepted" | "rejected";
  reason?: AckReason;
  detail?: string;
  applied?: Record<string, unknown>;
  clamped?: boolean;
  mission_id?: string;
  data?: Record<string, unknown>;
}

export type DuckMode = "booting" | "limp" | "holding" | "standing" | "walking" | "paused" | "fallen" | "estop" | "docked" | "waiting";
export type HeadJoint = "neck_pitch" | "head_pitch" | "head_yaw" | "head_roll";
export const HEAD_JOINTS: readonly HeadJoint[] = ["neck_pitch", "head_pitch", "head_yaw", "head_roll"];

export interface StateMessage extends Base {
  type: "state";
  mock?: boolean;
  mode: DuckMode;
  control_source: "none" | "duck_link" | "controller" | "console" | "mission" | "local";
  capabilities: Capabilities;
  faults: string[];
  presence?: PresenceState;
  expression?: string;
  tracking?: "none" | "face" | "sound";
  head?: Partial<Record<HeadJoint, number>> & { age_ms?: number };
  velocity_cmd?: { vx?: number; vy?: number; yaw_rate?: number; remaining_s?: number };
  battery?: { voltage_v?: number; source?: "servo_bus" | "sensor" | "none"; charging?: boolean | null };
  temperature_c?: { servo_max?: number; cpu?: number };
  tilt_deg?: number | null;
  mission?: { mission_id?: string; kind?: "go_to" | "find_person" | "return_home" | "follow_me"; phase?: string; progress?: number } | null;
  location?: { place?: string | null; localized?: boolean; uncertainty_m?: number | null; on_dock?: boolean | null } | null;
  link?: { lease_ok?: boolean; rtt_ms?: number | null };
  loop?: { hz?: number; overruns?: number };
}

export const DUCK_EVENTS = [
  "fell", "picked_up", "estop", "estop_cleared", "battery_low", "overheat", "motor_error",
  "link_lost", "link_restored", "controller_takeover",
  "gesture_done", "walk_done", "tracking_lost", "tracking_acquired",
  "mission_progress", "mission_done", "mission_failed",
  "wake_word", "docked", "undocked", "charging_started", "charging_stopped",
  "privacy_switch", "capability_changed",
] as const;
export type DuckEventName = (typeof DUCK_EVENTS)[number];

export interface EventMessage extends Base {
  type: "event";
  event: DuckEventName;
  event_id: string;
  request_id?: string;
  mission_id?: string;
  reason?: string;
  data?: Record<string, unknown>;
}

export type DuckLinkMessage = HelloMessage | HeartbeatMessage | CommandMessage | AckMessage | StateMessage | EventMessage;
