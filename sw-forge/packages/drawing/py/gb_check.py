# -*- coding: utf-8 -*-
"""
国标标注文本核查（纯文本 / 零第三方依赖）。

定位：给 sw-forge 的出图流程补一道"文字层截止校验"——只判那些**不看几何也能
判死**的国标错误：公差带极限偏差写错、引用了已换版的标准号、孔与螺纹公差混写、
材料牌号与铸件工艺矛盾、键槽尺寸不合表、基准字母与剖切字母重名、硬度写法、
尺寸语法/前缀、旧硬度代号、调质与高 HRC 矛盾、粗糙度句式歧义、GD&T 误加 Φ、
盲螺孔底孔深度矛盾、极限偏差上下颠倒、粗糙度附加参数单用、旧“其余”注法、
乱码/缺字占位符、剖切符号与剖视图标题配对、GD&T 框引用未声明基准。

刻意不做的部分：文字压线、线宽分层、粗糙度符号朝向、剖面线倾角——这些要真实矢量
图元，在 SolidWorks 导出的 PDF 上测不准（实测 g18 一张图报 7 条压线、三张图
`thick_lines` 全为 0、`roughness_symbols_detected` 全为 0），硬接只会把真问题淹掉。

来源与许可
----------
规则与查表数值移植自 GitHub `zxc252257911-ui/gb-drawing-kit`（MIT）：
`scripts/gb_audit.py` 的 `_check_shared_text_syntax` 等文本规则、
`scripts/gb_templates.py` 的 `GB_ISO_IT_TABLE` / `GB_ISO_SIZE_BANDS` /
`GB_ISO_FUND_DEV` / `GB_KEYWAY_TABLE`。数值已逐条与原表交叉核对。

本文件的差异（本地适配，均为刻意）：
  1. 不引 ezdxf / matplotlib / pymupdf / numpy，只吃字符串，任何 Python 3.8+ 可跑；
  2. 删掉全部几何/版面规则，只留 20 类能确定性判定的纯文字/声明规则；
  3. 查不到就沉默：超出表范围（>315 mm、未收录公差带）一律不报，绝不猜；
  4. 换版年号只写有把握的，没把握的只说"已换版"，不编年份。
"""

from __future__ import annotations

import re

# ======================================================== 一、国标查表
#

# GB/T 1800.2-2020（ISO 286-2）尺寸分段，区间前不含后含 (d_lo, d_hi]，单位 mm
GB_ISO_SIZE_BANDS = [
    (0.0, 3.0), (3.0, 6.0), (6.0, 10.0), (10.0, 18.0), (18.0, 30.0),
    (30.0, 50.0), (50.0, 80.0), (80.0, 120.0), (120.0, 180.0),
    (180.0, 250.0), (250.0, 315.0),
]

# 标准公差数值（μm），行=IT 等级，列=上面的尺寸分段
GB_ISO_IT_TABLE = {
    5: [4, 5, 6, 8, 9, 11, 13, 15, 18, 20, 23],
    6: [6, 8, 9, 11, 13, 16, 19, 22, 25, 29, 32],
    7: [10, 12, 15, 18, 21, 25, 30, 35, 40, 46, 52],
    8: [14, 18, 22, 27, 33, 39, 46, 54, 63, 72, 81],
    9: [25, 30, 36, 43, 52, 62, 74, 87, 100, 115, 130],
    10: [40, 48, 58, 70, 84, 100, 120, 140, 160, 185, 210],
    11: [60, 75, 90, 110, 130, 160, 190, 220, 250, 290, 320],
}

# 轴的基本偏差（μm）：f/g 给上偏差 es，k/m/n 给下偏差 ei（仅 IT5~IT7 使用 k/m/n）
GB_ISO_FUND_DEV = {
    "f": [-6, -10, -13, -16, -20, -25, -30, -36, -43, -50, -56],
    "g": [-2, -4, -5, -6, -7, -9, -10, -12, -14, -15, -17],
    "k_fine": [0, 1, 1, 1, 2, 2, 2, 3, 3, 4, 4],
    "m_fine": [2, 4, 6, 7, 8, 9, 11, 13, 15, 17, 20],
    "n_fine": [4, 8, 10, 12, 15, 17, 20, 23, 27, 31, 34],
}

# GB/T 1095-2003 / GB/T 1096-2003 普通平键及键槽剖面（(d_lo, d_hi]）
GB_KEYWAY_TABLE = [
    (6.0, 8.0, {"b": 2.0, "h": 2.0, "t1": 1.2, "t2": 1.0, "t1_tol": 0.1}),
    (8.0, 10.0, {"b": 3.0, "h": 3.0, "t1": 1.8, "t2": 1.4, "t1_tol": 0.1}),
    (10.0, 12.0, {"b": 4.0, "h": 4.0, "t1": 2.5, "t2": 1.8, "t1_tol": 0.1}),
    (12.0, 17.0, {"b": 5.0, "h": 5.0, "t1": 3.0, "t2": 2.3, "t1_tol": 0.1}),
    (17.0, 22.0, {"b": 6.0, "h": 6.0, "t1": 3.5, "t2": 2.8, "t1_tol": 0.1}),
    (22.0, 30.0, {"b": 8.0, "h": 7.0, "t1": 4.0, "t2": 3.3, "t1_tol": 0.2}),
    (30.0, 38.0, {"b": 10.0, "h": 8.0, "t1": 5.0, "t2": 3.3, "t1_tol": 0.2}),
    (38.0, 44.0, {"b": 12.0, "h": 8.0, "t1": 5.0, "t2": 3.3, "t1_tol": 0.2}),
    (44.0, 50.0, {"b": 14.0, "h": 9.0, "t1": 5.5, "t2": 3.8, "t1_tol": 0.2}),
    (50.0, 58.0, {"b": 16.0, "h": 10.0, "t1": 6.0, "t2": 4.3, "t1_tol": 0.2}),
    (58.0, 65.0, {"b": 18.0, "h": 11.0, "t1": 7.0, "t2": 4.4, "t1_tol": 0.2}),
    (65.0, 75.0, {"b": 20.0, "h": 12.0, "t1": 7.5, "t2": 4.9, "t1_tol": 0.2}),
    (75.0, 85.0, {"b": 22.0, "h": 14.0, "t1": 9.0, "t2": 5.4, "t1_tol": 0.2}),
    (85.0, 95.0, {"b": 25.0, "h": 14.0, "t1": 9.0, "t2": 5.4, "t1_tol": 0.2}),
    (95.0, 110.0, {"b": 28.0, "h": 16.0, "t1": 10.0, "t2": 6.4, "t1_tol": 0.2}),
]

