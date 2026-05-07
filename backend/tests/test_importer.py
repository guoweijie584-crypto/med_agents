from app.services.importer import iter_patient_records, normalize_patient


def test_iter_patient_records_handles_nan_and_nat() -> None:
    source = "backend/tests/fixtures/nonstandard_patients.json"

    records = list(iter_patient_records(source))

    assert len(records) == 1
    assert records[0]["随访记录"]["c_follow_detail"][0]["续费意向"] is None
    assert records[0]["血糖记录"][0]["删除时间"] is None


def test_normalize_patient_keeps_raw_payload_and_filters_deleted_glucose() -> None:
    raw = {
        "患者UUID": "PAT_002",
        "基础信息": {
            "u_patient": [{"姓名": "女士", "年龄": 62, "性别": "女"}],
            "u_patient_base_disease": [{"糖尿病类型": "2型", "是否规律用药": "是"}],
            "u_patient_base_habit": [{"饮食习惯": "均衡"}],
        },
        "血糖记录": [
            {"血糖值": 8.1, "测量时间": "2026-01-01T07:30:00", "血糖类别": "早餐前", "删除时间": None},
            {"血糖值": 20.5, "测量时间": "2026-01-02T07:30:00", "血糖类别": "早餐前", "删除时间": "2026-01-03T00:00:00"},
        ],
        "饮食记录": [{"diet": {"描述": "米饭和青菜"}}],
        "处方信息": [{"records": [{"药品名称": "二甲双胍", "频次": "每日两次"}]}],
        "化验信息": [{"项目名称": "糖化血红蛋白", "原始结果": "7.8", "原始单位": "%"}],
        "随访记录": {"c_follow_detail": [{"主诉": "餐后偏高", "解决方案": "增加餐后活动"}]},
    }

    patient = normalize_patient(raw)

    assert patient.patient_uuid == "PAT_002"
    assert patient.profile.age == 62
    assert len(patient.active_glucose_records) == 1
    assert patient.active_glucose_records[0].value == 8.1
    assert patient.medications[0]["药品名称"] == "二甲双胍"
    assert patient.raw_payload["患者UUID"] == "PAT_002"
