"use server";

import {execFile, spawn} from "node:child_process";
import {access, readFile} from "node:fs/promises";
import path from "node:path";
import {promisify} from "node:util";

const execFileAsync = promisify(execFile);
const CCCC_GROUP_ID = process.env.CCCC_GROUP_ID ?? "glucose-care";
const CCCC_TIMEOUT_MS = 30000;

export type JsonPrimitive = string | number | boolean | null;
export type JsonValue = JsonPrimitive | JsonValue[] | {[key: string]: JsonValue};
export type JsonRecord = {[key: string]: JsonValue};

export type NativeConsultationSubmitResult = {
  ok: boolean;
  eventId?: string;
  detail: string;
  submittedText?: string;
};

export type NativeConsultationAuditStatus = {
  ok: boolean;
  sourceEventId: string;
  status: string;
  detail: string;
  caseId?: string;
  patientUuid?: string;
  updatedAt?: string;
  caseRecord?: JsonRecord;
  turn?: JsonRecord;
};

export async function submitNativeConsultation(
  patientUuid: string,
  message: string
): Promise<NativeConsultationSubmitResult> {
  const cleanPatientUuid = patientUuid.trim();
  const cleanMessage = message.trim();
  if (!cleanPatientUuid || !cleanMessage) {
    return {ok: false, detail: "请选择患者并输入咨询问题。"};
  }

  const text = `${cleanPatientUuid}: ${cleanMessage}`;
  try {
    const groupId = await resolveCcccGroupId(CCCC_GROUP_ID);
    await ensureConsultationCoordinatorActor(groupId);
    const {stdout, stderr} = await execFileAsync(
      "cccc",
      [
        "send",
        "--group",
        groupId,
        "--by",
        "patient",
        "--to",
        "consultation_coordinator",
        "--priority",
        "attention",
        "--reply-required",
        text
      ],
      {timeout: CCCC_TIMEOUT_MS}
    );
    const detail = (stdout || stderr || "").trim();
    triggerCoordinatorPoll();
    return {
      ok: true,
      eventId: extractEventId(detail),
      detail: detail || "已提交到 CCCC consultation_coordinator。",
      submittedText: text
    };
  } catch (error) {
    const detail = formatExecError(error);
    return {ok: false, detail};
  }
}

export async function readNativeConsultationStatus(
  sourceEventId: string
): Promise<NativeConsultationAuditStatus> {
  const cleanSourceEventId = sourceEventId.trim();
  if (!cleanSourceEventId) {
    return {
      ok: false,
      sourceEventId: sourceEventId,
      status: "missing_event_id",
      detail: "CCCC 未返回可轮询的 source event id。"
    };
  }

  const auditPath = resolveAuditPath();
  try {
    await access(auditPath);
  } catch {
    return {
      ok: true,
      sourceEventId: cleanSourceEventId,
      status: "not_found",
      detail: `正在等待后端审计文件：${auditPath}`
    };
  }

  try {
    const payload = JSON.parse(await readFile(auditPath, "utf-8")) as unknown;
    const cases = Array.isArray(payload) ? payload.filter(isRecord) : [];
    const caseRecord = cases.find((item) => caseMatchesSourceEvent(item, cleanSourceEventId));
    if (!caseRecord) {
      return {
        ok: true,
        sourceEventId: cleanSourceEventId,
        status: "not_found",
        detail: "提交事件尚未出现在后端审计存储中。"
      };
    }

    const turns = asRecordArray(caseRecord.turns);
    const matchedTurn =
      turns.find((turn) => asString(turn.source_event_id) === cleanSourceEventId) ?? turns.at(-1);
    const status = asString(matchedTurn?.status) || asString(caseRecord.status) || "unknown";
    const error = asString(matchedTurn?.blocked_reason) || asString(matchedTurn?.error) || asString(caseRecord.error);

    return {
      ok: true,
      sourceEventId: cleanSourceEventId,
      status,
      detail: error || statusToDetail(status),
      caseId: asString(caseRecord.case_id),
      patientUuid: asString(caseRecord.patient_uuid),
      updatedAt: asString(matchedTurn?.updated_at) || asString(caseRecord.updated_at),
      caseRecord,
      turn: matchedTurn
    };
  } catch (error) {
    return {
      ok: false,
      sourceEventId: cleanSourceEventId,
      status: "audit_read_error",
      detail: error instanceof Error ? error.message : String(error)
    };
  }
}

