# 多阶段构建：builder 只安装依赖到独立前缀，最终层仅携带运行时文件，显著减小镜像体积
FROM python:3.12-slim AS builder

WORKDIR /build

# constraints.txt 锁定运行时依赖的具体版本：保证"CI 测的版本"与"镜像里的版本"一致
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt -c constraints.txt \
    && find /install -name '__pycache__' -type d -exec rm -rf {} + \
    && find /install -name '*.pyc' -delete

FROM python:3.12-slim

# 生产预设：关闭 debug、监听 0.0.0.0；开发调试请用 docker-compose.yml（覆盖为 development）
ENV APP_ENV=production

WORKDIR /app

# 仅复制运行时依赖（不包含构建工具链）
COPY --from=builder /install /usr/local

# 复制项目文件
COPY . .

# 清理源码目录中的缓存文件
RUN find /app -name '__pycache__' -type d -exec rm -rf {} + \
    && find /app -name '*.pyc' -delete

# 创建非 root 用户并切换
# 同时预建日志/上传目录并归属 appuser：
#   - 用 named volume 挂载时，Docker 会沿用镜像内目录的属主 → 容器可直接写；
#   - 用 bind mount（如 ./logs:/app/logs）时，宿主目录由 Docker 建成 root:root，
#     容器内 appuser(1000) 写不进去，需要宿主侧 `chown 1000:1000 ./logs`。
RUN useradd -m -u 1000 appuser \
    && mkdir -p /app/logs /app/storage \
    && chown -R appuser:appuser /app
USER appuser

# 暴露端口
EXPOSE 5000

# 健康检查（liveness）：python:3.12-slim 无 curl，用标准库 urllib 探测。
# 用 healthz（进程存活即 200）而非 readyz——依赖（DB/Redis）故障属"就绪"语义，
# 不应据此判定容器失败而触发重启循环。端口跟随 SERVER_PORT（默认 5000）。
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('SERVER_PORT','5000')+'/api/v1/healthz',timeout=3).status==200 else 1)"

# 默认生产入口：waitress WSGI 服务器（单进程多线程，零额外依赖）
# WebSocket 场景请改用: CMD ["python", "server.py"]（Flask-SocketIO，需安装 Flask-SocketIO）
# Linux 生产多进程: CMD ["python", "wsgi_gunicorn.py"]（需安装 gunicorn）
CMD ["python", "wsgi.py"]