_ISO_ZONE_RE = re.compile(r"^(JS|js|[Hhfgkmn])(\d{1,2})$")


def _band_index(d_mm):
    """返回尺寸所在分段下标；超出 (0, 315] 返回 None（不猜）。"""
    for idx, (d_lo, d_hi) in enumerate(GB_ISO_SIZE_BANDS):
        if d_lo < d_mm <= d_hi:
            return idx
    return None


def _fmt_mm(dev_um):
    """微米偏差 -> (毫米数值, 带符号字符串)。零写 '0'，半微米去尾零。"""
    if abs(dev_um) < 1e-9:
        return 0.0, "0"
    val = dev_um / 1000.0
    sign = "+" if val > 0 else "-"
    if abs(abs(dev_um) - round(abs(dev_um))) > 1e-4:
        text = ("%.4f" % abs(val)).rstrip("0").rstrip(".")
    else:
        text = "%.3f" % abs(val)
    return round(val, 4), sign + text


def lookup_iso_tol(zone, d_mm):
    """按 GB/T 1800.2-2020 查极限偏差。

    收录范围（照原表）：孔 H6~H11、JS6~JS11；轴 h5~h11、js5~js11、f7/f8、
    g6、k5/k6/k7、m6、n6。范围外抛 ValueError，调用方应吞掉当作"不判"。
    """
    match = _ISO_ZONE_RE.match(str(zone or "").strip())
    if not match:
        raise ValueError("不支持的公差带写法：%r" % (zone,))
    letter, grade = match.group(1), int(match.group(2))
    if grade not in GB_ISO_IT_TABLE:
        raise ValueError("未收录 IT%d（本表为 IT5~IT11）" % grade)

    d_val = float(d_mm)
    idx = _band_index(d_val)
    if idx is None:
        raise ValueError("公称尺寸 %g 超出 (0, 315] mm" % d_val)
    it_um = float(GB_ISO_IT_TABLE[grade][idx])

    if letter == "H":
        if grade < 6:
            raise ValueError("未收录孔公差带 %s" % zone)
        es, ei = it_um, 0.0
    elif letter == "h":
        es, ei = 0.0, -it_um
    elif letter in ("JS", "js"):
        if letter == "JS" and grade < 6:
            raise ValueError("未收录孔公差带 %s" % zone)
        es, ei = 0.5 * it_um, -0.5 * it_um
    elif letter in ("f", "g"):
        es = float(GB_ISO_FUND_DEV[letter][idx])
        ei = es - it_um
    elif letter == "k":
        ei = float(GB_ISO_FUND_DEV["k_fine"][idx]) if grade <= 7 else 0.0
        es = ei + it_um
    elif letter in ("m", "n"):
        if grade > 7:
            raise ValueError("未收录 %s（过渡/过盈轴仅 IT5~IT7）" % zone)
        ei = float(GB_ISO_FUND_DEV["%s_fine" % letter][idx])
        es = ei + it_um
    else:  # pragma: no cover - 正则已限定字母
        raise ValueError("不支持的公差带 %s" % zone)

    up_mm, up_str = _fmt_mm(es)
    lo_mm, lo_str = _fmt_mm(ei)
    return {
        "zone": str(zone).strip(),
        "d_mm": d_val,
        "it_um": it_um,
        "upper_mm": up_mm,
        "lower_mm": lo_mm,
        "upper_str": up_str,
        "lower_str": lo_str,
        "symmetric": letter.lower() == "js",
        "std": "GB/T 1800.2-2020",
    }


def lookup_keyway(d_mm):
    """按轴径查 GB/T 1095-2003 平键键槽剖面（b/h/t1/t2）。"""
    d_val = float(d_mm)
    for d_lo, d_hi, spec in GB_KEYWAY_TABLE:
        if d_lo < d_val <= d_hi:
            return dict(spec, d_mm=d_val, std="GB/T 1095-2003")
    raise ValueError("轴径 %g 超出本表 (6, 110] mm" % d_val)


# ======================================================== 二、规则
#

