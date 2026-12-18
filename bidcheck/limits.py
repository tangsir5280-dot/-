"""启动时从环境读取单文件字节上限。"""

import os
import sys


def byte_limit(name, default):
    value = int(os.environ.get(name, default))
    if not 0 < value < sys.maxsize:
        raise ValueError(f"{name} 必须为有效的正整数字节数")
    return value


MAX_UPLOAD = byte_limit("BIDCHECK_MAX_UPLOAD_BYTES", 32 * 1024**2)
MAX_PDF = byte_limit("BIDCHECK_MAX_PDF_BYTES", 200 * 1024**2)
