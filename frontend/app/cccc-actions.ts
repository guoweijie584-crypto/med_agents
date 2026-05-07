"use server";

import {execFile} from "node:child_process";
import {promisify} from "node:util";

const execFileAsync = promisify(execFile);
const CCCC_GROUP_ID = process.env.CCCC_GROUP_ID ?? "glucose-care";
const CCCC_TIMEOUT_MS = 30000;

export type NativeConsultationSubmitResult = {
  ok: boolean;
  eventId?: string;
  detail: string;
  submittedText?: string;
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
  return parts.join("\n") || "CCCC command failed";
}