# 已换版的常用标准号：命中即 WARN。年号只写有把握的现行版本，其余只报"已换版"。
_OUTDATED_PATTERNS = [
    (r"\d+\s*-\s*[A-Z]{2}\s*GB/T\s*10095\.1", "齿轮精度标注格式应改为 GB/T 10095.1-2022 的写法"),
    (r"\d+\s*CB\s*\(\s*GB/T", "旧代号写法，应按 GB/T 10095.1-2022 直接注标准号"),
    (r"GB/T\s*10095(?:\.[12])?(?:~2)?\s*[—-]\s*2008", "GB/T 10095.1-2022"),
    (r"GB/T\s*11365\s*[—-]\s*1989", "GB/T 11365-2019"),
    (r"GB/T\s*10089\s*[—-]\s*1988", "GB/T 10089-2018"),
    (r"GB/T\s*3480\.5\s*[—-]\s*2008", "GB/T 3480.5-2021"),
    (r"GB/T\s*3077\s*[—-]\s*1999", "GB/T 3077-2015"),
    (r"GB/T\s*145\s*[—-]\s*2001", "GB/T 145-2020"),
    (r"GB/T\s*131\s*[—-]\s*1993", "GB/T 131-2006"),
    (r"GB/T\s*894\.1\s*[—-]\s*1986", "GB/T 894-2017"),
    (r"GB/T\s*1095\s*[—-]\s*1979", "GB/T 1095-2003"),
    (r"GB/T\s*17851\s*[—-]\s*2010", "GB/T 17851-2022"),
    (r"GB/T\s*1800(?:\.[12])?\s*[—-]\s*2009", "GB/T 1800.1-2020"),
    (r"GB/T\s*1801\s*[—-]\s*2009", "GB/T 1801-2020"),
    (r"GB/T\s*1182\s*[—-]\s*(?:1996|2008)", "GB/T 1182-2018"),
    (r"GB/T\s*6403\.5\s*[—-]\s*1986", "GB/T 6403.5-2008"),
    (r"GB/T\s*4459\.3\s*[—-]\s*2013", "GB/T 4459.3 现行版本"),
    (r"GB/T\s*15754\s*[—-]\s*1995", "GB/T 15754 现行版本"),
    (r"GB/T\s*1243\s*[—-]\s*(?:1997|2006)", "GB/T 1243 现行版本"),
    (r"GB/T\s*11357\s*[—-]\s*(?:1989|2008)", "GB/T 11357-2020"),
    (r"GB/T\s*13575\.1\s*[—-]\s*2008", "GB/T 13575.1 现行版本"),
    (r"JB/T\s*7277\s*[—-]\s*1994", "JB/T 7277-2014"),
    (r"GB/T\s*13911\s*[—-]\s*1992", "GB/T 13911-2008"),
    (r"GB/T\s*9439\s*[—-]\s*(?:1988|2010)", "GB/T 9439 现行版本"),
    (r"GB/T\s*197\s*[—-]\s*(?:1981|2003)", "GB/T 197-2018"),
    (r"GB/T\s*16675\.2\s*[—-]\s*1996", "GB/T 16675.2-2012"),
    (r"GB/T\s*7307\s*[—-]\s*1987", "GB/T 7307-2001"),
    (r"GB/T\s*131\s*[—-]\s*1983", "GB/T 131-2006"),
    (r"GB/T\s*11352\s*[—-]\s*1989", "GB/T 11352-2009"),
    (r"GB/T\s*1173\s*[—-]\s*1995", "GB/T 1173-2013"),
    (r"GB/T\s*1348\s*[—-]\s*(?:1988|2009)", "GB/T 1348-2019"),
    (r"GB/T\s*6414\s*[—-]\s*1999", "GB/T 6414-2017"),
    (r"GB/T\s*117\s*[—-]\s*1986", "GB/T 117-2000"),
    (r"GB/T\s*699\s*[—-]\s*1999", "GB/T 699-2015"),
    (r"GB/T\s*700\s*[—-]\s*1988", "GB/T 700-2006"),
    (r"GB/T\s*14689\s*[—-]\s*1993", "GB/T 14689-2008"),
    (r"GB/T\s*10609\.1\s*[—-]\s*1989", "GB/T 10609.1-2008"),
    (r"GB/T\s*4458\.[1456]\s*[—-]\s*1984", "GB/T 4458 现行版本"),
    (r"GB/T\s*4459\.1\s*[—-]\s*1984", "GB/T 4459.1-1995"),
    # 旧镀覆代号：D.Cr / D.Zn 这类点号写法，应改 GB/T 13911 的 EP·Zn / EP·Cr
    (r"(?<![A-Za-z])D[.·](?:Cr|Zn|Ni|Cd|Cu|Sn|Ag|YCr)\b", "改为 GB/T 13911-2008 镀覆表示（如 EP·Zn）"),
]
_OUTDATED_COMPILED = [(re.compile(p), hint) for p, hint in _OUTDATED_PATTERNS]
_HYPHEN_QTY_RE = re.compile(r"\b\d+\s*-\s*(?:[ΦφR]\d|M\d)")

