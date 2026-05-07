# 多智能体血糖咨询管理平台 MVP

这是一个基于 CCCC / cccc-sdk 设计的患者端血糖咨询管理平台骨架。当前版本包含 FastAPI 后端、Next.js 患者工作台、流式患者数据导入、安全红旗规则、四专家会诊结构和 CCCC daemon 状态探测。

## 目录

- `backend/`：FastAPI API、数据导入、患者摘要、安全规则、会诊结构。
- `frontend/`：Next.js 患者端 UI。
- `infra/`：PostgreSQL 与 CCCC 启动说明。
- `patient_structured_all_desensitize.json`：本地脱敏样本数据，不纳入 git。

## 快速启动

后端：

```powershell
$env:PYTHONPATH="backend"
$env:PATIENT_DATA_PATH="patient_structured_all_desensitize.json"
python -m uvicorn app.main:app --app-dir backend --reload --port 8000
```

前端：

```powershell
cd frontend
npm.cmd install
npm.cmd run dev
```

打开 `http://localhost:3000`。

## CCCC

后端会调用 `cccc daemon status` 检查 daemon。若 CCCC daemon 不可用，`POST /consultations` 会返回本地结构化会诊结果，并在 `audit.cccc_warning` 中说明原因。真实 actor runtime 配置见 `infra/cccc.md`。

初始化真实 CCCC group 和四个 actor：

```powershell
.\infra\bootstrap_cccc.ps1 -GroupId glucose-care -Runtime codex
```

会诊接口会在 daemon 可用时发送真实 CCCC 消息，并可通过 `GET /consultations/{consultation_id}` 查看本地审计状态和最近 ledger 输出。

## 医疗安全边界

本项目用于演示和辅助管理设计。自动建议必须保留红旗提醒、药剂师安全检查、审计记录和人工复核入口，不能替代线下诊疗或急症处理。
