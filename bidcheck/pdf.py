"""保守读取普通 PDF 的 Tj/TJ 文本层。仅支持直接对象、无压缩或 Flate 流。"""

import re
import zlib

from . import limits

MAX_STREAM = 8 * 1024**2
REF = rb"(\d+)\s+\d+\s+R\b"
STRING = rb"<[0-9a-fA-F\s]+>|\((?:\\.|[^()\\])*\)"


def stream(obj, remaining):
    head, sep, body = obj.partition(b"stream")
    if not sep:
        return b""
    body = body.lstrip(b"\r\n").split(b"endstream", 1)[0]
    if b"/Filter" in head:
        if b"/FlateDecode" not in head:
            return b""
        decoder = zlib.decompressobj()
        # zlib 的 max_length=0 表示不限，最多多取一字节判定超限。
        remaining = min(MAX_STREAM, remaining)
        body = decoder.decompress(body, remaining + 1)
        if len(body) <= remaining and not decoder.eof:
            raise ValueError("PDF 流不完整")
    if len(body) > remaining:
        raise ValueError("PDF 解压超限，需人工核对")
    return body


def cmap(raw):
    mapping = {}
    for kind, block in re.findall(rb"beginbf(char|range)(.*?)endbf\1", raw, re.S):
        tokens = re.findall(rb"<([0-9a-fA-F]+)>", block)
        step = 2 if kind == b"char" else 3
        if b"[" in block:
            continue
        for i in range(0, len(tokens) - step + 1, step):
            first = int(tokens[i], 16)
            last = first if step == 2 else int(tokens[i + 1], 16)
            start = int(tokens[i + step - 1], 16)
            if len(mapping) + last - first > 65536 or start + last - first > 0x10FFFF:
                continue
            for code in range(first, last + 1):
                mapping[code.to_bytes(len(tokens[i]) // 2, "big")] = chr(start + code - first)
    return mapping


def decode(token, mapping):
    if token.startswith(b"<"):
        raw = bytes.fromhex(token[1:-1].decode())
    else:
        raw = re.sub(rb"\\([()\\])", rb"\1", token[1:-1])
    if mapping:
        width = len(next(iter(mapping)))
        if width:
            return "".join(mapping.get(raw[i : i + width], "�") for i in range(0, len(raw), width))
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", "replace")
    if raw.isascii() and b"\0" not in raw:
        return raw.decode()
    return raw.decode("utf-16-be", "replace")


def pages(data):
    objects = dict(re.findall(rb"(\d+)\s+\d+\s+obj\b(.*?)endobj", data, re.S))
    if not objects or b"/Encrypt" in data or b"/ObjStm" in data:
        raise ValueError("不支持该 PDF 结构，请转为可读文档")
    remaining = limits.MAX_PDF

    def read_stream(key):
        nonlocal remaining
        data = stream(objects[key], remaining)
        remaining -= len(data)
        return data

    seen = set()

    def walk(key, resources=b""):
        if key in seen or len(seen) > 2000:
            raise ValueError("PDF 页树异常")
        seen.add(key)
        obj = objects[key]
        ref = re.search(rb"/Resources\s*" + REF, obj)
        if ref:
            resources = objects[ref[1]]
        elif b"/Resources" in obj:
            resources = obj
        children = re.search(rb"/Kids\s*\[(.*?)\]", obj, re.S)
        if children:
            for child in re.findall(REF, children[1]):
                yield from walk(child, resources)
        else:
            yield obj, resources

    root = next(
        (
            re.search(rb"/Pages\s*" + REF, o)
            for o in objects.values()
            if re.search(rb"/Type\s*/Catalog\b", o)
        ),
        None,
    )
    if not root:
        raise ValueError("找不到 PDF 页树")
    maps = {}
    for obj, resources in walk(root[1]):
        fonts = {}
        font_ref = re.search(rb"/Font\s*" + REF, resources)
        if font_ref:
            resources = objects[font_ref[1]]
        for name, key in re.findall(rb"/([\w.+-]+)\s+" + REF, resources):
            ref = re.search(rb"/ToUnicode\s*" + REF, objects.get(key, b""))
            if ref:
                if ref[1] not in maps:
                    maps[ref[1]] = cmap(read_stream(ref[1]))
                fonts[name] = maps[ref[1]]
        contents = re.search(rb"/Contents\s*(\[.*?\]|" + REF + rb")", obj, re.S)
        lines = []
        font = {}
        for key in re.findall(REF, contents[1] if contents else b""):
            for block in re.findall(rb"BT\b(.*?)\bET", read_stream(key), re.S):
                line = []
                for match in re.finditer(
                    rb"/([\w.+-]+)\s+[\d.]+\s+Tf|(\[.*?\]|"
                    + STRING
                    + rb")\s*T[jJ]|\b(?:Td|TD|Tm)\b|T\*",
                    block,
                    re.S,
                ):
                    if match[1]:
                        font = fonts.get(match[1], {})
                    elif match[2]:
                        line.extend(decode(t, font) for t in re.findall(STRING, match[2], re.S))
                    elif line:
                        lines.append("".join(line))
                        line = []
                lines.append("".join(line))
        yield "\n".join(lines).strip()