_INLINE_ISO_TOL_RE = re.compile(
    r"(?<![A-Za-z-])(?P<d>\d+(?:\.\d+)?)\s*"
    r"(?P<zone>JS\d{1,2}|js\d{1,2}|[Hhfgkmn]\d{1,2})\s*"
    r"\(\s*(?P<up>[+-]?\d+(?:\.\d+)?)\s*/\s*(?P<lo>[+-]?\d+(?:\.\d+)?)\s*\)"
)
_SYMM_ISO_TOL_RE = re.compile(
    r"(?<![A-Za-z-])(?P<d>\d+(?:\.\d+)?)\s*(?P<zone>JS\d{1,2}|js\d{1,2})\s*"
    r"\(\s*(?:±|\+-|\+/-)\s*(?P<half>\d+(?:\.\d+)?)\s*\)"
)
_HOLE_THREAD_RE = re.compile(r"[ΦφØ]\s*\d+(?:\.\d+)?\s*-\s*[4-9][HhGgFfEe](?![A-Za-z0-9])")
_DECIMAL_QTY_RE = re.compile(r"(?<!\d)\d+\.\d+\s*[×xX]\s*[ΦφØ]\d")
_DUP_DIA_RE = re.compile(r"[Φφ]\s*[Φφ]|[Φφ]\s*\d+(?:\.\d+)?\s*[×xX]\s*[Φφ]")
_BAD_R_PREFIX_RE = re.compile(r"(?<![A-Za-z])R[SR]\d", re.I)
_THREAD_PLAIN_RE = re.compile(
    r"^(?:\d+\s*[×xX]\s*)?M\d+(?:\.\d+)?"
    r"(?:\s*[×xX]\s*(?:0\.\d+|\d+(?:\.\d+)?))?"
    r"(?:\s*(?:↓|深)\s*\d+(?:\.\d+)?)?(?:\s*EQS)?$"
)
_HARDNESS_SPACED_RE = re.compile(r"\b(HRC|HRB|HBW|HV|HS)\s+(?P<val>\d+(?:\.\d+)?)\b")
_HARDNESS_SYMBOL_OUTDATED_RE = re.compile(
    r"\d\s*(?:HBw|hbw|Hbw|HBS|hbs|HB(?![A-Za-z]))")
_HEAT_TREAT_CONFLICT_RE = re.compile(
    r"调质[^\n。；;]{0,24}(?:3[5-9]|[4-6]\d)\s*HRC", re.I)
_ROUGHNESS_NOTE_AMBIGUOUS_RE = re.compile(
    r"未注倒角[^。；;\n]{0,14}[，,]\s*(?:表面)?粗糙度")
_ROUGHNESS_NOTE_CLEAR_RE = re.compile(r"(?:其|倒角(?:的)?)\s*(?:表面)?粗糙度")
_GDT_INVALID_DIA_RE = re.compile(r"(?:▱|○|≡|↗|↗↗)\s*[Φφ]\d")
_THREAD_DEPTH_INLINE_RE = re.compile(
    r"(?:^|[\s×xX*])M\d+[^\n]{0,16}?(?:↓|深)\s*(\d+(?:\.\d+)?)"
    r"[\s\S]{0,24}?孔\s*(?:↓|深)?\s*(\d+(?:\.\d+)?)"
)
_GENERIC_TOL_PAIR_RE = re.compile(
    r"(?<![A-Za-z0-9.])[ΦφØ]?\s*(?P<d>\d+(?:\.\d+)?)\s*\(\s*"
    r"(?P<up>[+-]?\d+(?:\.\d+)?)\s*/\s*(?P<lo>[+-]?\d+(?:\.\d+)?)\s*\)"
)
_RA_EXTRA_PARAM_RE = re.compile(
    r"(?:^|[\s/\"'])(?:Rsm|Rmr)(?=\s|\d|\(|$)", re.I)
_RA_HEIGHT_PARAM_RE = re.compile(
    r"(?:^|[\s/\"'])(?:[UL]\s+)?(?:[\d.\-]+\s*/\s*)?"
    r"(?:Ra|Rz|Ry|Rp|Rv|Rt)(?=\s|\d|\(|$)", re.I)
_OLD_ROUGHNESS_CUE_RE = re.compile(
    r"(?:Ra|Rz|Ry|Rp|Rv|Rt|▽|√|粗糙度|表面结构)", re.I)
_GARBLED_BOX_RE = re.compile(r"□(?!\s*\d)")
_SECTION_VIEW_RE = re.compile(r"^([A-HJ-NP-Z])\s*[—\-–]{1,2}\s*\1$")
_SECTION_CUT_RE = re.compile(r"^[A-HJ-NP-Z]$")
_DATUM_LETTER_RE = re.compile(r"^[A-HJ-NP-Z]$")

_STEEL_GRADES = re.compile(
    r"^(?:Q235[A-D]?|Q345[A-E]?|Q355[A-E]?|20|20钢|30|35|35钢|40|40钢|45|45钢|50|65Mn|"
    r"40Cr|35CrMo|42CrMo|38CrMoAl|20CrMnTi|20CrMnMo|17CrNiMoA|GCr15|T8|T10)$"
)
_CAST_GRADES = re.compile(
    r"^(?:HT\d+|QT\d+-\d+|ZG\d+-\d+|ZL\d+|ZAl[A-Za-z0-9]+|ZCu[A-Za-z0-9]+|"
    r"KTH\d+-\d+|KTZ\d+-\d+)$",
    re.I,
)
_CAST_PROCESS = re.compile(r"铸件(?:不得有|需经|应经|须经|消除内应力)")
_STEEL_PROCESS = re.compile(r"锻件(?:不得有|需经|应经|须经|正火|调质)")
_TOL_EPS = 0.0015  # 极限偏差比对容差（mm），1.5 μm 内视为写对


def _issue(code, severity, message, suggestion="", text=None, index=None, **extra):
    item = {
        "code": code,
        "severity": severity,      # ERROR / WARN / INFO
        "message": message,
        "suggestion": suggestion,
    }
    if text is not None:
        item["text"] = text
    if index is not None:
        item["index"] = index
    item.update(extra)
    return item


