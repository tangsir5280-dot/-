"""生成六张工作表，原始规则与项目判断分别保存。"""
from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter as col
from openpyxl.worksheet.datavalidation import DataValidation

if __package__:
    from .plan import OUT, PLANS, rules
else:
    from plan import OUT, PLANS, rules

NAVY, TEAL, INK = "173553", "086963", "193951"
RISK = {"红": ("FFD8D9", "9B192B"), "橙": ("FFE1C0", "984000"),
        "黄": ("FFF0A6", "755600"), "灰": ("DFE5EB", "414D5B")}
REVIEW = "待复查 已整改 部分整改 仍未关闭 待确认 不适用"
MONEY = '#,##0.00######;[Red](#,##0.00######);0.00'
TIME = 'yyyy-mm-dd hh:mm'


def fill(color):
    return PatternFill("solid", fgColor=color)


def style(c, bg, fg=INK, size=10, bold=False, align="center"):
    c.font = Font(name="微软雅黑", size=size, bold=bold, color=fg)
    c.fill = fill(bg)
    c.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True,
                            indent=1 if align == "left" else 0)


def band(s, row, end, text, title=False):
    s.merge_cells(start_row=row, start_column=1, end_row=row, end_column=end)
    c = s.cell(row, 1, text)
    style(c, NAVY if title else "E3F3F1", "FFFFFF" if title else TEAL,
          15 if title else 10, title, "left")
    s.row_dimensions[row].height = 34 if title else 28


def sheet(w, name, title, note, fields, widths, last, inputs="", header=4, freeze="B5", height=32):
    s = w.create_sheet(name)
    fields = fields.split()
    assert len(fields) == len(widths)
    s.sheet_view.showGridLines = False
    s.sheet_view.zoomScale = 85
    s.sheet_properties.pageSetUpPr.fitToPage = True
    s.page_setup.orientation = "landscape"
    s.page_setup.paperSize = s.PAPERSIZE_A3
    s.page_setup.fitToWidth, s.page_setup.fitToHeight = 1, 0
    s.print_title_rows = f"1:{header}"
    s.sheet_properties.tabColor = TEAL if len(w.sheetnames) <= 4 else NAVY
    s.freeze_panes = freeze
    s.oddFooter.center.text = name + "    &P / &N"
    band(s, 1, len(fields), title, True)
    band(s, 2, len(fields), note)
    s.row_dimensions[header].height = 31
    for j, (label, width) in enumerate(zip(fields, widths), 1):
        s.column_dimensions[col(j)].width = width
        style(s.cell(header, j, label), TEAL if col(j) in inputs else NAVY, "FFFFFF", bold=True)
        for i in range(header + 1, last + 1):
            edit = col(j) in inputs
            style(s.cell(i, j), ("F0F7FF" if i % 2 else "E7F2FF") if edit else
                  ("FFFFFF" if i % 2 else "F2F5F8"), "135699" if edit else INK,
                  align="left" if width >= 24 else "center")
    for i in range(header + 1, last + 1):
        s.row_dimensions[i].height = height
    s.auto_filter.ref = f"A{header}:{col(len(fields))}{last}"
    return s


def choice(s, cells, options):
    dv = DataValidation(type="list", formula1='"' + options.replace(" ", ",") + '"',
                        allow_blank=True, showErrorMessage=True, error="请使用下拉选项。")
    s.add_data_validation(dv)
    dv.add(cells)


def highlight(s, cells, expr, level="红"):
    bg, fg = RISK[level]
    s.conditional_formatting.add(cells, FormulaRule(formula=[expr], fill=fill(bg),
                                 font=Font(color=fg, bold=True)))


