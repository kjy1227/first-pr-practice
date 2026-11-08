"""광고 성과 판단 규칙 (외부 API 호출 없음, 순수 로직).

각 채널 클라이언트가 수집한 성과를 AdStat 으로 통일한 뒤
evaluate() 가 '중지 / 유지 / 위너(확장 후보)' 를 판정한다.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class AdStat:
    channel: str          # naver | meta | daangn
    ad_id: str            # 채널 내 광고(또는 키워드) ID
    name: str
    level: str            # keyword | ad | adgroup
    impressions: int = 0
    clicks: int = 0
    spend_krw: float = 0.0
    conversions: float = 0.0
    active: bool = True
    conv_tracked: bool = True   # False 면 전환 기반 규칙 대신 CTR/CPC 규칙만 적용
    extra: dict = field(default_factory=dict)

    @property
    def ctr(self) -> float:
        return self.clicks / self.impressions if self.impressions else 0.0

    @property
    def cpc(self) -> float:
        return self.spend_krw / self.clicks if self.clicks else 0.0

    @property
    def cpa(self) -> float | None:
        return self.spend_krw / self.conversions if self.conversions else None

    @property
    def cvr(self) -> float:
        return self.conversions / self.clicks if self.clicks else 0.0


@dataclass
class Decision:
    stat: AdStat
    action: str   # pause | keep | winner
    reason: str


def evaluate(stats: list[AdStat], cfg: dict) -> list[Decision]:
    rules = cfg["rules"]
    target_cpa = cfg["conversion"]["target_cpa_krw"]
    protected = set(rules.get("protected_ids", []))
    out: list[Decision] = []

    for s in stats:
        if not s.active:
            continue
        if s.ad_id in protected:
            out.append(Decision(s, "keep", "보호 목록(protected_ids)에 있어 판단 제외"))
            continue

        if not s.conv_tracked:
            out.append(_proxy_rules(s, rules))
            continue

        # 1) 지출했는데 전환 0
        zero_conv_limit = target_cpa * rules["pause_if_zero_conv_spend_multiple"]
        if s.conversions == 0 and s.spend_krw >= zero_conv_limit:
            out.append(Decision(
                s, "pause",
                f"전환 0건인데 {s.spend_krw:,.0f}원 지출 (기준 {zero_conv_limit:,.0f}원)"))
            continue

        # 2) CPA 과다
        cpa = s.cpa
        if (cpa is not None
                and s.spend_krw >= rules["min_spend_for_cpa_judgement_krw"]
                and cpa > target_cpa * rules["pause_if_cpa_over_target_multiple"]):
            out.append(Decision(
                s, "pause",
                f"전환당 비용 {cpa:,.0f}원 > 목표의 {rules['pause_if_cpa_over_target_multiple']}배"))
            continue

        # 3) 노출 충분한데 CTR 저조 (소재 자체가 안 먹힘)
        min_ctr = rules["min_ctr"].get(s.channel, 0.0)
        if s.impressions >= rules["min_impressions_for_ctr"] and s.ctr < min_ctr:
            out.append(Decision(
                s, "pause",
                f"CTR {s.ctr:.2%} < 기준 {min_ctr:.2%} (노출 {s.impressions:,})"))
            continue

        # 4) 위너
        if cpa is not None and cpa <= target_cpa * rules["winner_cpa_under_target_multiple"]:
            out.append(Decision(s, "winner", f"전환당 비용 {cpa:,.0f}원으로 목표 대비 우수"))
            continue

        out.append(Decision(s, "keep", "판단 데이터 부족 또는 기준 내"))
    return out


def _proxy_rules(s: AdStat, rules: dict) -> Decision:
    """전환을 직접 못 보는 채널(메타·당근): 예약 링크 클릭 품질로 판단."""
    min_ctr = rules["min_ctr"].get(s.channel, 0.0)
    if s.impressions >= rules["min_impressions_for_ctr"] and s.ctr < min_ctr:
        return Decision(s, "pause", f"CTR {s.ctr:.2%} < 기준 {min_ctr:.2%} (노출 {s.impressions:,})")
    max_cpc = rules.get("max_cpc_krw", {}).get(s.channel)
    if max_cpc and s.clicks >= 10 and s.cpc > max_cpc:
        return Decision(s, "pause", f"클릭당 {s.cpc:,.0f}원 > 상한 {max_cpc:,}원")
    if s.clicks >= 10 and max_cpc and s.cpc <= max_cpc * 0.5 and s.ctr >= min_ctr * 1.5:
        return Decision(s, "winner", f"CTR {s.ctr:.2%}, 클릭당 {s.cpc:,.0f}원으로 우수 (전환 미추적)")
    return Decision(s, "keep", "전환 미추적 채널 · 클릭 지표 기준 내")


def budget_status(month_spend_krw: float, cfg: dict) -> str:
    """ok | freeze_new (95%) | stop_all (100%)"""
    cap = cfg["budget"]["monthly_cap_krw"]
    if month_spend_krw >= cap:
        return "stop_all"
    if month_spend_krw >= cap * 0.95:
        return "freeze_new"
    return "ok"


def daily_budget_krw(channel: str, cfg: dict, days_in_month: int = 30) -> int:
    share = cfg["budget"]["allocation"].get(channel, 0)
    return int(cfg["budget"]["monthly_cap_krw"] * share / days_in_month)