def check_iso_tol(text, index=None):
    """内联公差带极限偏差是否与 GB/T 1800.2-2020 一致。

    形如 `Φ18H11(+0.110/0)`、`Φ25js6(±0.0065)`；查不到的组合不报。
    """
    issues = []
    for match in _INLINE_ISO_TOL_RE.finditer(text):
        d_val, zone = float(match.group("d")), match.group("zone")
        try:
            exp = lookup_iso_tol(zone, d_val)
        except ValueError:
            continue
        up, lo = float(match.group("up")), float(match.group("lo"))
        if up < lo - 1e-6:
            continue  # 上下偏差写反由 check_tolerance_order 报 ERROR
        if abs(up - exp["upper_mm"]) <= _TOL_EPS and abs(lo - exp["lower_mm"]) <= _TOL_EPS:
            continue
        issues.append(_issue(
            "ISO_TOL_VALUE_MISMATCH", "WARN",
            "公差带极限偏差与 GB/T 1800.2-2020 不符：'%s'（%g%s 应为 %s/%s）"
            % (match.group(0), d_val, zone, exp["upper_str"], exp["lower_str"]),
            suggestion="按 GB/T 1800.2-2020 查表，%g%s 应注为 (%s/%s)"
            % (d_val, zone, exp["upper_str"], exp["lower_str"]),
            text=text, index=index))

    for match in _SYMM_ISO_TOL_RE.finditer(text):
        d_val, zone = float(match.group("d")), match.group("zone")
        try:
            exp = lookup_iso_tol(zone, d_val)
        except ValueError:
            continue
        half = float(match.group("half"))
        half_str = exp["upper_str"].lstrip("+")
        if abs(half - abs(exp["upper_mm"])) <= _TOL_EPS:
            continue
        issues.append(_issue(
            "ISO_TOL_VALUE_MISMATCH", "WARN",
            "对称偏差与 GB/T 1800.2-2020 不符：'%s'（%g%s 应为 ±%s）"
            % (match.group(0), d_val, zone, half_str),
            suggestion="%g%s 的偏差量应为 ±%s（标准公差 %g μm 的一半）"
            % (d_val, zone, half_str, exp["it_um"]),
            text=text, index=index))
    return issues


def check_outdated(text, index=None):
    """命中的标准号/镀覆代号是否已换版；连字符数量注法是否应改乘号。"""
    issues = []
    for pattern, hint in _OUTDATED_COMPILED:
        match = pattern.search(text)
        if not match:
            continue
        issues.append(_issue(
            "OUTDATED_GB_STANDARD", "WARN",
            "引用了已换版的标准写法：'%s'" % match.group(0),
            suggestion="改用现行版本：%s" % hint,
            text=text, index=index))
        break  # 一行只报一次，避免同一句刷出多条
    if issues:
        return issues
    match = _HYPHEN_QTY_RE.search(text)
    if match:
        issues.append(_issue(
            "OUTDATED_GB_STANDARD", "WARN",
            "数量注法用了连字符：'%s'" % match.group(0),
            suggestion="国标数量注法改用乘号（如 4×Φ7），不用 4-Φ7",
            text=text, index=index))
    return issues


def check_hole_thread(text, index=None):
    """孔公差带用到 6H/7G 之类螺纹专用字母——孔与螺纹公差混写。"""
    match = _HOLE_THREAD_RE.search(text)
    if not match:
        return []
    return [_issue(
        "HOLE_THREAD_TOL_CONFUSED", "ERROR",
        "孔尺寸用了螺纹公差带字母：'%s'" % match.group(0),
        suggestion="孔用 GB/T 1800.2 的 H 系列（如 Φ8H7）；螺纹才用 6H/6g",
        text=text, index=index)]


def check_dim_syntax(text, index=None):
    """尺寸标注语法：小数数量、重复 Φ 前缀、非法 R 前缀、裸 +0/-0。"""
    if _DECIMAL_QTY_RE.search(text):
        match = _DECIMAL_QTY_RE.search(text)
        return [_issue(
            "DIM_SYNTAX_ERROR", "ERROR",
            "数量写成小数：'%s'" % match.group(0),
            suggestion="数量必须是正整数（如 2×Φ7）；若本意是尺寸，改为 Φ7 并另注数量",
            text=text, index=index)]
    match = _DUP_DIA_RE.search(text) or _BAD_R_PREFIX_RE.search(text)
    if match:
        return [_issue(
            "DIM_SYNTAX_ERROR", "ERROR",
            "尺寸标注前缀错误：'%s'" % match.group(0),
            suggestion="修正重复或非法前缀（如 4×Φ20、SR8）；浅沉孔/槽深应另注 'Φ18 ↓2.5' 或分标",
            text=text, index=index)]
    if text.strip() in ("+0", "-0"):
        return [_issue(
            "DIM_SYNTAX_ERROR", "ERROR",
            "零偏差写法不规范：'%s'" % text.strip(),
            suggestion="零偏差直接写 '0'，不写 '+0' / '-0'",
            text=text, index=index)]
    return []


def check_decimal_qty(text, index=None):
    """旧函数名保留：等价于 check_dim_syntax（含小数数量检查）。"""
    return check_dim_syntax(text, index=index)


def check_thread_no_tol(text, index=None):
    """螺纹标注漏了公差带（M10、2×M10）。仅 INFO：公差带可能注在技术要求里。"""
    stripped = text.strip()
    if not _THREAD_PLAIN_RE.match(stripped):
        return []
    if re.search(r"(?:^|[^A-Za-z0-9])[67][HhGg](?:$|[^A-Za-z0-9])", stripped):
        return []
    return [_issue(
        "THREAD_MISSING_TOL_ZONE", "INFO",
        "螺纹标注未写公差带：'%s'" % stripped,
        suggestion="内螺纹注 6H、外螺纹注 6g（如 M10-6H），或在技术要求中统一说明",
        text=text, index=index)]


