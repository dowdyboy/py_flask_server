"""对象存储模块：统一接口 + 本地文件系统 / S3 兼容两种后端。

    from flask_server.module import object_storage

    object_storage.put('avatars/1.png', data, content_type='image/png')
    data = object_storage.get('avatars/1.png')
    url = object_storage.presigned_url('avatars/1.png', expires=3600)

后端由 STORAGE_BACKEND 配置选择（首次使用时解析并缓存，配置变化自动重建）：
  - local（默认）：本地文件系统 storage/ 目录，复用 LocalFileStorage 的路径穿越防护；
  - s3：S3 兼容对象存储（AWS S3 / MinIO / 阿里 OSS 等），基于可选依赖 boto3——
    启用需 pip install boto3（或 pip install ".[s3]"），未安装时首次使用即报错（fail-fast，
    不会静默写到本地造成"以为在 S3 实际在本地"的数据去向事故）。

S3 后端要点：
  - S3_ENDPOINT_URL 指向自建服务（如 http://minio:9000）时自动使用 path-style 寻址；
    AWS 默认 virtual-host 寻址（可用 S3_ADDRESSING_STYLE 覆盖）；
  - 凭据留空时 boto3 走默认凭据链（IAM 角色 / ~/.aws/credentials / AWS_* 环境变量）；
  - list() 只返回单页（最多 1000 条）；大前缀请自行分页或换用 SDK。

ARM/离线部署：boto3 及其依赖全部是纯 Python wheel（py3-none-any），任何架构可用，
离线板子按 docs/object-storage.md 的方式把 wheel 放进部署包即可。
"""

import mimetypes
import os
import threading

from ..config import config
from ..util import Logger
from .local_file_storage import local_file_storage


class StorageError(RuntimeError):
    """对象存储操作失败（后端错误 / 配置缺失 / 依赖未安装）"""


def _validate_key(key):
    """校验并归一对象 key。

    - 拒绝空 key；反斜杠归一为正斜杠；去掉前导斜杠（避免产生 '//xxx' 这类空段 key）；
    - 拒绝含 '..' 路径段的 key：S3 的 key 本身是扁平字符串没有穿越问题，但业务 key
      常按路径组织，统一拒绝可让两个后端的安全语义一致（本地后端本就有穿越防护）。
    """
    if not isinstance(key, str) or not key.strip():
        raise StorageError('对象 key 不能为空')
    normalized = key.replace('\\', '/').lstrip('/')
    if not normalized or any(part == '..' for part in normalized.split('/')):
        raise StorageError(f'非法对象 key: {key!r}')
    return normalized


class LocalObjectStorageBackend:
    """本地文件系统后端（复用 local_file_storage：路径穿越防护/目录自动创建均已内置）"""

    def put(self, key, data, content_type=None):
        """写入对象；content_type 对本地后端无意义（仅保持接口一致）"""
        try:
            local_file_storage.save(_validate_key(key), data)
        except ValueError as e:      # 路径穿越被底层拒绝
            raise StorageError(str(e)) from e
        except OSError as e:
            raise StorageError(f'本地存储写入失败: {e}') from e

    def get(self, key):
        try:
            return local_file_storage.load(_validate_key(key))
        except ValueError as e:
            raise StorageError(str(e)) from e
        except FileNotFoundError as e:
            raise StorageError(f'对象不存在: {key}') from e

    def delete(self, key):
        try:
            local_file_storage.delete(_validate_key(key))
        except ValueError as e:
            raise StorageError(str(e)) from e
        except FileNotFoundError as e:
            raise StorageError(f'对象不存在: {key}') from e

    def exists(self, key):
        try:
            return local_file_storage.exists(_validate_key(key))
        except ValueError:
            return False

    def list(self, prefix=''):
        """列出以 prefix 开头的对象 key（相对路径，'/' 分隔）；目录不存在返回 []"""
        root = local_file_storage.root_path
        if not os.path.isdir(root):
            return []
        prefix = _validate_key(prefix) if prefix else ''
        result = []
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, root).replace(os.sep, '/')
                if not prefix or rel.startswith(prefix):
                    result.append(rel)
        return sorted(result)

    def presigned_url(self, key, expires=3600):
        raise StorageError('本地后端不支持预签名 URL（S3 后端提供）')

    def presigned_put_url(self, key, expires=3600, content_type=None):
        raise StorageError('本地后端不支持预签名 URL（S3 后端提供）')


