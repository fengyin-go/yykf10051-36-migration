"""车辙读数单位解析与毫米换算（纯领域规则，不依赖数据库 / Web）。

迁移规则版本：``RUT-UNIT-MM-V1``

换算约定（题目明确要求）：
- 显式 ``cm`` / ``厘米`` / ``公分``：1 cm = 10 mm；
- 显式 ``mm`` / ``毫米`` / ``公厘``：1 mm = 1 mm；
- 显式 ``m`` / ``米``：1 m = 1000 mm（兼容扩展）；
- 无单位读数（如仅写 ``15``）：状态为 ``unverified``（未核定），
  ``mm_value`` 为 ``None``，录入原文原样保留，**不得**按任意默认单位参加新决策；
- 无法识别的文本（如历史占位说明）：状态为 ``invalid``，同样不产生毫米值。

所有毫米值用 :class:`decimal.Decimal` 计算并规范化为字符串，
保证 ``1.5 cm`` 与 ``15 mm`` 得到完全相同的 ``"15"``，不出现浮点误差。
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

RULE_CODE = "RUT-UNIT-MM-V1"
RULE_NAME = "车辙读数单位换算规则（深度/宽度统一折算毫米）"
RULE_VERSION = "v1"

#: 字段中文名 -> 新存储列名 / 状态键
FIELD_KEYS: dict[str, str] = {"车辙深度": "depth", "车辙宽度": "width"}
KEY_FIELDS: dict[str, str] = {v: k for k, v in FIELD_KEYS.items()}

#: 单位词表：归一化单位标记 -> (规范单位, 到毫米的因子, 中文标签)
UNIT_TABLE: dict[str, tuple[str, Decimal, str]] = {
    "mm": ("mm", Decimal("1"), "毫米"),
    "毫米": ("mm", Decimal("1"), "毫米"),
    "公厘": ("mm", Decimal("1"), "毫米"),
    "cm": ("cm", Decimal("10"), "厘米"),
    "厘米": ("cm", Decimal("10"), "厘米"),
    "公分": ("cm", Decimal("10"), "厘米"),
    "m": ("m", Decimal("1000"), "米"),
    "米": ("m", Decimal("1000"), "米"),
}

# 数值部分（支持 15、1.5、.5、+1.5、-3）+ 单位部分（字母 / 中文 / 空）
_READING_RE = re.compile(
    r"^\s*(?P<value>[+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(?P<unit>\S.*?)?\s*$"
)
# 单位标记尾部常见标点（录入时顺带带入）
_UNIT_TAIL_PUNCT = "。，,；;、）)】]》>\"'”’"


@dataclass(frozen=True)
class ParsedReading:
    """一条读数原文的解析结果。``raw`` 永远是调用方传入的录入原文。"""

    raw: str
    status: str  # converted | unverified | invalid
    value_text: str | None = None
    unit_token: str | None = None
    unit: str | None = None
    unit_label: str | None = None
    factor_to_mm: str | None = None
    mm_value: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _canonical_decimal_text(value: Decimal) -> str:
    """把 Decimal 规范化为不带科学计数法的字符串：15.00 -> '15'。"""
    return format(value.normalize(), "f")


def parse_reading(raw: Any) -> ParsedReading:
    """解析一条车辙读数（深度或宽度）。

    解析失败 / 无单位都不会抛异常，而是返回带状态的 :class:`ParsedReading`，
    以便迁移批处理逐条留痕。
    """
    if raw is None:
        return ParsedReading(raw="", status="invalid", reason="读数为空")
    original = str(raw)
    # NFKC 归一化只用于识别（全角数字/字母），凭据中保留 original 原文。
    text = unicodedata.normalize("NFKC", original).strip()
    text = re.sub(r"\s+", " ", text)
    if not text:
        return ParsedReading(raw=original, status="invalid", reason="读数为空")

    match = _READING_RE.match(text)
    if not match:
        return ParsedReading(
            raw=original, status="invalid", reason="无法识别的读数格式（需为数值加可选单位）"
        )

    value_text = match.group("value")
    unit_token = (match.group("unit") or "").strip().strip(_UNIT_TAIL_PUNCT).strip()
    try:
        value = Decimal(value_text)
    except Exception:  # pragma: no cover - 正则已保证数值形态
        return ParsedReading(raw=original, status="invalid", reason=f"数值无法解析：{value_text}")

    if not unit_token:
        # 关键业务规则：无单位旧读数保留原文，标记未核定，绝不默认按 mm/cm 换算。
        return ParsedReading(
            raw=original,
            status="unverified",
            value_text=_canonical_decimal_text(value),
            unit_token=None,
            reason="缺少明确单位，保留录入原文，标记为未核定，不参与新决策",
        )

    lookup_key = unit_token.replace(" ", "").lower()
    spec = UNIT_TABLE.get(lookup_key)
    if spec is None:
        return ParsedReading(
            raw=original,
            status="invalid",
            value_text=_canonical_decimal_text(value),
            unit_token=unit_token,
            reason=f"无法识别的单位「{unit_token}」，支持 cm/mm/m 或 厘米/毫米/米",
        )

    canonical_unit, factor, label = spec
    mm = value * factor
    return ParsedReading(
        raw=original,
        status="converted",
        value_text=_canonical_decimal_text(value),
        unit_token=unit_token,
        unit=canonical_unit,
        unit_label=label,
        factor_to_mm=str(factor),
        mm_value=_canonical_decimal_text(mm),
        reason=f"{value_text} {label} = {_canonical_decimal_text(mm)} 毫米",
    )


def credential_integrity_payload(
    *, field: str, raw_text: str, value_text: str | None,
    unit: str | None, factor_to_mm: str | None, mm_value: str | None,
) -> dict[str, Any]:
    return {
        "rule_code": RULE_CODE,
        "field": field,
        "raw_text": raw_text,
        "value": value_text,
        "unit": unit,
        "factor_to_mm": factor_to_mm,
        "mm_value": mm_value,
    }


def _integrity_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def credential_id_for(field: str, raw_text: str) -> str:
    """凭据编号由规则、字段与原文确定性派生：同一原文跨重启 / 重复迁移得到同一凭据。"""
    digest = hashlib.sha256(
        f"{RULE_CODE}|{field}|{raw_text}".encode("utf-8")
    ).hexdigest()[:16].upper()
    return f"CRED-RUT-{digest}"


def build_credential(field: str, parsed: ParsedReading, *, issued_at: str | None = None,
                     actor: str = "rut-unit-migration") -> dict[str, Any]:
    """为一条已明确单位的读数构建「车辙单位换算凭据」。

    凭据自带完整性哈希；``verify_credential`` 可在回滚 / 重进新存储后复验。
    """
    if parsed.status != "converted":
        raise ValueError(f"只有明确单位且换算成功的读数才能签发凭据：{parsed.raw!r}（{parsed.status}）")
    issued_at = issued_at or _now_iso()
    core = credential_integrity_payload(
        field=field,
        raw_text=parsed.raw,
        value_text=parsed.value_text,
        unit=parsed.unit,
        factor_to_mm=parsed.factor_to_mm,
        mm_value=parsed.mm_value,
    )
    credential_id = credential_id_for(field, parsed.raw)
    credential: dict[str, Any] = {
        "credential_id": credential_id,
        "credential_no": credential_id,
        "rule_code": RULE_CODE,
        "rule_name": RULE_NAME,
        "rule_version": RULE_VERSION,
        "issued_at": issued_at,
        "issued_by": actor,
        "field": field,
        "source_text": parsed.raw,
        "source_value": parsed.value_text,
        "source_unit": parsed.unit,
        "source_unit_label": parsed.unit_label,
        "factor_to_mm": parsed.factor_to_mm,
        "mm_value": parsed.mm_value,
        "canonical_unit": "mm",
        "integrity": _integrity_hash(core),
        "valid": True,
    }
    return credential


def verify_credential(credential: dict[str, Any]) -> tuple[bool, str]:
    """复验凭据完整性与换算结果；返回 (是否有效, 原因)。"""
    if not isinstance(credential, dict):
        return False, "凭据为空"
    if credential.get("rule_code") != RULE_CODE:
        return False, f"凭据规则版本不符：{credential.get('rule_code')}"
    core = credential_integrity_payload(
        field=str(credential.get("field") or ""),
        raw_text=str(credential.get("source_text") or ""),
        value_text=credential.get("source_value"),
        unit=credential.get("source_unit"),
        factor_to_mm=credential.get("factor_to_mm"),
        mm_value=credential.get("mm_value"),
    )
    expected = _integrity_hash(core)
    if credential.get("integrity") != expected:
        return False, "凭据完整性哈希不匹配，原文或换算参数可能被篡改"
    # 用原文重新解析一次，确认毫米值仍可复算。
    reparsed = parse_reading(credential.get("source_text"))
    if reparsed.status != "converted" or reparsed.mm_value != credential.get("mm_value"):
        return False, "按录入原文重新换算的毫米值与凭据不一致"
    return True, f"凭据有效：{credential.get('source_text')} = {credential.get('mm_value')} mm"


#: 修补条件阈值（毫米），工程师按凭据毫米值核对；与换算规则同版本留痕。
REPAIR_THRESHOLDS: list[tuple[Decimal, str, str]] = [
    (Decimal("25"), "严重车辙（≥25 mm）", "铣刨车辙层后重铺 AC 面层并复测"),
    (Decimal("15"), "中度车辙（15–24.9 mm）", "铣刨找平 + 罩面 / 微表处，按凭据毫米值确认修补范围"),
    (Decimal("5"), "轻度车辙（5–14.9 mm）", "局部修补或封层处理，纳入下周期观测"),
    (Decimal("0"), "基本完好（<5 mm）", "日常巡查观测，暂不安排专项修补"),
]


def assess_repair_condition(mm_value: str | Decimal | None) -> dict[str, Any]:
    """按换算后的毫米值给出修补条件评估（仅对有有效凭据的读数调用）。"""
    if mm_value is None:
        return {"eligible": False, "level": "未核定", "condition": "读数单位未核定，不能作为修补条件依据",
                "suggested_action": "补测明确单位或由工程师人工核定后再立项"}
    mm = Decimal(str(mm_value))
    for threshold, level, action in REPAIR_THRESHOLDS:
        if mm >= threshold:
            return {
                "eligible": True,
                "mm_value": _canonical_decimal_text(mm),
                "threshold_mm": _canonical_decimal_text(threshold),
                "level": level,
                "condition": f"车辙深度换算值 {_canonical_decimal_text(mm)} mm，达到修补阈值 {_canonical_decimal_text(threshold)} mm",
                "suggested_action": action,
                "rule_code": "RUT-REPAIR-CONDITION-V1",
            }
    return {"eligible": False, "level": "未知", "condition": "无法评估", "suggested_action": ""}


def _now_iso() -> str:
    from datetime import datetime

    return datetime.now().isoformat(timespec="seconds")
