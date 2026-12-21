"""群文件视频上传 (file_type=2, msg_type=7)"""
import base64, os
from botpy.http import Route

def _next_seq():
    import music
    return music._next_seq()

async def send_video_group_file(bot, message, video_path, fname):
    """上传视频到群文件并发送"""
    gid = getattr(message, 'group_openid', None) or ''
    if not gid:
        raise RuntimeError('视频只能存群文件，私聊发不了')
    with open(video_path, 'rb') as f:
        b64 = base64.b64encode(f.read()).decode('ascii')
    http = bot.api._http
    old = getattr(http, 'timeout', None)
    try:
        http.timeout = max(int(old or 5), 120)
        route = Route('POST', '/v2/groups/{group_openid}/files', group_openid=gid)
        up = await http.request(route, json={
            'file_type': 2, 'file_name': fname, 'file_data': b64
        })
        info = (up or {}).get('file_info') if isinstance(up, dict) else None
        if not info:
            raise RuntimeError('上传无 file_info: ' + str(up)[:140])
        kw = {'msg_type': 7, 'content': ' ', 'media': {'file_info': info}}
        kw['msg_seq'] = _next_seq()
        await bot.api.post_group_message(group_openid=gid, **kw)
    finally:
        if old is not None:
            http.timeout = old
