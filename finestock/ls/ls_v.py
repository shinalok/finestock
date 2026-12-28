from loguru import logger
from finestock.ls import LS

class LSV(LS):

    def __init__(self):
        super().__init__()
        logger.debug("create LS_V Components")
