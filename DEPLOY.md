# 财报智能问数助手部署说明

这个项目是一个 `Flask + SQLite + DeepSeek API` Web 应用，适合部署为动态网站。

## 上线前必须处理

1. 不要把 API Key 写死在代码里，改用环境变量。
2. 生产环境用 `gunicorn` 启动，不用本地开发方式直接跑。
3. 平台要求服务监听 `0.0.0.0`，端口使用平台注入的 `PORT`。

## 本地启动

1. 进入项目目录：

```bash
cd /Users/l/Downloads/示例数据
```

2. 安装依赖：

```bash
pip install -r requirements.txt
```

3. 配置环境变量：

```bash
export DEEPSEEK_API_KEY=你的密钥
export PORT=8080
```

4. 启动：

```bash
python app.py
```

## Render 部署

适合做正式公网演示站。

1. 把整个项目上传到 GitHub 仓库。
2. 在 Render 新建 `Web Service`，连接你的仓库。
3. 填写：

```text
Build Command: pip install -r requirements.txt
Start Command: gunicorn app:app
```

4. 在 Render 后台添加环境变量：

```text
DEEPSEEK_API_KEY=你的密钥
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat
```

5. 部署完成后会得到一个公开网址，例如：

```text
https://your-app-name.onrender.com
```

也可以直接使用仓库里的 `render.yaml` 自动创建服务。

补充：

- 仓库里已包含 `runtime.txt`，用于固定 Render 的 Python 版本。
- `result/financial.db` 需要保留并一起上传到 GitHub。
- Render 免费实例可能休眠，首次打开会慢几十秒，比赛演示时要提前预热。

## Railway 部署

也适合部署这个项目。

1. 上传代码到 GitHub。
2. Railway 新建项目并导入仓库。
3. 如果平台没有自动识别启动命令，手动设置：

```text
gunicorn app:app
```

4. 添加同样的环境变量：

```text
DEEPSEEK_API_KEY
DEEPSEEK_BASE_URL
DEEPSEEK_MODEL
```

## 临时公开演示

如果你只是想临时给评委或同学看，不想马上部署云平台，可以先用内网穿透或隧道工具，把本机服务暴露出去。但这不是正式上线方案，本机必须一直开机联网。

## 数据文件说明

- `result/financial.db` 需要跟代码一起部署。
- 当前会话历史保存在内存里，服务重启后会清空。
- SQLite 适合演示和轻量访问；如果后续多人并发使用，再考虑迁移数据库。
