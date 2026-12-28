"""KIS 종목·지수 목록과 종목마스터. Kis 클래스가 상속해 쓴다."""
import csv
import os
from pathlib import Path
import time

from loguru import logger

import finestock
from finestock.comm.support import unsupported
from finestock.comm import stock_master as master


class KisMaster:
    _INDEX_LIST_PATH = Path(__file__).resolve().parent / "data" / "idxcode.csv"

    @staticmethod
    def _parse_idxcode_zip(content):
        # ZIP이 아니거나 비었거나 레코드 길이가 다르면 FinestockAPIError다.
        return [finestock.Index(code, name or "", division, division)
                for (division, code), name in master.parse_kis_industries(content).items()]

    @staticmethod
    def _write_index_csv(csv_path, indices):
        """임시 파일에 다 쓴 뒤 바꿔치기한다. 쓰다가 실패해도 기존 파일이 깨지지 않는다."""
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = csv_path.with_name(f"{csv_path.name}.{os.getpid()}.tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["market", "code", "name"])
                writer.writerows([item.market, item.code, item.name] for item in indices)
            os.replace(str(temporary), str(csv_path))
        finally:
            if temporary.exists():
                temporary.unlink()

    def get_index_list(self, *, refresh=False, path=None):
        """국내 지수·업종 목록을 돌려준다.

        기본값(refresh=False)은 패키지에 동봉된 CSV(finestock/kis/data/idxcode.csv)를 읽어
        네트워크 호출 없이 즉시 반환한다. refresh=True이거나 CSV 파일이 없으면 KIS 공개 마스터
        idxcode.mst.zip을 내려받아 파싱한 뒤 CSV로 저장하고 반환한다.
        """
        csv_path = Path(path) if path is not None else self._INDEX_LIST_PATH
        if refresh or not csv_path.is_file():
            response = self._request("GET", f"{self.STOCK_MASTER}/idxcode.mst.zip", log_tag="Kis.get_index_list")
            if response.status_code != 200:
                raise finestock.FinestockAPIError(
                    f"Kis.get_index_list download failed (HTTP {response.status_code})")
            indices = self._parse_idxcode_zip(response.content)
            try:
                self._write_index_csv(csv_path, indices)
            except OSError as error:
                # 설치 폴더에 쓰기 권한이 없을 수 있다. 받은 목록은 그대로 쓸 수 있으므로 알리고 돌려준다.
                logger.warning(f"[Kis.get_index_list] 받은 목록을 저장하지 못했습니다({csv_path}): {error}")
            return indices

        indices = []
        with csv_path.open("r", encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                code = (row.get("code") or "").strip()
                if not code:
                    continue
                market = (row.get("market") or "").strip()
                name = (row.get("name") or "").strip()
                indices.append(finestock.Index(code, name, market, market))
        return indices

    @unsupported
    def get_stock_list(self, mrkt_tp="0"):
        raise NotImplementedError("Kis.get_stock_list is not supported; use get_stock_master()")

    _MASTER_FILE_INTERVAL = 1.0  # 초. 공개 파일 내려받기 간격

    def get_stock_master(self, *, include_industry=True):
        """공개 종목마스터 파일로 만든 코스피·코스닥 종목 목록. 토큰이 필요 없고 모의투자도 같은 파일을 쓴다.

        업종은 지수업종 대·중·소분류이며 표준산업분류(CTPF1002R)는 섞지 않는다.
        """
        observed_at = master.now_kst()
        names = ["kospi_code.mst.zip", "kosdaq_code.mst.zip"] + (["idxcode.mst.zip"] if include_industry else [])
        files = {}
        for index, name in enumerate(names):
            if index:
                time.sleep(self._MASTER_FILE_INTERVAL)
            with self._history_page(index):
                files[name] = master.download_public(f"{self.STOCK_MASTER}/{name}")
        industries = master.parse_kis_industries(files["idxcode.mst.zip"]) if include_industry else None
        records = []
        for market, name in ((master.KOSPI, names[0]), (master.KOSDAQ, names[1])):
            records += master.parse_kis_master(files[name], market, self.api_type, f"{self.STOCK_MASTER}/{name}",
                                               observed_at, industries)
        return master.merge_records(records, self.api_type)