def checks(w):
    data = rules()
    s = sheet(w, "100条规则", "投标文件体检  /  逐条审核",
              "蓝底可填。先判适用性，再选检查结果。按有效条款调整风险，所有红项须单人两遍复核，灰项须人工确认。",
              "编号 分组 检查点 依据 默认风险 审核方式 是否适用 检查结果 问题位置 整改建议 复查状态 调整等级 实际风险 采购依据及原文 差异及影响 人工复核",
              [8, 23, 51, 11, 12, 13, 13, 17, 25, 32, 15, 12, 12, 30, 27, 15],
              104, "GHIJKLNOP", freeze="C5", height=47)
    band(s, 3, 16, "来源  docs/bid-check-plan.md · 交付物一    法 法规　政 政策　招 采购文件及更正　评 评分　技 技术　台 平台　内 内部检查")
    for i, row in enumerate(data, 5):
        for j, val in enumerate(row, 1):
            s.cell(i, j, val)
        s[f"G{i}"], s[f"H{i}"] = "待判断", "未检查"
        s[f"M{i}"] = (f'=IF(G{i}<>"适用","",IF(OR(H{i}="未提供",H{i}="需人工确认"),"灰",'
                      f'IF(OR(H{i}="未通过",H{i}="部分响应"),IF(L{i}="",E{i},L{i}),"")))')
    choice(s, "G5:G104", "待判断 适用 不适用")
    choice(s, "H5:H104", "未检查 已通过 未通过 部分响应 未提供 需人工确认 不适用")
    choice(s, "K5:K104", REVIEW)
    choice(s, "L5:L104", "红 橙 黄 灰")
    choice(s, "P5:P104", "待复核 已人工确认 已完成两遍复核")
    for level in RISK:
        highlight(s, "E5:E104", f'$E5="{level}"', level)
        highlight(s, "M5:M104", f'$M5="{level}"', level)
        highlight(s, "H5:H104", f'$M5="{level}"', level)
    highlight(s, "P5:P104", 'AND($M5="红",$P5<>"已完成两遍复核")')
    highlight(s, "G5:H104", 'OR(AND($G5="不适用",$H5<>"不适用"),AND($G5="适用",$H5="不适用"))')
    return list(dict.fromkeys(r[1] for r in data))


def summary(w, groups):
    s = sheet(w, "风险统计", "初审风险统计  /  按实际等级与分组",
              "按规则行计数。未判定、未检查和不适用均不计风险。红项待复核数清零后仍须人工审签。",
              "分组 规则数 红 橙 黄 灰 风险合计 已通过 不适用 待处理 红项待第二遍复核",
              [29, 12, 10, 10, 10, 10, 14, 12, 12, 12, 17], 16, height=28)
    s.auto_filter.ref = None
    for j, (bg, fg) in enumerate(RISK.values(), 3):
        style(s.cell(4, j), bg, fg, bold=True)

    def ref(k):
        return f"'100条规则'!${k}$5:${k}$104"

    for i, group in enumerate(groups, 5):
        s[f"A{i}"] = group
        start = f'=COUNTIFS({ref("B")},$A{i},'
        s[f"B{i}"] = f'=COUNTIF({ref("B")},$A{i})'
        for k in "CDEF":
            s[f"{k}{i}"] = start + f'{ref("M")},{k}$4)'
        s[f"G{i}"] = f"=SUM(C{i}:F{i})"
        s[f"H{i}"] = start + f'{ref("G")},"适用",{ref("H")},"已通过")'
        s[f"I{i}"] = start + f'{ref("G")},"不适用",{ref("H")},"不适用")'
        s[f"J{i}"] = f"=B{i}-SUM(G{i}:I{i})"
        s[f"K{i}"] = f'=C{i}-COUNTIFS({ref("B")},$A{i},{ref("M")},"红",{ref("P")},"已完成两遍复核")'
    for k in "ABCDEFGHIJK":
        s[f"{k}17"] = "全部分组" if k == "A" else f"=SUM({k}5:{k}16)"
        style(s[f"{k}17"], NAVY, "FFFFFF", 11, True)
    s.row_dimensions[17].height = 34
    highlight(s, "K5:K17", "K5>0")
    band(s, 19, 11, "待处理包括适用性未定、结果空白、尚未检查和适用性与结果不一致的规则。")
    band(s, 20, 11, "一项问题可能对应多条规则。报告按问题编号去重，逐项核对数量。这里保留初审记录，复查另记。")