class S3ObjectStorageBackend:
    """S3 兼容后端（boto3；AWS S3 / MinIO 等）。构造即校验配置与依赖，失败抛 StorageError。"""

    def __init__(self, cfg):
        # 配置校验先行（不依赖 boto3 是否安装——配置错误比依赖缺失更可操作）
        if not cfg.s3_bucket:
            raise StorageError('STORAGE_BACKEND=s3 需要配置 S3_BUCKET')
        try:
            import boto3
            from botocore.config import Config as BotoConfig
            from botocore.exceptions import BotoCoreError, ClientError
        except ImportError as e:
            raise StorageError(
                'STORAGE_BACKEND=s3 需要可选依赖 boto3：pip install boto3'
                '（或 pip install ".[s3]"；ARM 离线部署见 docs/object-storage.md）') from e
        addressing = cfg.s3_addressing_style
        if addressing == 'auto':
            endpoint = cfg.s3_endpoint_url or ''
            # 自建端点（MinIO 等）不支持 virtual-host 寻址（bucket 子域名解析不了），
            # 用 path-style；AWS 官方端点保持 virtual-host
            addressing = 'path' if (endpoint and 'amazonaws.com' not in endpoint) else 'virtual'
        kwargs = {
            'region_name': cfg.s3_region,
            # signature_version 显式 s3v4：不指定时 botocore 对预签名 URL 可能落到
            # 已弃用的 SigV2（AWSAccessKeyId/Expires 参数）；MinIO 等兼容实现均支持 s3v4
            'config': BotoConfig(s3={'addressing_style': addressing},
                                 signature_version='s3v4'),
        }
        if cfg.s3_endpoint_url:
            kwargs['endpoint_url'] = cfg.s3_endpoint_url
        if cfg.s3_access_key_id and cfg.s3_secret_access_key:
            kwargs['aws_access_key_id'] = cfg.s3_access_key_id
            kwargs['aws_secret_access_key'] = cfg.s3_secret_access_key
        try:
            self._client = boto3.client('s3', **kwargs)
        except Exception as e:      # 凭据链/配置错误（NoCredentialsError 等）
            raise StorageError(f'S3 客户端初始化失败: {e}') from e
        self._bucket = cfg.s3_bucket
        self._errors = (ClientError, BotoCoreError)

    def _call(self, fn, *, what, **kwargs):
        try:
            return fn(**kwargs)
        except self._errors as e:
            raise StorageError(f'S3 {what} 失败: {e}') from e

    def put(self, key, data, content_type=None):
        key = _validate_key(key)
        if content_type is None:
            content_type = mimetypes.guess_type(key)[0] or 'application/octet-stream'
        self._call(self._client.put_object, what='put',
                    Bucket=self._bucket, Key=key, Body=data, ContentType=content_type)

    def get(self, key):
        key = _validate_key(key)
        resp = self._call(self._client.get_object, what='get', Bucket=self._bucket, Key=key)
        return resp['Body'].read()

    def delete(self, key):
        # S3 语义：删除不存在的 key 也是成功（幂等），与本地后端的 FileNotFoundError 不同——
        # 这是两个后端的已知差异，调用方不应依赖 delete 的"不存在"信号
        self._call(self._client.delete_object, what='delete',
                    Bucket=self._bucket, Key=_validate_key(key))

    def exists(self, key):
        try:
            self._client.head_object(Bucket=self._bucket, Key=_validate_key(key))
            return True
        except self._errors[0] as e:      # ClientError
            code = (e.response or {}).get('Error', {}).get('Code', '')
            if code in ('404', 'NoSuchKey'):
                return False
            raise StorageError(f'S3 exists 失败: {e}') from e
        except self._errors[1] as e:      # BotoCoreError（网络等）
            raise StorageError(f'S3 exists 失败: {e}') from e

    def list(self, prefix=''):
        """列出对象 key（单页，最多 1000 条；Prefix 按 S3 字面前缀匹配）"""
        kwargs = {'Bucket': self._bucket}
        if prefix:
            kwargs['Prefix'] = _validate_key(prefix)
        resp = self._call(self._client.list_objects_v2, what='list', **kwargs)
        return [obj['Key'] for obj in resp.get('Contents', [])]

    def presigned_url(self, key, expires=3600):
        """生成预签名 GET URL（有效期内任何人可下载，适合前端直传/直下场景）"""
        return self._call(self._client.generate_presigned_url, what='presign',
                          ClientMethod='get_object',
                          Params={'Bucket': self._bucket, 'Key': _validate_key(key)},
                          ExpiresIn=int(expires))

    def presigned_put_url(self, key, expires=3600, content_type=None):
        """生成预签名 PUT URL（客户端凭此 URL 直接上传，不经过服务端中转）

        content_type 参与 SigV4 签名：指定时上传方必须携带**完全相同**的
        Content-Type 头，否则签名校验失败（403 SignatureDoesNotMatch）——
        前端直传场景务必保证两端一致；不指定则上传方也不应设置该头。
        """
        params = {'Bucket': self._bucket, 'Key': _validate_key(key)}
        if content_type:
            params['ContentType'] = content_type
        return self._call(self._client.generate_presigned_url, what='presign-put',
                          ClientMethod='put_object', Params=params,
                          ExpiresIn=int(expires))