def check_hardness(text, index=None):
    """硬度符号与数值之间夹空格——国标写法是 `45HRC`。"""
    match = _HARDNESS_SPACED_RE.search(text)
    if not match:
        return []
    symbol, val = match.group(1), match.group("val")
    return [_issue(
        "HARDNESS_NOTATION", "INFO",
        "硬度写法不规范：'%s'" % match.group(0),
        suggestion="按 GB/T 230.1 写作 %s%s（数值在前、符号在后、不留空格）" % (val, symbol),
        text=text, index=index)]


def check_hardness_symbol(text, index=None):
    """布氏硬度旧代号 HBw / HBS / 裸 HB——现行国标统一写 HBW。"""
    match = _HARDNESS_SYMBOL_OUTDATED_RE.search(text)
    if not match:
        return []
    return [_issue(
        "HARDNESS_SYMBOL_OUTDATED", "WARN",
        "布氏硬度代号不符合现行国标：'%s'" % match.group(0),
        suggestion="按 GB/T 231.1-2018，布氏硬度代号统一写为大写 'HBW'（禁用 HBw/HBS/裸 HB）",
        text=text, index=index)]


def check_heat_treat_conflict(text, index=None):
    """调质 + 35~60HRC 属于工艺与硬度矛盾（调质通常 190~250HBW）。"""
    match = _HEAT_TREAT_CONFLICT_RE.search(text)
    if not match:
        return []
    return [_issue(
        "HEAT_TREAT_CONFLICT", "WARN",
        "热处理工艺与硬度矛盾：'%s'" % match.group(0),
        suggestion="调质（淬火+高温回火）通常为 190~250HBW（约 20~25HRC）；若需 45~55HRC，"
                   "应改写为表面淬火或淬火+中低温回火",
        text=text, index=index)]


def check_roughness_note_ambiguous(text, index=None):
    """`未注倒角 C1，表面粗糙度 Ra12.5` 的主语容易被读成全图粗糙度。"""
    if not _ROUGHNESS_NOTE_AMBIGUOUS_RE.search(text):
        return []
    if _ROUGHNESS_NOTE_CLEAR_RE.search(text):
        return []
    return [_issue(
        "ROUGHNESS_NOTE_AMBIGUOUS", "WARN",
        "技术要求中倒角与粗糙度句式存在主语歧义：'%s'" % text,
        suggestion="明确主语，例如“未注倒角为 C1，其表面粗糙度为 Ra12.5μm”",
        text=text, index=index)]


def check_gdt_undefined_datum(gdt_refs, datums):
    """形位公差框格里的基准引用字母必须在图面基准声明里存在。

    gdt_refs / datums 任一未提供（None）就沉默；datums 显式给 [] 表示图面无基准，
    此时所有框格基准引用都会报 WARN。gdt_refs 每项应是纯基准引用字符串（如
    "A"、"A-B"），无法解析为基准字母的条目直接跳过，不做裸字符串猜测。
    """
    if gdt_refs is None or datums is None:
        return []

    declared = set()
    for item in datums or ():
        for token in re.split(r"[^\w]+", str(item).strip().upper()):
            if _DATUM_LETTER_RE.match(token):
                declared.add(token)

    issues = []
    for raw in gdt_refs or ():
        raw_s = str(raw).strip().upper().replace("—", "-").replace("–", "-")
        if not raw_s:
            continue
        parts = [p.strip() for p in re.split(r"[-/]", raw_s) if p.strip()]
        if not parts or any(not _DATUM_LETTER_RE.match(p) for p in parts):
            continue
        ref_txt = "-".join(parts)
        for part in parts:
            if part in declared:
                continue
            issues.append(_issue(
                "GDT_UNDEFINED_DATUM", "WARN",
                "形位公差框引用了图面未声明的基准 '%s'（来自 '%s'）" % (part, ref_txt),
                suggestion="请补充基准符号 '%s'（drawing_datum）或核对公差框基准字母" % part,
                text=part))
    return issues


def check_gdt_diameter_prefix(text, index=None):
    """平面度/圆度/圆柱度/对称度/跳动等公差值前不应加 Φ。"""
    match = _GDT_INVALID_DIA_RE.search(text)
    if not match:
        return []
    return [_issue(
        "GDT_INVALID_DIAMETER_PREFIX", "WARN",
        "非圆柱/非空间轴线公差带误加直径符号 Φ：'%s'" % match.group(0),
        suggestion="平面度、圆度、圆柱度、对称度、圆跳动、全跳动等公差值前严禁加 Φ",
        text=text, index=index)]


def check_garbled_text(text, index=None):
    """替换符/豆腐块占位符：``\\ufffd`` 或非数字前的 ``□``。"""
    if "\ufffd" not in text and not _GARBLED_BOX_RE.search(text):
        return []
    return [_issue(
        "GARBLED_TEXT", "ERROR",
        "检测到疑似乱码或缺字占位符：'%s'" % text,
        suggestion="确认使用仿宋字体并启用 unicode_minus=False 与 pdf.fonttype=42；"
                   "特殊符号改用工程图原生命令或矢量图形",
        text=text, index=index)]


