from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.db import db
from app.services.common import emit, rows_to_list
from app.services import windows as win_service
from app.services.window_policy import ACTIVE_POLICY, PROTECTED_KEYS, PolicyError, RuleGuardError

router = APIRouter(tags=["板规"])


class SettingIn(BaseModel):
    key: str
    value: str
    note: str = ""


@router.get("/板规")
def list_settings():
    with db() as conn:
        return rows_to_list(conn.execute("SELECT * FROM settings ORDER BY key").fetchall())


@router.post("/板规")
def upsert_setting(body: SettingIn):
    """写板规。

    - window_policy 等受保护键一律拒写（策略动工前钉死，板规旁不弹问答）；
    - reset_window_sec 即“拨窗长”，须与在途窗跟随同笔收束，走专门服务。
    """
    with db() as conn:
        try:
            if body.key == "reset_window_sec":
                outcome = win_service.dial_reset_sec(conn, body.value, note=body.note)
                return {
                    "key": body.key,
                    "value": body.value,
                    "policy": outcome["policy"],
                    "dial_id": outcome["dial_id"],
                    "affected": outcome["affected"],
                }
            try:
                from app.services.window_policy import guard_setting_write

                guard_setting_write(body.key)
            except RuleGuardError as exc:
                raise HTTPException(409, str(exc))
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (body.key, body.value),
            )
            emit(conn, "板规", f"{body.key}={body.value}")
            return {"key": body.key, "value": body.value}
        except PolicyError as exc:
            raise HTTPException(400, str(exc))


@router.get("/板规/策略")
def read_policy():
    """只读：钉死的在途窗长策略与写保护键。生产侧无切换口。"""
    with db() as conn:
        reset_sec = win_service.current_reset_sec(conn)
        return {
            "active_policy": ACTIVE_POLICY,
            "protected_keys": sorted(PROTECTED_KEYS),
            "reset_window_sec": reset_sec,
            "口径": "以开窗瞬间冻结的窗长秒数为准，事后拨窗长不得偷改在途窗秒数",
        }


@router.get("/事件")
def list_events(limit: int = 60):
    with db() as conn:
        return rows_to_list(
            conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        )

def _panel_settings_fw23() -> dict:
    return {"tag": "fw23", "panel": "settings"}