class ObjectStorage:
    """对象存储门面：按 STORAGE_BACKEND 解析后端（首次使用时构建并缓存）。

    配置指纹变化（如 local→s3、或 S3 端点/桶/凭据变更）时自动重建后端；
    boto3 客户端构建较重，故缓存而非每次调用重建。进程级单例语义与 db/redis 一致：
    同进程多 app 共享（多 app 需要不同 S3 配置时用多进程部署）。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._backend = None
        self._fingerprint = None

    def _resolve(self):
        cfg = config
        backend = cfg.storage_backend
        if backend == 's3':
            # 显式注解：两个分支的元组长度不同（7 元 / 1 元），不注解时 mypy 按首分支推断报错
            fingerprint: tuple = ('s3', cfg.s3_endpoint_url, cfg.s3_bucket, cfg.s3_region,
                           cfg.s3_access_key_id, cfg.s3_secret_access_key,
                           cfg.s3_addressing_style)
        else:
            fingerprint = ('local',)
        if self._backend is not None and self._fingerprint == fingerprint:
            return self._backend
        with self._lock:
            if self._backend is None or self._fingerprint != fingerprint:
                if backend == 's3':
                    self._backend = S3ObjectStorageBackend(cfg)
                else:
                    self._backend = LocalObjectStorageBackend()
                self._fingerprint = fingerprint
                Logger.info(f'object storage backend: {backend}')
        return self._backend

    @property
    def backend_name(self):
        return config.storage_backend

    # ---- 统一接口（委托当前后端） ----

    def put(self, key, data, content_type=None):
        """写入对象。data 为 bytes/bytearray/文件对象（FileStorage 由本地后端原生支持）"""
        return self._resolve().put(key, data, content_type=content_type)

    def get(self, key):
        """读取对象（bytes）；不存在抛 StorageError"""
        return self._resolve().get(key)

    def delete(self, key):
        """删除对象"""
        return self._resolve().delete(key)

    def exists(self, key):
        """对象是否存在（无副作用）"""
        return self._resolve().exists(key)

    def list(self, prefix=''):
        """列出以 prefix 开头的对象 key（S3 后端单页最多 1000 条）"""
        return self._resolve().list(prefix)

    def presigned_url(self, key, expires=3600):
        """预签名 GET URL（仅 S3 后端；本地后端抛 StorageError）"""
        return self._resolve().presigned_url(key, expires=expires)

    def presigned_put_url(self, key, expires=3600, content_type=None):
        """预签名 PUT URL（仅 S3 后端；客户端直传上传）

        content_type 指定时参与签名，上传方必须发送相同的 Content-Type 头。
        """
        return self._resolve().presigned_put_url(key, expires=expires,
                                                 content_type=content_type)


# 进程级单例（与 local_file_storage/tcp_server 等同风格；配置变化自动重建后端）
object_storage = ObjectStorage()
