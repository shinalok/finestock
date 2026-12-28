"""LS 종목·지수 목록과 종목마스터. LS 클래스가 상속해 쓴다."""
import json

from loguru import logger

import finestock
from finestock.comm import stock_master as master
from finestock.model.flag import MARKET_FLAG


class LSMaster:
    # t8424에서 글자 사이에 자리 맞춤 공백을 넣어 주는 코드("운       송", "KRX자 동 차"). 코스피 시장·규모·업종,
    # 코스닥 업종·소속부, KRX 섹터다. 나머지 지수명의 공백은 원래 띄어쓰기라 그대로 둔다("KP200 L KQ150 S").
    _PADDED_INDEX_CODES = frozenset(
        f"{n:03d}" for n in (*range(1, 31), *range(303, 339), *range(342, 345), *range(501, 518)))

    @classmethod
    def _index_name(cls, code, name):
        return "".join(name.split()) if code in cls._PADDED_INDEX_CODES and isinstance(name, str) else name

    def get_index_list(self):
        """전체업종(t8424)의 업종·지수 목록. 원본 dict 목록이며 업종명(hname)의 자리 맞춤 공백만 없앤다."""
        url = f"{self.DOMAIN}/{self.INDEX_LIST}"
        header = self.headers.copy()
        header["tr_cd"] = "t8424"

        body = {
            "t8424InBlock": {
                "gubun1": "",  #주기구분(2:일3:주4:월5:년)
            }
        }

        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS")
        res = self._json(response)

        if response.status_code == 200 and "t8424OutBlock" in res:
            return [dict(row, hname=self._index_name(row.get("upcode"), row["hname"])) if "hname" in row else row
                    for row in res['t8424OutBlock']]
        raise self._query_failure(res, "get_index_list")

    def get_stock_list(self, mrkt_tp="0"):
        url = f"{self.DOMAIN}/{self.STOCK_LIST}"
        header = self.headers.copy()
        header["tr_cd"] = "t8436"

        body = {
            "t8436InBlock": {
                "gubun": str(mrkt_tp),  #0:전체, 1:코스피, 2:코스닥
            }
        }

        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS")
        res = self._json(response)
        '''
        logger.debug(f"[API: oauth]\n"
                     f"[URL: {url}]\n"
                     f"[header: {self._redact(header)}]\n"
                     f"[param: {body}]\n"
                     f"[response: {res}]")        
        '''
        if response.status_code == 200 and "t8436OutBlock" in res:
            return res['t8436OutBlock']
        raise self._query_failure(res, "get_stock_list")

    _MASTER_INTERVAL = 1.05  # t8424·t1516 초당 1건(t8436은 2건)
    # 초. 유량 초과 응답 뒤 같은 요청을 다시 보내기 전 대기(최대 6회, 합계 120초). TR별 초당 한도를 지켜도 업종을
    # 이어서 조회하면 초과가 났고 16초로도 풀리지 않은 적이 있다(2026-12-23 운영). LS가 공개한 누적 한도는 찾지 못했다.
    _MASTER_RETRY_WAITS = (2, 4, 8, 16, 30, 60)
    _MASTER_MAX_INTERVAL = 5.0  # 초. 초과 응답을 받을 때마다 1.5배로 늘리는 요청 간격의 상한
    _master_interval = _MASTER_INTERVAL  # 진행 중인 조회의 현재 간격. get_stock_master가 시작할 때 되돌린다
    _INDUSTRY_SCHEME = "LS_INDUSTRY"
    # t8424의 산업 업종 코드(2026-12-23 운영 응답). 업종명이 구형 표기("의 약 품", "운 수 장 비")라 이름으로는
    # 고를 수 없다. 나머지 코드는 종합·규모·테마 지수다.
    _INDUSTRY_CODES = {
        master.KOSPI: frozenset(f"{n:03d}" for n in (*range(5, 22), *range(24, 31))),
        master.KOSDAQ: frozenset(str(n) for n in (303, 306, 307, 308, 310, 311, 312, 313, *range(315, 328), 338)),
    }
    # 상위 업종: 027·306 제조, 021 금융(하위 024 증권, 025 보험). 구성종목이 상위·하위에 함께 나온다.
    _INDUSTRY_CHILDREN = {
        "027": frozenset(f"{n:03d}" for n in range(5, 16)), "306": frozenset(str(n) for n in range(315, 328)),
        "021": frozenset({"024", "025"}),
    }
    _MASTER_TYPES = {  # t8436 bu12gubun(증권그룹). 01(주식)은 우선주도 포함하므로 여기서 정하지 않는다
        "06": finestock.SecurityType.REIT, "08": finestock.SecurityType.ETF, "13": finestock.SecurityType.ETF,
        "15": finestock.SecurityType.ETN,
        **{group: finestock.SecurityType.OTHER for group in ("03", "04", "10", "12", "14")},
    }

    def _master_block(self, path, tr_cd, in_block, out_block, started, cursor=False):
        """조회 TR을 tr_cont로 끝까지 받는다. cursor=True(t1516)면 OutBlock.shcode를 다음 요청의 shcode로 넘긴다."""
        cont_key = ""

        def slow_down():
            self._master_interval = min(self._master_interval * 1.5, self._MASTER_MAX_INTERVAL)
            logger.warning(f"[{self.api_type}] {tr_cd} 이후 요청 간격 {self._master_interval:.2f}초")

        def fetch(key):
            nonlocal cont_key
            header = self.headers.copy()
            header.update(tr_cd=tr_cd, tr_cont="Y" if key else "N", tr_cont_key=cont_key)
            body = dict(in_block, shcode=key) if cursor and key else in_block
            # 유량 초과 응답만 같은 TR·같은 페이지로 다시 보낸다. 조회라 재전송해도 상태가 바뀌지 않는다.
            response = self._request("POST", f"{self.DOMAIN}/{path}", headers=dict(header),
                                     data=json.dumps({f"{tr_cd}InBlock": body}), log_tag="LS",
                                     retry_waits=self._MASTER_RETRY_WAITS, on_refused=slow_down)
            res = self._json(response)
            block = res.get(out_block) if isinstance(res, dict) else None
            # 모의(LSV)는 조회 성공을 00136으로도 답한다. 행이 있을 때만 성공으로 본다.
            ok = isinstance(res, dict) and (res.get("rsp_cd") == "00000" or (
                self.api_type == "LSV" and res.get("rsp_cd") == "00136" and block))
            if response.status_code != 200 or not ok:
                raise self._query_failure(res, f"get_stock_master {tr_cd}")
            if str(response.headers.get("tr_cont") or "").strip().upper() != "Y":
                return block, None
            cont_key = str(response.headers.get("tr_cont_key") or "").strip()
            following = str((res.get(f"{tr_cd}OutBlock") or {}).get("shcode") or "").strip() if cursor else cont_key
            return block, following
        return self._master_pages(fetch, f"get_stock_master {tr_cd}", lambda: self._master_interval,
                                  started=started)

    def _master_type(self, row):
        group, etf, spac = (master.text(row, key) for key in ("bu12gubun", "etfgubun", "spac_gubun"))
        kind = self._MASTER_TYPES.get(group)
        if spac == "Y":
            kind = finestock.SecurityType.SPAC if group == "01" and etf in ("", "0") else None
        elif etf in ("1", "2"):
            # ETF구분과 증권그룹이 서로 다르면 어느 쪽도 고르지 않는다.
            expected = finestock.SecurityType.ETF if etf == "1" else finestock.SecurityType.ETN
            kind = expected if kind is expected else None
        return kind, f"{group}/{etf}/{spac}"

    def get_stock_master(self, *, include_industry=True):
        """주식종목조회(t8436)의 코스피·코스닥 종목 목록. 업종은 t8424 사전과 업종별 구성종목(t1516)을 잇는다.

        증권그룹 01에는 우선주도 있어 보통주·우선주는 None이다. 업종은 업종마다 페이지를 초당 1건으로 받으므로
        수 분이 걸릴 수 있다. 필요 없으면 include_industry=False를 쓴다.
        """
        self._master_interval = self._MASTER_INTERVAL
        observed_at = master.now_kst()
        rows = master.lower_rows(
            self._master_block(self.STOCK_LIST, "t8436", {"gubun": "0"}, "t8436OutBlock", False),
            ("shcode", "hname"), ("expcode", "gubun", "bu12gubun", "etfgubun", "spac_gubun"), self.api_type, "t8436")
        records = []
        for row in rows:
            kind, raw = self._master_type(row)
            records.append(finestock.StockMaster(
                master.text(row, "shcode"), master.text(row, "hname"), self.api_type, "LS:t8436", observed_at,
                f"{self.DOMAIN}/{self.STOCK_LIST}",
                {"1": master.KOSPI, "2": master.KOSDAQ}.get(master.text(row, "gubun")),
                master.valid_isin(master.text(row, "expcode")), kind, raw, "LS:t8436" if kind else None))
        master.warn_items(self.api_type, "시장 구분을 확인하지 못함", [r.code for r in records if r.market is None])
        records = master.merge_records(records, self.api_type)
        if not include_industry:
            return records

        memberships = []
        for market, gubun in ((master.KOSPI, "1"), (master.KOSDAQ, "2")):
            entries = [(master.text(row, "upcode"), self._index_name(master.text(row, "upcode"), master.text(row, "hname")))
                       for row in master.lower_rows(
                           self._master_block(self.INDEX_LIST, "t8424", {"gubun1": gubun}, "t8424OutBlock", True),
                           ("upcode", "hname"), (), self.api_type, "t8424")]
            for code, name in master.select_industry_codes(
                    entries, self._INDUSTRY_CODES[market], market, self.api_type):
                members = master.lower_rows(
                    self._master_block(self.INDEX_LIST, "t1516", {"upcode": code, "gubun": gubun, "shcode": " "},
                                       "t1516OutBlock1", True, cursor=True),
                    ("shcode",), (), self.api_type, f"t1516({code})")
                memberships.append((market, code, name, {master.text(row, "shcode") for row in members}))
        return master.attach_members(records, memberships, self._INDUSTRY_CHILDREN, self._INDUSTRY_SCHEME,
                                     "LS:t8424+t1516", self.api_type)

    def _get_stock_master(self):
        stock_list = self.get_stock_list()
        self.stock_master = {
            item['shcode']: {'hname': item['hname'], 'gubun': item['gubun'], 'etfgubun': item['etfgubun']} for item in
            stock_list
        }

    def _get_market_flag(self, code):
        if self.stock_master is None:
            self._get_stock_master()

        stock_info = self.stock_master[code]

        if stock_info['gubun'] == '1':
            '''
           if stock_info['etfgubun'] == '0':
               return finestock.MARKET_FLAG.KOSPI

           if stock_info['etfgubun'] == '1':
               return finestock.MARKET_FLAG.ETF
           if stock_info['etfgubun'] == '2':
               return finestock.MARKET_FLAG.ETN
           '''
            return MARKET_FLAG.KOSPI

        elif stock_info['gubun'] == '2':
            return MARKET_FLAG.KOSDAQ