async function resolveCcccGroupId(group: string): Promise<string> {
  if (group.startsWith("g_")) return group;

  const {stdout} = await execFileAsync("cccc", ["groups"], {timeout: CCCC_TIMEOUT_MS});
  const payload = JSON.parse(stdout) as {
    result?: {groups?: Array<{group_id?: string; title?: string}>};
  };
  const match = payload.result?.groups?.find((item) => item.title === group);
  if (!match?.group_id) {
    throw new Error(`CCCC group not found by title: ${group}`);
  }
  return match.group_id;
}

async function ensureConsultationCoordinatorActor(groupId: string): Promise<void> {
  const {stdout} = await execFileAsync("cccc", ["actor", "list", "--group", groupId], {timeout: CCCC_TIMEOUT_MS});
  const payload = JSON.parse(stdout) as {
    result?: {actors?: Array<{id?: string}>};
  };
  const exists = payload.result?.actors?.some((actor) => actor.id === "consultation_coordinator");
  if (exists) return;

  await execFileAsync(
    "cccc",
    [
      "actor",
      "add",
      "consultation_coordinator",
      "--title",
      "Consultation Coordinator",
      "--runtime",
      "codex",
      "--group",
      groupId
    ],
    {timeout: CCCC_TIMEOUT_MS}
  );
}

function resolveAuditPath() {
  return path.join(resolveProjectRoot(), "backend", ".audit", "cccc_patient_cases.json");
}

function resolveProjectRoot() {
  const cwd = process.cwd();
  return path.basename(cwd) === "frontend" ? path.resolve(cwd, "..") : cwd;
}

function triggerCoordinatorPoll() {
  const projectRoot = resolveProjectRoot();
  const pythonCode =
    "from app.services.cccc_consultation_coordinator import build_default_coordinator; " +
    "build_default_coordinator('glucose-care').poll_once()";
  try {
    const child = spawn("python", ["-c", pythonCode], {
      cwd: projectRoot,
      detached: true,
      env: {
        ...process.env,
        PYTHONPATH: "backend",
        PATIENT_DATA_PATH: process.env.PATIENT_DATA_PATH ?? "patient_structured_all_desensitize.json"
      },
      stdio: "ignore",
      windowsHide: true
    });
    child.unref();
  } catch {
    // The audit polling UI will continue to show waiting/blocked state if the local coordinator cannot be started.
  }
}

function caseMatchesSourceEvent(caseRecord: JsonRecord, sourceEventId: string) {
  if (asString(caseRecord.source_event_id) === sourceEventId) return true;
  return asRecordArray(caseRecord.turns).some((turn) => asString(turn.source_event_id) === sourceEventId);
}

function extractEventId(text: string): string | undefined {
  try {
    const payload = JSON.parse(text) as {result?: {event?: {id?: string}}};
    if (payload.result?.event?.id) return payload.result.event.id;
  } catch {
    // Fall through to regex extraction for non-JSON CCCC output.
  }
  return text.match(/(?:event_id|event|id)\s*[:=]\s*([A-Za-z0-9_.:-]+)/)?.[1];
}

function formatExecError(error: unknown): string {
  if (!error || typeof error !== "object") return String(error);
  const maybe = error as {message?: string; stdout?: string; stderr?: string};
  const parts = [maybe.stderr, maybe.stdout, maybe.message]
    .map((item) => item?.trim())
    .filter(Boolean);
  return parts.join("\n") || "CCCC 命令失败";
}

function statusToDetail(status: string) {
  if (status === "completed") return "最终答复已就绪。";
  if (status === "blocked") return "咨询已阻塞，请查看下方原因。";
  if (status === "waiting_experts") return "正在等待临床编排与记忆阶段输出。";
  if (status === "waiting_attending") return "正在等待医生 Agent 生成综合答复。";
  if (status === "waiting_attending_rewrite") return "安全审查后正在重写医生答复。";
  if (status === "received") return "后端审计已收到患者问题。";
  return status || "正在等待后端审计状态。";
}

function isRecord(value: unknown): value is JsonRecord {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function asRecordArray(value: JsonValue | undefined): JsonRecord[] {
  return Array.isArray(value) ? value.filter(isRecord) : [];
}

function asString(value: JsonValue | undefined): string | undefined {
  return typeof value === "string" ? value : undefined;
}
