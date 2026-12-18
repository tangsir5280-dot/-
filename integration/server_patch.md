# 标讯雷达本机接入补丁

按附件的 server.py，先备份 data/radar.db，安装依赖并将 bidcheck、toolkit 和 docs 放在 server.py 同级。保持原来的 127.0.0.1 监听。若使用 `python -I server.py`，在下列导入前用 `sys.path.insert(0, BASE)` 加入可信的程序目录。

在 DB 定义后加入

```python
import bidcheck
from bidcheck.http import handle, allow_bid
bidcheck.init(DB)
```

在 H.do_GET **和** H.do_POST 的函数体最前面各加入以下两行。必须早于原来的读取请求体和 json.loads，上传走二进制。

```python
        if handle(self, DB):
            return
```

原有 `if u.path == "/api/bid":` 内，更新 tenders 和启动进程之前加入

```python
            if not allow_bid(self, DB, data):
                return
```

看板渲染每行时用实际行对象 row、操作栏容器 actions 创建入口

```js
const audit = document.createElement("button")
audit.textContent = "投标文件体检"
audit.onclick = () => location.assign("/api/audit/page?id=" + encodeURIComponent(row.id))
actions.append(audit)
```

原写标书点击处理器须补录实际投标方。以下替换原请求部分，保留成功后的看板刷新。

```js
const customer_id = prompt("实际投标企业全称或 ID")
if (!customer_id?.trim()) return
const project_number = prompt("采购项目编号，留空则按标题识别或用采购人和标题")
if (project_number === null) return
const response = await fetch("/api/bid", {
  method: "POST", headers: {"Content-Type":"application/json"},
  body: JSON.stringify({id:row.id, customer_id, project_number})
})
if (!response.ok) return alert((await response.json()).err)
```

从 http://127.0.0.1:8765/ 进入。写标缺客户返回 400，冲突返回 409，均不会更新标讯或排队。启动子进程失败时保留锁，核实后在体检页「有效独家锁」填写原因释放。已有写标业务需按 README 手工补登记。
