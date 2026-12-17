"""在仓库中执行本脚本，覆盖生成五份空白办公模板。"""
from checklist import build
from documents import agreement, collection, quotation, report


if __name__ == "__main__":
    build()
    report()
    collection()
    quotation()
    agreement()
