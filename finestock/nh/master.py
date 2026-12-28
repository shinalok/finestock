"""NH 종목·지수 목록과 종목마스터. Nh 클래스가 상속해 쓴다."""
import time

from finestock.comm import stock_master as master
from finestock.comm.support import unsupported


class NhMaster:
    # ------------------------------------------------------------------
    # 종목/지수 목록 — NH는 전종목 조회 REST API가 없고 종목마스터 파일(.mst,
    # CP949 고정길이 바이너리, https://www.nhplug.com/instruments/)로만 제공된다.
    # ------------------------------------------------------------------
    @unsupported
    def get_stock_list(self, mrkt_tp="0"):
        raise NotImplementedError("Nh.get_stock_list is not supported; use get_stock_master()")

    _MASTER_FILE_INTERVAL = 1.0  # 초. 공개 파일 내려받기 간격

    def get_stock_master(self, *, include_industry=True):
        """공개 종목마스터 파일(m_new_stock)과 대응 헤더로 만든 종목 목록. 토큰이 필요 없다.

        파일에 없는 ISIN·업종명은 None이고, 일반 주식(보통주·우선주·스팩)의 종류도 구분되지 않아 None이다.
        """
        observed_at = master.now_kst()
        header = master.download_public(f"{self.STOCK_MASTER}/m_new_stock.h")
        time.sleep(self._MASTER_FILE_INTERVAL)
        url = f"{self.STOCK_MASTER}/m_new_stock.mst"
        with self._history_page(1):
            content = master.download_public(url)
        return master.merge_records(
            master.parse_nh_master(content, header, self.api_type, url, observed_at, include_industry), self.api_type)

    @unsupported
    def get_index_list(self):
        raise NotImplementedError("Nh.get_index_list is not supported; NH PLUG offers no index list")
