# QQ 机器人云端模板（纯机器人，不含聊天室）

把 QQ 机器人部署到 Render 免费服务，手机关机也能 7x24 在线。

## 部署步骤
1. 用你自己的账号注册 https://render.com
2. New -> Web Service -> 连接本仓库
3. Region 选 Singapore，Runtime 选 Python
4. Build Command: `pip install -r requirements.txt`
5. Start Command: `python app.py`
6. Environment 添加 `ADMIN_SECRET`（自己设一串随机字符，App 上传配置时要填）
7. Create Web Service，等部署完成

## 上传配置
在小阳管家 App 部署页填你的服务地址 + ADMIN_SECRET，点「上传配置到我的服务器」。

## 保活
render.yaml 已配 healthCheckPath=/，另可用免费 cron 每 5 分钟 GET 一次服务根路径防休眠。