def check_tolerance_order(text, index=None):
    """内联括号内的上下偏差顺序：上偏差必须大于下偏差。"""
    issues = []

    def _append(match, up_s, lo_s):
        if float(up_s) < float(lo_s) - 1e-6:
            issues.append(_issue(
                "TOLERANCE_ORDER_ERROR", "ERROR",
                "极限偏差上下颠倒（上偏差 %s < 下偏差 %s）：'%s'"
                % (up_s, lo_s, match.group(0)),
                suggestion="按 GB/T 4458.4 / GB/T 1800.2，上偏差必须大于下偏差",
                text=text, index=index))

    for match in _INLINE_ISO_TOL_RE.finditer(text):
        _append(match, match.group("up"), match.group("lo"))
    for match in _GENERIC_TOL_PAIR_RE.finditer(text):
        up_s, lo_s = match.group("up"), match.group("lo")
        if not (up_s.startswith(("+", "-")) or lo_s.startswith(("+", "-"))):
            continue  # 无任何符号的 (1/2) 不是偏差对，避免误报
        _append(match, up_s, lo_s)
    return issues


def check_roughness_extra_param(text, index=None):
    """粗糙度附加评定参数 Rsm/Rmr 不得脱离高度参数 Ra/Rz 等单独使用。"""
    if not _RA_EXTRA_PARAM_RE.search(text):
        return []
    if _RA_HEIGHT_PARAM_RE.search(text):
        return []
    return [_issue(
        "ROUGHNESS_EXTRA_PARAM_ALONE", "WARN",
        "粗糙度附加评定参数（Rsm/Rmr）单独使用，缺少高度参数：'%s'" % text,
        suggestion="Rsm/Rmr(c) 不能单独使用，须与 Ra 或 Rz 等高度参数联合标注",
        text=text, index=index)]


def check_roughness_old_standard(text, index=None):
    """粗糙度注法仍使用旧版 GB/T 131-1993 的“其余”表述（需与粗糙度线索同现）。"""
    if "其余" not in text or not _OLD_ROUGHNESS_CUE_RE.search(text):
        return []
    return [_issue(
        "ROUGHNESS_OLD_STANDARD", "WARN",
        "使用旧版粗糙度“其余”注法：'%s'" % text,
        suggestion="按 GB/T 131-2006 在标题栏上方集中标注其余表面结构要求，正文不写“其余”",
        text=text, index=index)]


def check_thread_depth_conflict(text, index=None):
    """同一串文本里的盲螺孔底孔深度不得小于或等于有效螺纹深度。"""
    match = _THREAD_DEPTH_INLINE_RE.search(text)
    if not match:
        return []
    t_depth, h_depth = float(match.group(1)), float(match.group(2))
    if h_depth > t_depth + 1e-6:
        return []
    return [_issue(
        "THREAD_DEPTH_CONFLICT", "WARN",
        "盲螺孔底孔深度 (%g) 小于或等于有效螺纹深度 (%g)：'%s'"
        % (h_depth, t_depth, text),
        suggestion="盲螺孔先钻底孔再攻丝，底孔深度应大于有效螺纹深度（通常多出 ≥0.5d~6mm）",
        text=text, index=index)]


def _grade_of(token):
    """把一个疑似牌号串归类：'steel' / 'cast' / None。"""
    raw = str(token or "").strip()
    if not raw:
        return None
    if _CAST_GRADES.match(raw):
        return "cast"
    if _STEEL_GRADES.match(raw):
        return "steel"
    return None


def check_material_process(texts, material=None):
    """材料牌号与工艺要求矛盾：钢牌号却要求"铸件不得有砂眼"这类。"""
    issues = []
    grade = _grade_of(material)
    if grade is None:
        for item in texts:
            grade = _grade_of(str(item).strip())
            if grade is not None:
                break
    if grade is None:
        return issues

    bad_pattern = _CAST_PROCESS if grade == "steel" else _STEEL_PROCESS
    for idx, item in enumerate(texts):
        text = str(item)
        match = bad_pattern.search(text)
        if not match:
            continue
        issues.append(_issue(
            "MATERIAL_PROCESS_CONFLICT", "ERROR",
            "材料与工艺要求矛盾：" + ("钢牌号" if grade == "steel" else "铸件牌号")
            + "却写了 '%s'" % match.group(0),
            suggestion=("钢件不要写铸件工艺要求；若确为铸件，材料改为 HT200/QT450-10 等铸件牌号"
                        if grade == "steel"
                        else "铸件不要写锻件工艺要求；若确为锻件，材料改为 45钢/40Cr 等锻件用钢"),
            text=text, index=idx))
    return issues


def check_datum_section(sections, datums):
    """基准字母与剖切字母重名（GB/T 1182-2018 要求避开）。"""
    def letters(items):
        out = set()
        for item in items or ():
            for token in re.split(r"[^\w]+", str(item).strip().upper()):
                token = token.strip("—-_ ")
                if len(token) == 1 and token.isalpha():
                    out.add(token)
        return out

    overlap = sorted(letters(sections) & letters(datums))
    if not overlap:
        return []
    return [_issue(
        "DATUM_SECTION_LETTER_COLLISION", "WARN",
        "基准字母与剖切字母重名：%s" % "、".join(overlap),
        suggestion="按 GB/T 1182-2018，基准字母应避开剖切符号占用的字母（把剖视改 B—B 或换基准）")]


