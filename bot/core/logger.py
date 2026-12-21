"""日志模块（北京时间 UTC+8）"""
import logging, sys, os
from pathlib import Path
from datetime import datetime, timedelta, timezone

class _BeijingFormatter(logging.Formatter):
    """固定渲染北京时间"""
    def formatTime(self, record, datefmt=None):
        dt = datetime.fromtimestamp(record.created, timezone.utc) + timedelta(hours=8)
        return dt.strftime(datefmt or "%H:%M:%S")

def _setup_logger(log_dir=None):
    log = logging.getLogger('qqbot')
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    fmt = _BeijingFormatter('[%(asctime)s] [%(levelname)s] %(message)s', datefmt='%H:%M:%S')
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    ch.setLevel(logging.INFO)
    log.addHandler(ch)
    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(Path(log_dir) / 'bot.log', encoding='utf-8')
        fh.setFormatter(fmt)
        fh.setLevel(logging.DEBUG)
        logging.getLogger().addHandler(fh)
    return log

_LOG_DIR = os.environ.get('QQBOT_LOG_DIR', str(Path(__file__).resolve().parent.parent / 'logs'))
logger = _setup_logger(_LOG_DIR)
