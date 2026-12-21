"""摄像头地方解析模块"""
import json, os
from _region_alias import ALIAS, CAT_CN, CATS

_CAM_DB_PATH = os.path.join(os.path.dirname(__file__), "cam_db.json")
_cam_db_cache = None

def _load():
    global _cam_db_cache
    if _cam_db_cache is None:
        try:
            with open(_CAM_DB_PATH, encoding="utf-8") as f:
                _cam_db_cache = json.load(f)
        except Exception:
            _cam_db_cache = {"sources": []}
    return _cam_db_cache

def resolve_place(place):
    """解析中文地名，返回 (source_std, std_name)"""
    srcs = _load().get("sources", [])
    place_l = place.lower().strip()
    # 精确匹配机位名
    for s in srcs:
        if (s.get("name") or "").lower() == place_l:
            return s.get("name"), s.get("name")
    return None, place

def eagle_keyword(place, source):
    """生成英文搜索关键词"""
    p = (source or place).lower()
    mapping = {
        "樱岛火山": "sakurajima", "樱岛": "sakurajima", "火山": "volcano",
        "海滩": "beach", "悉尼": "sydney", "悉尼海滩": "sydney",
        "挪威": "norway", "挪威极光": "aurora norway", "极光": "aurora",
        "伦敦": "london", "夏威夷": "hawaii", "檀香山": "honolulu",
        "美国": "usa", "纽约": "new york", "旧金山": "san francisco",
        "洛杉矶": "los angeles", "芝加哥": "chicago", "西雅图": "seattle",
        "巴黎": "paris", "伦敦": "london", "东京": "tokyo", "大阪": "osaka",
    }
    return mapping.get(p, p)

def latest_frame(kw):
    """帧目录兜底（proot 临时目录，重启后会清）"""
    import glob, re, time
    out_dir = os.path.join(os.path.dirname(__file__), "cam_grabs")
    files = glob.glob(os.path.join(out_dir, "cam_*"))
    if not files:
        return None, None
    files.sort(key=os.path.getmtime, reverse=True)
    return files[0], time.time() - os.path.getmtime(files[0])
