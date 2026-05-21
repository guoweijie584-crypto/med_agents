"use client";

import {
  Activity,
  AlertTriangle,
  Apple,
  CalendarCheck,
  CheckCircle2,
  ClipboardCheck,
  Clock3,
  Database,
  HeartPulse,
  LoaderCircle,
  MessageSquareText,
  Pill,
  Route,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Stethoscope,
  Utensils,
  XCircle
} from "lucide-react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis
} from "recharts";
import {useEffect, useMemo, useState} from "react";
import {
  readNativeConsultationStatus,
  submitNativeConsultation,
  type JsonRecord,
  type JsonValue,
  type NativeConsultationAuditStatus,
  type NativeConsultationSubmitResult
} from "./cccc-actions";

type PatientSummary = {
  patient_uuid: string;
  profile: {
    name?: string;
    age?: number;
    sex?: string;
    diabetes_type?: string;
    medication_adherence?: string;
    diet_habit?: string;
  };
  latest_glucose?: {
    value: number;
    measured_at: string;
    category: string;
  };
  glucose_count: number;
  abnormal_count: number;
  average_glucose?: number;
  risk_level: "stable" | "moderate" | "high" | "critical";
  red_flags: Array<{code: string; title: string; message: string; severity: string}>;
  medications: Array<Record<string, string | number | null>>;
  recent_diets: Array<Record<string, unknown>>;
  recent_labs: Array<Record<string, string | number | null>>;
  recent_followups: Array<Record<string, string | number | null>>;
};

type PatientDetail = {
  summary: PatientSummary;
  glucose_records: Array<{value: number; measured_at: string; category: string}>;
  diet_records: Array<Record<string, unknown>>;
  medications: Array<Record<string, string | number | null>>;
  labs: Array<Record<string, string | number | null>>;
  followups: Array<Record<string, string | number | null>>;
  important_notes: Array<Record<string, string | number | null>>;
};

type AgentOpinion = {
  agent_key: string;
  title: string;
  conclusion: string;
  evidence: string[];
  risks: string[];
  next_steps: string[];
  confidence: number;
  safety_checked: boolean;
};

type ConsultationResponse = {
  result: {
    consultation_id: string;
    status: string;
    agent_opinions: AgentOpinion[];
    attending_summary: {
      conclusion: string;
      management_plan: Record<string, string[]>;
      red_flags: Array<{title: string; message: string; severity: string}>;
      requires_human_review: boolean;
    };
    audit: Record<string, string | number | boolean | null>;
  };
};

type ConsultationStatus = {
  status: "waiting" | "fallback" | "completed" | "failed";
  ledger_tail?: string;
  audit?: Record<string, string | number | boolean | null>;
  result?: ConsultationResponse["result"];
};

type VisibleAgentId = "clinical_orchestrator_agent" | "memory_agent" | "doctor_agent";

type VisibleAgentCard = {
  id: VisibleAgentId;
  title: string;
  status: string;
  inputSummary: string;
  outputSummary?: JsonValue;
};

const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000";

const riskLabel = {
  stable: "平稳",
  moderate: "需关注",
  high: "高风险",
  critical: "紧急"
};

const agentIcons: Record<string, React.ElementType> = {
  attending_doctor: Stethoscope,
  metabolic_specialist: Activity,
  pharmacist: Pill,
  nutritionist: Apple
};

const visibleAgentMeta: Array<{id: VisibleAgentId; title: string; icon: React.ElementType}> = [
  {id: "clinical_orchestrator_agent", title: "临床编排 Agent", icon: Route},
  {id: "memory_agent", title: "记忆 Agent", icon: Database},
  {id: "doctor_agent", title: "医生 Agent", icon: Stethoscope}
];

const quickQuestions = [
  "最近餐后血糖偏高，可能是什么原因？",
  "我今天血糖 3.6，有点手抖，应该怎么办？",
  "复诊前我需要准备哪些血糖和化验记录？"
];

