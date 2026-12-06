"""时间戳服务领域服务：时间戳确认与补签流转。

补签是本模块新增的状态流转：

    草稿 / 待确认 / 已确认 / 已撤回
         │
         ├─ 标记过期 ─────────────► 过期
         │                           │
         │                           └─ 办理补签 ─► 补签待认领
         │                                            │
         │                                            ├─ 同源迟到续证（T2）并入同一轮
         │                                            └─ 签名结果确认采信 ─► 已归档

一条签章（例如 Z17）在**本轮**只能发出一个有效补签认领凭据。凭据是验收员本次
补验的处理权，不代表已经选择用哪一份回来时间戳。补签回执里的签章时间始终
回溯到原结果的签章时间，不随认领发出的时刻变化。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 本轮有效、待核、已用、已失效。
CLAIM_OPEN = "有效"
CLAIM_USED = "已用"
CLAIM_VOID = "已失效"

CLAIM_ACTIONS = {"办理补签", "发起补签", "补签认领", "登记补签", "补签"}
EXPIRE_ACTIONS = {"标记过期", "过期", "到期"}
ARCHIVE_ACTIONS = {"归档", "确认归档", "补签归档", "确认后归档"}

# 动作参数里可能出现的字段别名。
SEAL_KEYS = ("签章编号", "签章号", "seal_id", "seal")
SUPPLEMENT_NO_KEYS = ("补签号", "补签编号", "supplement_no", "supplement_id")


def _first(values: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = values.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


class TimestampService(BaseModuleService):
    MODULE = "timestamp"
    ENTITY = "时间戳"
    OPERATION_TERM = "时间戳确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "时间戳编号", "签章时间", "时间戳令牌", "验证状态", "负责人", "附注",
        "签章编号", "补签号", "补签认领凭据", "补签状态", "认领状态", "原时间戳", "后续去向",
    ]
    REQUIRED_FIELDS = ["时间戳编号", "签章时间", "时间戳令牌"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回", "过期", "补签待认领", "已归档"]
    ACTION_RULES = {
        "时间戳确认": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
        "标记过期": "过期",
        "过期": "过期",
        "到期": "过期",
        "办理补签": "补签待认领",
        "发起补签": "补签待认领",
        "补签认领": "补签待认领",
        "登记补签": "补签待认领",
        "补签": "补签待认领",
        "归档": "已归档",
        "确认归档": "已归档",
        "补签归档": "已归档",
        "确认后归档": "已归档",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]
    TERMINAL_STATUSES = ("已确认", "已撤回", "已归档")
    STATUS_ALIASES = {
        "已过期": "过期",
        "待认领": "补签待认领",
        "补签待领取": "补签待认领",
        "归档": "已归档",
        "已补签归档": "已归档",
    }
    ALIAS_FIELDS = {
        "签章编号": ("签章号", "签章", "seal", "seal_id"),
        "原时间戳": ("原签时间戳", "原始时间戳"),
    }
    # 补签回执是回执快照，可随动作更新，登记时由服务生成。
    DERIVED_FIELDS = ("补签回执", "本轮资格依据", "归属")

    # ------------------------------------------------------------------ 查询
    def pending_review(self) -> list[dict[str, Any]]:
        """待核清单：本轮补签里尚未核销的时间戳。"""
        return [
            row for row in store.rows(self.MODULE)
            if row.get("补签状态") == "待核"
        ]

    def claim_for(self, credential: str) -> dict[str, Any] | None:
        """按补签认领凭据查找本轮受理记录。"""
        if not credential:
            return None
        for row in store.rows(self.MODULE):
            if row.get("补签认领凭据") == credential:
                return row
        return None

    def claims_for_seal(self, seal: str) -> list[dict[str, Any]]:
        return [
            row for row in store.rows(self.MODULE)
            if seal and str(row.get("签章编号") or "") == seal
            and row.get("补签认领凭据")
        ]

    # ------------------------------------------------------------------ 动作
    def run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        # 补签认领会改写同签章的其它材料，整轮写入放在同一事务里。
        with store.edit(self.MODULE, "result"):
            return self._run_action(entry_id, action, values or {}, remark)

    def _run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        values = values or {}
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        if action in CLAIM_ACTIONS:
            seal = _first(values, SEAL_KEYS) or str(entry.get("签章编号") or "")
            if not seal:
                return None, "缺少签章编号，无法核验补签归属"
            supplement_no = _first(values, SUPPLEMENT_NO_KEYS)
            open_claim = self._open_claim(store.rows(self.MODULE), seal)
            if open_claim is not None:
                existing_no = str(open_claim.get("补签号") or "")
                if supplement_no and existing_no and supplement_no != existing_no:
                    return None, (
                        f"同一签章 {seal} 本轮已有有效补签认领凭据"
                        f"（补签号 {existing_no}），不能重复认领"
                    )
                # 同一补签号重复提交：沿用原来那次有效认领，不新增凭据。
                self._attach(entry, open_claim, seal, existing_no or supplement_no)
                return entry, (
                    f"同一补签号已在签章 {seal} 的本轮有效认领中，"
                    f"沿用凭据 {open_claim['补签认领凭据']}"
                )
            if supplement_no:
                recorded = self._recorded_claim(store.rows(self.MODULE), seal, supplement_no)
                if recorded is not None:
                    # 补签号已经受理过（即使本轮已核销），不再重复记一次有效认领。
                    return entry, (
                        f"补签号 {supplement_no} 已记入签章 {seal} 的认领记录"
                        f"（凭据 {recorded['补签认领凭据']}），重复提交不新增凭据"
                    )
            # 校验通过后才发出本轮唯一凭据。
            return self._claim(entry, seal, supplement_no, remark)
        if action in EXPIRE_ACTIONS:
            entry["status"] = "过期"
            entry["pending"] = True
            entry["abnormal"] = False
            if remark:
                entry["附注"] = remark
            return entry, f"{self.ENTITY}已标记过期"
        if action in ARCHIVE_ACTIONS:
            entry["status"] = "已归档"
            entry["pending"] = False
            entry["abnormal"] = False
            entry["补签状态"] = "已核"
            entry["认领状态"] = CLAIM_USED if entry.get("补签认领凭据") else entry.get("认领状态", "")
            return entry, f"{self.ENTITY}已归档"

        return super()._run_action(entry_id, action, values, remark)

    # -------------------------------------------------------------- 补签认领
    def _claim(
        self,
        entry: dict[str, Any],
        seal: str,
        supplement_no: str,
        remark: str | None,
    ) -> tuple[dict[str, Any] | None, str]:
        rows = store.rows(self.MODULE)
        round_no = self._next_round(rows, seal)
        credential = f"SC-{seal}-R{round_no}"
        supplement_no = supplement_no or f"S-{seal}-{round_no}"
        origin = self._origin_material(rows, entry, seal)

        result = self._result_for_seal(seal)
        # 回执的签章时间回溯原结果的签章时间，绝不使用认领发出的时刻。
        signing_time = str(
            (result or {}).get("签名时间")
            or origin.get("签章时间")
            or ""
        )
        receipt = {
            "凭据号": credential,
            "签章编号": seal,
            "原时间戳": origin.get("时间戳编号") or entry.get("原时间戳") or "",
            "原结果编号": (result or {}).get("结果编号") or seal,
            "签章时间": signing_time,
            "补签号": supplement_no,
            "轮次": round_no,
            "受理依据": credential,
            "状态": CLAIM_OPEN,
        }
        self._attach(entry, receipt, seal, supplement_no, credential=credential)
        entry["补签回执"] = dict(receipt)

        # 两项材料只要已经确属同一签章，就都挂到同一个受理依据下，
        # 不因到达先后再生成第二个凭据。
        for row in rows:
            if row is entry or str(row.get("签章编号") or "") != seal:
                continue
            if row.get("认领状态") == CLAIM_USED or row.get("status") == "已归档":
                continue
            if row.get("补签认领凭据") == credential and row.get("认领状态") == CLAIM_OPEN:
                continue
            # 历史遗留的其它凭据一律挂到本轮唯一凭据下；本轮资格依据只有一份。
            if row.get("补签认领凭据") and row.get("认领状态") == CLAIM_OPEN:
                closed = dict(row.get("补签回执") or {})
                closed["状态"] = CLAIM_VOID
                row["补签回执"] = closed
            self._attach(row, receipt, seal, supplement_no, credential=credential)

        if remark:
            entry["附注"] = remark
        return entry, (
            f"补签认领已登记，凭据 {credential}，"
            f"回执签章时间 {signing_time}"
        )

    def _attach(
        self,
        row: dict[str, Any],
        claim: dict[str, Any],
        seal: str,
        supplement_no: str,
        credential: str | None = None,
    ) -> None:
        credential = credential or str(claim.get("补签认领凭据") or claim.get("凭据号") or "")
        receipt = claim.get("补签回执") or claim
        signing_time = (
            receipt.get("签章时间")
            or claim.get("签章时间")
            or row.get("签章时间")
            or ""
        )
        row["status"] = "补签待认领"
        row["pending"] = True
        row["abnormal"] = False
        row["签章编号"] = seal
        row["补签认领凭据"] = credential
        row["补签号"] = row.get("补签号") or supplement_no
        row["认领状态"] = CLAIM_OPEN
        row["补签状态"] = "待核"
        row["原时间戳"] = (
            row.get("原时间戳")
            or receipt.get("原时间戳")
            or claim.get("原时间戳")
            or ""
        )
        row["本轮资格依据"] = credential
        row["补签回执"] = {
            "凭据号": credential,
            "签章编号": seal,
            "原时间戳": receipt.get("原时间戳") or claim.get("原时间戳") or "",
            "原结果编号": receipt.get("原结果编号") or claim.get("原结果编号") or "",
            "签章时间": signing_time,
            "补签号": receipt.get("补签号") or supplement_no,
            "轮次": receipt.get("轮次") or claim.get("轮次"),
            "状态": CLAIM_OPEN,
        }

    @staticmethod
    def _recorded_claim(
        rows: list[dict[str, Any]], seal: str, supplement_no: str
    ) -> dict[str, Any] | None:
        for row in rows:
            if (
                str(row.get("签章编号") or "") == seal
                and str(row.get("补签号") or "") == supplement_no
                and row.get("补签认领凭据")
            ):
                return row
        return None

    @staticmethod
    def _open_claim(rows: list[dict[str, Any]], seal: str) -> dict[str, Any] | None:
        for row in rows:
            if (
                str(row.get("签章编号") or "") == seal
                and row.get("补签认领凭据")
                and row.get("认领状态") == CLAIM_OPEN
            ):
                return row
        return None

    @staticmethod
    def _next_round(rows: list[dict[str, Any]], seal: str) -> int:
        issued = {
            row.get("补签认领凭据")
            for row in rows
            if str(row.get("签章编号") or "") == seal and row.get("补签认领凭据")
        }
        return len(issued) + 1

    @staticmethod
    def _result_for_seal(seal: str) -> dict[str, Any] | None:
        for row in store.rows("result"):
            if str(row.get("签章编号") or "") == seal:
                return row
            if str(row.get("结果编号") or "") == seal:
                return row
        return None

    @staticmethod
    def _origin_material(
        rows: list[dict[str, Any]],
        entry: dict[str, Any],
        seal: str,
    ) -> dict[str, Any]:
        """原时间戳：该签章下最早登记的那份材料；找不到时退回当前材料。"""
        candidates = [
            row for row in rows
            if str(row.get("签章编号") or "") == seal
            and row.get("时间戳编号")
        ]
        if not candidates:
            return entry
        return min(candidates, key=lambda row: int(row.get("id", 0)))

    # ------------------------------------------------------------ 登记附表
    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 登记迟到续证时可能并入本轮认领，需要同时读取结果与时间戳。
        with store.edit(self.MODULE, "result"):
            return self._create_entry(values)

    def after_create(self, entry: dict[str, Any]) -> None:
        """迟到续证：确认前并入本轮认领，确认后另立独立去向。"""
        seal = str(entry.get("签章编号") or "")
        if not seal:
            return
        result = self._result_for_seal(seal)
        if result is not None and result.get("status") == "已确认":
            # 既有确认回执已经落定，迟到续证不得回头改写它；
            # 该份续证保持独立，进入待核清单等待新一轮处理。
            entry["status"] = "补签待认领"
            entry["pending"] = True
            entry["abnormal"] = True
            entry["补签状态"] = "待核"
            entry["认领状态"] = ""
            entry["补签认领凭据"] = ""
            entry["本轮资格依据"] = ""
            entry["后续去向"] = "确认后迟到续证，另行补验"
            entry["归属"] = f"独立于已确认结果 {result.get('结果编号') or seal}"
            return

        open_claim = self._open_claim(store.rows(self.MODULE), seal)
        if open_claim is None:
            return
        # 本轮的受理依据只有那一个凭据：T2 不新开认领。
        self._attach(
            entry,
            open_claim,
            seal,
            str(open_claim.get("补签号") or ""),
        )
