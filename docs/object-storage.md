# 对象存储（本地 / S3 兼容）

统一接口的文件存取层：`STORAGE_BACKEND` 选择后端，业务代码不感知后端差异。
本地后端复用 `LocalFileStorage`（路径穿越防护内置）；S3 后端基于 **boto3**
（可选依赖，纯 Python——任何架构可用，含 ARM 板子）。

## 快速开始

```python
from flask_server.module import object_storage

# 写入（content_type 缺省按扩展名推断，兜底 application/octet-stream）
object_storage.put('avatars/1.png', data, content_type='image/png')

# 读取 / 判断 / 删除
data = object_storage.get('avatars/1.png')          # bytes；不存在抛 StorageError
ok = object_storage.exists('avatars/1.png')
object_storage.delete('avatars/1.png')

# 列举（前缀过滤；S3 后端单页最多 1000 条）
keys = object_storage.list('avatars/')

# 预签名 URL（仅 S3 后端；有效期内任何人可下载，适合前端直传/直下）
url = object_storage.presigned_url('avatars/1.png', expires=3600)

# 预签名 PUT URL（仅 S3 后端；客户端凭此 URL 直接上传，不经过服务端中转）
put_url = object_storage.presigned_put_url('uploads/avatar.png', expires=3600,
                                           content_type='image/png')
```

> **预签名 PUT 的 Content-Type 约束**：`content_type` 参与 SigV4 签名——指定时
> 上传方必须携带**完全相同**的 `Content-Type` 头，否则 403 SignatureDoesNotMatch；
> 不指定时上传方也不应设置该头。

key 约定：存储内相对路径（`'/'` 分隔）；反斜杠自动归一、前导斜杠去除、
含 `..` 路径段的 key 一律拒绝（两个后端的安全语义一致）。

## 后端配置

### local（默认）

无需配置——写入项目 `storage/` 目录（`file_saved_path`）。与 `local_file_storage`
共享根目录，二者数据互通。

### s3（AWS S3 / MinIO / 阿里 OSS 等 S3 兼容服务）

```bash
pip install boto3          # 或 pip install ".[s3]"
```

```bash
# .env（MinIO 示例）
STORAGE_BACKEND=s3
S3_ENDPOINT_URL=http://minio:9000
S3_BUCKET=app-files
S3_ACCESS_KEY_ID=minioadmin
S3_SECRET_ACCESS_KEY=minioadmin
S3_REGION=us-east-1          # MinIO 默认区域即可
# S3_ADDRESSING_STYLE=auto   # 默认：自定义端点自动 path-style，AWS 自动 virtual-host
```

| 配置 | 说明 |
|---|---|
| `S3_ENDPOINT_URL` | 自建服务端点（MinIO 等）；留空 = AWS S3 |
| `S3_BUCKET` | 桶名；`s3` 后端必填（缺失时首次使用即报错，不静默） |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` | 凭据；**留空走 boto3 默认凭据链**（IAM 角色 / `~/.aws/credentials` / `AWS_*` 环境变量）——生产部署在 ECS/K8s 上建议用角色而非静态密钥 |
| `S3_REGION` | 区域（默认 `us-east-1`） |
| `S3_ADDRESSING_STYLE` | `auto`（默认）/ `path` / `virtual`。MinIO 等自建端点必须 path-style（bucket 子域名解析不了），auto 已按"自定义端点→path"处理 |

**fail-fast 语义**：`STORAGE_BACKEND=s3` 但 boto3 未安装 / `S3_BUCKET` 未配置时，
首次对象存储操作抛 `StorageError` 并给出明确原因——不会静默写到本地造成
"以为在 S3 实际在本地"的数据去向事故。启动 banner 对"s3 后端缺 bucket"也会告警。

## 后端行为差异

| 行为 | local | s3 |
|---|---|---|
| `delete` 不存在的 key | 抛 `StorageError` | 幂等成功（S3 语义） |
| `presigned_url` | 抛 `StorageError` | 预签名 GET URL（SigV4） |
| `presigned_put_url` | 抛 `StorageError` | 预签名 PUT URL（SigV4；content_type 参与签名） |
| `list` 上限 | 无限制（目录遍历） | 单页 1000 条（S3 API 限制） |
| 空目录 | 可存在 | 无目录概念（key 前缀） |

调用方不应依赖 `delete` 的"不存在"信号（两后端语义不同）。

## 与既有代码的关系

- `examples/controller/file_controller.py` 直接用 `local_file_storage`——简单场景继续可用；
  需要切换后端/预签名时改用 `object_storage`（接口兼容其 save/load/exists 语义）。
- 后端实例按配置指纹缓存（首次使用构建；`local↔s3` 切换或 S3 配置变更自动重建）。
  boto3 客户端构建较重，故不每次重建。
- 进程级单例语义与 db/redis 一致：同进程多 app 共享；多 app 需要不同 S3 配置时
  用多进程部署。

## ARM / 离线部署

boto3 及其全部依赖（botocore/jmespath/s3transfer/python-dateutil/urllib3 等）
都是**纯 Python wheel**（`py3-none-any`），无平台编译——armv7/aarch64 板子直接可用。

离线板子（无外网）启用 S3 后端的步骤：

```bash
# 有网机器：下载 wheel（含依赖闭包）
pip download boto3 -d wheels/          # 自动带上 botocore 等全部传递依赖

# 板子：把 wheels/ 放进部署包后
pip install --no-index --find-links wheels/ boto3
```

板子通常与 MinIO 同内网：`S3_ENDPOINT_URL` 填内网地址（如 `http://192.168.1.10:9000`），
凭据建议用 MinIO 的独立服务账号而非 admin。