def check_section_pairs(sections, section_views):
    """剖切符号字母（sections）与剖视图标题 A—A（section_views）双向配对。"""
    cut_letters = {}
    view_letters = {}

    def _add_view(raw, letter):
        view_letters.setdefault(letter, raw)

    for item in sections or ():
        raw = str(item).strip()
        if not raw:
            continue
        if _SECTION_CUT_RE.match(raw):
            cut_letters.setdefault(raw, raw)
            continue
        match = _SECTION_VIEW_RE.match(raw)
        if match:
            _add_view(raw, match.group(1))

    for item in section_views or ():
        raw = str(item).strip()
        if not raw:
            continue
        match = _SECTION_VIEW_RE.match(raw)
        if match:
            _add_view(raw, match.group(1))
            continue
        if _SECTION_CUT_RE.match(raw):
            _add_view("%s—%s" % (raw, raw), raw)

    issues = []
    for lbl, raw in cut_letters.items():
        if lbl not in view_letters:
            issues.append(_issue(
                "SECTION_UNPAIRED_LABEL", "WARN",
                "检测到剖切符号 '%s' 但未找到对应的剖视图标题 '%s—%s'" % (lbl, lbl, lbl),
                suggestion="请核对是否遗漏了剖视图标题 '%s—%s'" % (lbl, lbl),
                text=raw))
    for lbl, raw in view_letters.items():
        if lbl not in cut_letters:
            display = "%s—%s" % (lbl, lbl)
            issues.append(_issue(
                "SECTION_UNPAIRED_LABEL", "ERROR",
                "检测到剖视图标题 '%s' 但原视图未找到对应的剖切符号 '%s'" % (display, lbl),
                suggestion="按 GB/T 4458.1 / 4458.6，标注字母名称的剖视图或移出断面"
                           "必须在原视图补画剖切线、投射箭头及字母 '%s'" % lbl,
                text=raw))
    return issues


def check_keyway(items):
    """平键键槽尺寸（d / b / t1 / h）与 GB/T 1095-2003 对照。"""
    issues = []
    for idx, item in enumerate(items or ()):
        if not isinstance(item, dict) or item.get("d") in (None, ""):
            continue
        d_val = float(item["d"])
        try:
            exp = lookup_keyway(d_val)
        except ValueError:
            continue
        if item.get("b") not in (None, ""):
            got = float(item["b"])
            if abs(got - exp["b"]) > 0.05:
                issues.append(_issue(
                    "KEYWAY_SPEC_MISMATCH", "ERROR",
                    "轴径 Φ%g 的键宽 b=%g 与 GB/T 1095-2003 不符（标准 b=%g）"
                    % (d_val, got, exp["b"]),
                    suggestion="按表选 b=%g（键宽公差 N9 或 js9）" % exp["b"],
                    index=idx))
        if item.get("t1") not in (None, ""):
            got = float(item["t1"])
            if abs(got - exp["t1"]) > 0.05:
                issues.append(_issue(
                    "KEYWAY_SPEC_MISMATCH", "ERROR",
                    "轴径 Φ%g 的轴槽深 t1=%g 与 GB/T 1095-2003 不符（标准 t1=%g +%g/0）"
                    % (d_val, got, exp["t1"], exp["t1_tol"]),
                    suggestion="轴槽深改为 t1=%g（公差 +%g/0）" % (exp["t1"], exp["t1_tol"]),
                    index=idx))
        if item.get("h") not in (None, ""):
            got = float(item["h"])
            want = round(d_val - exp["t1"], 3)
            if abs(got - want) > 0.05:
                issues.append(_issue(
                    "KEYWAY_SPEC_MISMATCH", "ERROR",
                    "轴径 Φ%g 的槽底至对面 h=%g 与 GB/T 1095-2003 不符（应为 d-t1=%g）"
                    % (d_val, got, want),
                    suggestion="h 应等于 d - t1 = %g（Φ%g 配 t1=%g）" % (want, d_val, exp["t1"]),
                    index=idx))
    return issues


_TEXT_RULES = (
    check_iso_tol,
    check_outdated,
    check_hole_thread,
    check_dim_syntax,
    check_thread_no_tol,
    check_hardness,
    check_hardness_symbol,
    check_heat_treat_conflict,
    check_roughness_note_ambiguous,
    check_gdt_diameter_prefix,
    check_thread_depth_conflict,
    check_tolerance_order,
    check_roughness_extra_param,
    check_roughness_old_standard,
    check_garbled_text,
)


def check_texts(texts=None, material=None, keyways=None, sections=None, datums=None,
                section_views=None, gdt_refs=None):
    """跑全部文本规则。返回 {issues, summary}，可直接塞进 op 的 data。

    texts 里每一条独立判定；material / keyways / sections / datums / gdt_refs 是"声明"，
    由调用方从标题栏或对话里抽出来传进来。任何一条查不到就沉默，不猜。
    section_views 仅在调用方明确传入时做剖切符号↔剖视图标题双向配对；
    gdt_refs 与 datums 同时明确传入时才校验框格基准引用是否已声明。
    """
    items = [t for t in (texts or []) if str(t).strip()]
    issues = []

    for idx, raw in enumerate(items):
        text = str(raw)
        for rule in _TEXT_RULES:
            issues.extend(rule(text, index=idx))

    issues.extend(check_material_process(items, material=material))
    issues.extend(check_datum_section(sections, datums))
    if section_views is not None:
        issues.extend(check_section_pairs(sections, section_views))
    issues.extend(check_gdt_undefined_datum(gdt_refs, datums))
    issues.extend(check_keyway(keyways))

    seen = {}
    deduped = []
    for item in issues:
        key = (item["code"], item.get("text"), item.get("index"))
        if key in seen:
            continue
        seen[key] = True
        deduped.append(item)

    summary = {
        "errors": sum(1 for i in deduped if i["severity"] == "ERROR"),
        "warnings": sum(1 for i in deduped if i["severity"] == "WARN"),
        "infos": sum(1 for i in deduped if i["severity"] == "INFO"),
        "checked_texts": len(items),
        "passed": not any(i["severity"] == "ERROR" for i in deduped),
    }
    return {"issues": deduped, "summary": summary,
            "rules": [r.__name__ for r in _TEXT_RULES]}
