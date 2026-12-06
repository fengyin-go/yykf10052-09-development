"""时间戳补签流转的验收用例。

覆盖：过期 → 补签待认领 → 迟到续证并入 → 结果采信 → 确认后归档，
以及本轮唯一凭据、补签号去重、回执回溯原签章时间、确认后迟到不改写回执。
"""
from __future__ import annotations

import pytest

from app.services import SERVICES
from app.services.result import ResultService
from app.services.timestamp import TimestampService
from app.store import store


@pytest.fixture()
def clean(tmp_path, monkeypatch):
    """每个用例一套独立库，并把单例里的服务换到该库上。"""
    monkeypatch.setenv("WORKBENCH_DB", str(tmp_path / "test.sqlite3"))
    import app.store as store_module

    fresh = store_module.Store()
    monkeypatch.setattr(store_module, "store", fresh)
    import app.services.base as base_module

    monkeypatch.setattr(base_module, "store", fresh)
    import app.services.timestamp as ts_module

    monkeypatch.setattr(ts_module, "store", fresh)
    import app.services.result as res_module

    monkeypatch.setattr(res_module, "store", fresh)
    # 清掉所有记录，只留下用例需要的数据。
    for name in fresh.module_names():
        with fresh.edit(name):
            fresh.rows(name).clear()
    return fresh, TimestampService(), ResultService()


def _register(service, **values):
    entry, missing = service.create_entry(values)
    assert entry is not None, missing
    return entry


def _reload(store_, module, entry):
    return store_.find(module, entry["id"])


def _result(service, result_no="Z17", signing_time="10:00"):
    return _register(
        service,
        结果编号=result_no, 签名值=f"sig-{result_no}", 签名时间=signing_time,
        验签状态="待验", 负责人="验收员", 附注="原签", 签章编号=result_no,
    )


def _timestamp(service, ts_no, signing_time, token, seal="Z17", **extra):
    return _register(
        service,
        时间戳编号=ts_no, 签章时间=signing_time, 时间戳令牌=token,
        验证状态=extra.pop("验证状态", "已登记"), 负责人="验收员",
        签章编号=seal, 原时间戳=ts_no, **extra,
    )


def test_full_supplement_flow(clean):
    store_, ts, rs = clean
    result = _result(rs)
    t1 = _timestamp(ts, "T1", "10:00", "tok-t1")

    entry, message = ts.run_action(t1["id"], "办理补签", {"补签号": "S-Z17-1"})
    assert entry is not None, message
    t1 = _reload(store_, "timestamp", t1)
    assert t1["status"] == "补签待认领"
    assert t1["补签状态"] == "待核"
    assert t1["认领状态"] == "有效"
    credential = t1["补签认领凭据"]
    assert credential
    # 回执回溯原结果的签章时间 10:00。
    assert t1["补签回执"]["签章时间"] == "10:00"
    assert t1["补签回执"]["原时间戳"] == "T1"

    # 结果确认请求未完成，T2 作为同源迟到续证送到。
    t2 = _timestamp(ts, "T2", "10:05", "tok-t2", 验证状态="迟到续证")
    t2 = _reload(store_, "timestamp", t2)
    assert t2["status"] == "补签待认领"
    assert t2["补签认领凭据"] == credential
    assert t2["本轮资格依据"] == credential
    assert ts.claim_for(credential) is not None

    # 两项材料同属 Z17，本轮只有一个凭据。
    assert {row["补签认领凭据"] for row in ts.claims_for_seal("Z17")} == {credential}

    # 结果确认用补签认领凭据验证同源材料，采信 T1。
    confirmed, message = rs.run_action(
        result["id"], "结果确认",
        {"补签认领凭据": credential, "采信时间戳": "T1"},
    )
    assert confirmed is not None, message
    result = _reload(store_, "result", result)
    assert result["status"] == "已确认"
    assert result["采信时间戳"] == "T1"
    assert result["未采信时间戳"] == "T2"
    assert result["未采信去向"]
    assert result["确认回执"]["签章时间"] == "10:00"
    assert result["确认回执"]["凭据号"] == credential

    t1 = _reload(store_, "timestamp", t1)
    t2 = _reload(store_, "timestamp", t2)
    assert t1["status"] == "已归档"
    assert t1["补签状态"] == "已核"
    assert t1["本轮资格依据"] == credential
    # 另一份留在待核清单，有独立去向。
    assert t2["status"] == "补签待认领"
    assert t2["补签状态"] == "待核"
    assert t2["后续去向"]
    pending = ts.pending_review()
    assert [row["时间戳编号"] for row in pending] == ["T2"]

    # 确认后 T3 才到：旧回执不改写，T3 独立处置。
    t3 = _timestamp(ts, "T3", "10:30", "tok-t3", 验证状态="迟到")
    t3 = _reload(store_, "timestamp", t3)
    assert t3["status"] == "补签待认领"
    assert t3["补签认领凭据"] == ""
    assert t3["abnormal"] is True
    assert "独立" in t3["归属"]
    result = _reload(store_, "result", result)
    assert result["采信时间戳"] == "T1"
    assert result["确认回执"]["采信时间戳"] == "T1"


