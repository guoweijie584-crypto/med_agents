"use client";

import {
  Activity,
  AlertTriangle,
  Apple,
  CalendarCheck,
  ClipboardCheck,
  HeartPulse,
  MessageSquareText,
  Pill,
  Send,
  ShieldCheck,
  Sparkles,
  Stethoscope,
  Utensils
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
import { useEffect, useMemo, useState } from "react";
import {submitNativeConsultation, type NativeConsultationSubmitResult} from "./cccc-actions";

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
  red_flags: Array<{ code: string; title: string; message: string; severity: string }>;
  medications: Array<Record<string, string | number | null>>;
  recent_diets: Array<Record<string, unknown>>;
  recent_labs: Array<Record<string, string | number | null>>;
  recent_followups: Array<Record<string, string | number | null>>;
};

type PatientDetail = {
  summary: PatientSummary;
  glucose_records: Array<{ value: number; measured_at: string; category: string }>;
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
      red_flags: Array<{ title: string; message: string; severity: string }>;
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

export default function DashboardPage() {
  const [patients, setPatients] = useState<PatientSummary[]>([]);
  const [selected, setSelected] = useState<string>("");
  const [detail, setDetail] = useState<PatientDetail | null>(null);
  const [consultation, setConsultation] = useState<ConsultationResponse | null>(null);
  const [consultationStatus, setConsultationStatus] = useState<ConsultationStatus | null>(null);
  const [nativeQuestion, setNativeQuestion] = useState("");
  const [nativeResult, setNativeResult] = useState<NativeConsultationSubmitResult | null>(null);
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
    try {
      const result = await submitNativeConsultation(selected, nativeQuestion);
      setNativeResult(result);
      if (result.ok) {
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

  return (
    <main className="shell">
      <section className="topbar">
        <div>
          <p className="eyebrow">Glucose Multi-Agent Care</p>
          <h1>血糖咨询管理工作台</h1>
        </div>
        <select value={selected} onChange={(event) => setSelected(event.target.value)} aria-label="选择患者">
          {patients.map((patient) => (
            <option key={patient.patient_uuid} value={patient.patient_uuid}>
              {patient.patient_uuid} · {patient.profile.age ?? "-"}岁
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
                {summary.profile.sex ?? "患者"} · {summary.profile.age ?? "-"}岁 · {summary.profile.diabetes_type ?? "糖尿病"}
              </h2>
              <p>
                最近血糖 {summary.latest_glucose?.value ?? "-"} mmol/L，
                {summary.latest_glucose?.category ?? "暂无分类"}，共纳入 {summary.glucose_count} 条有效记录。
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
                <p className="eyebrow">Patient Consultation</p>
                <h3>患者在线咨询</h3>
                <p>
                  当前患者的问题会直接发送到 CCCC group <strong>glucose-care</strong> 的
                  <strong> consultation_coordinator</strong>，再由协调器分发给三位专家和主治医生。
                </p>
              </div>
              <div className="quickQuestions">
                {[
                  "最近餐后血糖偏高，可能是什么原因？",
                  "我今天血糖 3.6，有点手抖，应该怎么办？",
                  "复诊前我需要准备哪些血糖和化验记录？"
                ].map((question) => (
                  <button key={question} type="button" onClick={() => setNativeQuestion(question)}>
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
              <div>
                <span>1</span>
                <strong>患者提问</strong>
                <p>前端提交到 CCCC。</p>
              </div>
              <div>
                <span>2</span>
                <strong>协调器分诊</strong>
                <p>执行准入、风险、意图和证据装配。</p>
              </div>
              <div>
                <span>3</span>
                <strong>专家会诊</strong>
                <p>三位专家回复后交给主治医生整合。</p>
              </div>
              <div>
                <span>4</span>
                <strong>安全答复</strong>
                <p>通过 safety gate 后发布最终答复。</p>
              </div>
            </div>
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
                  summary.red_flags.map((flag) => (
                    <div className="alertItem" key={flag.code}>
                      <strong>{flag.title}</strong>
                      <p>{flag.message}</p>
                    </div>
                  ))
                ) : (
                  <div className="empty">当前样本未触发紧急红旗，仍需持续监测。</div>
                )}
              </div>
            </div>
          </section>

          <section className="contentGrid three">
            <InfoPanel icon={Pill} title="用药信息" items={formatMedications(detail?.medications ?? [])} />
            <InfoPanel icon={Apple} title="饮食记录" items={formatDiets(detail?.diet_records ?? [])} />
            <InfoPanel icon={CalendarCheck} title="随访建议" items={formatFollowups(detail?.followups ?? [])} />
          </section>

          <section className="consultation">
            <div className="panelHeader">
              <h3>四 Agent 会诊</h3>
              <ConsultationBadge consultation={consultation} status={consultationStatus} />
            </div>
            <div className="agentGrid">
              {(consultation?.result.agent_opinions ?? defaultAgents()).map((opinion) => {
                const Icon = agentIcons[opinion.agent_key] ?? ClipboardCheck;
                return (
                  <article className="agentCard" key={opinion.agent_key}>
                    <div className="agentTitle">
                      <Icon size={20} />
                      <strong>{opinion.title}</strong>
                      {"confidence" in opinion && <span>{Math.round(opinion.confidence * 100)}%</span>}
                    </div>
                    <p>{opinion.conclusion}</p>
                    {opinion.next_steps?.length > 0 && (
                      <ul>
                        {opinion.next_steps.slice(0, 3).map((step) => (
                          <li key={step}>{step}</li>
                        ))}
                      </ul>
                    )}
                  </article>
                );
              })}
            </div>
            {consultationStatus?.ledger_tail && (
              <pre className="ledgerTail">{consultationStatus.ledger_tail}</pre>
            )}
          </section>

          {consultation && (
            <section className="finalPlan">
              <div>
                <p className="eyebrow">Attending Summary</p>
                <h3>主治医生综合管理建议</h3>
                <p>{consultation.result.attending_summary.conclusion}</p>
              </div>
              <div className="planGrid">
                {Object.entries(consultation.result.attending_summary.management_plan).map(([title, items]) => (
                  <div className="planBlock" key={title}>
                    <strong>{title}</strong>
                    {items.map((item) => (
                      <p key={item}>{item}</p>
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

function ConsultationBadge({consultation, status}: {consultation: ConsultationResponse | null; status: ConsultationStatus | null}) {
  if (!consultation) return <span>等待启动</span>;
  if (status?.status === "fallback") return <span className="status fallback">本地安全兜底</span>;
  if (status?.status === "waiting") return <span className="status waiting">已发送到 CCCC，等待 Actor 回复</span>;
  return <span className="status">{consultation.result.status}</span>;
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
        {items.length ? items.slice(0, 5).map((item) => <p key={item}>{item}</p>) : <div className="empty">暂无结构化记录</div>}
      </div>
    </div>
  );
}

function defaultAgents(): AgentOpinion[] {
  return [
    {agent_key: "attending_doctor", title: "主治医生", conclusion: "启动后将整合三位专家意见。", evidence: [], risks: [], next_steps: [], confidence: 0, safety_checked: false},
    {agent_key: "metabolic_specialist", title: "代谢病医生", conclusion: "等待分析血糖模式和化验指标。", evidence: [], risks: [], next_steps: [], confidence: 0, safety_checked: false},
    {agent_key: "pharmacist", title: "药剂师", conclusion: "等待执行用药安全检查。", evidence: [], risks: [], next_steps: [], confidence: 0, safety_checked: false},
    {agent_key: "nutritionist", title: "营养师", conclusion: "等待分析饮食和生活方式。", evidence: [], risks: [], next_steps: [], confidence: 0, safety_checked: false}
  ];
}

function formatMedications(items: Array<Record<string, string | number | null>>) {
  return items.map((item) => `${item["药品名称"] ?? "未知药品"} · ${item["剂量"] ?? ""}${item["单位"] ?? ""} · ${item["频次"] ?? ""}`);
}

function formatDiets(items: Array<Record<string, unknown>>) {
  return items
    .map((item) => {
      const diet = item.diet as Record<string, string> | undefined;
      return diet?.描述 ? `${diet.餐次 ?? "餐次"} · ${diet.描述}` : "";
    })
    .filter(Boolean);
}

function formatFollowups(items: Array<Record<string, string | number | null>>) {
  return items.map((item) => `${item["日期"] ?? ""} · ${item["主诉"] ?? ""} ${item["解决方案"] ?? ""}`.trim());
}
