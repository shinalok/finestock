"""Kiwoom 종목·지수 목록과 종목마스터. Kiwoom 클래스가 상속해 쓴다."""
import json

from loguru import logger

import finestock
from finestock.comm import stock_master as master


class KiwoomMaster:
    def get_stock_list(self, mrkt_tp="0"):
        # TR: ka10099 (Stock Info)
        # params: {mrkt_tp} 0:KOSPI, 10:KOSDAQ
        url = f"{self.DOMAIN}/{self.STOCK_INFO}"
        
        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "ka10099",
            "cont-yn": "N",
            "next-key": ""
        }
        
        params = {
            "mrkt_tp": mrkt_tp
        }
        
        response = self._request("POST", url, headers=header, data=json.dumps(params), log_tag="Kiwoom")
        self._query_json(response, "get_stock_list")
        
        if response.status_code == 200:
            try:
                res = response.json()
                if res.get('rt_cd', '0') == '0': # Note: User example says return_code, but standard Kiwoom is rt_cd usually. Wait, User example shows "return_code":0.
                    # Let's check user example again.
                    # User example response: 
                    # { "return_msg":..., "return_code":0, "list": [...] }
                    # Standard Kiwoom usually uses rt_cd. But user example shows return_code. 
                    # I should handle both or trust user example for this specific TR.
                    # Actually, for consistency, I will check return_code or rt_cd.
                    # The user example shows "return_code": 0 (integer).
                    
                    # Logic:
                    if str(res.get('return_code', res.get('rt_cd', '1'))) == '0':
                        data_list = res.get('list', [])
                        stocks = []
                        for item in data_list:
                            # Mapping
                            # code: "005930"
                            # name: "삼성전자"
                            # marketName: "코스닥" (Wait, 005930 is KOSPI, example says KOSDAQ? Example might be mock/mixed)
                            # state: "관리종목" / "증거금100%"
                            # auditInfo: "투자주의환기종목" / "정상"
                            
                            code = item.get('code', '')
                            name = item.get('name', '')
                            market = item.get('marketName', '')
                            
                            # Simple mapping for bool flags
                            is_suspended = item.get('auditInfo') != '정상'
                            is_admin = item.get('state') == '관리종목'
                            
                            stocks.append(finestock.Stock(code, name, market, is_suspended, is_admin))
                        
                        logger.info(f"[Kiwoom] get_stock_list received {len(stocks)} items")
                        return stocks
                    else:
                        logger.error(f"[Kiwoom] Stock List Error: {res.get('return_msg', res.get('msg1'))}")
                else: # fallback if return_code is not present check rt_cd
                     pass
            except Exception as e:
                raise finestock.FinestockAPIError(f"Kiwoom response could not be parsed: {e}") from e
        else:
             logger.error(f"[Kiwoom] HTTP Error: {response.status_code} {response.text}")
        return []

    _MASTER_INTERVAL = 0.25  # 운영 초당 5회
    _INDUSTRY_SCHEME = "KIWOOM_INDUSTRY"
    # 2026-12-23 실측(8·6·60)과 명세(70·90)의 상품별 시장구분. 0·10은 일반 주식이라 보통주·우선주를 가릴 수 없다.
    _MASTER_TYPES = {
        "8": finestock.SecurityType.ETF, "6": finestock.SecurityType.REIT,
        "60": finestock.SecurityType.ETN, "70": finestock.SecurityType.ETN, "90": finestock.SecurityType.ETN,
    }

    def _stkinfo_list(self, api_id, mrkt_tp, started):
        """ka10099/ka10101 목록을 cont-yn/next-key로 끝까지 받는다."""
        def fetch(key):
            response = self._request("POST", f"{self.DOMAIN}/{self.STOCK_INFO}", headers={
                "Content-Type": "application/json;charset=UTF-8",
                "authorization": f"{self.token_type} {self.access_token}",
                "api-id": api_id,
                "cont-yn": "Y" if key else "N",
                "next-key": key or "",
            }, data=json.dumps({"mrkt_tp": mrkt_tp}), log_tag="Kiwoom")
            res = self._query_json(response, f"get_stock_master {api_id}")
            more = str(response.headers.get("cont-yn") or "").strip().upper() == "Y"
            return res.get("list"), str(response.headers.get("next-key") or "").strip() if more else None
        return self._master_pages(fetch, f"get_stock_master {api_id}({mrkt_tp})", self._MASTER_INTERVAL,
                                  started=started)

    def get_stock_master(self, *, include_industry=True):
        """종목정보 리스트(ka10099)의 코스피·코스닥 종목 목록. 업종은 ka10101 사전과 이름이 하나로 맞을 때만 붙인다.

        보통주·우선주는 구분되지 않아 None이고, ISIN도 제공되지 않는다. 회사구분이 "스팩"인 종목만 SPAC이며
        스팩 전수 목록은 아니다.
        """
        observed_at = master.now_kst()
        records, no_code, wrong_market = [], [], []
        # 같은 코스닥이 ka10099에서는 10, ka10101에서는 1이다.
        for market, list_tp, index_tp in ((master.KOSPI, "0", "0"), (master.KOSDAQ, "10", "1")):
            rows = master.lower_rows(self._stkinfo_list("ka10099", list_tp, bool(records)), ("code", "name"),
                                     ("marketcode", "companyclassname", "upname"), self.api_type, "ka10099")
            if not rows:
                raise finestock.FinestockAPIError(f"{self.api_type} ka10099({list_tp}) returned no stocks")
            codes = {}
            if include_industry:
                for row in master.lower_rows(self._stkinfo_list("ka10101", index_tp, True), ("code", "name"), (),
                                             self.api_type, "ka10101"):
                    codes.setdefault(master.text(row, "name"), set()).add(master.text(row, "code"))
            for row in rows:
                code, raw = master.text(row, "code"), master.text(row, "marketcode")
                company, industry = master.text(row, "companyclassname"), master.text(row, "upname")
                kind = self._MASTER_TYPES.get(raw)
                if company == "스팩":
                    kind = finestock.SecurityType.SPAC if raw in ("0", "10") else None
                listed = market
                if raw in ("0", "10") and raw != list_tp:
                    wrong_market.append(code)
                    listed = None
                industries = ()
                if include_industry and industry:
                    matched = codes.get(industry, ())
                    if len(matched) == 1:
                        industries = (finestock.StockIndustry(
                            self._INDUSTRY_SCHEME, next(iter(matched)), industry, source="KIWOOM:ka10099+ka10101"),)
                    else:
                        no_code.append(f"{code}({industry})")
                records.append(finestock.StockMaster(
                    code, master.text(row, "name"), self.api_type, "KIWOOM:ka10099", observed_at,
                    f"{self.DOMAIN}/{self.STOCK_INFO}", listed, None, kind, f"{raw}/{company}",
                    "KIWOOM:ka10099" if kind else None, industries))
        master.warn_items(self.api_type, "업종명이 사전의 코드 하나와 맞지 않아 업종 미확인 처리", no_code)
        master.warn_items(self.api_type, "요청한 시장과 응답 시장이 달라 시장 미확인 처리", wrong_market)
        return master.merge_records(records, self.api_type)

    def get_index_list(self, mrkt_tp="0"):
        # TR: ka10101 (Index Info)
        # params: {mrkt_tp} 0:KOSPI, 1:KOSDAQ, ...
        url = f"{self.DOMAIN}/{self.STOCK_INFO}"
        
        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "ka10101",
            "cont-yn": "N",
            "next-key": ""
        }
        
        params = {
            "mrkt_tp": mrkt_tp
        }
        
        response = self._request("POST", url, headers=header, data=json.dumps(params), log_tag="Kiwoom")
        self._query_json(response, "get_index_list")
        
        if response.status_code == 200:
            try:
                res = response.json()
                # User example uses return_code. Standard Kiwoom uses rt_cd.
                # Logic: Check return_code first, then rt_cd.
                return_code = str(res.get('return_code', res.get('rt_cd', '1')))
                
                if return_code == '0':
                    data_list = res.get('list', [])
                    indices = []
                    for item in data_list:
                        # Mapping
                        # marketCode: "0"
                        # code: "001"
                        # name: "종합(KOSPI)"
                        # group: "1"
                        
                        code = item.get('code', '')
                        name = item.get('name', '')
                        market = item.get('marketCode', '0')
                        group = item.get('group', '')
                        
                        indices.append(finestock.Index(code, name, market, group))
                        
                    logger.info(f"[Kiwoom] get_index_list received {len(indices)} items")
                    return indices
                else:
                    logger.error(f"[Kiwoom] Index List Error: {res.get('return_msg', res.get('msg1'))}")
            except Exception as e:
                raise finestock.FinestockAPIError(f"Kiwoom response could not be parsed: {e}") from e
        else:
             logger.error(f"[Kiwoom] HTTP Error: {response.status_code} {response.text}")
        return []
