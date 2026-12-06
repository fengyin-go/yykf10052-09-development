"""签名结果领域服务：结果确认与补签采信。

时间戳补签发出认领凭据后，签名结果确认必须带上该凭据，才能核验同一次签章
（例如 Z17）下的同源材料。结果模块只记录“实际采信了哪一份”以及另一份的后续
去向；本轮可办资格以同一份补签认领凭据为依据，不按材料到达先后另发凭据。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store

CONFIRM_ACTIONS = {"结果确认", "补签采信", "采信确认"}
CREDENTIAL_KEYS = ("补签认领凭据", "认领凭据", "凭据号", "credential")
ADOPT_KEYS = ("采信时间戳", "采信补签", "采信凭据", "adopted_timestamp", "adopted")
SEAL_KEYS = ("签章编号", "签章号", "seal_id", "seal")


def _field(values: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = values.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


class ResultService(BaseModuleService):
    MODULE = "result"
    ENTITY = "签名结果"
    OPERATION_TERM = "结果确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "结果编号", "签名值", "签名时间", "验签状态", "负责人", "附注",
        "签章编号", "补签认领凭据", "采信时间戳", "未采信时间戳", "未采信去向",
    ]
    REQUIRED_FIELDS = ["结果编号", "签名值", "签名时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "结果确认": "已确认",
        "补签采信": "已确认",
        "采信确认": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ------------------------------------------------------------------ 动作
    def _run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        values = values or {}
        if action in CONFIRM_ACTIONS:
            return self._confirm(entry_id, action, values, remark)
        return super()._run_action(entry_id, action, values, remark)

    def _confirm(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any],
        remark: str | None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        seal = (
            _field(values, SEAL_KEYS)
            or str(entry.get("签章编号") or "")
            or self._seal_from_result(entry)
        )
        credential = _field(values, CREDENTIAL_KEYS) or str(
            entry.get("补签认领凭据") or ""
        )

        if not credential and seal:
            # 结果模块按同一签章回查本轮唯一的有效凭据；有且只有一份时直接采信。
            open_claims = self._open_claims(seal)
            if len(open_claims) > 1:
                return None, f"签章 {seal} 本轮存在多个有效补签凭据，无法确定受理依据"
            if open_claims:
                credential = str(open_claims[0].get("补签认领凭据") or "")

        if not seal and not credential:
            # 与补签无关的普通结果确认，沿用原行为。
            return super()._run_action(entry_id, action, values, remark)

        if not credential:
            # 该签章本轮没有未结的补签材料时，普通结果确认仍然可用；
            # 一旦有在办材料，就必须凭据核验，避免无依据地采信。
            if self._open_claims(seal) or self._pending_materials(seal):
                return None, "结果确认缺少补签认领凭据，无法核验同源材料"
            return super()._run_action(entry_id, action, values, remark)
        if not seal:
            return None, "结果缺签章编号，无法核对补签归属"

        claim = self._claim(credential, seal)
        if claim is None:
            return None, f"补签认领凭据 {credential} 不属于签章 {seal} 的本轮有效认领"
        if claim.get("认领状态") != "有效":
            return None, f"补签认领凭据 {credential} 本轮已失效或已使用，不能再次采信"

        materials = self._materials(credential, seal)
        if not materials:
            return None, f"签章 {seal} 没有可核验的同源材料"

        adopted = self._resolve_adopted(values, materials, claim)
        if adopted is None:
            return None, (
                f"采信材料不在凭据 {credential} 的同源范围内："
                f"{'、'.join(str(row.get('时间戳编号')) for row in materials)}"
            )
        others = [row for row in materials if row is not adopted]

        # 回执签章时间回溯原结果的签章时间（例如登记 Z17 原签的 10:00），
        # 不用认领或确认发生的时刻。
        signing_time = (
            str((claim.get("补签回执") or {}).get("签章时间") or "")
            or str(claim.get("签章时间") or "")
            or str(entry.get("签名时间") or "")
        )

        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["签章编号"] = seal
        entry["补签认领凭据"] = credential
        entry["采信时间戳"] = str(adopted.get("时间戳编号") or "")
        entry["采信补签号"] = str(adopted.get("补签号") or "")
        entry["未采信时间戳"] = "、".join(
            str(row.get("时间戳编号") or "") for row in others
        )
        entry["未采信去向"] = "待核清单，另行处置" if others else ""
        entry["确认回执"] = {
            "凭据号": credential,
            "签章编号": seal,
            "签章时间": signing_time,
            "采信时间戳": str(adopted.get("时间戳编号") or ""),
            "采信补签号": str(adopted.get("补签号") or ""),
            "未采信时间戳": entry["未采信时间戳"],
            "未采信去向": entry["未采信去向"],
        }
        if remark:
            entry["附注"] = remark

        # 采信的补签随确认回执归档；另一份保留在待核清单并记录独立去向。
        self._settle(adopted, entry, archived=True)
        for row in others:
            self._settle(row, entry, archived=False)

        message = (
            f"{self.ENTITY}已{action}，凭据 {credential}，"
            f"采信 {entry['采信时间戳']}，回执签章时间 {signing_time}"
        )
        if others:
            message += f"；{entry['未采信时间戳']} 转入待核清单"
        return entry, message

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _seal_from_result(entry: dict[str, Any]) -> str:
        result_no = str(entry.get("结果编号") or "")
        for row in store.rows("timestamp"):
            if result_no and str(row.get("原时间戳") or "") == result_no:
                return str(row.get("签章编号") or "")
        return result_no

    @staticmethod
    def _open_claims(seal: str) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        for row in store.rows("timestamp"):
            credential = str(row.get("补签认领凭据") or "")
            if (
                str(row.get("签章编号") or "") == seal
                and credential
                and row.get("认领状态") == "有效"
            ):
                seen.setdefault(credential, row)
        return list(seen.values())

    @staticmethod
    def _claim(credential: str, seal: str) -> dict[str, Any] | None:
        for row in store.rows("timestamp"):
            if (
                str(row.get("补签认领凭据") or "") == credential
                and str(row.get("签章编号") or "") == seal
            ):
                return row
        return None

    @staticmethod
    def _materials(credential: str, seal: str) -> list[dict[str, Any]]:
        return [
            row for row in store.rows("timestamp")
            if str(row.get("补签认领凭据") or "") == credential
            and str(row.get("签章编号") or "") == seal
        ]

    @staticmethod
    def _pending_materials(seal: str) -> list[dict[str, Any]]:
        """该签章下仍留在待核清单、尚未结案的时间戳。"""
        return [
            row for row in store.rows("timestamp")
            if str(row.get("签章编号") or "") == seal
            and row.get("补签状态") == "待核"
            and row.get("认领状态") != "已用"
        ]

    @staticmethod
    def _resolve_adopted(
        values: dict[str, Any],
        materials: list[dict[str, Any]],
        claim: dict[str, Any],
    ) -> dict[str, Any] | None:
        chosen = _field(values, ADOPT_KEYS)
        if chosen:
            for row in materials:
                if chosen in {
                    str(row.get("时间戳编号") or ""),
                    str(row.get("补签号") or ""),
                    str(row.get("时间戳令牌") or ""),
                    str(row.get("id") or ""),
                    str(row.get("签章时间") or ""),
                }:
                    return row
            return None
        # 未显式选择时，默认沿用原时间戳（T1）；另一份记录为未采信。
        original = str((claim.get("补签回执") or {}).get("原时间戳") or "")
        for row in materials:
            if str(row.get("时间戳编号") or "") == original:
                return row
        return materials[0]

    @staticmethod
    def _settle(
        row: dict[str, Any],
        result: dict[str, Any],
        *,
        archived: bool,
    ) -> None:
        row["认领状态"] = "已用"
        if archived:
            row["status"] = "已归档"
            row["pending"] = False
            row["补签状态"] = "已核"
            # 获得本轮可办资格的只有实际采信的那一份，依据仍是同一个凭据。
            row["本轮资格依据"] = str(
                (result.get("确认回执") or {}).get("凭据号")
                or row.get("补签认领凭据")
                or ""
            )
            row["后续去向"] = "已采信，随结果确认回执归档"
        else:
            row["status"] = "补签待认领"
            row["pending"] = True
            row["补签状态"] = "待核"
            row["本轮资格依据"] = ""
            row["后续去向"] = (
                f"未随结果 {result.get('结果编号')} 采信，留待后续处置"
            )
        receipt = dict(row.get("补签回执") or {})
        receipt["状态"] = "已用"
        receipt["采信时间戳"] = str(result.get("采信时间戳") or "")
        row["补签回执"] = receipt
