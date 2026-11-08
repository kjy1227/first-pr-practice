"""네이버 검색광고 API 클라이언트 (파워링크 + 플레이스 광고).

필요 환경변수 (클라우드 환경 설정에서 사장님이 직접 입력, 채팅에 붙여넣지 말 것):
  NAVER_AD_API_KEY      검색광고 > 도구 > API 사용 관리 의 '액세스라이선스'
  NAVER_AD_SECRET_KEY   같은 화면의 '비밀키'
  NAVER_AD_CUSTOMER_ID  광고주 고객 ID (숫자)

비즈머니 충전은 API 로 할 수 없으므로 잔액만 조회해 리포트에 경고를 띄운다.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time

import requests

from .rules import AdStat

BASE = "https://api.searchad.naver.com"


def sign(timestamp: str, method: str, uri: str, secret: str) -> str:
    msg = f"{timestamp}.{method}.{uri}"
    digest = hmac.new(secret.encode(), msg.encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


class NaverAds:
    def __init__(self, api_key=None, secret=None, customer_id=None, dry_run=True):
        self.api_key = api_key or os.environ.get("NAVER_AD_API_KEY", "")
        self.secret = secret or os.environ.get("NAVER_AD_SECRET_KEY", "")
        self.customer_id = customer_id or os.environ.get("NAVER_AD_CUSTOMER_ID", "")
        self.dry_run = dry_run

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.secret and self.customer_id)

    def _req(self, method: str, uri: str, params=None, body=None):
        ts = str(int(time.time() * 1000))
        headers = {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Timestamp": ts,
            "X-API-KEY": self.api_key,
            "X-Customer": str(self.customer_id),
            "X-Signature": sign(ts, method, uri, self.secret),
        }
        r = requests.request(method, BASE + uri, params=params, json=body,
                             headers=headers, timeout=30)
        r.raise_for_status()
        return r.json() if r.content else None

    # ---------- 조회 ----------
    def campaigns(self):
        return self._req("GET", "/ncc/campaigns")

    def adgroups(self, campaign_id):
        return self._req("GET", "/ncc/adgroups", params={"nccCampaignId": campaign_id})

    def keywords(self, adgroup_id):
        return self._req("GET", "/ncc/keywords", params={"nccAdgroupId": adgroup_id})

    def ads(self, adgroup_id):
        return self._req("GET", "/ncc/ads", params={"nccAdgroupId": adgroup_id})

    def bizmoney(self) -> int:
        return int(self._req("GET", "/billing/bizmoney").get("bizmoney", 0))

    def stats(self, ids: list[str], since: str, until: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            res = self._req("GET", "/stats", params={
                "ids": ",".join(chunk),
                "fields": json.dumps(["impCnt", "clkCnt", "salesAmt", "ccnt"]),
                "timeRange": json.dumps({"since": since, "until": until}),
            })
            for row in (res or {}).get("data", []):
                out[row["id"]] = row
        return out

    def collect(self, since: str, until: str) -> list[AdStat]:
        """모든 캠페인의 키워드(파워링크)와 소재(플레이스 등) 성과를 AdStat 으로."""
        units = []  # (level, id, name, active, adgroup_id)
        for c in self.campaigns():
            for g in self.adgroups(c["nccCampaignId"]):
                gid = g["nccAdgroupId"]
                if c.get("campaignTp") == "WEB_SITE":
                    for k in self.keywords(gid):
                        units.append(("keyword", k["nccKeywordId"], k["keyword"],
                                      not k.get("userLock"), gid))
                else:
                    for a in self.ads(gid):
                        units.append(("ad", a["nccAdId"],
                                      f'{c["name"]}/{g["name"]}', not a.get("userLock"), gid))
        rows = self.stats([u[1] for u in units], since, until) if units else {}
        result = []
        for level, uid, name, active, gid in units:
            r = rows.get(uid, {})
            result.append(AdStat(
                channel="naver", ad_id=uid, name=name, level=level,
                impressions=int(r.get("impCnt", 0)), clicks=int(r.get("clkCnt", 0)),
                spend_krw=float(r.get("salesAmt", 0)), conversions=float(r.get("ccnt", 0)),
                active=active, extra={"adgroup_id": gid}))
        return result

    # ---------- 변경 ----------
    def pause(self, stat: AdStat) -> str:
        if stat.level == "keyword":
            uri = f"/ncc/keywords/{stat.ad_id}"
            body = {"nccKeywordId": stat.ad_id,
                    "nccAdgroupId": stat.extra.get("adgroup_id"), "userLock": True}
        else:
            uri = f"/ncc/ads/{stat.ad_id}"
            body = {"nccAdId": stat.ad_id, "userLock": True}
        if self.dry_run:
            return f"[DRY-RUN] PUT {uri} userLock=true"
        self._req("PUT", uri, params={"fields": "userLock"}, body=body)
        return f"중지 완료 {uri}"

    def add_keywords(self, adgroup_id: str, keywords: list[str], bid_krw: int) -> str:
        body = [{"keyword": k, "bidAmt": bid_krw, "useGroupBidAmt": False} for k in keywords]
        if self.dry_run:
            return f"[DRY-RUN] POST /ncc/keywords {keywords} bid={bid_krw}"
        self._req("POST", "/ncc/keywords", params={"nccAdgroupId": adgroup_id}, body=body)
        return f"키워드 등록 완료 {keywords}"