def test_only_one_open_claim_per_seal(clean):
    store_, ts, _ = clean
    t1 = _timestamp(ts, "T1", "10:00", "tok-t1")

    first, _ = ts.run_action(t1["id"], "办理补签", {"补签号": "S-Z17-1"})
    assert first is not None
    credential = _reload(store_, "timestamp", t1)["补签认领凭据"]

    # 同一补签号重复提交只记一次有效认领。
    again, message = ts.run_action(t1["id"], "办理补签", {"补签号": "S-Z17-1"})
    assert again is not None
    assert _reload(store_, "timestamp", t1)["补签认领凭据"] == credential
    assert len(ts.claims_for_seal("Z17")) == 1

    # 不同补签号试图在同一签章上再开一轮，被拒绝。
    rejected, message = ts.run_action(t1["id"], "办理补签", {"补签号": "S-Z17-2"})
    assert rejected is None
    assert "本轮已有有效补签认领凭据" in message


def test_result_can_adopt_t2_instead(clean):
    store_, ts, rs = clean
    result = _result(rs, result_no="Z18")
    t1 = _timestamp(ts, "T1", "10:00", "tok-t1", seal="Z18")
    ts.run_action(t1["id"], "办理补签", {"补签号": "S-Z18-1"})
    t1 = _reload(store_, "timestamp", t1)
    t2 = _timestamp(ts, "T2", "10:20", "tok-t2", seal="Z18")
    credential = t1["补签认领凭据"]

    confirmed, message = rs.run_action(
        result["id"], "结果确认",
        {"补签认领凭据": credential, "采信时间戳": "T2"},
    )
    assert confirmed is not None, message
    result = _reload(store_, "result", result)
    assert result["采信时间戳"] == "T2"
    assert result["未采信时间戳"] == "T1"
    t2 = _reload(store_, "timestamp", t2)
    assert t2["status"] == "已归档"
    assert t2["本轮资格依据"] == credential
    pending = [row["时间戳编号"] for row in ts.pending_review()]
    assert pending == ["T1"]


def test_confirmation_requires_open_credential(clean):
    store_, ts, rs = clean
    result = _result(rs)
    _timestamp(ts, "T1", "10:00", "tok-t1")

    rejected, message = rs.run_action(
        result["id"], "结果确认", {"补签认领凭据": "SC-Z17-R9"})
    assert rejected is None
    assert "不属于签章" in message

    # 同一签章已经有本轮唯一的补签凭据时，结果模块按签章回查并默认采信原时间戳。
    ts.run_action(
        store_.find("timestamp", 1)["id"], "办理补签", {"补签号": "S-Z17-1"})
    auto, message = rs.run_action(result["id"], "结果确认")
    assert auto is not None, message
    result = _reload(store_, "result", result)
    assert result["采信时间戳"] == "T1"
    assert result["确认回执"]["签章时间"] == "10:00"

    # 没有补签材料的另一签章，普通结果确认仍然照旧可用。
    plain_result = _result(rs, result_no="Z20")
    plain, message = rs.run_action(plain_result["id"], "结果确认")
    assert plain is not None, message


