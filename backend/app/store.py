"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS

# 模块 key（英文）→ 中文名，供概览和提示使用。
MODULE_LABELS = {
    "certificate": "证书管理", "channel": "签名通道", "request": "签名请求",
    "result": "签名结果", "rotate": "轮换策略", "audit": "审计记录",
    "revoke": "证书吊销", "policy": "签名策略", "throttle": "频率限制",
    "timestamp": "时间戳服务", "batch_sign": "批量签名", "chain": "证书链",
    "ocsp": "在线验证", "hsm": "加密机状态", "backup": "密钥备份",
    "tenant": "租户隔离", "alert": "异常告警", "batch": "批量签章",
    "notarize": "链上存证", "limit": "额度管理",
}


def _seed_timestamp_rows() -> list[dict[str, object]]:
    """时间戳样例带上新增的补签字段，避免新字段在旧结构上缺键。"""
    rows = SEED_ROWS["timestamp"]
    return [
        {
            **row,
            "签章编号": row.get("签章编号") or f"SEAL-{row['id']:02d}",
            "补签号": "",
            "补签认领凭据": "",
            "补签状态": "",
            "认领状态": "",
            "原时间戳": row.get("时间戳编号", ""),
            "后续去向": "",
        }
        for row in rows
    ]


def _seed_result_rows() -> list[dict[str, object]]:
    rows = SEED_ROWS["result"]
    return [
        {
            **row,
            "签章编号": row.get("签章编号") or f"SEAL-{row['id']:02d}",
            "补签认领凭据": "",
            "采信时间戳": "",
            "未采信时间戳": "",
            "未采信去向": "",
        }
        for row in rows
    ]


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            seeded = {
                "timestamp": _seed_timestamp_rows(),
                "result": _seed_result_rows(),
            }
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(seeded.get(name, rows), ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, *modules):
        """打开一个写事务。

        事务内第一次访问其他模块的记录时也会被纳入同一个快照，
        提交时逐模块写回。补签流转需要同时改写时间戳和签名结果，
        跨模块写入因此不会丢在事务之外。
        """
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = {name: self.read(db, name) for name in modules}
            token = self.active.set((db, records))
            try:
                yield
                for name, rows in records.items():
                    db.execute(
                        "UPDATE modules SET records=? WHERE name=?",
                        (json.dumps(rows, ensure_ascii=False), name),
                    )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, records = active
            if module not in records:
                records[module] = self.read(db, module)
            return records[module]
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        label=MODULE_LABELS.get(key, key),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                        created=len(rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
