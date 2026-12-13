# 只读在线演示

在本机用一条命令拉起前后端。演示模式不启动 worker，不调用模型，也不需要 GitHub Token。页面可以浏览内置的已完成任务、补丁、审查证据，并回放时间线。

## 本地启动

在项目根目录执行：

```bash
docker compose up --build
```

浏览器打开 `http://127.0.0.1:8080`。默认只绑定本机回环地址。页面顶部会出现「只读在线演示」。创建任务、审批和发布入口已关闭。

停止并清掉本次容器与数据卷：

```bash
docker compose down -v
```

`docker compose down -v` 会删除演示数据卷。不要把它用在存有其他数据的目录上。

## 只读验证

服务起来后可以用下面的请求核对。把地址换成实际访问地址。

```bash
curl -sS http://127.0.0.1:8080/api/health
curl -sS http://127.0.0.1:8080/api/tasks
curl -sS -X POST http://127.0.0.1:8080/api/tasks -H 'content-type: application/json' -d '{}'
```

健康检查里的 `demo_mode` 应为 `true`。任务列表应能读到一条已完成的演示任务。写请求返回 `403`，正文说明当前处于只读在线演示模式，禁止写操作。

打开该任务的「执行日志」，可以拖动或播放时间线。事件流路径是 `/api/tasks/<task_id>/events`。前端 Nginx 对这条路径关闭了代理缓冲，避免回放被卡住。

演示任务、补丁和验证输出都是本地生成的示例，不是一次真实模型运行，也不包含密钥或私有仓库。

## 单机公网部署

默认绑定 `127.0.0.1:8080`，适合本机查看。要放到公网机器上时：

1. 在前面加一层 TLS 反向代理，只把 443 暴露出去。不要把后端 8000 端口直接公开。
2. 设置 `PATCHLOOP_DEMO_BIND=0.0.0.0` 后重新启动，让容器接受本机代理的连接。
3. 设置 `PATCHLOOP_ALLOWED_HOSTS` 为实际访问域名，多个域名用逗号分隔。未设置时，接口仍只接受 `localhost` 和 `127.0.0.1`。这个白名单只在演示模式生效，不会放宽普通模式的回环限制。不要填写 `*`。
4. 不要配置模型密钥或 `PATCHLOOP_GITHUB_TOKEN`。不要挂载真实仓库、生产数据库或含有密钥的目录。
5. 不要启动 worker，也不要构建 SWE-bench 镜像。演示模式会拒绝所有 `POST`、`PUT`、`PATCH` 和 `DELETE`，但它不是登录系统。不要把私有任务放进演示数据库。

示例：

```bash
PATCHLOOP_DEMO_BIND=0.0.0.0 \
PATCHLOOP_ALLOWED_HOSTS=demo.example.com \
docker compose up --build -d
```

然后由本机的 TLS 代理把 `https://demo.example.com` 转到 `127.0.0.1:8080`。
