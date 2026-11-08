"""메타(페이스북/인스타그램) Marketing API 클라이언트.

필요 설정:
  META_AD_ACCOUNT_ID   광고 계정 ID (숫자만, act_ 제외)
  META_PAGE_ID         페이스북 페이지 ID
  META_ACCESS_TOKEN    (선택) 시스템 사용자 토큰. 클라우드 세션에서는 네트워크 시크릿으로
                       graph.facebook.com 에 자동 주입되므로 비워둬도 된다.
  META_API_VERSION     기본 v23.0

결제: 광고 계정에 등록된 카드로 메타가 자동 청구한다. 이 코드는 결제를 다루지 않는다.
신규 광고는 항상 status=PAUSED 로 만들고, 승인되면 activate() 로 켠다.
"""
from __future__ import annotations

import json
import os

import requests

from .rules import AdStat


class MetaAds:
    def __init__(self, account_id=None, page_id=None, token=None, dry_run=True):
        self.account_id = account_id or os.environ.get("META_AD_ACCOUNT_ID", "")
        self.page_id = page_id or os.environ.get("META_PAGE_ID", "")
        # 프록시가 실제 토큰으로 바꿔 넣으므로 비어 있으면 형식만 맞는 더미 값을 보낸다.
        self.token = token or os.environ.get("META_ACCESS_TOKEN", "proxy-injected")
        ver = os.environ.get("META_API_VERSION", "v23.0")
        self.base = f"https://graph.facebook.com/{ver}"
        self.dry_run = dry_run

    @property
    def configured(self) -> bool:
        return bool(self.account_id)

    def _req(self, method, path, params=None, data=None):
        r = requests.request(method, f"{self.base}/{path}", params=params, data=data,
                             headers={"Authorization": f"Bearer {self.token}"}, timeout=30)
        r.raise_for_status()
        return r.json()

    def _paged(self, path, params):
        res = self._req("GET", path, params=params)
        items = list(res.get("data", []))
        while res.get("paging", {}).get("next"):
            r = requests.get(res["paging"]["next"],
                             headers={"Authorization": f"Bearer {self.token}"}, timeout=30)
            r.raise_for_status()
            res = r.json()
            items += res.get("data", [])
        return items

    # ---------- 조회 ----------
    def collect(self, since: str, until: str) -> list[AdStat]:
        act = f"act_{self.account_id}"
        ads = {a["id"]: a for a in self._paged(f"{act}/ads", {
            "fields": "id,name,effective_status,adset_id", "limit": 200})}
        rows = self._paged(f"{act}/insights", {
            "level": "ad",
            "fields": "ad_id,ad_name,impressions,clicks,spend,actions",
            "time_range": json.dumps({"since": since, "until": until}),
            "limit": 200,
        })
        out = []
        for r in rows:
            a = ads.get(r["ad_id"], {})
            link_clicks = sum(float(x["value"]) for x in r.get("actions", [])
                              if x["action_type"] == "link_click")
            out.append(AdStat(
                channel="meta", ad_id=r["ad_id"], name=r.get("ad_name", ""), level="ad",
                impressions=int(r.get("impressions", 0)),
                clicks=int(link_clicks or r.get("clicks", 0)),
                spend_krw=float(r.get("spend", 0)),
                active=a.get("effective_status") == "ACTIVE",
                extra={"adset_id": a.get("adset_id")}))
        return out

    # ---------- 변경 ----------
    def pause(self, stat: AdStat) -> str:
        if self.dry_run:
            return f"[DRY-RUN] POST /{stat.ad_id} status=PAUSED"
        self._req("POST", stat.ad_id, data={"status": "PAUSED"})
        return f"중지 완료 ad {stat.ad_id}"

    def activate(self, ad_id: str) -> str:
        if self.dry_run:
            return f"[DRY-RUN] POST /{ad_id} status=ACTIVE"
        self._req("POST", ad_id, data={"status": "ACTIVE"})
        return f"활성화 완료 ad {ad_id}"

    def create_paused_ad(self, adset_id: str, name: str, message: str, headline: str,
                         link: str, image_hash: str) -> tuple[str, str | None]:
        """승인 대기용 광고를 PAUSED 상태로 생성."""
        act = f"act_{self.account_id}"
        spec = {"page_id": self.page_id, "link_data": {
            "link": link, "message": message, "name": headline, "image_hash": image_hash,
            "call_to_action": {"type": "BOOK_NOW", "value": {"link": link}}}}
        if self.dry_run:
            return f"[DRY-RUN] 광고 생성(PAUSED) '{name}' adset={adset_id}", None
        cr = self._req("POST", f"{act}/adcreatives",
                       data={"name": name, "object_story_spec": json.dumps(spec)})
        ad = self._req("POST", f"{act}/ads", data={
            "name": name, "adset_id": adset_id, "status": "PAUSED",
            "creative": json.dumps({"creative_id": cr["id"]})})
        return f"광고 생성(PAUSED) id={ad['id']}", ad["id"]
