# 哨兵 Sentinel · 网页版
# 纯 Python 标准库，无需第三方依赖；任何支持 Docker 的国内云平台均可直接部署。
FROM python:3.12-slim

WORKDIR /app

# 仅复制运行所需文件（历史报告、测试、缓存不进入镜像）
COPY main.py web.py requirements.txt ./
COPY src ./src
COPY web ./web

# 报告输出目录（容器内可写；如需持久化可在平台侧挂载卷到 /app/data/outputs）
RUN mkdir -p /app/data/outputs

# 云平台通常注入 HOST/PORT；默认监听 0.0.0.0:8000
ENV HOST=0.0.0.0
ENV PORT=8000
EXPOSE 8000

CMD ["python", "web.py"]
