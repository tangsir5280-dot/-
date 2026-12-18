"""按方案第四至六部分生成可编辑的中文表单、报告、报价及协议。"""
from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

if __package__:
    from .plan import OUT, ARTICLES, BANNED, CONSENT, MATERIALS, PRICES, rows
else:
    from plan import OUT, ARTICLES, BANNED, CONSENT, MATERIALS, PRICES, rows

NAVY, TEAL = "213F5D", "006B65"
TINT = {"红": "FADADB", "橙": "FFE3C4", "黄": "FFF0B8", "灰": "DEE6EC"}
FONT = "微软雅黑"


def tag(name, **attrs):
    node = OxmlElement("w:" + name)
    for key, val in attrs.items():
        node.set(qn("w:" + key), str(val))
    return node


def run(p, text, size=10.5, color="233B50", bold=False):
    r = p.add_run(text)
    r.font.name = FONT
    r._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), FONT)
    r.font.size, r.bold = Pt(size), bold
    r.font.color.rgb = RGBColor.from_string(color)
    return r


def para(d, text, size=10.5, color="233B50", bold=False, before=4, after=3):
    p = d.add_paragraph()
    f = p.paragraph_format
    f.space_before, f.space_after = Pt(before), Pt(after)
    f.line_spacing = 1.16
    run(p, text, size, color, bold)
    return p


def heading(d, text, page=False, title=False):
    p = d.add_paragraph(style="Title" if title else "Heading 1")
    f = p.paragraph_format
    f.page_break_before = page
    f.space_before = Pt(0 if page or title else 10)
    f.space_after, f.line_spacing = Pt(6), 1.08
    run(p, text, 22 if title else 14, "000000", True)


def start(title, label):
    d = Document()
    d.core_properties.author = "标讯雷达"
    d.core_properties.title = title
    sec = d.sections[0]
    sec.page_width, sec.page_height = Cm(21.59), Cm(27.94)
    sec.left_margin = sec.right_margin = Cm(1.9)
    sec.top_margin = sec.bottom_margin = Cm(1.85)
    sec.header_distance = sec.footer_distance = Cm(.8)
    for name in ("Title", "Heading 1", "Normal"):
        st = d.styles[name]
        st.font.name = FONT
        st.font.color.rgb = RGBColor.from_string("000000")
        st.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), FONT)
        for border in st.element.xpath("./w:pPr/w:pBdr"):
            border.getparent().remove(border)
    run(sec.header.paragraphs[0], "标讯雷达     /     广告行业投标审核服务", 9, "000000", True)
    p = sec.footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run(p, label + "      /      第 ", 9, "536779")
    p._p.append(tag("fldSimple", instr="PAGE"))
    run(p, " 页", 9, "536779")
    heading(d, title, title=True)
    return d


def table(d, heads, data, widths, *, size=10, pad=55, center=(), featured=None):
    t = d.add_table(rows=0, cols=len(widths))
    t.autofit = False
    pr = t._tbl.tblPr
    borders = tag("tblBorders")
    for side in ("top", "bottom", "left", "right", "insideH", "insideV"):
        borders.append(tag(side, val="single", sz=5, color="D9D9D9"))
    pr.append(borders)
    mar = tag("tblCellMar")
    for side in ("top", "bottom", "left", "right"):
        mar.append(tag(side, w=pad if side in ("top", "bottom") else 88, type="dxa"))
    pr.append(mar)
    for c, width in zip(t.columns, widths):
        c.width = Cm(17.7 * width / sum(widths))
    for i, vals in enumerate([heads] + data):
        assert len(vals) == len(widths), vals
        row = t.add_row()
        rp = row._tr.get_or_add_trPr()
        rp.append(tag("cantSplit"))
        if not i:
            rp.append(tag("tblHeader"))
        for j, (c, text) in enumerate(zip(row.cells, vals)):
            c.width = t.columns[j].width
            c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            bg = ("FFFFFF" if i % 2 else "F3F7F9") if i else NAVY
            if j == featured:
                bg = "DDF3EF" if i else TEAL
            if j == 0 and text in TINT:
                bg = TINT[text]
            c._tc.get_or_add_tcPr().append(tag("shd", fill=bg))
            p = c.paragraphs[0]
            p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.03
            if not i or j in center:
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            fg = "FFFFFF" if not i else TEAL if j == featured else "21394D"
            run(p, text, 13 if i == 1 and featured is not None else size, fg,
                not i or j == featured or (i == 1 and featured is not None))