def price(w):
    s = sheet(w, "报价复算", "报价复算  /  同一采购包 · 金额单位为元",
              "蓝底录入。逐行填数量和单价，差额为填报减复算。未指定舍入时保留乘积，按项目规则另核舍入及税费。",
              "清单行号 项目名称 规格型号 单位 数量 单价 填报合价 复算合价 行差额 单价限价 单价比对 原文件及单元格 行状态",
              [16, 24, 17, 12, 16, 19, 19, 19, 19, 19, 17, 25, 17],
              308, "ABCDEFGJL", header=8, freeze="C9", height=28)
    for i in range(9, 309):
        s[f"H{i}"] = f'=IF(COUNT(E{i}:F{i})=2,E{i}*F{i},"")'
        s[f"I{i}"] = f'=IF(COUNT(G{i}:H{i})=2,G{i}-H{i},"")'
        s[f"K{i}"] = f'=IF(COUNT(F{i},J{i})=2,IF(F{i}>J{i},"超限","未超限"),"")'
        s[f"M{i}"] = (f'=IF(COUNTA(A{i}:G{i},J{i},L{i})=0,"",IF(ISNUMBER(H{i}),'
                      f'IF(OR(E{i}<=0,F{i}<=0),"核对非正数","已复算"),"缺数量或单价"))')
        for k in "FGHIJ":
            s[f"{k}{i}"].number_format = MONEY
    for addr, label, value in [
        ("A4", "投标函金额", None), ("A5", "最高限价", None),
        ("A6", "复算合计", '=IF(D4>0,"待补齐",IF(COUNT(H9:H308)=0,"",SUM(H9:H308)))'),
        ("C4", "缺项行数", '=COUNTIF(M9:M308,"缺数量或单价")'),
        ("C5", "投标函减复算", '=IF(COUNT(B4,B6)=2,B4-B6,"")'),
        ("C6", "限价减复算", '=IF(COUNT(B5:B6)=2,B5-B6,"")'),
        ("F4", "投标函比限价", '=IF(COUNT(B4:B5)=2,IF(B4>B5,"超限","未超限"),"待确认")'),
        ("F5", "复算比限价", '=IF(COUNT(B5:B6)=2,IF(B6>B5,"超限","未超限"),"待确认")'),
        ("F6", "报价一致性", '=IF(ISNUMBER(D5),IF(D5=0,"一致","存在差额"),"待确认")')
    ]:
        c = s[addr]
        c.value = label
        style(c, "D9EAEF", bold=True)
        result = s.cell(c.row, c.column + 1, value)
        style(result, "DFEEFF" if value is None else "EFF5F5",
              "135699" if value is None else INK, bold=True)
        if c.column == 1 or addr in ("C5", "C6"):
            result.number_format = MONEY
        s.row_dimensions[c.row].height = 26
    highlight(s, "G4:G6", 'OR(G4="超限",G4="存在差额")')
    highlight(s, "K9:K308", 'K9="超限"')
    highlight(s, "I9:I308", 'AND(ISNUMBER(I9),I9<>0)', "黄")
    highlight(s, "M9:M308", 'AND(M9<>"",M9<>"已复算")', "橙")


def followup(w):
    s = sheet(w, "整改复查", "整改任务单  /  按原问题编号复查",
              "每项问题单列，填写原规则编号和证据位置。复查仅覆盖原问题及关联修改。交付前仅提取当单内容。",
              "问题编号 规则编号 风险 问题位置 整改任务 责任人 优先级 期限 整改状态 复查材料及版本 复查结果 剩余事项 复查人 复查日期",
              [14, 16, 10, 25, 35, 15, 12, 22, 15, 28, 16, 25, 14, 18],
              104, "ABCDEFGHIJKLMN", freeze="C5", height=39)
    for i in range(5, 105):
        s[f"B{i}"].number_format = "@"
        s[f"H{i}"].number_format = TIME
        s[f"N{i}"].number_format = "yyyy-mm-dd"
    for k, options in zip("CGIK", ["红 橙 黄 灰", "P0 P1 P2", "待办 待确认 整改中 已整改", REVIEW]):
        choice(s, f"{k}5:{k}104", options)
    for level in RISK:
        highlight(s, "C5:C104", f'C5="{level}"', level)


