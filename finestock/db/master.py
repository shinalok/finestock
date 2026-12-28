"""DB 종목·지수 목록과 종목마스터. Db 클래스가 상속해 쓴다."""
import json

import finestock
from finestock.comm.support import unsupported
from finestock.comm import stock_master as master


class DbMaster:
    # ------------------------------------------------------------------
    # 종목/지수 목록 (미연동)
    # ------------------------------------------------------------------
    @unsupported
    def get_stock_list(self, mrkt_tp="0"):
        raise NotImplementedError("Db.get_stock_list is not supported; use get_stock_master()")

    _MASTER_INTERVAL = 0.55  # USTOCKCOND·USTOCKCONDLIST 2 TPS(JCODES는 3 TPS)
    _INDUSTRY_SCHEME = "DB_INDUSTRY"

    def _master_block(self, path, in_body, what, started):
        """조회 TR의 Out 목록을 cont_yn/cont_key로 끝까지 받는다."""
        def fetch(key):
            response = self._request(
                "POST", f"{self.DOMAIN}/{path}",
                headers=dict(self.headers, cont_yn="Y" if key else "N", cont_key=key or ""),
                data=json.dumps({"In": in_body}), log_tag="Db.get_stock_master")
            res = self._json(response)
            if response.status_code != 200 or not isinstance(res, dict) or res.get("rsp_cd") != self.RSP_OK:
                raise self._query_failure(res, f"get_stock_master {what}")
            more = str(response.headers.get("cont_yn") or "").strip().upper() == "Y"
            return res.get("Out"), str(response.headers.get("cont_key") or "").strip() if more else None
        return self._master_pages(fetch, f"get_stock_master {what}", self._MASTER_INTERVAL, started=started)

    def get_stock_master(self, *, include_industry=True):
        """주식종목 조회(JCODES)의 KRX 주식·ETF(J)와 ETN(EN) 목록. 업종은 USTOCKCOND 사전과 구성종목을 잇는다.

        응답의 시장구분명으로 ETF·ETN만 확인되고 보통주·우선주·스팩·리츠는 None이다. ETN은 상장시장이 응답에 없어
        market이 None이다. 업종은 업종마다 호출하므로 필요 없으면 include_industry=False를 쓴다.
        """
        observed_at = master.now_kst()
        # 명세의 시장구분코드 설명(1 코스닥, 4 코스피)은 실응답과 반대라, 이름과 코드가 함께 맞을 때만 시장을 정한다.
        # E(ETF) 요청은 전부 J와 겹치고 ETF가 아닌 X클래스도 섞여 있어 쓰지 않는다.
        labels = {
            ("거래소", "1"): (master.KOSPI, None), ("코스닥", "4"): (master.KOSDAQ, None),
            ("ETF", "1"): (master.KOSPI, finestock.SecurityType.ETF), ("ETN", "A"): (None, finestock.SecurityType.ETN),
        }
        records, unknown = [], []
        for division in ("J", "EN"):
            rows = master.lower_rows(
                self._master_block(self.STOCK_LIST, {"InputCondMrktDivCode": division}, f"JCODES({division})",
                                   bool(records)),
                ("iscd", "korisnm"), ("stndiscd", "mrktclsname", "mrktclscode"), self.api_type, "JCODES")
            if not rows:
                raise finestock.FinestockAPIError(f"{self.api_type} JCODES({division}) returned no stocks")
            for row in rows:
                code, label = master.text(row, "iscd"), (master.text(row, "mrktclsname"), master.text(row, "mrktclscode"))
                if label not in labels:
                    unknown.append(f"{code}({'/'.join(label)})")
                market, kind = labels.get(label, (None, None))
                records.append(finestock.StockMaster(
                    code, master.text(row, "korisnm"), self.api_type, "DB:JCODES", observed_at,
                    f"{self.DOMAIN}/{self.STOCK_LIST}", market, master.valid_isin(master.text(row, "stndiscd")),
                    kind, "/".join(label), "DB:JCODES" if kind else None))
        master.warn_items(self.api_type, "알 수 없는 시장구분(이름/코드)이라 시장·종류 미확인 처리", unknown)
        records = master.merge_records(records, self.api_type)
        if not include_industry:
            return records

        memberships, children = [], {}
        for market, division in ((master.KOSPI, "K"), (master.KOSDAQ, "Q")):
            entries = [(master.text(row, "iscd"), master.text(row, "korisnm")) for row in master.lower_rows(
                self._master_block(self.INDUSTRY_LIST, {"InputCondMrktDivCode": "U", "InputMrktClsCode": division},
                                   f"USTOCKCOND({division})", True),
                ("iscd", "korisnm"), (), self.api_type, "USTOCKCOND")]
            industries = master.select_industries(entries, market, self.api_type)
            children.update(master.children_by_name(industries))
            for code, name in industries:
                members = master.lower_rows(
                    self._master_block(self.INDUSTRY_MEMBERS, {
                        "InputCondMrktDivCode": "UJ", "InputBstpIscd": code, "InputRankSortClsCode1": "2",
                    }, f"USTOCKCONDLIST({code})", True), ("iscd",), (), self.api_type, "USTOCKCONDLIST")
                memberships.append((market, code, name,
                                    {self._strip_exchange_prefix(master.text(row, "iscd")) for row in members}))
        return master.attach_members(records, memberships, children, self._INDUSTRY_SCHEME,
                                     "DB:USTOCKCOND+USTOCKCONDLIST", self.api_type)

    def get_index_list(self, mrkt_tp=None):
        """업종분류코드 조회(USTOCKCOND)로 국내 지수·업종 목록을 돌려준다.

        mrkt_tp 생략 시 코스피(K)·코스닥(Q)·KOSPI200(K2)·KRX(KR) 전체를 조회한다.
        """
        divisions = (str(mrkt_tp).strip(),) if mrkt_tp else ("K", "Q", "K2", "KR")
        indices = []
        seen = set()
        for idx, division in enumerate(divisions):
            with self._history_page(idx):
                res = self._post(
                    self.INDUSTRY_LIST,
                    {"InputCondMrktDivCode": "U", "InputMrktClsCode": division},
                    log_tag="Db.get_index_list",
                )
                if res.get("rsp_cd") != self.RSP_OK:
                    raise self._query_failure(res, "get_index_list")
            rows = res.get("Out")
            if isinstance(rows, dict):
                rows = [rows]
            if not isinstance(rows, list):
                raise finestock.FinestockAPIError(f"DB get_index_list({division}) response has no list")
            for row in rows:
                code = str(row.get("Iscd") or "").strip()
                name = str(row.get("KorIsnm") or "").strip()
                key = (division, code)
                if code and key not in seen:
                    seen.add(key)
                    indices.append(finestock.Index(code, name, division, division))
        return indices