def save(d, name):
    d.save(OUT / (name + ".docx"))


def quotation():
    d = start("广告标书体检服务报价单", "按采购包计价")
    para(d, "主推标准版　499 元／采购包　｜　200 页以内，逐行复算报价，含一次修改后复查。", 11, TEAL, True)
    table(d, ["服务内容", "基础版", "标准版　主推", "深度版"],
          [["包含" if x == "✓" else "不含" if x == "—" else x for x in row] for row in PRICES],
          [27, 16, 24, 33], size=9.4, pad=32, center=(1, 2, 3), featured=2)
    heading(d, "计价与交付确认")
    para(d, "每个采购包单独计价。页数包括投标文件和独立证明附件，重复文件只计一次，常规采购文件不计页数。报价表、图纸或大量扫描件先确认工作量，多包另议，超页和升级须经您确认后收费。", 9.6)
    para(d, "标准版、深度版的初审时效及服务边界为试运营建议。独家检查通过、确认订单、付清费用、资料完整可读且服务方确认开审后开始计时。具体交付时间以双方确认为准。", 9.6)
    para(d, "含税口径【填写】　发票类型【填写】　开票主体【填写】　联系方式【填写】", 9.6, TEAL, True)
    para(d, "同一采购项目跨包只服务一家投标方。资料保密，不伪造材料，不出售个人信息，不承诺中标。", 9.3)
    save(d, "报价单")


def collection():
    d = start("广告标书体检客户资料收集表", "客户资料收集表   仅限本次委托使用")
    heading(d, "第一阶段　项目独家冲突检查")
    para(d, "请先只提交本页。我们将核对实际投标单位、采购项目和历史服务记录。冲突检查通过并收到确认前，请勿发送完整标书或证明附件。", 11, TEAL, True)
    table(d, ["登记项目", "请替换【】内文字并勾选适用项"], [
        ["委托企业", "【企业全称】　统一社会信用代码【填写】"],
        ["企业联系人", "【姓名】　联系电话或企业微信【填写】"],
        ["委托身份", "实际投标单位　□ 是　□ 否　　受托人已获授权　□ 是　□ 否　□ 不适用"],
        ["实际投标企业", "【企业全称】"],
        ["联合体", "□ 是　□ 否　　成员【如有请列明】"],
        ["采购项目", "项目名称【填写】　项目编号【填写】"],
        ["采购人及代理机构", "采购人【填写】　代理机构【填写】"],
        ["公告信息", "省市【填写】　公开采购公告链接【填写】"],
        ["采购方式及范围", "采购方式【填写】　采购包编号【填写】"],
        ["投标截止时间", "【年　月　日　时　分】"],
        ["重新采购或二次招标", "□ 是　□ 否　　原项目编号【如有请填写】"],
        ["本项目既有服务", "标讯雷达定制写标书　□ 有　□ 无　　历史体检订单　□ 有　□ 无"],
        ["其他授权代理服务商", "□ 有　□ 无　　【如有请说明】"],
        ["预计工作量", "投标文件【　】页　报价清单【　】行　图纸 □ 有 □ 无　检测报告 □ 有 □ 无"],
        ["意向套餐", "□ 基础版 199 元　　□ 标准版 499 元　　□ 深度版 999 元"],
        ["希望收到报告的时间", "【年　月　日　时　分】"],
    ], [25, 75], pad=80)
    heading(d, "预约确认")
    for line in ("本次提交的信息真实准确。", "同意服务方使用本页信息开展项目独家冲突检查。",
                 "冲突检查通过前不提交完整投标文件。"):
        para(d, "□  " + line)
    para(d, "委托方确认人【填写】　　　　　　　　　　　日期【年　月　日】", bold=True)
    heading(d, "第二阶段　完整资料提交清单", True)
    para(d, "仅在收到独家检查通过通知并完成授权后，按约定安全渠道提交。请标明版本、日期和缺失项，复查时附上原问题编号与修改位置。", 10, TEAL, True)
    table(d, ["序号", "文件", "提交要求", "提交状态及版本"],
          [r + ["□ 已交【　】"] for r in MATERIALS], [8, 40, 33, 19], pad=40, size=9.6, center=(0, 3))
    para(d, "未交或不适用的序号及原因【填写】　　当前投标文件版本【填写】", 10)
    heading(d, "禁止提交清单")
    for i in range(0, 8, 2):
        para(d, f"{i+1}. {BANNED[i]}。　{i+2}. {BANNED[i+1]}。", 10, before=2)
    para(d, "请遮盖与本次审核无关的敏感信息。若资料涉及国家秘密或禁止外部处理，请勿上传。", 10, TEAL, True)
    heading(d, "投标文件审核授权及保密确认书", True)
    para(d, "委托方【全称】　　　　服务方【全称】　　　　订单编号【填写】")
    para(d, "项目名称【填写】　　　项目编号【填写】　　　采购包【填写】")
    for line in CONSENT:
        para(d, line, 10.3, before=3, after=2)
    heading(d, "数据处理与授权范围")
    table(d, ["事项", "双方确认的安排"], [
        ["处理清单", "□ 无第三方　□ 涉及第三方，服务商及服务类型【填写】"],
        ["目的与权限", "处理目的、文件类别、范围和授权人员【填写】"],
        ["留存与安全", "保存期限、安全措施、删除或返还方式【填写】"],
        ["联系与通知", "数据事件通知方式及双方联系人【填写】"],
    ], [22, 78], size=10)
    para(d, "□ 已阅读并同意以上内容　　□ 已确认第三方数据处理清单及授权范围（如适用）", 10)
    para(d, "委托方确认人【签署】　　　服务方确认人【签署】　　　日期【年　月　日】", bold=True)
    save(d, "客户资料收集表")