export default function DashboardPage() {
  const [patients, setPatients] = useState<PatientSummary[]>([]);
  const [selected, setSelected] = useState<string>("");
  const [detail, setDetail] = useState<PatientDetail | null>(null);
  const [consultation, setConsultation] = useState<ConsultationResponse | null>(null);
  const [consultationStatus, setConsultationStatus] = useState<ConsultationStatus | null>(null);
  const [nativeQuestion, setNativeQuestion] = useState("");
  const [nativeResult, setNativeResult] = useState<NativeConsultationSubmitResult | null>(null);
  const [nativeAudit, setNativeAudit] = useState<NativeConsultationAuditStatus | null>(null);
  const [nativeSubmitting, setNativeSubmitting] = useState(false);
  const [loading, setLoading] = useState(true);
  const [consulting, setConsulting] = useState(false);
  const [error, setError] = useState<string>("");

  useEffect(() => {
    async function loadPatients() {
      try {
        const res = await fetch(`${API_BASE}/patients`);
        if (!res.ok) throw new Error(`API ${res.status}`);
        const data = (await res.json()) as PatientSummary[];
        setPatients(data);
        setSelected(data[0]?.patient_uuid ?? "");
      } catch {
        setError("后端暂不可用。请先启动 FastAPI 服务，或检查样本数据路径。");
      } finally {
        setLoading(false);
      }
    }
    loadPatients();
  }, []);

  useEffect(() => {
    if (!selected) return;
    async function loadDetail() {
      const res = await fetch(`${API_BASE}/patients/${selected}`);
      const data = (await res.json()) as PatientDetail;
      setDetail(data);
      setConsultation(null);
      setConsultationStatus(null);
    }
    loadDetail().catch(() => setError("患者详情加载失败。"));
  }, [selected]);

  useEffect(() => {
    const consultationId = consultation?.result.consultation_id;
    if (!consultationId || consultationStatus?.status !== "waiting") return;
    const timer = window.setInterval(() => {
      refreshConsultationStatus(consultationId).catch(() => undefined);
    }, 4000);
    return () => window.clearInterval(timer);
  }, [consultation?.result.consultation_id, consultationStatus?.status]);

  useEffect(() => {
    const eventId = nativeResult?.ok ? nativeResult.eventId : undefined;
    if (!eventId) return;
    const sourceEventId = eventId;
    let cancelled = false;

    async function pollAudit() {
      const status = await readNativeConsultationStatus(sourceEventId);
      if (!cancelled) setNativeAudit(status);
    }

    pollAudit().catch(() => undefined);
    if (nativeAudit && isTerminalNativeStatus(nativeAudit.status)) return;

    const timer = window.setInterval(() => {
      pollAudit().catch(() => undefined);
    }, 3000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [nativeResult?.ok, nativeResult?.eventId, nativeAudit?.status]);

  async function runConsultation() {
    if (!selected) return;
    setConsulting(true);
    try {
      const res = await fetch(`${API_BASE}/consultations`, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({patient_uuid: selected})
      });
      const data = (await res.json()) as ConsultationResponse;
      setConsultation(data);
      await refreshConsultationStatus(data.result.consultation_id);
    } finally {
      setConsulting(false);
    }
  }

  async function submitPatientQuestion() {
    if (!selected || !nativeQuestion.trim()) return;
    setNativeSubmitting(true);
    setNativeResult(null);
    setNativeAudit(null);
    try {
      const result = await submitNativeConsultation(selected, nativeQuestion);
      setNativeResult(result);
      if (result.ok && result.eventId) {
        setNativeAudit({
          ok: true,
          sourceEventId: result.eventId,
          status: "submitted",
          detail: "已提交到 CCCC，正在等待 coordinator audit 进度。"
        });
        setNativeQuestion("");
      }
    } finally {
      setNativeSubmitting(false);
    }
  }

  function focusPatientConsultation() {
    document.getElementById("patient-consultation")?.scrollIntoView({behavior: "smooth", block: "start"});
    window.setTimeout(() => document.getElementById("native-question")?.focus(), 350);
  }

  async function refreshConsultationStatus(consultationId: string) {
    const res = await fetch(`${API_BASE}/consultations/${consultationId}`);
    if (!res.ok) return;
    const status = (await res.json()) as ConsultationStatus;
    setConsultationStatus(status);
    if (status.result) {
      setConsultation({result: status.result});
    }
  }

  const chartData = useMemo(
    () =>
      (detail?.glucose_records ?? []).slice(-42).map((record) => ({
        time: new Date(record.measured_at).toLocaleDateString("zh-CN", {month: "2-digit", day: "2-digit"}),
        value: record.value,
        category: record.category
      })),
    [detail]
  );

  const summary = detail?.summary ?? patients[0];
  const nativeTurn = getRecord(nativeAudit?.turn);
  const routeContract = getFirstRecord(nativeTurn?.route_contract, nativeTurn?.routeContract);
  const memoryTrace = buildMemoryTrace(nativeTurn);
  const visibleAgents = buildVisibleAgents(nativeAudit);
  const finalResponse = getFinalResponse(nativeAudit);
  const blockedReason = getBlockedReason(nativeAudit);

  return (
    <main className="shell">
      <section className="topbar">
        <div>
          <p className="eyebrow">Glucose Multi-Agent Care</p>
          <h1>血糖咨询管理工作台</h1>
        </div>
        <select value={selected} onChange={(event) => setSelected(event.target.value)} aria-label="选择患者">
          {patients.map((patient) => (
            <option key={`patient-${patient.patient_uuid}`} value={patient.patient_uuid}>
              {patient.patient_uuid} / {patient.profile.age ?? "-"}岁
            </option>
          ))}
        </select>
      </section>

      {loading && <div className="notice">正在读取患者样本数据...</div>}
      {error && <div className="notice warning">{error}</div>}

      {summary && (
        <>
          <section className="hero">
            <div className="heroText">
              <span className={`risk ${summary.risk_level}`}>{riskLabel[summary.risk_level]}</span>
              <h2>
                {summary.profile.sex ?? "患者"} / {summary.profile.age ?? "-"}岁 /{" "}
                {summary.profile.diabetes_type ?? "糖尿病"}
              </h2>
              <p>
                最近血糖 {summary.latest_glucose?.value ?? "-"} mmol/L，{summary.latest_glucose?.category ?? "暂无分类"}，
                共纳入 {summary.glucose_count} 条有效记录。
              </p>
              <button onClick={focusPatientConsultation}>
                <MessageSquareText size={18} />
                进入患者咨询
              </button>
            </div>
            <div className="metricGrid">
              <Metric icon={HeartPulse} label="平均血糖" value={`${summary.average_glucose ?? "-"} mmol/L`} />
              <Metric icon={AlertTriangle} label="异常记录" value={`${summary.abnormal_count} 条`} />
              <Metric icon={Pill} label="当前用药" value={`${summary.medications.length} 项`} />
              <Metric icon={Utensils} label="饮食记录" value={`${summary.recent_diets.length} 条近期`} />
            </div>
          </section>

          <section className="patientConsultation" id="patient-consultation">
            <div className="consultComposer">
              <div>
                <p className="eyebrow">患者咨询</p>
                <h3>患者在线咨询</h3>
                <p>
                  当前患者的问题会发送到 CCCC group <strong>glucose-care</strong> 的{" "}
                  <strong>consultation_coordinator</strong>，由三层 agent 闭环处理；前端直接读取本地 audit 状态展示进度和最终答复。
                </p>
              </div>
              <div className="quickQuestions">
                {quickQuestions.map((question, index) => (
                  <button
                    key={`quick-question-${index}-${question.slice(0, 18)}`}
                    type="button"
                    onClick={() => setNativeQuestion(question)}
                  >
                    {question}
                  </button>
                ))}
              </div>
              <textarea
                id="native-question"
                value={nativeQuestion}
                onChange={(event) => setNativeQuestion(event.target.value)}
                placeholder="输入患者想咨询的问题，例如：最近晚餐后血糖总是高，饮食上要怎么调整？"
                rows={4}
              />
              <div className="consultActions">
                <button type="button" onClick={submitPatientQuestion} disabled={nativeSubmitting || !nativeQuestion.trim()}>
                  <Send size={18} />
                  {nativeSubmitting ? "提交中..." : "提交给 CCCC 咨询"}
                </button>
                <button type="button" className="ghostButton" onClick={runConsultation} disabled={consulting}>
                  <Sparkles size={18} />
                  {consulting ? "会诊快照生成中..." : "生成看板会诊快照"}
                </button>
              </div>
              {nativeResult && (
                <div className={`nativeResult ${nativeResult.ok ? "ok" : "fail"}`}>
                  <strong>{nativeResult.ok ? "已提交到 CCCC" : "提交失败"}</strong>
                  <p>{nativeResult.eventId ? `事件 ID：${nativeResult.eventId}` : nativeResult.detail}</p>
                  {nativeResult.submittedText && <code>{nativeResult.submittedText}</code>}
                </div>
              )}
            </div>
            <div className="consultFlow">
              {buildProgressSteps(nativeAudit).map((step, index) => (
                <div className={step.state} key={`native-step-${index}-${step.label}`}>
                  <span>{step.icon}</span>
                  <strong>{step.label}</strong>
                  <p>{step.detail}</p>
                </div>
              ))}
            </div>
          </section>

          <section className="nativeAuditPanel">
            <div className="panelHeader">
              <div>
                <p className="eyebrow">CCCC 审计状态</p>
                <h3>三层咨询闭环</h3>
              </div>
              <NativeStatusBadge audit={nativeAudit} />
            </div>

            {blockedReason && (
              <div className="notice warning">
                <strong>流程阻塞</strong>
                <p>{blockedReason}</p>
              </div>
            )}

            {finalResponse && (
              <div className="finalResponse">
                <p className="eyebrow">最终答复</p>
                <h3>最终患者答复</h3>
                <p>{finalResponse}</p>
              </div>
            )}

            <div className="nativeAgentGrid">
              {visibleAgents.map((agent) => {
                const Icon = visibleAgentMeta.find((item) => item.id === agent.id)?.icon ?? ClipboardCheck;
                return (
                  <article className="nativeAgentCard" key={`visible-agent-${agent.id}`}>
                    <div className="agentTitle">
                      <Icon size={20} />
                      <strong>{agent.title}</strong>
                      <span className={`status ${statusClass(agent.status)}`}>{displayAgentStatus(agent.status)}</span>
                    </div>
                    <p>{agent.inputSummary}</p>
                    <JsonPreview label="输出 JSON 摘要" value={agent.outputSummary} />
                  </article>
                );
              })}
            </div>

            <div className="auditDetailsGrid">
              <RouteContractPanel contract={routeContract} />
              <MemoryTracePanel trace={memoryTrace} />
            </div>
            <InternalAgentTracePanel turn={nativeTurn} />
          </section>

          <section className="contentGrid">
            <div className="panel chartPanel">
              <div className="panelHeader">
                <h3>血糖趋势</h3>
                <span>最近 42 条记录</span>
              </div>
              <ResponsiveContainer width="100%" height={300}>
                <LineChart data={chartData}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#dbe7e5" />
                  <XAxis dataKey="time" tick={{fontSize: 12}} />
                  <YAxis tick={{fontSize: 12}} domain={["dataMin - 1", "dataMax + 1"]} />
                  <Tooltip />
                  <Line type="monotone" dataKey="value" stroke="#0f9f8f" strokeWidth={3} dot={{r: 3}} />
                </LineChart>
              </ResponsiveContainer>
            </div>

            <div className="panel">
              <div className="panelHeader">
                <h3>红旗提醒</h3>
                <ShieldCheck size={20} />
              </div>
              <div className="stack">
                {summary.red_flags.length ? (
                  summary.red_flags.map((flag, index) => (
                    <div className="alertItem" key={`red-flag-${flag.code}-${index}`}>
                      <strong>{flag.title}</strong>
                      <p>{flag.message}</p>
                    </div>
                  ))
                ) : (
                  <div className="empty">当前样本没有触发紧急红旗提醒。</div>
                )}
              </div>
            </div>
          </section>

          <section className="contentGrid three">
            <InfoPanel icon={Pill} title="用药" items={formatMedications(detail?.medications ?? [])} />
            <InfoPanel icon={Apple} title="饮食记录" items={formatDiets(detail?.diet_records ?? [])} />
            <InfoPanel icon={CalendarCheck} title="随访" items={formatFollowups(detail?.followups ?? [])} />
          </section>

          <section className="consultation">
            <div className="panelHeader">
              <h3>看板快照 Agent</h3>
              <ConsultationBadge consultation={consultation} status={consultationStatus} />
            </div>
            <div className="agentGrid">
              {(consultation?.result.agent_opinions ?? defaultAgents()).map((opinion) => {
                const Icon = agentIcons[opinion.agent_key] ?? ClipboardCheck;
                return (
                  <article className="agentCard" key={`snapshot-agent-${opinion.agent_key}`}>
                    <div className="agentTitle">
                      <Icon size={20} />
                      <strong>{opinion.title}</strong>
                      {"confidence" in opinion && <span>{Math.round(opinion.confidence * 100)}%</span>}
                    </div>
                    <p>{opinion.conclusion}</p>
                    {opinion.next_steps?.length > 0 && (
                      <ul>
                        {opinion.next_steps.slice(0, 3).map((step, index) => (
                          <li key={`snapshot-step-${opinion.agent_key}-${index}`}>{step}</li>
                        ))}
                      </ul>
                    )}
                  </article>
                );
              })}
            </div>
            {consultationStatus?.ledger_tail && <pre className="ledgerTail">{consultationStatus.ledger_tail}</pre>}
          </section>

            {consultation && (
            <section className="finalPlan">
              <div>
                <p className="eyebrow">主治总结</p>
                <h3>综合管理建议</h3>
                <p>{consultation.result.attending_summary.conclusion}</p>
              </div>
              <div className="planGrid">
                {Object.entries(consultation.result.attending_summary.management_plan).map(([title, items], index) => (
                  <div className="planBlock" key={`plan-block-${index}-${title}`}>
                    <strong>{title}</strong>
                    {items.map((item, itemIndex) => (
                      <p key={`plan-item-${index}-${itemIndex}`}>{item}</p>
                    ))}
                  </div>
                ))}
              </div>
            </section>
          )}
        </>
      )}
    </main>
  );
}

function NativeStatusBadge({audit}: {audit: NativeConsultationAuditStatus | null}) {
  if (!audit) return <span className="status">未提交</span>;
  const Icon = statusIcon(audit.status);
  return (
    <span className={`status ${statusClass(audit.status)}`}>
      <Icon size={16} />
      {displayNativeStatus(audit.status)}
    </span>
  );
}

function ConsultationBadge({consultation, status}: {consultation: ConsultationResponse | null; status: ConsultationStatus | null}) {
  if (!consultation) return <span>等待开始</span>;
  if (status?.status === "fallback") return <span className="status fallback">本地安全回退</span>;
  if (status?.status === "waiting") return <span className="status waiting">已发送到 CCCC，等待 agent</span>;
  return <span className="status">{displayConsultationStatus(consultation.result.status)}</span>;
}

function Metric({icon: Icon, label, value}: {icon: React.ElementType; label: string; value: string}) {
  return (
    <div className="metric">
      <Icon size={20} />
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function InfoPanel({icon: Icon, title, items}: {icon: React.ElementType; title: string; items: string[]}) {
  return (
    <div className="panel infoPanel">
      <div className="panelHeader">
        <h3>{title}</h3>
        <Icon size={20} />
      </div>
      <div className="stack">
        {items.length ? (
          items.slice(0, 5).map((item, index) => <p key={`info-${title}-${index}`}>{item}</p>)
        ) : (
          <div className="empty">暂无结构化记录。</div>
        )}
      </div>
    </div>
  );
}

function RouteContractPanel({contract}: {contract?: JsonRecord}) {
  const keyFields = [
    "route_id",
    "primary_intent",
    "timeline_scope",
    "lifecycle_scope",
    "retrieval_budget",
    "writeback_policy",
    "doctor_handoff_required"
  ];
  return (
    <div className="auditBlock">
      <div className="panelHeader compact">
        <h3>RouteContract 路由合同</h3>
        <Route size={20} />
      </div>
      <dl className="contractList">
        {keyFields.map((field) => (
          <div key={`contract-field-${field}`}>
            <dt>{field}</dt>
            <dd>{formatCompactValue(contract?.[field])}</dd>
          </div>
        ))}
      </dl>
      <JsonPreview label="完整合同摘要" value={contract} />
    </div>
  );
}

function MemoryTracePanel({trace}: {trace: ReturnType<typeof buildMemoryTrace>}) {
  return (
    <div className="auditBlock">
      <div className="panelHeader compact">
        <h3>记忆轨迹</h3>
        <Database size={20} />
      </div>
      <TraceList title="读取的记忆" items={trace.readMemories} />
      <TraceList title="过滤后的记忆" items={trace.filteredMemories} />
      <TraceList title="待写回候选" items={trace.writebackCandidates} />
      <TraceList title="复核 / 待审 / 丢弃决策" items={trace.decisions} />
    </div>
  );
}

function InternalAgentTracePanel({turn}: {turn?: JsonRecord}) {
  const traces = firstArray(turn?.agent_traces, turn?.agentTraces).filter(isRecord);
  const llmCalls = firstArray(turn?.llm_calls, turn?.llmCalls).filter(isRecord);

  return (
    <div className="auditBlock internalTracePanel">
      <div className="panelHeader compact">
        <h3>内部 Agent Trace</h3>
        <Sparkles size={20} />
      </div>
      {traces.length ? (
        <div className="internalTraceGrid">
          {traces.map((traceItem, index) => (
            <div className="internalTraceItem" key={`internal-trace-${asString(traceItem.agent_key) ?? index}`}>
              <div>
                <strong>{asString(traceItem.agent_key) ?? `agent_${index + 1}`}</strong>
                <span className={`status ${statusClass(asString(traceItem.status) ?? "")}`}>
                  {asString(traceItem.status) ?? "unknown"}
                </span>
              </div>
              <p>{asString(traceItem.summary) ?? formatCompactValue(traceItem.findings)}</p>
              <small>
                llm={String(traceItem.llm_used ?? false)} · confidence={formatCompactValue(traceItem.confidence)}
              </small>
            </div>
          ))}
        </div>
      ) : (
        <div className="empty">暂无内部 agent 审计记录。</div>
      )}
      <JsonPreview label="LLM 调用摘要" value={llmCalls.length ? llmCalls : undefined} />
    </div>
  );
}

function TraceList({title, items}: {title: string; items: JsonValue[]}) {
  return (
    <div className="traceList">
      <strong>{title}</strong>
      {items.length ? (
        <ul>
          {items.slice(0, 5).map((item, index) => (
            <li key={`trace-${title}-${index}`}>{formatCompactValue(item)}</li>
          ))}
        </ul>
      ) : (
        <p>尚未记录。</p>
      )}
    </div>
  );
}

function JsonPreview({label, value}: {label: string; value?: JsonValue}) {
  return (
    <div className="jsonPreview">
      <strong>{label}</strong>
      <pre>{value === undefined ? "尚未记录。" : formatJsonPreview(value)}</pre>
    </div>
  );
}

function buildVisibleAgents(audit: NativeConsultationAuditStatus | null): VisibleAgentCard[] {
  const turn = getRecord(audit?.turn);
  const status = audit?.status ?? "idle";
  const patientMessage = asString(turn?.patient_message) ?? "No patient message submitted.";
  const routeContract = getFirstRecord(turn?.route_contract, turn?.routeContract);
  const evidence = getRecord(turn?.evidence);
  const memoryTrace = buildMemoryTrace(turn);
  const safetyReview = getRecord(turn?.safety_review);

  return visibleAgentMeta.map((meta) => {
    if (meta.id === "clinical_orchestrator_agent") {
      return {
        id: meta.id,
        title: meta.title,
        status: agentStatus(status, Boolean(routeContract)),
        inputSummary: `患者问题：${patientMessage}`,
        outputSummary: compactRecord({
          risk: getRecord(turn?.risk),
          intent: getRecord(turn?.intent),
          route_contract: routeContract
        })
      };
    }

    if (meta.id === "memory_agent") {
      return {
        id: meta.id,
        title: meta.title,
        status: agentStatus(status, Boolean(evidence) || memoryTrace.readMemories.length > 0),
        inputSummary: `读取范围：${formatCompactValue(routeContract?.read_memory_scopes)}`,
        outputSummary: compactRecord({
          read_memories: memoryTrace.readMemories,
          filtered_memories: memoryTrace.filteredMemories,
          writeback_candidates: memoryTrace.writebackCandidates,
          decisions: memoryTrace.decisions
        })
      };
    }

    return {
      id: meta.id,
      title: meta.title,
      status: doctorStatus(status, Boolean(getFinalResponse(audit))),
      inputSummary: "综合已批准的 agent 输出，只发送通过安全门的 final_response。",
      outputSummary: compactRecord({
        safety_review: safetyReview,
        final_response: getFinalResponse(audit),
        blocked_reason: getBlockedReason(audit)
      })
    };
  });
}

function buildProgressSteps(audit: NativeConsultationAuditStatus | null) {
  const status = audit?.status ?? "idle";
  return [
    {
      label: "患者问题",
      detail: audit?.sourceEventId ? `来源事件 ${audit.sourceEventId}` : "准备提交到 CCCC。",
      state: audit ? "done" : "pending",
      icon: audit ? <CheckCircle2 size={18} /> : <Clock3 size={18} />
    },
    {
      label: "临床编排",
      detail: progressDetail(status, ["received", "waiting_experts"], "风险、意图、RouteContract 和证据装配。"),
      state: stepState(status, ["received", "waiting_experts", "waiting_attending", "waiting_attending_rewrite", "completed"]),
      icon: stepIcon(status, ["received", "waiting_experts", "waiting_attending", "waiting_attending_rewrite", "completed"])
    },
    {
      label: "记忆轨迹",
      detail: "读取、过滤并提出可写回候选记忆。",
      state: stepState(status, ["waiting_experts", "waiting_attending", "waiting_attending_rewrite", "completed"]),
      icon: stepIcon(status, ["waiting_experts", "waiting_attending", "waiting_attending_rewrite", "completed"])
    },
    {
      label: "医生最终答复",
      detail: audit?.detail ?? "等待 doctor_agent 与安全门审查。",
      state:
        status === "completed" || status === "light_ack"
          ? "done"
          : status === "blocked" || status === "audit_read_error"
            ? "blocked"
            : "pending",
      icon:
        status === "completed" || status === "light_ack" ? (
          <CheckCircle2 size={18} />
        ) : status === "blocked" ? (
          <XCircle size={18} />
        ) : (
          <Clock3 size={18} />
        )
    }
  ];
}

function defaultAgents(): AgentOpinion[] {
  return [
    {
      agent_key: "attending_doctor",
      title: "主治医生",
      conclusion: "上线后由主治医生整合各阶段输出并形成最终答复。",
      evidence: [],
      risks: [],
      next_steps: [],
      confidence: 0,
      safety_checked: false
    },
    {
      agent_key: "metabolic_specialist",
      title: "代谢分析",
      conclusion: "等待分析血糖模式和化验指标。",
      evidence: [],
      risks: [],
      next_steps: [],
      confidence: 0,
      safety_checked: false
    },
    {
      agent_key: "pharmacist",
      title: "用药审查",
      conclusion: "等待执行用药安全检查。",
      evidence: [],
      risks: [],
      next_steps: [],
      confidence: 0,
      safety_checked: false
    },
    {
      agent_key: "nutritionist",
      title: "营养分析",
      conclusion: "等待分析饮食和生活方式因素。",
      evidence: [],
      risks: [],
      next_steps: [],
      confidence: 0,
      safety_checked: false
    }
  ];
}

function buildMemoryTrace(turn?: JsonRecord) {
  const evidence = getRecord(turn?.evidence);
  const trace = getFirstRecord(turn?.memory_trace, turn?.memoryTrace, turn?.memory_agent_trace);
  const readMemories = firstArray(
    trace?.read_memories,
    trace?.readMemories,
    turn?.read_memories,
    evidence?.memories
  );
  const filteredMemories = firstArray(trace?.filtered_memories, trace?.filteredMemories, turn?.filtered_memories);
  const writebackCandidates = firstArray(
    trace?.writeback_candidates,
    trace?.writebackCandidates,
    turn?.writeback_candidates,
    turn?.memory_writeback_candidates
  );
  const decisions = firstArray(
    trace?.decisions,
    trace?.writeback_decisions,
    turn?.memory_decisions,
    turn?.writeback_decisions
  );

  return {readMemories, filteredMemories, writebackCandidates, decisions};
}

function getFinalResponse(audit: NativeConsultationAuditStatus | null): string | undefined {
  if (audit?.status !== "completed" && audit?.status !== "light_ack") return undefined;
  const turn = getRecord(audit.turn);
  return asString(turn?.final_response) || asString(turn?.finalResponse);
}

function getBlockedReason(audit: NativeConsultationAuditStatus | null): string | undefined {
  if (!audit) return undefined;
  const turn = getRecord(audit.turn);
  if (audit.status !== "blocked" && audit.status !== "audit_read_error" && audit.status !== "failed") return undefined;
  return (
    asString(turn?.blocked_reason) ||
    asString(turn?.error) ||
    asString(getRecord(turn?.safety_review)?.reason) ||
    audit.detail
  );
}

function isTerminalNativeStatus(status: string) {
  return ["completed", "blocked", "failed", "light_ack", "audit_read_error", "missing_event_id"].includes(status);
}

function agentStatus(status: string, hasOutput: boolean) {
  if (status === "blocked" || status === "audit_read_error" || status === "failed") return "blocked";
  if (hasOutput || ["waiting_attending", "waiting_attending_rewrite", "completed"].includes(status)) return "completed";
  if (status === "submitted" || status === "received" || status === "waiting_experts") return "running";
  return "pending";
}

function doctorStatus(status: string, hasFinalResponse: boolean) {
  if (hasFinalResponse) return "completed";
  if (status === "blocked" || status === "audit_read_error" || status === "failed") return "blocked";
  if (status === "waiting_attending" || status === "waiting_attending_rewrite") return "running";
  return "pending";
}

function stepState(status: string, doneStatuses: string[]) {
  if (status === "blocked" || status === "audit_read_error" || status === "failed") return "blocked";
  if (status === "light_ack") return "done";
  if (doneStatuses.includes(status)) return "done";
  if (status === "submitted" || status === "received" || status === "not_found") return "running";
  return "pending";
}

function stepIcon(status: string, doneStatuses: string[]) {
  const state = stepState(status, doneStatuses);
  if (state === "done") return <CheckCircle2 size={18} />;
  if (state === "blocked") return <XCircle size={18} />;
  if (state === "running") return <LoaderCircle size={18} />;
  return <Clock3 size={18} />;
}

function progressDetail(status: string, activeStatuses: string[], fallback: string) {
  if (activeStatuses.includes(status)) return fallback;
  if (status === "not_found" || status === "submitted") return "等待后端审计状态。";
  if (status === "completed") return "已完成。";
  if (status === "blocked") return "已阻塞。";
  return fallback;
}

function statusIcon(status: string) {
  if (status === "completed" || status === "light_ack") return CheckCircle2;
  if (status === "blocked" || status === "audit_read_error" || status === "failed") return ShieldAlert;
  if (status === "submitted" || status.startsWith("waiting") || status === "received") return LoaderCircle;
  return Clock3;
}

function statusClass(status: string) {
  if (status === "completed" || status === "light_ack") return "completed";
  if (status === "blocked" || status === "audit_read_error" || status === "failed") return "blocked";
  if (status === "submitted" || status === "received" || status.startsWith("waiting")) return "waiting";
  return "";
}

function displayNativeStatus(status: string) {
  if (status === "completed") return "已完成";
  if (status === "blocked") return "已阻塞";
  if (status === "waiting_experts") return "等待编排";
  if (status === "waiting_attending") return "等待医生";
  if (status === "waiting_attending_rewrite") return "等待重写";
  if (status === "received") return "已接收";
  if (status === "submitted") return "已提交";
  if (status === "light_ack") return "轻量确认";
  if (status === "audit_read_error") return "审计读取失败";
  if (status === "missing_event_id") return "缺少事件 ID";
  if (status === "failed") return "失败";
  return status;
}

function displayConsultationStatus(status: string) {
  if (status === "completed") return "已完成";
  if (status === "failed") return "失败";
  if (status === "waiting") return "等待中";
  if (status === "fallback") return "本地回退";
  return status;
}

function displayAgentStatus(status: string) {
  if (status === "completed") return "已完成";
  if (status === "blocked") return "已阻塞";
  if (status === "running") return "进行中";
  if (status === "pending") return "待开始";
  return status;
}

function formatMedications(items: Array<Record<string, string | number | null>>) {
  return items.map((item) => {
    const name = valueFromKeys(item, ["drug_name", "medicine_name", "medication", "name"]) ?? firstPrimitiveValue(item);
    const dose = valueFromKeys(item, ["dose", "dosage", "amount"]) ?? "";
    const unit = valueFromKeys(item, ["unit"]) ?? "";
    const frequency = valueFromKeys(item, ["frequency", "freq", "schedule"]) ?? "";
    return `${name} / ${dose}${unit} / ${frequency}`;
  });
}

function formatDiets(items: Array<Record<string, unknown>>) {
  return items
    .map((item) => {
      const diet = isRecord(item.diet) ? item.diet : undefined;
      const meal = valueFromKeys(diet, ["meal", "meal_type", "type"]) ?? "Meal";
      const description = valueFromKeys(diet, ["description", "summary", "content", "text"]);
      return description ? `${meal} / ${description}` : summarizeRecord(diet ?? item);
    })
    .filter(Boolean);
}

function formatFollowups(items: Array<Record<string, string | number | null>>) {
  return items.map((item) => {
    const date = valueFromKeys(item, ["date", "created_at", "updated_at"]) ?? "";
    const complaint = valueFromKeys(item, ["chief_complaint", "complaint", "subject"]) ?? "";
    const plan = valueFromKeys(item, ["plan", "solution", "recommendation"]) ?? "";
    if (!date && !complaint && !plan) return summarizeRecord(item);
    return `${date} / ${complaint} ${plan}`.trim();
  });
}

function compactRecord(record: Record<string, JsonValue | undefined>): JsonRecord | undefined {
  const entries = Object.entries(record).filter(([, value]) => value !== undefined);
  return entries.length ? Object.fromEntries(entries) as JsonRecord : undefined;
}

function valueFromKeys(record: Record<string, unknown> | undefined, keys: string[]) {
  if (!record) return undefined;
  for (const key of keys) {
    const value = record[key];
    if (typeof value === "string" || typeof value === "number") return String(value);
  }
  return undefined;
}

function firstPrimitiveValue(record: Record<string, unknown>) {
  for (const value of Object.values(record)) {
    if (typeof value === "string" || typeof value === "number") return String(value);
  }
  return "Unknown";
}

function summarizeRecord(record: Record<string, unknown>) {
  return Object.values(record)
    .filter((value) => typeof value === "string" || typeof value === "number")
    .slice(0, 4)
    .map(String)
    .join(" / ");
}

function formatJsonPreview(value: JsonValue, maxLength = 900) {
  const text = JSON.stringify(value, null, 2) ?? "";
  return text.length > maxLength ? `${text.slice(0, maxLength)}\n...` : text;
}

function formatCompactValue(value: JsonValue | undefined) {
  if (value === undefined) return "尚未记录";
  if (value === null) return "null";
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return String(value);
  const text = JSON.stringify(value);
  if (!text) return "尚未记录";
  return text.length > 180 ? `${text.slice(0, 180)}...` : text;
}

function getRecord(value: JsonValue | undefined | NativeConsultationAuditStatus["turn"]): JsonRecord | undefined {
  return isRecord(value) ? value : undefined;
}

function getFirstRecord(...values: Array<JsonValue | undefined>) {
  return values.find(isRecord);
}

function firstArray(...values: Array<JsonValue | undefined>): JsonValue[] {
  const match = values.find(Array.isArray);
  return Array.isArray(match) ? match : [];
}

function asString(value: JsonValue | unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

function isRecord(value: unknown): value is JsonRecord {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}
