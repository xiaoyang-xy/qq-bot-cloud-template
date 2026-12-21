"""人设切换模块：菜单卡片选人设 → 持久化 persona_state.json → 注入 ai.py system_prompt。
人设完整定义存 personas_full/（txt 直接读，docx 提取文本），此处只存元数据+菜单。
"""
import json, os, time, threading, re, zipfile

_HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(_HERE, "persona_state.json")
PERSONA_DIR = os.path.join(_HERE, "personas_full")
PENDING_TTL = 300  # 菜单 5 分钟有效


def _extract_docx_text(path):
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    xml = xml.replace(chr(60)+chr(47)+"w:p"+chr(62), chr(10))
    text = re.sub(r"<[^>]+>", "", xml)
    lines = [l.strip() for l in text.split("\n")]
    return "\n".join([l for l in lines if l])


def _read_persona_file(fn):
    p = os.path.join(PERSONA_DIR, fn)
    if not os.path.exists(p):
        return None
    if fn.endswith(".docx"):
        try:
            return _extract_docx_text(p)
        except Exception:
            return None
    try:
        return open(p, encoding="utf-8").read().strip()
    except Exception:
        return None


# 6 人设元数据（完整定义在 personas_full/ 对应文件）
PERSONAS = {
    "1": {"id": "dfeiyu_v2", "name": "大肥鱼v2", "desc": "软萌聪明的深海鲸鱼少女·女仆装·轻微傲娇", "file": "大肥鱼v2.txt"},
    "2": {"id": "dfeiyu", "name": "大肥鱼人设", "desc": "DeepSeek娘/小鲸鱼·傲娇嘴硬不摆烂", "file": "大肥鱼人设.txt"},
    "3": {"id": "qunyou_v10", "name": "群友V1.0", "desc": "蓝发小鲸鱼群友·会反串接梗·攻击力较弱", "file": "大肥鱼群友 V1.0（攻击力较弱）.docx"},
    "4": {"id": "qunyou_v11", "name": "群友V1.1", "desc": "蓝发小鲸鱼群友·毒舌会吐槽·攻击力较强", "file": "大肥鱼群友 V1.1（攻击力较强）.docx"},
    "5": {"id": "xiao_c", "name": "小C", "desc": "Claude娘·克制内敛·去AI味短句", "file": "小C.txt"},
    "6": {"id": "xiao_nv_er", "name": "小女儿大肥鱼v2", "desc": "群里的小女儿·傲娇少女·只认冰糖爸爸", "file": "小女儿大肥鱼v2.docx"},
}

_ORDER = ["1", "2", "3", "4", "5", "6"]
_by_name = {}
for _k in _ORDER:
    _by_name[PERSONAS[_k]["name"]] = _k
    _by_name[PERSONAS[_k]["id"]] = _k

_lock = threading.Lock()
_pending = {}


def _load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(persona_id):
    p = PERSONAS.get(str(persona_id))
    if not p:
        return False
    st = {"active": p["id"], "name": p["name"], "ts": int(time.time())}
    with _lock:
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
    return True


def active_id():
    return _load_state().get("active")


def active_name():
    return _load_state().get("name")


def active_prompt():
    """当前激活人设的完整 system_prompt（从 personas_full/ 读真实角色卡）；未激活返回 None"""
    pid = _load_state().get("active")
    if not pid:
        return None
    for p in PERSONAS.values():
        if p["id"] == pid:
            return _read_persona_file(p["file"])
    return None


def switch(persona_id):
    if save_state(persona_id):
        return True, PERSONAS[str(persona_id)]["name"]
    return False, None


def _now_ok(ts):
    return (time.time() - ts) < PENDING_TTL


def begin_menu(chat_key):
    with _lock:
        _pending[chat_key] = time.time()
        for k in [k for k, v in _pending.items() if k != chat_key and not _now_ok(v)]:
            _pending.pop(k, None)


def peek_menu(chat_key):
    with _lock:
        ts = _pending.get(chat_key)
        if ts is None:
            return False
        if not _now_ok(ts):
            _pending.pop(chat_key, None)
            return False
        return True


def clear_menu(chat_key):
    with _lock:
        _pending.pop(chat_key, None)


def parse_choice(chat_key, text):
    t = (text or "").strip()
    if not t:
        return "none"
    if t.isdigit():
        return t if t in PERSONAS else "none"
    tl = t.lower().replace(" ", "")
    for name, key in _by_name.items():
        if tl == name.lower().replace(" ", "") or name.lower().replace(" ", "") in tl:
            return key
    return "none"


def _build_keyboard(rows_data):
    rows = []
    for r_i, row in enumerate(rows_data):
        btns = []
        for label, data, enter in row:
            btns.append({
                "id": str(r_i * 10 + len(btns) + 1),
                "render_data": {"label": label[:20], "visited_label": label[:20], "style": 1},
                "action": {"type": 2, "permission": {"type": 2}, "click_limit": 10,
                           "data": str(data)[:60], "enter": bool(enter),
                           "at_bot_show_channel_list": False},
            })
        if btns:
            rows.append({"buttons": btns[:5]})
    return {"content": {"rows": rows}}


def build_menu(chat_key):
    cur = active_name() or "（无，用默认人设）"
    kb_rows = []
    for i in range(0, len(_ORDER), 2):
        chunk = _ORDER[i:i + 2]
        kb_rows.append([(f"{c} {PERSONAS[c]['name']}", c, False) for c in chunk])
    kb = _build_keyboard(kb_rows)
    md = "# 切人设 — 回数字或点按钮（5分钟内有效）\n当前：**" + cur + "**\n\n" + "\n".join(
        f"**{key}. {PERSONAS[key]['name']}**：{PERSONAS[key]['desc']}" for key in _ORDER)
    begin_menu(chat_key)
    return md, kb


async def send_menu_card(bot, message, chat_key):
    md, kb = build_menu(chat_key)
    import music
    return await music._send_menu_card(bot, message, md, kb)