def agreement():
    d = start("广告标书体检服务协议", "服务协议   双方留存")
    para(d, "委托方【全称】　　　　　　服务方【全称】　　　　　　订单编号【填写】", bold=True)
    table(d, ["订单要素", "双方填写并确认"], [
        ["项目及采购包", "项目名称【填写】　项目编号【填写】　采购包【填写】"],
        ["审核资料", "文件版本【填写】　页数【填写】　资料清单【附件名称及版本】"],
        ["套餐与费用", "□ 基础版 199 元　□ 标准版 499 元　□ 深度版 999 元　合计【　】元"],
        ["收款及开票", "付款方式【填写】　含税口径【填写】　发票类型及开票主体【填写】"],
        ["交付安排", "投标截止【日期时间】　初审交付【日期时间】　复查截止【日期时间】"],
        ["交付内容", "【按报价单列明交付物及范围】　接收人及安全交付方式【填写】"],
        ["工作量结算", "中途终止时已完成工作量的确认及结算方法【事先约定】"],
    ], [21, 79], size=9.7)
    for i, (name, body) in enumerate(ARTICLES, 1):
        heading(d, name, page=i == 5)
        if i == 5:
            table(d, ["情况", "处理方式"], rows(body), [39, 61], size=9.6, pad=41)
        elif i == 7:
            para(d, "双方按《投标文件审核授权及保密确认书》约定的目的、文件类别、期限、授权人员、外部处理服务商、删除方式和事件通知安排处理资料。委托方有权监督并要求按约返还或删除，服务方按约落实保密、安全措施和事件通知。", 10)
            para(d, body.split("\n\n")[-1] + "服务方不出售个人信息。", 10)
        else:
            content = body.replace("> ", "").replace("\n>\n", "\n\n").replace("- ", "")
            if i == 2:
                content = content.split("服务不包含")[0].strip() + "\n\n服务不包含" + "、".join(
                    line[2:].rstrip("。") for line in body.splitlines() if line.startswith("- ")) + "。"
            if i == 3:
                content = content.replace("开始计算：\n\n", "开始计算。\n\n").replace("。\n", "。").replace("。1.", "。\n\n1.")
            if i == 4:
                content = "基础版不含免费复查。" + content.replace("\n", "")
            if i == 8:
                content += "此约定跨采购包执行，也覆盖同项目的深度咨询。"
            for line in content.split("\n\n"):
                if line.strip():
                    para(d, line.strip(), 10.3, before=2, after=2)
    para(d, "委托方签字或盖章【签署】　　　　　　　　服务方签字或盖章【签署】", bold=True, before=13)
    para(d, "日期【年　月　日】　　　　　　　　　　　日期【年　月　日】")
    save(d, "服务协议")


