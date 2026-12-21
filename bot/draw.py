"""画图模块：文生图（格式：画图 要求）。

配置来源（按优先级，全部来自用户自己填写的配置，本模块不内置任何凭证）：
  1) config["draw"]       : {enabled, api_base, api_key, model}
  2) config["image_gen"]  : 同上
  3) config["image"]      : 同上
  4) 扁平字段 draw_api_base / draw_api_key / draw_model / image_api_base ...
  5) 回退 config["ai"]    : 复用对话 AI 的 api_base + api_key（用户已配）

调用 OpenAI 兼容文生图接口：POST {api_base}/images/generations
响应兼容：data[0].url / data[0].b64_json / images[0].url / 顶层 image_url。
"""
import base64
import json
import re
import urllib.request
import urllib.error

from core.logger import logger


def _cfg(config):
    """把配置对象的 section 安全取出来。"""
    out = {}
    for key in ("draw", "image_gen", "image", "drawing"):
        try:
            sec = config.get(key, {}) if hasattr(config, "get") else None
        except Exception:
            sec = None
        if isinstance(sec, dict) and sec:
            out.setdefault("sections", []).append(sec)
    return out


def _pick(config, field, *aliases):
    """从各画图 section / 扁平字段 / ai section 中挑一个非空值。"""
    names = (field,) + aliases
    # 1. 各画图 section
    for key in ("draw", "image_gen", "image", "drawing"):
        try:
            sec = config.get(key, {}) if hasattr(config, "get") else None
        except Exception:
            sec = None
        if isinstance(sec, dict):
            for n in names:
                v = sec.get(n)
                if v not in (None, "", "sk-xxx"):
                    return v
    # 2. 扁平字段
    for n in names:
        for flat in (n, "draw_" + n, "image_" + n):
            try:
                v = config.get(flat, None) if hasattr(config, "get") else None
            except Exception:
                v = None
            if v not in (None, "", "sk-xxx"):
                return v
    # 3. 回退对话 AI
    try:
        ai = config.get("ai", {}) or {}
    except Exception:
        ai = {}
    if field == "api_base":
        return ai.get("api_base", "https://api.openai.com/v1")
    if field == "api_key":
        return ai.get("api_key", "")
    return None


def resolve_config(config):
    api_base = str(_pick(config, "api_base", "base_url", "url") or "").strip()
    api_key = str(_pick(config, "api_key", "key", "token") or "").strip()
    # model 只取专门配的画图模型；不回退到对话 AI 的文本模型名
    # （把文本模型名传给 /images/generations 通常会被服务端拒绝）。
    # 没配就用服务端默认画图模型，请求里不写 model 字段。
    model = ""
    for key in ("draw", "image_gen", "image", "drawing"):
        try:
            sec = config.get(key, {}) if hasattr(config, "get") else None
        except Exception:
            sec = None
        if isinstance(sec, dict):
            for n in ("model", "model_name"):
                v = sec.get(n)
                if v not in (None, ""):
                    model = str(v).strip()
                    break
        if model:
            break
    if not model:
        for flat in ("draw_model", "image_model", "draw_model_name"):
            try:
                v = config.get(flat, None) if hasattr(config, "get") else None
            except Exception:
                v = None
            if v not in (None, ""):
                model = str(v).strip()
                break
    return api_base, api_key, model


def is_configured(config):
    _, key, _ = resolve_config(config)
    return bool(key) and key != "sk-xxx"


def _extract_image_url(data):
    """从多种响应结构中找出图片。返回 (kind, value)，kind in url/b64。"""
    if not isinstance(data, dict):
        return None
    # openai 标准
    arr = data.get("data") or data.get("images") or []
    if isinstance(arr, list) and arr:
        first = arr[0]
        if isinstance(first, dict):
            if first.get("url"):
                return "url", first["url"]
            if first.get("b64_json"):
                return "b64", first["b64_json"]
        elif isinstance(first, str):
            return "url", first
    # 顶层常见字段
    for k in ("image_url", "url", "image"):
        v = data.get(k)
        if isinstance(v, str) and v.startswith(("http://", "https://")):
            return "url", v
        if isinstance(v, str) and len(v) > 200:
            return "b64", v
    return None


def generate_image_sync(prompt, config, timeout=120):
    """同步调用文生图接口，返回图片 bytes；失败抛异常。"""
    api_base, api_key, model = resolve_config(config)
    if not api_key or api_key == "sk-xxx":
        raise RuntimeError("未配置画图 api_key")
    url = api_base.rstrip("/")
    # 兼容用户把完整 /images/generations 或 /v1 填进 api_base 的情况
    if url.endswith("/images/generations"):
        endpoint = url
    else:
        endpoint = url + "/images/generations"

    payload = {"prompt": prompt}
    if model:
        payload["model"] = model
    # 常见兼容参数
    payload["n"] = 1
    payload["size"] = "1024x1024"

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + api_key,
        },
        method="POST",
    )
    logger.info("[DRAW] POST %s model=%s prompt=%s" % (endpoint, model, prompt[:40]))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    data = json.loads(raw)
    got = _extract_image_url(data)
    if not got:
        raise RuntimeError("画图接口未返回图片: " + raw[:160])
    kind, value = got
    if kind == "b64":
        try:
            return base64.b64decode(value), model
        except Exception as e:
            raise RuntimeError("base64 解码失败: %s" % e)
    # url -> 下载
    dlreq = urllib.request.Request(value, headers={"User-Agent": "qq-bot-draw/1.0"})
    with urllib.request.urlopen(dlreq, timeout=timeout) as resp:
        img = resp.read()
    if not img:
        raise RuntimeError("下载图片为空")
    return img, model
