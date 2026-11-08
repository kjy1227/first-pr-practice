"""히어로보드게임카페 익산점 일일 광고 운영.

  python run_daily.py            # 기본: DRY-RUN (조회·판단·리포트만, 광고 변경 없음)
  python run_daily.py --live     # 실제 중지/승인된 신규 등록 실행

흐름: 성과 수집 → 예약 데이터 보정 → 규칙 판단 → 자동 중지 → 신규 소재 승인 대기 등록
      → 승인된 소재 등록 → reports/YYYY-MM-DD.md 리포트 작성
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
from pathlib import Path

from hero_ads.meta import MetaAds
from hero_ads.naver import NaverAds
from hero_ads.rules import AdStat, budget_status, daily_budget_krw, evaluate

ROOT = Path(__file__).parent
DATA = ROOT / "data"
REPORTS = ROOT / "reports"


def load_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if not r.get("date", "").startswith("#")]


def in_range(d: str, since: str, until: str) -> bool:
    return since <= d <= until


def daangn_stats(since: str, until: str) -> list[AdStat]:
    """당근은 공개 광고 API가 없어 data/daangn.csv(광고센터 수치를 옮겨 적은 것)를 읽는다."""
    agg: dict[str, AdStat] = {}
    for r in read_csv(DATA / "daangn.csv"):
        if not in_range(r["date"], since, until):
            continue
        s = agg.setdefault(r["ad_id"], AdStat("daangn", r["ad_id"], r.get("ad_name", ""), "ad",
                                             active=r.get("active", "1") == "1"))
        s.impressions += int(r.get("impressions") or 0)
        s.clicks += int(r.get("clicks") or 0)
        s.spend_krw += float(r.get("spend_krw") or 0)
    return list(agg.values())


def apply_bookings(stats: list[AdStat], since: str, until: str, cfg: dict) -> None:
    """data/bookings.csv: 스마트플레이스 예약 유입경로/쿠폰 등으로 확인한 광고별 예약 수."""
    tracked = set(cfg["conversion"].get("tracked_channels", []))
    booked: dict[tuple, float] = {}
    for r in read_csv(DATA / "bookings.csv"):
        if in_range(r["date"], since, until):
            key = (r["channel"], r["ad_id"])
            booked[key] = booked.get(key, 0) + float(r.get("bookings") or 0)
    for s in stats:
        s.conv_tracked = s.channel in tracked
        if (s.channel, s.ad_id) in booked:
            s.conversions = booked[(s.channel, s.ad_id)]
            s.conv_tracked = True


def propose_new(decisions, creatives, cfg, used: set[str]) -> list[dict]:
    """위너의 앵글을 우선으로, 아직 안 써본 소재를 승인 대기로 제안."""
    winner_names = " ".join(d.stat.name for d in decisions if d.action == "winner")
    fresh = []
    for ch, key in (("naver", "naver_keywords"), ("meta", "meta_ads"), ("daangn", "daangn_ads")):
        unused = [c for c in creatives.get(key, []) if c["id"] not in used]
        fresh += [(i, ch, c) for i, c in enumerate(unused)]
    # 위너와 같은 앵글 우선, 그다음 채널을 번갈아가며
    fresh.sort(key=lambda x: (0 if x[2]["angle"] in winner_names else 1, x[0]))
    fresh = [(ch, c) for _, ch, c in fresh]
    n = cfg["rules"]["max_new_ads_per_day"]
    return [{"id": c["id"], "channel": ch, "angle": c["angle"], "status": "pending"}
            for ch, c in fresh[:n]]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="실제 광고 변경 실행")
    ap.add_argument("--date", help="기준일(YYYY-MM-DD), 기본 어제")
    args = ap.parse_args(argv)

    cfg = load_json(ROOT / "config.json", {})
    creatives = load_json(ROOT / "creatives.json", {})
    dry = not args.live
    until_d = dt.date.fromisoformat(args.date) if args.date else dt.date.today() - dt.timedelta(days=1)
    since_d = until_d - dt.timedelta(days=cfg["rules"]["lookback_days"] - 1)
    month_d = until_d.replace(day=1)
    since, until, month_start = since_d.isoformat(), until_d.isoformat(), month_d.isoformat()

    naver, meta = NaverAds(dry_run=dry), MetaAds(dry_run=dry)
    notes, errors = [], []
    stats: list[AdStat] = []
    month_spend = 0.0

    collectors = [("naver", naver), ("meta", meta)]
    for name, cli in collectors:
        if not cli.configured:
            notes.append(f"{name}: 계정 정보 미설정 → 건너뜀")
            continue
        try:
            stats += cli.collect(since, until)
            month_spend += sum(s.spend_krw for s in cli.collect(month_start, until))
        except Exception as e:  # 한 채널 실패가 전체를 멈추지 않도록
            errors.append(f"{name} 수집 실패: {e}")
    stats += daangn_stats(since, until)
    month_spend += sum(s.spend_krw for s in daangn_stats(month_start, until))
    apply_bookings(stats, since, until, cfg)

    if naver.configured:
        try:
            bm = naver.bizmoney()
            need = daily_budget_krw("naver", cfg) * 7
            if bm < need:
                notes.append(f"⚠️ 네이버 비즈머니 {bm:,}원 — 1주 예산 {need:,}원보다 적음. 충전 필요")
        except Exception as e:
            errors.append(f"비즈머니 조회 실패: {e}")

    decisions = evaluate(stats, cfg)
    bstatus = budget_status(month_spend, cfg)
    actions = []
    clients = {"naver": naver, "meta": meta}

    for d in decisions:
        should_pause = d.action == "pause" or bstatus == "stop_all"
        if not should_pause:
            continue
        if bstatus == "stop_all" and d.action != "pause":
            d.reason = "월 예산 상한 도달"
        if d.stat.channel == "daangn":
            actions.append(f"[수동] 당근 광고 '{d.stat.name}' 중지 필요 — {d.reason}")
        elif cfg["automation"]["auto_pause"]:
            try:
                actions.append(clients[d.stat.channel].pause(d.stat) + f" — {d.reason}")
            except Exception as e:
                errors.append(f"중지 실패 {d.stat.ad_id}: {e}")

    # 승인 처리
    appr_path = DATA / "approvals.json"
    approvals = load_json(appr_path, {"items": []})
    used = {i["id"] for i in approvals["items"]}
    by_id = {c["id"]: c for k in ("naver_keywords", "meta_ads", "daangn_ads")
             for c in creatives.get(k, [])}
    for item in approvals["items"]:
        if item["status"] != "approved":
            continue
        if bstatus != "ok":
            notes.append(f"예산 상태 {bstatus} → 승인된 {item['id']} 등록 보류")
            continue
        c = by_id.get(item["id"])
        try:
            if item["channel"] == "naver" and item.get("adgroup_id"):
                actions.append(naver.add_keywords(item["adgroup_id"], c["keywords"], c["bid_krw"]))
            elif item["channel"] == "meta" and item.get("adset_id") and item.get("image_hash"):
                msg, ad_id = meta.create_paused_ad(
                    item["adset_id"], f"{c['id']} {c['angle']}", c["message"], c["headline"],
                    cfg["store"]["booking_url"], item["image_hash"])
                actions.append(msg)
                if ad_id:  # 사장님이 승인한 소재이므로 생성 후 활성화
                    actions.append(meta.activate(ad_id))
                    item["ad_id"] = ad_id
            elif item["channel"] == "daangn":
                actions.append(f"[수동] 당근 광고 등록: '{c['title']}'")
            else:
                notes.append(f"{item['id']} 승인됨, 하지만 adgroup_id/adset_id/image_hash 미입력")
                continue
            if not dry:
                item["status"] = "launched"
        except Exception as e:
            errors.append(f"등록 실패 {item['id']}: {e}")

    proposals = [] if bstatus != "ok" else propose_new(decisions, creatives, cfg, used)
    if not dry:
        approvals["items"] += proposals
        appr_path.write_text(json.dumps(approvals, ensure_ascii=False, indent=2), encoding="utf-8")

    report = render(cfg, since, until, month_spend, bstatus, stats, decisions,
                    actions, proposals, by_id, notes, errors, dry)
    REPORTS.mkdir(exist_ok=True)
    out = REPORTS / f"{dt.date.today().isoformat()}.md"
    out.write_text(report, encoding="utf-8")
    print(report)
    return 1 if errors else 0


def render(cfg, since, until, month_spend, bstatus, stats, decisions, actions,
           proposals, by_id, notes, errors, dry) -> str:
    cap = cfg["budget"]["monthly_cap_krw"]
    L = [f"# {cfg['store']['name']} 광고 일일 리포트",
         f"기간 {since} ~ {until} (최근 {cfg['rules']['lookback_days']}일)"
         + (" · **DRY-RUN (실제 변경 없음)**" if dry else ""), "",
         f"**이번 달 지출 {month_spend:,.0f}원 / 상한 {cap:,}원 ({month_spend / cap:.0%})** · 예산 상태: {bstatus}", ""]

    L += ["## 채널 요약", "| 채널 | 노출 | 클릭 | CTR | 지출 | 전환(예약) | 전환당 비용 |",
          "|---|---:|---:|---:|---:|---:|---:|"]
    for ch in ("naver", "meta", "daangn"):
        ss = [s for s in stats if s.channel == ch]
        if not ss:
            continue
        imp = sum(s.impressions for s in ss); clk = sum(s.clicks for s in ss)
        sp = sum(s.spend_krw for s in ss); cv = sum(s.conversions for s in ss)
        L.append(f"| {ch} | {imp:,} | {clk:,} | {clk / imp if imp else 0:.2%} | {sp:,.0f}원 | "
                 f"{cv:g} | {f'{sp / cv:,.0f}원' if cv else '-'} |")
    if not stats:
        L.append("| (수집된 데이터 없음) | | | | | | |")

    for title, act in (("🛑 중지 대상", "pause"), ("🏆 잘 되는 광고", "winner")):
        rows = [d for d in decisions if d.action == act]
        L += ["", f"## {title}"] + ([f"- [{d.stat.channel}] {d.stat.name} — {d.reason}" for d in rows]
                                    or ["- 없음"])
    L += ["", "## 실행한 작업"] + ([f"- {a}" for a in actions] or ["- 없음"])

    L += ["", "## ✋ 승인 대기 신규 광고",
          "data/approvals.json 에서 status 를 \"approved\" 로 바꾸고 네이버는 adgroup_id, "
          "메타는 adset_id·image_hash 를 채우면 다음 실행 때 등록됩니다.", ""]
    for p in proposals:
        c = by_id[p["id"]]
        body = c.get("keywords") or c.get("headline") or c.get("title")
        L.append(f"- `{p['id']}` [{p['channel']}] {p['angle']}: {body}")
    if not proposals:
        L.append("- 없음")

    if notes or errors:
        L += ["", "## 참고 / 오류"] + [f"- {n}" for n in notes] + [f"- ❌ {e}" for e in errors]
    L += ["", "## 당근 수동 체크리스트",
          "- 당근 광고센터 어제 수치를 data/daangn.csv 에 추가",
          "- 스마트플레이스 예약 유입경로를 data/bookings.csv 에 추가 (메타/당근 전환 보정)"]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    sys.exit(main())