def report():
    d = start("投标文件体检报告", "投标文件体检报告   仅限委托方使用")
    para(d, "【项目名称】", 18, TEAL, True, before=26, after=14)
    para(d, "委托单位【全称】　　　报告编号【填写】　　　报告日期【填写】", 11)
    para(d, "服务套餐【版本及价格】　审核版本【填写】　报告性质【初审或复查】", 11)
    para(d, "审核人【填写】　两遍确认时间【填写】　　　　　保密等级　仅限委托方使用", 11, after=22)
    heading(d, "01　项目概况")
    table(d, ["项目", "以最终有效文件为准"], [
        ["项目名称及编号", "【名称】　【编号】"],
        ["采购人及代理机构", "【采购人】　【代理机构】"],
        ["采购方式及评审方式", "【采购方式】　【评审方式】"],
        ["合同包及采购数量", "【包号】　【数量及计量单位】"],
        ["预算及最高限价", "预算【　】元　最高限价【　】元　分项限价【填写】"],
        ["保证金", "【金额、形式及期限，或不适用】"],
        ["递交要求", "【截止日期及时间】　【递交地点或平台及方式】"],
        ["联合体及中小企业", "【是否接受联合体】　【是否专门面向中小企业】"],
        ["主要需求", "【标的类别、采购范围及主要成果】"],
        ["公开依据", "【公告链接、有效更正与澄清、发布日期及版本】"],
    ], [29, 71], pad=105)
    heading(d, "02　审核资料及范围", True)
    para(d, "本次依据【有效采购文件及版本】对照检查【投标版本】。审核范围为【按套餐列明实际审核项】。")
    table(d, ["文件类别", "文件名与版本", "页数或份数", "收件及审核状态"],
          [[x, "【填写】", "【填写】", "【填写】"] for x in
           ("采购文件及更正", "商务资格", "技术方案及图纸", "业绩和其他证明", "报价文件及原表")],
          [25, 29, 18, 28], pad=75)
    para(d, "投标文件共【　】页，可读【　】页。未读页码、缺失附件及影响【填写】。")
    para(d, "未收到资料【填写】。未覆盖事项及外部状态【按套餐列明，注明未验证事项】。")
    heading(d, "03　风险总览")
    table(d, ["风险", "问题数", "可能影响", "处理要求"],
          [[x, "【　】", y, z] for x, y, z in [
              ("红", "资格、符合性、投标有效性或递交", "优先整改，单人两遍复核"),
              ("橙", "评分或证明充分性", "提交前尽量补齐"),
              ("黄", "格式、一致性或履约表达", "核实并统一"),
              ("灰", "证据不足、规则冲突或状态未知", "人工确认，不作通过处理"),
              ("合计", "【按问题编号去重】", "【核对四类合计】")]],
          [12, 15, 43, 30], pad=77, center=(0, 1))
    para(d, "审核结论【说明当前版本的主要风险、是否建议暂缓递交及判断依据】", 11, TEAL, True, before=12)
    heading(d, "优先整改事项")
    for i in range(1, 4):
        para(d, f"{i}.  【问题编号、具体动作、责任人及完成时点】")
    para(d, "红色表示可能存在重大风险，最终审查结论由有权机构作出。", 10)
    for n, (key, label, note) in enumerate([
        ("红", "红色风险明细", "【条款有效性、替代或豁免条件、优先级及单人两遍复核记录】"),
        ("橙", "橙色风险明细", "【评分要求、待补的真实证明材料及对应评分项】"),
        ("黄", "黄色风险明细", "【应统一的文件、字段及同步修改位置】"),
        ("灰", "灰色待确认事项", "【未验证原因、人工确认路径及客户动作】"),
    ], 4):
        heading(d, f"0{n}　{label}", page=n == 4)
        table(d, ["等级", "问题编号及规则", "采购依据", "投标位置", "差异及影响"],
              [[key, "【问题编号】\n【规则编号】", "【文件、页码、条款及原文】",
                "【版本、页码或单元格】", "【现状、证据及可能影响】"]],
              [10, 21, 25, 20, 24], center=(0,), pad=65)
        para(d, "整改建议【填写】　　复查材料【填写】　　人工复核【人员及结果】", 10)
        para(d, note, 10, TEAL)
    heading(d, "08　报价复算表", True)
    para(d, "采购包【填写】　报价文件及版本【填写】　费用及税费口径【填写】　舍入规则【填写】")
    table(d, ["分项及位置", "单位", "数量", "单价（元）", "填报合价（元）", "复算合价（元）"],
          [["【填写】"] + ["【　】"] * 5 for _ in range(3)], [23, 10, 11, 16, 20, 20], pad=65)
    table(d, ["核对项", "结果及依据"], [
        ["最高限价及分项限价", "【总限价及分项限价，注明条款】"],
        ["投标函金额与复算合计", "投标函【　】元　　明细复算【　】元"],
        ["填报减复算", "【　】元　　报价一致性【填写】"],
        ["限价减复算", "【　】元　　投标函、明细及分项超限情况【填写】"],
        ["修正及异常低价风险", "【适用规则、核验结果及需补充的真实成本证明】"],
    ], [32, 68], pad=62)
    para(d, "整改说明【填写应同步核实的报价文件和成本项目】。最终商业报价由委托方决定。", 10)
    heading(d, "09　客户整改任务单")
    table(d, ["问题编号", "任务及复查材料", "建议责任人", "优先级", "期限", "状态"],
          [["【填写】", "【填写】", "【填写】", "【　】", "【填写】", "【填写】"] for _ in range(4)],
          [15, 32, 16, 12, 13, 12], pad=73)
    para(d, "评分材料补充清单【对应评分项、缺失证明、需补页码及签章】")
    para(d, "复查次数【　】　提交期限【填写】　提交方式【填写】　请附修改版本、原问题编号及修改说明。")
    heading(d, "10　最终递交前确认", True)
    for item in ["已核实最新采购文件及更正，授权委托书已正确签署。",
                 "资格材料及承诺真实完整，保证金已按规定提交。",
                 "采购范围已完整响应，各处报价一致，签字、盖章及电子签章已完成。",
                 "已核对纸质文件数量与密封，或电子文件分册、加密、容量和上传要求。",
                 "已安排递交人员、备用时间及解密，委托方已自行确认递交成功并保存回执。"]:
        para(d, "□  " + item, before=2)
    heading(d, "11　复查结果")
    para(d, "第【　】次复查　整改版本【填写】　复查日期【填写】　复查人【填写】")
    table(d, ["风险", "初审数量", "已整改", "仍未关闭"],
          [[key, "【　】", "【　】", "【　】"] for key in [*TINT, "合计"]],
          [20, 26, 26, 28], center=(0, 1, 2, 3), pad=64)
    para(d, "剩余事项【原问题编号、复查证据、未关闭原因和后续动作】", before=10)
    para(d, "复查结论【说明原问题及关联修改的核实范围、结果与待确认事项】")
    heading(d, "12　免责声明")
    para(d, "本报告依据委托方提供的材料及已获取的公开信息形成，仅提供投标文件检查和整改建议。报告不代替采购人、采购代理机构或评审委员会的审查结论，不构成中标承诺或投标有效性保证。")
    save(d, "投标体检报告模板")