def test_expire_then_supplement(clean):
    store_, ts, rs = clean
    result = _result(rs, result_no="Z19")
    t1 = _timestamp(ts, "T1", "10:00", "tok-t1", seal="Z19")
    expired, message = ts.run_action(t1["id"], "标记过期")
    assert expired is not None, message
    assert _reload(store_, "timestamp", t1)["status"] == "过期"

    claimed, message = ts.run_action(t1["id"], "办理补签", {"补签号": "S-Z19-1"})
    assert claimed is not None, message
    assert _reload(store_, "timestamp", t1)["补签回执"]["签章时间"] == "10:00"


def test_repeat_supplement_after_confirm_is_idempotent(clean):
    """同一补签号在确认归档后再次提交，也不会新增有效认领。"""
    store_, ts, rs = clean
    result = _result(rs)
    t1 = _timestamp(ts, "T1", "10:00", "tok-t1")
    ts.run_action(t1["id"], "办理补签", {"补签号": "S-Z17-1"})
    t1 = _reload(store_, "timestamp", t1)
    credential = t1["补签认领凭据"]
    t2 = _timestamp(ts, "T2", "10:05", "tok-t2")
    rs.run_action(
        result["id"], "结果确认",
        {"补签认领凭据": credential, "采信时间戳": "T1"},
    )

    again, message = ts.run_action(t1["id"], "办理补签", {"补签号": "S-Z17-1"})
    assert again is not None
    credentials = {row["补签认领凭据"] for row in ts.claims_for_seal("Z17")}
    assert credentials == {credential}
    # 已归档的 T1 保持归档，结果回执不被改写。
    assert _reload(store_, "timestamp", t1)["status"] == "已归档"
    result = _reload(store_, "result", result)
    assert result["采信时间戳"] == "T1"


def test_t2_before_claim_joins_after_claim(clean):
    """T2 先于认领到达时，认领发出后一并挂到同一凭据，不另开凭据。"""
    store_, ts, rs = clean
    result = _result(rs)
    t1 = _timestamp(ts, "T1", "10:00", "tok-t1")
    t2 = _timestamp(ts, "T2", "10:05", "tok-t2", 验证状态="迟到续证")

    ts.run_action(t1["id"], "办理补签", {"补签号": "S-Z17-1"})
    t1 = _reload(store_, "timestamp", t1)
    t2 = _reload(store_, "timestamp", t2)
    credential = t1["补签认领凭据"]
    assert t1["补签认领凭据"] == credential
    assert t2["补签认领凭据"] == credential
    assert t2["本轮资格依据"] == credential


def test_archive_action_direct(clean):
    store_, ts, rs = clean
    result = _result(rs)
    t1 = _timestamp(ts, "T1", "10:00", "tok-t1")
    ts.run_action(t1["id"], "办理补签", {"补签号": "S-Z17-1"})
    t2 = _timestamp(ts, "T2", "10:05", "tok-t2")
    t1 = _reload(store_, "timestamp", t1)
    credential = t1["补签认领凭据"]
    rs.run_action(
        result["id"], "结果确认",
        {"补签认领凭据": credential, "采信时间戳": "T2"},
    )
    t1 = _reload(store_, "timestamp", t1)
    archived, message = ts.run_action(t1["id"], "确认后归档")
    assert archived is not None, message
    assert _reload(store_, "timestamp", t1)["status"] == "已归档"