def register(w):
    s = sheet(w, "独家冲突登记", "内部台账  /  全项目独家冲突检查",
              "一人统一登记。跨采购包、写标、体检、修改和咨询查重。提示只供筛查，还须人工核实公告、重招、主体和联合体。",
              "原始项目编号 标准化项目编号 唯一性提示 实际投标企业 统一社会信用代码 采购人 标准化项目名称 代理机构 公告链接及公告ID 原项目及重招关系 联合体成员 服务类型 锁定状态 负责人 锁定时间 项目唯一标识 解除时间",
              [25, 24, 23, 26, 27, 22, 29, 22, 30, 24, 24, 19, 15, 14, 22, 23, 22],
              204, "ADEFGHIJKLMNOPQ", freeze="D5")
    for i in range(5, 205):
        for k in "AEJP":
            s[f"{k}{i}"].number_format = "@"
        for k in "OQ":
            s[f"{k}{i}"].number_format = TIME
        key = f"UPPER(CLEAN(A{i}))"
        for char in " 　-－—_【】[]()（）":
            key = f'SUBSTITUTE({key},"{char}","")'
        s[f"B{i}"] = f'=IF(A{i}="","",{key})'
        s[f"C{i}"] = (f'=IF(B{i}="",IF(COUNTA(A{i},D{i}:Q{i})=0,"","请补编号"),'
                      f'IF(SUMPRODUCT(--($B$5:$B$204=B{i}))>1,"重复，暂停接单","未重复，仍须核实"))')
    highlight(s, "A5:C204", '$C5="重复，暂停接单"')
    choice(s, "L5:L204", "定制写标书 人工体检 人工修改 深度咨询")
    choice(s, "M5:M204", "预约 已锁定 审核中 已交付 结束 冲突拒单")
    s = sheet(w, "订单登记", "内部台账  /  首批十单",
              "先核实独家并锁定，再确认订单。记录实付、版本和约定时间。未经单人两遍复核不得发布红色问题。",
              "订单 企业 项目编号 截止时间 套餐 独家检查 收款 首次审核 第二遍复核 状态 采购包 页数 投标版本 实付金额（元） 约定交付时间 实际交付时间 已用复查次数 人工分钟 资料删除或返还记录",
              [9, 26, 24, 22, 19, 15, 14, 13, 13, 18, 14, 10, 15, 18, 22, 22, 17, 14, 30],
              14, "BCDEFGHIJKLMNOPQRS", freeze="C5", height=37)
    for i in range(5, 15):
        s[f"A{i}"] = f"{i - 4:03}"
        for k in "DOP":
            s[f"{k}{i}"].number_format = TIME
        for k in "CK":
            s[f"{k}{i}"].number_format = "@"
        s[f"N{i}"].number_format = MONEY
    choice(s, "E5:E14", " ".join(PLANS))
    choice(s, "F5:F14", "待核实 已锁定 冲突拒单")
    choice(s, "G5:G14", "待付款 已收款 已退款 部分退款")
    choice(s, "J5:J14", "草稿 独家冲突检查 冲突拒单 检查通过 待付款 待资料 待初审 AI处理中 人工审核中 单人两遍复核中 已交付 待客户整改 复查中 已完成 按约删除资料")
    highlight(s, "F5:F14", 'F5="冲突拒单"')


def workbook():
    w = Workbook()
    w.remove(w.active)
    w.calculation.calcMode = "auto"
    w.calculation.fullCalcOnLoad = True
    summary(w, checks(w))
    price(w)
    followup(w)
    register(w)
    return w


def build():
    workbook().save(OUT / "投标体检检查表.xlsx")
