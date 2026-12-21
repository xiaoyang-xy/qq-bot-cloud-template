# QQ 机器人云端自助部署包

这个包**只包含 QQ 机器人代码**，不含任何聊天室代码。

## 部署到 Render（免费）
1. 打开 https://render.com 注册账号（用你自己的账号）
2. New → Web Service → 连接你这个 GitHub 仓库
3. Region 选 Singapore，其余用 render.yaml 默认配置
4. Create Web Service，等部署完成
5. 记下地址 `https://你的服务名.onrender.com`

## 生成 ADMIN_SECRET（重要）
在 Render 服务的 Environment 里添加环境变量：
- Key: `ADMIN_SECRET`
- Value: 随便写一串长随机字符（自己记住，App 上传配置时要填）

render.yaml 已配置 generateValue，Render 会自动生成一个，可在 Environment 页面查看。

## 用 App 上传配置
在小阳管家 App 里：
1. 填你的服务器地址
2. 填 ADMIN_SECRET
3. 点「上传配置到云端」，App 会把你填的机器人 AppID/Secret/AI 模型传上来

## 保活（防 15 分钟休眠）
在 Render 服务里加一个健康检查（render.yaml 已配 healthCheckPath=/），
另可用免费 cron 服务每 5 分钟 GET 一次 `https://你的服务名.onrender.com/`。
