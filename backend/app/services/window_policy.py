"""在途窗长策略纯领域内核。

本模块不碰数据库、不碰 HTTP、不读时钟，全部为纯函数，便于重放与对拍。

全局唯一贯彻的生产策略是 FROZEN（冻结秒）：
    以开窗瞬间冻结的窗长秒数为准，事后拨窗长不得偷改已冻结进窗的秒数；
    对读跟窗内冻结秒，关窗失败时冻结秒须回显。

CURRENT_RULE（现规秒）是同一套内核上的第二臂，仅用于同夹具对拍验证：
    以关窗当刻板规现窗长为准，在途窗吃新秒数，跟随须留可核痕。
生产侧没有任何开关可以切到现规秒（板规写保护 window_policy，见 guard_setting_write）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional

PolicyName = Literal["冻结秒", "现规秒"]

FROZEN: PolicyName = "冻结秒"
CURRENT_RULE: PolicyName = "现规秒"
POLICIES: tuple[PolicyName, ...] = (FROZEN, CURRENT_RULE)

# 策略动工前钉死：窗长规矩全局只贯彻冻结秒。板规旁不许再弹问答。
ACTIVE_POLICY: PolicyName = FROZEN

# 板规写保护键：这些键只许读，写入一律拒（不存在“运行时切策略”的口子）。
PROTECTED_KEYS = frozenset({"window_policy"})

SEC_MIN = 1
SEC_MAX = 3600


class PolicyError(Exception):
    """策略域内一切错误的基类。"""


class RuleGuardError(PolicyError):
    """撞板规写保护。"""


class SettlementError(PolicyError):
    """关窗收口非法（重复收口等）。"""


def validate_sec(value) -> int:
    """窗长秒数合法性，板规拨杆与开窗共用一把尺。"""
    try:
        sec = int(value)
    except (TypeError, ValueError) as exc:
        raise PolicyError(f"窗长秒数必须是整数，收到：{value!r}") from exc
    if not SEC_MIN <= sec <= SEC_MAX:
        raise PolicyError(f"窗长秒数须落在[{SEC_MIN},{SEC_MAX}]，收到：{sec}")
    return sec


def guard_setting_write(key: str) -> None:
    """板规写保护：策略键不可写，别只改板规数字标签。"""
    if key in PROTECTED_KEYS:
        raise RuleGuardError(
            f"板规键 {key} 受写保护：窗长策略动工前已钉死为 {ACTIVE_POLICY}，不接受运行时改写"
        )


@dataclass
class Window:
    """在途复位窗的纯领域投影。"""

    id: int
    board_id: int
    opened_at: str
    frozen_sec: int
    status: str = "开窗"
    follow_version: int = 0
    settled_sec: Optional[int] = None
    settled_at: Optional[str] = None
    settle_result: Optional[str] = None
    fail_echo_sec: Optional[int] = None
    traces: list["FollowTrace"] = field(default_factory=list)


@dataclass
class FollowTrace:
    """对读跟随格一行：每次拨档对在途窗是否生效，都要留可核痕。"""

    window_id: int
    version: int
    policy: PolicyName
    applied_sec: int        # 该版本下对读实际看到的生效秒数
    frozen_sec: int         # 开窗冻结秒，永远随行，防止两臂混站
    rule_sec: int           # 刻下板规秒数
    changed: bool           # 本次拨档有没有改写在途窗生效秒
    at: str
    note: str = ""


@dataclass
class Dial:
    """拨窗长流水上的一档。"""

    new_sec: int
    at: str
    note: str = ""


def open_window(window_id: int, board_id: int, opened_at: str, rule_sec: int) -> Window:
    """开窗即冻结：把开窗瞬间的板规秒数冻进窗内。"""
    sec = validate_sec(rule_sec)
    win = Window(id=window_id, board_id=board_id, opened_at=opened_at, frozen_sec=sec)
    win.traces.append(
        FollowTrace(
            window_id=window_id,
            version=0,
            policy=ACTIVE_POLICY,
            applied_sec=sec,
            frozen_sec=sec,
            rule_sec=sec,
            changed=False,
            at=opened_at,
            note="开窗建档，冻结窗长",
        )
    )
    return win


def effective_sec(window: Window, policy: PolicyName) -> int:
    """该策略下在途窗刻下生效的窗长秒数。两臂口径在此分叉。"""
    if policy == FROZEN:
        # 冻结臂：任何时候只认开窗瞬间冻进来的秒数。
        return window.frozen_sec
    if policy == CURRENT_RULE:
        # 现规臂：认最近一次跟随格上的生效秒（无拨档时等于冻结秒）。
        return window.traces[-1].applied_sec if window.traces else window.frozen_sec
    raise PolicyError(f"未知策略：{policy!r}")


def apply_dial(
    window: Window, policy: PolicyName, dial: Dial
) -> Optional[FollowTrace]:
    """一档拨窗长作用于一个在途窗，产出跟随格痕迹。

    冻结臂：留痕但不改变生效秒（changed=False），事后拨杆偷不进窗。
    现规臂：留痕且生效秒吃到新秒数（changed=True），版本号前进。
    已收口的窗不再吃任何拨档。
    """
    if window.status != "开窗":
        return None
    new_sec = validate_sec(dial.new_sec)
    before = effective_sec(window, policy)
    if policy == FROZEN:
        applied = window.frozen_sec
        note = f"拨档->{new_sec}s：冻结臂不跟随，仍按冻结{window.frozen_sec}s"
    elif policy == CURRENT_RULE:
        applied = new_sec
        note = f"拨档->{new_sec}s：现规臂跟随，在途窗改按{new_sec}s收口"
    else:
        raise PolicyError(f"未知策略：{policy!r}")
    window.follow_version += 1
    trace = FollowTrace(
        window_id=window.id,
        version=window.follow_version,
        policy=policy,
        applied_sec=applied,
        frozen_sec=window.frozen_sec,
        rule_sec=new_sec,
        changed=(applied != before),
        at=dial.at,
        note=dial.note or note,
    )
    window.traces.append(trace)
    return trace


def settle(window: Window, policy: PolicyName, at: str) -> int:
    """正常关窗收口，返回关窗账结算秒数。"""
    if window.status != "开窗":
        raise SettlementError(f"窗#{window.id} 已收口，拒绝重复关窗")
    sec = effective_sec(window, policy)
    window.status = "关窗"
    window.settled_sec = sec
    window.settled_at = at
    window.settle_result = "成功"
    return sec


def fail_close(window: Window, policy: PolicyName, at: str) -> int:
    """关窗失败：窗保持在途，冻结秒必须回显，便于读侧核对。

    回显口径同样随臂分叉但冻结秒本身永远随行：
    冻结臂回显 frozen_sec；现规臂回显 frozen_sec 与现规秒两个数，不许混站。
    """
    if window.status != "开窗":
        raise SettlementError(f"窗#{window.id} 已收口，无关窗失败可演")
    window.settle_result = "失败"
    window.fail_echo_sec = window.frozen_sec
    return window.frozen_sec


def replay(
    policy: PolicyName, frozen_sec: int, dials: list[Dial]
) -> list[FollowTrace]:
    """纯重放：给定冻结秒与有序拨档流水，重建跟随格，不依赖数据库。

    读侧“在途该不该吃新窗长”的口径由此可重放、可对拍。
    """
    sec = validate_sec(frozen_sec)
    win = open_window(window_id=-1, board_id=-1, opened_at="", rule_sec=sec)
    win.traces[0] = FollowTrace(
        window_id=-1,
        version=0,
        policy=policy,
        applied_sec=sec,
        frozen_sec=sec,
        rule_sec=sec,
        changed=False,
        at="",
        note="重放：开窗建档",
    )
    for dial in dials:
        apply_dial(win, policy, dial)
    return win.traces
