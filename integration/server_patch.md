# 标讯雷达本机接入补丁

按附件的 server.py，先备份 data/radar.db，安装依赖并将 bidcheck、toolkit 和 docs 放在 server.py 同级。保持原来的 127.0.0.1 监听。若使用 `python -I server.py`，在下列导入前用 `sys.path.insert(0, BASE)` 加入可信的程序目录。

在 DB 定义后加入

```python
import bidcheck
from bidcheck.http import FrameProtection, handle, allow_bid
bidcheck.init(DB)
```

将处理器类声明改为 `class H(FrameProtection, BaseHTTPRequestHandler):`，保留原有方法。若原类重写了 `end_headers`，必须经 `super().end_headers()` 结束响应。这样包括原路由、下载和错误在内的响应都会拒绝被嵌入框架。

在 H.do_GET **和** H.do_POST 的函数体最前面各加入以下两行。必须早于原来的读取请求体和 json.loads，上传走二进制。

```python
        if handle(self, DB):
            return
```

将原有 `/api/bid` 分支按下例调整。先完成参数和命令校验，将原来的标讯更新和启动代码移入同步回调。示例中 `update_sql`、`params`、`argv` 需沿用原服务的 SQL、参数和命令列表。保留原启动选项和成功响应，删除原分支重复的更新及启动。

```python
        if u.path == "/api/bid":
            def start(con):
                import subprocess
                if con.execute(update_sql, params).rowcount != 1:
                    raise ValueError("标讯状态不允许写标")
                subprocess.Popen(argv)

            if not allow_bid(self, DB, data, start):
                return
            self.send(200, {"queued": True})
            return
```

回调只使用传入的连接，不能另开写连接、提交、吞掉异常或等待子进程退出。校验不通过须抛出 ValueError 或返回 False。启动是提交前最后一步，启动异常会将标讯修改和锁一起回滚。进程已启动后的运行错误不属于启动失败，需核实进程状态后决定是否人工释放。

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

从 http://127.0.0.1:8765/ 进入。写标缺客户返回 400，冲突返回 409，均不会更新标讯或排队。启动失败返回 500，可以重试。已有写标业务需按 README 手工补登记。
