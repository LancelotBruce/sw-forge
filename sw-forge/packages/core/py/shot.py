# -*- coding: utf-8 -*-
"""
看：把 SaveBMP 抓出来的标准视角拼成一张多视图看板。

为什么不是"截个窗口"：
  · SolidWorks 图形区是 OpenGL 画的，PrintWindow 抓下来只有黑底和工具栏；
  · 抓屏要先把 SW 抢到前台，会打断用户手上的操作，还会把别的窗口一起截进来；
  · SaveBMP 是 SW 自己给的渲染出口，不需要窗口可见、不挑前后台、不脏屏幕。
    代价是只有图形区，没有特征树/工具栏——那部分交给 inspect 的 features 文本。

为什么不是一张图：
  单视角只能看到一个面的轮廓，"拉伸方向反了""少切了一个孔""圆角做成了倒角"
  这类错误在单个视角里经常躲在背面。四个标准视角（ISO/前/俯/右）+ 体积与
  包围盒写在同一张图上，图里图外两套证据才对得上。

取景（这台机器上逐条实测，2026-12-09 修订）：
  · ShowNamedView2 的 Name 要给 "*Top" / "*Isometric" 这种官方名字；只传
    ViewId、名字留空时视角"差一步"，俯视图里还留着一点透视。
  · ViewZoomtofit2 对 SaveBMP 出来的是有效的：四视角实测零件落在画面的
    75%~79%，四周留着 SW 自己的白边。**但它的 Scale2 属性不跟着动**
    （1.5433 → 1.5656），所以不能拿 Scale2 判断它有没有生效——要判就判图。
    2026-12-07 曾经因为信了 Scale2 而放弃这个接口，是个误判。
  · ViewZoomin 是**朝视口中心**放大的，零件本来不居中时每放大一档就往外
    甩一段。右视图（零件最窄的投影，fill 最小、最需要放大）连放 8 档，
    零件中心从 (446,314) 漂到 (35,206)，整块被推出画面；量出来的框落在
    纯背景上，格子里于是一片空白——2026-12-09 修的"右视图全白"就是这么
    来的。所以取景不能靠"数拍子"往回收。
  · 现在的顺序：先切视角 → 一次 ViewZoomtofit2 → 量一次 → **只有零件
    真贴边（被切了）才退一档复量**。缩放只往"退"的方向走，退是朝中心收，
    不会再把零件甩出去。
  · 每次 ShowNamedView2 会把 Scale2 复位成 1.0，所以顺序必须是"先切视角、
    再取景"，不能反过来。

为什么只量、不裁：
  试过按暗像素把背景裁掉、把零件撑满格子，对**曲面件**是坏的：圆柱在正视里
  两侧轮廓是白面接白底，没有暗线可裁，裁框会把圆柱切掉一截。所以整幅画面
  等比贴进格子，零件居中、四周留 SW 自己的背景，保证"看得到全貌"。代价是
  曲面件留白偏多，这是拿可靠性换的。

输出格式：PNG（默认）或 JPG。视觉模型（vision_describe / 原生多模态）只吃
png/jpeg/webp/gif，BMP 会被拒——这是这个模块存在的直接原因。
"""

import math
import os
import shutil
import sys
import tempfile
import time

import sw_com
import paths

# swStandardViews_e（swconst.tlb 实测，勿改）。
# 第三项是 ShowNamedView2 的 Name：SW 官方示例里标准视图叫 "*Top" / "*Isometric"
# 这种带星号的名字，带上它视角才真的停在正交方向。
VIEWS = {
    "iso": (7, "ISO 等轴测", "*Isometric"),
    "front": (1, "前视 Front", "*Front"),
    "back": (2, "后视 Back", "*Back"),
    "left": (3, "左视 Left", "*Left"),
    "right": (4, "右视 Right", "*Right"),
    "top": (5, "俯视 Top", "*Top"),
    "bottom": (6, "仰视 Bottom", "*Bottom"),
    "trimetric": (8, "三轴测 Trimetric", "*Trimetric"),
    "dimetric": (9, "二轴测 Dimetric", "*Dimetric"),
}

# 默认四视图。顺序即排版顺序：先给"整体长什么样"，再给三个正交面。
DEFAULT_VIEWS = ["iso", "front", "top", "right"]

# 视图名只是**候选**，不是事实（2026-12-13 实测，环状件）：
#   · `*Top` 出来是"看脸"方向，而且画面上下颠倒（卷云看着像挂在箍带下方）；
#   · `*Front` 才是整圈俯视；
#   · `*Isometric` 的成像与本件 bbox 不自洽（椭圆环被画成竖椭圆）。
# 结论：ShowNamedView2 的返回成功不代表视角符合直觉。出图后必须用 bbox 主轴
# 反推真实朝向，别把 label 当结论直接写给用户。所以返回体带 `viewNote`，
# 每个 cell 带 `labelVerified=False`，由调用方决定要不要采信标签。
VIEW_LABEL_NOTE = (
    "视角标签是名义引入（swStandardViews_e），未按几何自检："
    "本机实测 *Top 可能上下颠倒、*Isometric 可能与 bbox 不自洽；"
    "以图中实际朝向为准，必要时改用 *Bottom/*Back 复核"
)

# 2026-12-31（FloW 实战）：SW 标准基准面的坐标约定固定 —— front=XY（法向 +Z）、
# top=XZ（法向 +Y）、right=YZ（法向 +X）。`capture(view="front")` 得到的是沿 Z
# 看的 XY 投影（长轴沿 Z 的件看着像端视），因此不能按"front=长边侧视"猜。
VIEW_CONVENTION_NOTE = (
    "SW 标准约定（非本桥自定义）：front=XY 平面（法向 +Z），top=XZ 平面（法向 +Y），"
    "right=YZ 平面（法向 +X）。视图名对应的是标准投影面；长轴沿 Z 的零件在 "
    "view='front' 下看到轴向端面、在 view='top' 下看到 XZ 长轴侧面。"
    "ShowNamedView2 的画面上下/左右仍可能镜像，构图前以 bbox 主轴和实际成图复核。"
)
VIEW_CONVENTIONS = {
    "front": {"plane": "XY", "normal": [0.0, 0.0, 1.0], "swNamedView": "*Front"},
    "back": {"plane": "XY", "normal": [0.0, 0.0, -1.0], "swNamedView": "*Back"},
    "top": {"plane": "XZ", "normal": [0.0, 1.0, 0.0], "swNamedView": "*Top"},
    "bottom": {"plane": "XZ", "normal": [0.0, -1.0, 0.0], "swNamedView": "*Bottom"},
    "right": {"plane": "YZ", "normal": [1.0, 0.0, 0.0], "swNamedView": "*Right"},
    "left": {"plane": "YZ", "normal": [-1.0, 0.0, 0.0], "swNamedView": "*Left"},
    "iso": {"plane": None, "normal": None, "swNamedView": "*Isometric"},
    "trimetric": {"plane": None, "normal": None, "swNamedView": "*Trimetric"},
    "dimetric": {"plane": None, "normal": None, "swNamedView": "*Dimetric"},
}


def view_convention(views=None):
    """回包附带的视图/基准面坐标约定： requested view -> 投影面/法向。"""
    keys = parse_views(views) if views not in (None, "", []) else list(DEFAULT_VIEWS)
    if isinstance(keys, str):
        keys = parse_views(keys)
    table = {}
    for key in keys:
        info = VIEW_CONVENTIONS.get(str(key).strip().lower())
        if info:
            table[str(key).strip().lower()] = dict(info)
    return {
        "note": VIEW_CONVENTION_NOTE,
        "views": table,
        "standardPlanes": {
            "front": {"plane": "XY", "normal": [0.0, 0.0, 1.0]},
            "top": {"plane": "XZ", "normal": [0.0, 1.0, 0.0]},
            "right": {"plane": "YZ", "normal": [1.0, 0.0, 0.0]},
        },
    }

def _default_shots_dir() -> str:
    """截图默认目录：$SW_FORGE_WORK\\shots（SW_FORGE_SHOTS_DIR / 配置文件可覆盖）。"""
    return paths.shots_dir()

# 视角切换之后等多久再截。切换是异步排进 SW 的 UI 线程的，立刻截会截到
# "切了一半"的画面。慢机器可用环境变量调大。
SWITCH_SETTLE_SEC = float(os.environ.get("SW_FORGE_VIEW_SETTLE", "0.35"))


def _capture_phase(name, started=None, extra=""):
    """给 capture_single 各阶段输出进度行，刷新桥的 progress_age_sec。"""
    try:
        dt = ""
        if started is not None:
            dt = " elapsed=%.1fs" % max(0.0, time.perf_counter() - started)
        print("[capture] phase=%s%s%s" % (name, dt, (" " + extra) if extra else ""),
              file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001
        pass
ZOOM_SETTLE_SEC = float(os.environ.get("SW_FORGE_ZOOM_SETTLE", "0.22"))

# 取景验收线。有了 ViewZoomtofit2 之后 fill 不是调节量、只是一道门：
# 四视角实测落在 0.75~0.79，低于 LO 只说明零件本身很细（裁完照样撑满格子），
# 高于 HI 说明量到的框把画面装饰也算进去了。两个方向都只告警、不再缩放。
FILL_ACCEPT_LO = 0.40
FILL_ACCEPT_HI = 0.95

# 贴边（零件被画面切掉）时最多退几档。退是朝视口中心收，不会把零件甩出去；
# 三轮还退不开就按现状裁，并在 notes 里说清楚。
MAX_ROUNDS = 3

# 格子在整张看板里的高宽比（4:3，和 SW 默认图形区一致）
CELL_ASPECT = 0.75
# 零件在格子里最多占多少（再往外一点就是边线，别顶着边框）
CELL_FILL = 0.94
# 按轮廓裁剪时四周留的余量（按零件长边比例）
CROP_PAD = 0.06
# 抓图时按格子的多少倍先抓大图（裁剪时才不会糊）。
# 取景固定成"一次 Zoomtofit 就拍"，不再靠反复缩放收敛，所以抓图分辨率
# 直接决定最终清晰度：2.5 倍时零件在原件里约 800 像素，缩小后仍然锐利。
CAPTURE_ZOOM = 2.5


def shots_dir(hint: str = "") -> str:
    raw = (hint or "").strip()
    return raw or _default_shots_dir()


def parse_views(value) -> list:
    """接受 "iso,top" / ["iso", "top"] / 中文别名，去重保序。"""
    if value is None or value == "" or value == []:
        return list(DEFAULT_VIEWS)

    if isinstance(value, str):
        raw = [p.strip() for p in value.replace("，", ",").split(",")]
    else:
        raw = [str(p).strip() for p in value]

    alias = {
        "等轴测": "iso", "等轴": "iso", "轴测": "iso", "iso": "iso",
        "前": "front", "前视": "front", "主视": "front",
        "后": "back", "后视": "back",
        "左": "left", "左视": "left",
        "右": "right", "右视": "right",
        "上": "top", "顶": "top", "俯": "top", "俯视": "top", "顶视": "top",
        "下": "bottom", "底": "bottom", "仰视": "bottom",
        "三轴测": "trimetric", "二轴测": "dimetric",
    }

    out, seen = [], set()
    for item in raw:
        if not item:
            continue
        key = alias.get(item.lower(), item.lower())
        if key not in VIEWS:
            # R6（2026-12-20）：给合法枚举，并点明最常被误塞进来的那些
            # （`["iso","section"]` 这类）不是视角，别让人瞎试。
            hints = "可选：%s" % " / ".join(VIEWS.keys())
            if key in ("section", "剖", "剖面", "剖视", "detail", "局部", "局部视图",
                       "crop", "剖面图", "half", "半剖"):
                hints += "。注意：剖面/局部视图不是视角——剖面用 op `section`，局部放大用 `drawing` 的视图落位"
            else:
                hints += "。只能是这 %d 个（中英文别名都认，如 前视/俯视/等轴测）" % len(VIEWS)
            raise sw_com.SwError("BAD_REQUEST：不认识的视角 %r。%s" % (item, hints))
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out or list(DEFAULT_VIEWS)


def normalize_view(value, default="front") -> str:
    """把单个 view 参数规范化成 VIEWS 里的合法键；非法值统一回 BAD_REQUEST。

    T11（2027-01-01）：capture 的 view / view 的 views 共用同一套枚举与别名；
    不再把裸字符串直接丢进 VIEWS[...] 触发 KeyError。只接受单个视角，
    多视角请走 view 的 views 或 capture 的逐张调用。
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        if default is None:
            raise sw_com.SwError(
                "BAD_REQUEST：view 不能为空。可选：%s" % " / ".join(VIEWS.keys()))
        return default
    if isinstance(value, (list, tuple)):
        items = [p for p in value if str(p).strip()]
        if len(items) != 1:
            raise sw_com.SwError(
                "BAD_REQUEST：view 只支持单个视角，收到 %r。可选：%s"
                % (value, " / ".join(VIEWS.keys())))
        value = items[0]
    text = str(value).strip()
    if "," in text or "，" in text:
        raise sw_com.SwError(
            "BAD_REQUEST：view 只支持单个视角，收到 %r。可选：%s"
            % (text, " / ".join(VIEWS.keys())))
    chosen = parse_views(text)
    if len(chosen) != 1:
        raise sw_com.SwError(
            "BAD_REQUEST：view 只支持单个视角，收到 %r。可选：%s"
            % (text, " / ".join(VIEWS.keys())))
    return chosen[0]


def _pil():
    try:
        from PIL import Image, ImageDraw, ImageFont  # noqa: F401
        return Image, ImageDraw, ImageFont
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "PIL_MISSING：拼接视图要 Pillow，这台机器上的 Python 还没装"
            "（%s）。装一下：<python.exe> -m pip install pillow" % type(exc).__name__
        )


def _font(size: int):
    _, _, ImageFont = _pil()
    for name in ("msyh.ttc", "msyhbd.ttc", "simhei.ttf", "arial.ttf"):
        path = os.path.join(r"C:\Windows\Fonts", name)
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:  # noqa: BLE001
                continue
    return ImageFont.load_default()


def _lum(px, x, y):
    r, g, b = px[x, y]
    return (r + g + b) / 3.0


def _bodies(doc):
    """零件里的实体。拿不到就返回空表（装配/工程图之类，走别的退路）。"""
    for body_type in (0, 1):  # 0=全部，1=实体
        try:
            arr = sw_com._value(doc, "GetBodies2", body_type, False)
        except Exception:  # noqa: BLE001
            continue
        if arr:
            try:
                return list(arr)
            except TypeError:
                return [arr]
    return []


_MEASURE_ALT_COLORS = (
    (255, 0, 255), (0, 255, 0), (0, 0, 0), (255, 255, 255),
    (255, 255, 0), (0, 255, 255),
)
_MEASURE_REF_KINDS = ("planes", "sketches", "origins", "axes")


def _pick_alt_bg(raw_path: str):
    """挑一个与当前画面边角背景反差最大的纯色，供换背景差分测轮廓用。"""
    Image, _, _ = _pil()
    im = Image.open(raw_path).convert("RGB")
    w, h = im.size
    if w < 4 or h < 4:
        return None
    px = im.load()
    pts = []
    for fx, fy in ((0.01, 0.01), (0.99, 0.01), (0.01, 0.99), (0.99, 0.99),
                   (0.5, 0.01), (0.5, 0.99), (0.01, 0.5), (0.99, 0.5)):
        x = min(max(1, int(round((w - 1) * fx))), w - 2)
        y = min(max(1, int(round((h - 1) * fy))), h - 2)
        pts.append(px[x, y])
    best, best_min = None, -1
    for c in _MEASURE_ALT_COLORS:
        d = min(max(abs(c[0] - p[0]), abs(c[1] - p[1]), abs(c[2] - p[2])) for p in pts)
        if d > best_min:
            best, best_min = c, d
    return best if best_min >= 40 else None


def _same_bbox(cap_path: str, alt_path: str, thresh: int = 18, step: int = 0):
    """两帧间不变像素的包围盒 = 模型轮廓。

    与旧的“藏起实体拍纯背景再相减”相反：这里只改应用级背景色并在探测帧里
    临时隐藏参考几何/关掉落影，模型像素两帧都不变 → 保留；背景、落影、参考
    几何线条都会变 → 排除。绝不再调 `Body2.HideBody`：实机确认它会置脏文档
    且 `SetSaveFlag`/`ClearUndoList` 都清不掉，出图后会误伤 verify_delivery。
    """
    Image, _, _ = _pil()
    a = Image.open(cap_path).convert("RGB")
    b = Image.open(alt_path).convert("RGB")
    if a.size != b.size:
        b = b.resize(a.size)
    w, h = a.size
    pa, pb = a.load(), b.load()
    step = step or max(1, w // 400)

    x0, y0, x1, y1 = w, h, -1, -1
    hits = 0
    for y in range(0, h, step):
        for x in range(0, w, step):
            r1, g1, b1 = pa[x, y]
            r2, g2, b2 = pb[x, y]
            if (abs(r1 - r2) <= thresh and abs(g1 - g2) <= thresh
                    and abs(b1 - b2) <= thresh):
                hits += 1
                if x < x0:
                    x0 = x
                if x > x1:
                    x1 = x
                if y < y0:
                    y0 = y
                if y > y1:
                    y1 = y
    if x1 < 0 or y1 < 0 or hits < 40:
        return None
    pad = max(2, step)
    return (max(0, x0 - pad), max(0, y0 - pad), min(w - 1, x1 + pad), min(h - 1, y1 + pad))


def _bg_swap_bbox(doc, app, raw_path: str, w: int, h: int):
    """换应用级纯色背景拍探测帧，与正片差分量轮廓（不改模型、不置脏）。"""
    alt = _pick_alt_bg(raw_path)
    if alt is None:
        return None
    old_prefs = {}
    for k in LOOK_BG_PREF_KEYS:
        try:
            old_prefs[k] = int(app.GetUserPreferenceIntegerValue(k))
        except Exception:  # noqa: BLE001
            return None
    ref_before, ref_doc = {}, {}
    shadow_old = None
    alt_path = os.path.splitext(raw_path)[0] + "-altbg.bmp"
    try:
        try:
            ref_before = sw_com.set_ref_geometry(app, {k: False for k in _MEASURE_REF_KINDS})
        except Exception:  # noqa: BLE001
            ref_before = {}
        try:
            ref_doc = sw_com.set_ref_geometry_doc(doc, {k: False for k in _MEASURE_REF_KINDS})
        except Exception:  # noqa: BLE001
            ref_doc = {}
        shadow_old = _floor_shadows(doc, False)
        try:
            app.SetUserPreferenceIntegerValue(305, 0)  # plain background
            app.SetUserPreferenceIntegerValue(
                99, alt[0] + (alt[1] << 8) + (alt[2] << 16))
            try:
                sw_com._value(doc, "GraphicsRedraw2")
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.28)
            _capture_phase("measure.alt_bmp_save", extra="%dx%d" % (w, h))
            _save(doc, alt_path, w, h)
            _capture_phase("measure.alt_bmp_saved")
        finally:
            for k, v in old_prefs.items():
                try:
                    app.SetUserPreferenceIntegerValue(k, v)
                except Exception:  # noqa: BLE001
                    pass
            if shadow_old is not None:
                try:
                    _floor_shadows(doc, shadow_old)
                except Exception:  # noqa: BLE001
                    pass
            try:
                sw_com.restore_ref_geometry_doc(doc, ref_doc)
            except Exception:  # noqa: BLE001
                pass
            try:
                sw_com.restore_ref_geometry(app, ref_before)
            except Exception:  # noqa: BLE001
                pass
            try:
                sw_com._value(doc, "GraphicsRedraw2")
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.18)
        return _same_bbox(raw_path, alt_path)
    finally:
        try:
            if os.path.exists(alt_path):
                os.remove(alt_path)
        except OSError:
            pass

def _bg_ref(px, w, y, band=8):
    """这一行的背景色。SW 场景背景是**竖向渐变**（上白下浅蓝）、横向均匀，
    所以左右两端那几列就是这一行的背景；取中位数，抗住偶尔被零件压到的列。"""
    vals = []
    for x in list(range(0, min(band, w))) + list(range(max(0, w - band), w)):
        vals.append(px[x, y])
    vals.sort(key=lambda c: c[0] + c[1] + c[2])
    return vals[len(vals) // 2]


def _model_bbox(bmp_path: str, step: int = 0):
    """量零件在这张图里占的范围。

    判据是"和同一行的背景色不一样"，不是"暗"。前两版都栽在这上面：
      · 判"中性/够亮"的时候，SW 背景最亮处就是纯白 (254,254,254)，整张图被
        当成零件，fill=1.00 死循环；
      · 判"亮度 < 110"的时候，能抓到黑边线，但**曲面件的白面接白底没有暗线**，
        圆柱正视量出来的框比真身窄一截，裁下去就把圆柱切掉一块。
    背景是竖向渐变、横向均匀的，于是每一行拿左右两端的中位数当这一行的背景，
    只要某个像素和它差得够多（任一通道 > 26），就是零件。这样白面也算得进来，
    因为它总有明暗/偏色，和那行背景对不上。

    返回 (minx, miny, maxx, maxy)；量不到（空零件）时返回 None。
    """
    Image, _, _ = _pil()
    im = Image.open(bmp_path).convert("RGB")
    w, h = im.size
    px = im.load()
    step = step or max(1, w // 400)

    x0, y0, x1, y1 = w, h, -1, -1
    hits = 0
    for y in range(0, h, step):
        ref = _bg_ref(px, w, y)
        rr, rg, rb = ref
        for x in range(0, w, step):
            r, g, b = px[x, y]
            if (abs(r - rr) > 26) or (abs(g - rg) > 26) or (abs(b - rb) > 26):
                hits += 1
                if x < x0:
                    x0 = x
                if x > x1:
                    x1 = x
                if y < y0:
                    y0 = y
                if y > y1:
                    y1 = y
    if x1 < 0 or y1 < 0 or hits < 200:
        return None
    return (x0, y0, x1, y1)


def dirty_state_fields(dirty_before, dirty_after, stage: str = "view") -> dict:
    """把显示操作前后的脏标记变化转成结构化回包字段。

    view/capture 已不再通过 Body2.HideBody（实机确认它会置脏文档）或改模型
    来取景，正常应干净进、干净出。若仍出现干净进、脏出，不静默当作没事：
    明确 needsSave/dirtyNotice，提示先 save 再 verify_delivery，避免白跑一次
    重开核验才撞 DELIVERY_STALE。
    """
    before = None if dirty_before is None else bool(dirty_before)
    after = None if dirty_after is None else bool(dirty_after)
    out = {
        "documentDirty": after,
        "dirtyBefore": before,
        "dirtyAfter": after,
        "needsSave": bool(after),
    }
    if before is False and after is True:
        out["dirtyNotice"] = (
            "%s 检测到文档从干净变为未保存（可能有临时显示操作残留）；"
            "交付前先 save 再 verify_delivery" % stage
        )
    return out


def _floor_shadows(doc, on):
    """开关地表落影（ISwScene.FloorShadows）。

    为什么非要管这个：SW 默认给零件投一片斜影，那片灰黑和零件贴在一起，
    "这一行背景色"的判据会把它算成零件的一部分，bbox 一路拖到画面角上，
    取景于是把零件缩得很小。关掉落影，画面里只剩零件本身，量出来的框才准。
    只是显示设置，不碰模型；关之前记下原值，退出时还原。
    取不到（老版本 / 接口缺失）就算了，只是图难看一点，不影响能不能看。
    """
    try:
        cfg = sw_com._value(doc, "GetActiveConfiguration")
        scene = sw_com._value(cfg, "GetScene")
        if scene is None:
            return None
        old = bool(sw_com._value(scene, "FloorShadows"))
        scene.FloorShadows = bool(on)
        return old
    except Exception:  # noqa: BLE001
        return None


def _switch_view(doc, view: str, notes: list):
    """切到标准视角。带 "*Top" 这种官方名字，切完才真的停在正交方向。"""
    view_id, _label, sw_name = VIEWS[view]
    try:
        sw_com._value(doc, "ShowNamedView2", sw_name, view_id)
        time.sleep(SWITCH_SETTLE_SEC)
    except Exception as exc:  # noqa: BLE001
        try:
            sw_com._value(doc, "ShowNamedView2", "", view_id)
            time.sleep(SWITCH_SETTLE_SEC)
        except Exception:  # noqa: BLE001
            notes.append("%s 视角切换失败（%s），按当前视角截" % (view, type(exc).__name__))


def _save(doc, path: str, w: int, h: int):
    ok = bool(sw_com._value(doc, "SaveBMP", path, w, h))
    if not ok or not os.path.exists(path) or os.path.getsize(path) < 1024:
        raise sw_com.SwError("VIEW_FAILED：SaveBMP 没写出图（%s）" % path)


def _normalize_names(value):
    """zoom_features 接受 list 或逗号分隔字符串；去空去重保序。"""
    if not value:
        return []
    if isinstance(value, str):
        raw = [p.strip() for p in value.replace("，", ",").split(",")]
    elif isinstance(value, (list, tuple)):
        raw = [str(p).strip() for p in value]
    else:
        raw = [str(value).strip()]
    out = []
    for n in raw:
        if n and n not in out:
            out.append(n)
    return out


# 抓拍检查用背景/材质（2026-12-20 加）。白底 + 银色 emission 0.65 会把银边
# 冲成纯白，轮廓和圆角全糊掉；特写/检查时临时切深灰底并把亮色实体改成
# 低 emission 的中灰「检查银」，拍完在 finally 里还原。
LOOK_BG_PREF_KEYS = (305, 99, 100, 101)  # appearance / plain color / grad top / grad bottom
LOOK_BG_PRESETS = {
    "dark": (52, 60, 73),      # #343C49 深蓝灰：银/黑都能与背景分开
    "mid": (108, 117, 132),    # #6C7584 中灰蓝
    "light": (246, 248, 250),  # #F6F8FA
}
LOOK_INSPECT_TUPLE = (0.78, 0.80, 0.84, 1.0, 1.0, 0.6, 0.5, 0.0, 0.12)


def _parse_bg(value):
    """bg 参数：dark/mid/light/#RRGGBB；空/keep/default 表示不改背景。"""
    if value is None:
        return None, ""
    s = str(value).strip()
    if not s or s.lower() in ("keep", "default", "none"):
        return None, ""
    low = s.lower()
    if low in LOOK_BG_PRESETS:
        return LOOK_BG_PRESETS[low], low
    if s.startswith("#") and len(s) == 7:
        try:
            return (int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16)), s
        except ValueError:
            pass
    raise sw_com.SwError(
        "BAD_REQUEST：无法识别的 bg=%r（可选 dark/mid/light 或 #RRGGBB）" % s)


def _apply_capture_look(doc, app, bg, inspection, notes):
    """临时应用抓拍检查外观：纯色背景 + 亮色实体低 emission 检查银。

    只改当前会话显示，不写模型文件；返回 state 交给 _restore_capture_look。
    """
    state = {"prefs": {}, "bodies": [], "bgApplied": None, "inspected": 0}
    bg_col, bg_name = _parse_bg(bg)
    if bg_col is not None and app is not None:
        try:
            for k in LOOK_BG_PREF_KEYS:
                state["prefs"][k] = int(app.GetUserPreferenceIntegerValue(k))
            # swUserPreferenceIntegerValue_e: 305=背景外观(0=Plain),
            # 99=视口背景色(COLORREF = R + G<<8 + B<<16)
            app.SetUserPreferenceIntegerValue(305, 0)
            app.SetUserPreferenceIntegerValue(
                99, bg_col[0] + (bg_col[1] << 8) + (bg_col[2] << 16))
            state["bgApplied"] = bg_name
        except Exception as exc:  # noqa: BLE001
            notes.append("设置抓拍背景失败（%s：%s），沿用原背景"
                         % (type(exc).__name__, str(exc)[:80]))
            # 已改了一半也先还原，避免把用户背景留在半截状态
            for k, v in state["prefs"].items():
                try:
                    app.SetUserPreferenceIntegerValue(k, v)
                except Exception:  # noqa: BLE001
                    pass
            state["prefs"] = {}
            state["bgApplied"] = None

    if inspection:
        try:
            for b in (doc.GetBodies2(0, True) or []):
                try:
                    m = tuple(float(v) for v in b.MaterialPropertyValues2)
                except Exception:  # noqa: BLE001
                    continue
                # 存名字而不是 COM Body 引用：捕获/量轮廓过程会隐藏再显示实体，
                # 旧 Body 指针可能失效，还原时按名字从 GetBodies2 重新取。
                state["bodies"].append((b.Name, m))
                # 只改亮色实体（银/白色：RGB 均 > 0.85），黑芯/深色不动
                if len(m) >= 9 and m[0] > 0.85 and m[1] > 0.85 and m[2] > 0.85:
                    b.MaterialPropertyValues2 = sw_com.com_array(LOOK_INSPECT_TUPLE, "r8")
                    state["inspected"] += 1
        except Exception as exc:  # noqa: BLE001
            notes.append("应用检查银材质失败（%s：%s）"
                         % (type(exc).__name__, str(exc)[:80]))

    if state["bgApplied"] or state["inspected"]:
        try:
            sw_com._value(doc, "GraphicsRedraw2")
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.45)
    return state


def _restore_capture_look(doc, app, state, notes):
    if not state:
        return
    # 按名字从最新 GetBodies2 取实体再还原（旧 COM Body 引用可能已失效），
    # 还原后回读校验，失败会写进 notes 而不是静默留下灰色材质。
    try:
        fresh = {}
        for b in (doc.GetBodies2(0, True) or []):
            try:
                fresh.setdefault(b.Name, []).append(b)
            except Exception:  # noqa: BLE001
                pass
        bad = []
        for name, m in state.get("bodies", []):
            cand = fresh.get(name) or []
            if not cand:
                bad.append(name)
                continue
            b = cand.pop(0)
            try:
                b.MaterialPropertyValues2 = sw_com.com_array(m, "r8")
            except Exception:  # noqa: BLE001
                bad.append(name)
                continue
            try:
                got = [float(v) for v in b.MaterialPropertyValues2]
                if any(abs(got[i] - m[i]) > 0.02 for i in range(min(len(got), len(m)))):
                    bad.append(name)
            except Exception:  # noqa: BLE001
                pass
        if bad:
            notes.append("检查材质还原异常：%s" % ",".join(bad[:6]))
    except Exception as exc:  # noqa: BLE001
        notes.append("还原检查材质失败（%s）" % type(exc).__name__)
    for k, v in (state.get("prefs") or {}).items():
        try:
            app.SetUserPreferenceIntegerValue(k, v)
        except Exception as exc:  # noqa: BLE001
            notes.append("还原背景偏好 %s 失败（%s）" % (k, type(exc).__name__))
    if state.get("bgApplied") or state.get("inspected"):
        try:
            sw_com._value(doc, "GraphicsRedraw2")
        except Exception:  # noqa: BLE001
            pass


def _select_zoom_targets(doc, names, notes):
    """按特征名逐个加入选择集，供 ViewZoomToSelection 特写取景。

    BODYFEATURE 是零件实体拉伸/旋转的首选；失败时再试 COMPONENT（装配）与
    SKETCH（草图范围）。返回实际选中的名字列表；没选中的写进 notes。
    """
    hit, missing = [], []
    callout = None
    try:
        callout = sw_com.empty_dispatch()
    except Exception:  # noqa: BLE001
        callout = None
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    for name in names:
        ok = False
        for typ in ("BODYFEATURE", "SKETCH", "COMPONENT"):
            try:
                ok = bool(doc.Extension.SelectByID2(
                    name, typ, 0.0, 0.0, 0.0, bool(hit), 0, callout, 0))
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                break
        if ok:
            hit.append(name)
        else:
            missing.append(name)
    if missing:
        notes.append("特写取景：未选中 %s（将按已选中的 %d 个特征取景）"
                     % (",".join(missing), len(hit)))
    return hit, missing


def _zoom_to_selection(doc, names, view, notes):
    """拉近到一组特征的外包框，返回 (hit, missing, zoomed)。"""
    hit, missing = _select_zoom_targets(doc, names, notes)
    if not hit:
        notes.append("%s 特写取景未命中任何特征，退回 ViewZoomtofit2" % view)
        return hit, missing, False
    zoomed = False
    try:
        sw_com._value(doc, "ViewZoomToSelection")
        time.sleep(max(ZOOM_SETTLE_SEC, 0.35))
        zoomed = True
    except Exception as exc:  # noqa: BLE001
        notes.append("%s ViewZoomToSelection 失败（%s），退回 ViewZoomtofit2"
                     % (view, type(exc).__name__))
    finally:
        try:
            doc.ClearSelection2(True)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.12)
    return hit, missing, zoomed


def _fill_of(box, w, h):
    if not box:
        return 0.0
    return max((box[2] - box[0]) / float(w), (box[3] - box[1]) / float(h))


def _measure(doc, raw_path: str, w: int, h: int, notes: list, round_tag: str = "",
             app=None):
    """量零件在当前画面里占多少。

    优先换应用级背景色拍探测帧、与正片差出模型（不再 HideBody，避免置脏）；
    取不到应用对象或反差不足时退回按行背景色比较。"""
    _capture_phase("measure.raw_bmp_save", extra="%dx%d" % (w, h))
    _save(doc, raw_path, w, h)
    _capture_phase("measure.raw_bmp_saved")
    box = None
    if app is not None:
        try:
            box = _bg_swap_bbox(doc, app, raw_path, w, h)
        except Exception as exc:  # noqa: BLE001
            notes.append("换背景测轮廓失败（%s），退回按背景色量取" % type(exc).__name__)
    if box is None:
        box = _model_bbox(raw_path)
    return box


def _touches_edge(box, w, h):
    return box[0] <= 2 or box[1] <= 2 or box[2] >= w - 3 or box[3] >= h - 3


def _framed_capture(doc, view: str, raw_path: str, w: int, h: int, notes: list, app=None):
    """切视角 → ViewZoomtofit2 → 量轮廓。返回 (fill, box)。

    为什么不再"数拍子"缩放（2026-12-09 改）：
      ViewZoomin 是朝**视口中心**放大的。零件在画面里只要不居中，每放大
      一档就被往外甩一段；右视图零件最窄、最需要放大，连放 8 档后整块被
      推出画面，量出来的框落在纯背景上，格子里一片空白。Zoomtofit 一步就
      把零件摆进画面并留好边，不需要再猜该放几档。

    唯一还要动的方向是"退"：零件贴着画面边缘会被切，退一档是朝中心收，
    不会重演往外的漂移。退三轮还贴边就按现状裁并说明。
    """
    _switch_view(doc, view, notes)

    try:
        sw_com._value(doc, "ViewZoomtofit2")
        time.sleep(ZOOM_SETTLE_SEC)
    except Exception as exc:  # noqa: BLE001
        notes.append("%s ViewZoomtofit2 失败（%s），按当前画面裁"
                     % (view, type(exc).__name__))

    box = _measure(doc, raw_path, w, h, notes, app=app)
    if box is None:
        return 0.0, None

    for _round in range(MAX_ROUNDS):
        if not _touches_edge(box, w, h):
            break
        if _round == MAX_ROUNDS - 1:
            notes.append("%s 零件一直贴边，可能被画面切掉一点" % view)
            break
        try:
            sw_com._value(doc, "ViewZoomout")
            time.sleep(ZOOM_SETTLE_SEC)
        except Exception as exc:  # noqa: BLE001
            notes.append("%s ViewZoomout 失败（%s），按当前画面裁"
                         % (view, type(exc).__name__))
            break
        box = _measure(doc, raw_path, w, h, notes, app=app)
        if box is None:
            return 0.0, None

    fill = _fill_of(box, w, h)
    if fill < FILL_ACCEPT_LO:
        notes.append("%s 零件在画面里占比偏小（fill=%.2f），按量到的轮廓裁" % (view, fill))
    elif fill > FILL_ACCEPT_HI:
        notes.append("%s 量到的轮廓几乎铺满画面（fill=%.2f），可能含画面装饰" % (view, fill))
    return fill, box


def capture_single(doc, view: str, out_path: str, app=None,
                   width: int = 2400, height: int = 1000,
                   out_width: int = 2200, out_height: int = 760,
                   zoom_out: int = 0, margin_rounds: int = 4,
                   crop: bool = True, hide_refs: bool = True,
                   ref_kinds=("planes", "sketches", "origins", "axes"),
                   zoom_features=None, bg=None, inspection=False,
                   notes: list | None = None, fast_mesh: bool = False,
                   degrade_reason: str = "") -> dict:
    """单视角宽幅截图：切视角 → ZoomToFit → 固定退档 + 贴边自动退档 → 存图。

    与 ``look()`` 看板的区别：
      · 输出比例可按零件长宽比自定义（长件不再被固定 4:3 格子裁掉右端）；
      · 基准面/草图/原点/轴用**全局显示开关**临时隐藏（不依赖选择集和焦点，
        比 SelectByID2+EditHide 稳），finally 里按原值还原；
      · 返回 ``clipped``（退到上限仍贴边）和 ``box``，调用方可据此再加大 zoom_out。

    ``zoom_out`` 是 ZoomToFit 之后固定再退的档数（长件留边用）；``margin_rounds``
    是量到贴边时最多自动补退几档。crop=True 时按轮廓裁剪并等比放进 out 画布，
    False 时整帧转 PNG（保留 SW 背景）。

    ``zoom_features``：特写抓拍模式。传一个或多个特征名（如 ["徽章黑座"] 或
    "左翼银底,右翼银底"），切完视角后选中这些特征 → ViewZoomToSelection
    把取景拉近到它们的外包框 → 清选择集消除高亮 → 再走贴边退档/裁切。
    整剑图里护手只占约 530 px，用这个模式可以把护手/徽章放大 10 倍以上；
    未命中任何特征时自动退回 ViewZoomtofit2，并在 notes 里说明。

    ``bg`` / ``inspection``（检查用临时显示，不写模型）：
      bg="dark"|"mid"|"light"|"#RRGGBB" 把背景临时切成纯色（dark=#343C49），
      inspection=True 把亮色实体（RGB 均 >0.85，如银色）临时换成低 emission
      中灰检查银（0.78/0.80/0.84, emission 0.12），避免白底+强自发光糊掉轮廓。
      两者都在 finally 自动还原；inspection=True 未显式给 bg 时默认用 dark。
    """
    zoom_names = _normalize_names(zoom_features)
    if inspection and (bg is None or str(bg).strip() == "" or str(bg).strip().lower() == "inspection"):
        bg = "dark"
    notes = notes if notes is not None else []
    # T11：入口先统一校验视角枚举，非法值直接 BAD_REQUEST，不落到下面的
    # VIEWS[view] 里抛 KeyError；合法别名也在这里归一成 canonical 键。
    view = normalize_view(view)
    Image, _, _ = _pil()

    old_refs = {}
    old_refs_doc = {}
    ref_changed = []
    dirty_before = None
    _started = time.perf_counter()
    _capture_phase("single.start", _started)
    try:
        dirty_before = sw_com.is_dirty(doc)
    except Exception:  # noqa: BLE001
        dirty_before = None
    if hide_refs and app is not None:
        _capture_phase("single.hide_refs", _started)
        try:
            old_refs = sw_com.set_ref_geometry(app, {k: False for k in ref_kinds})
            # 2026-12-14：全局关了也不够——文档级偏好是另一套，常常还是 True。
            # 手轮-键槽的等轴测图里「基准面1」框和「基准轴1」名字就是漏在这一层。
            try:
                old_refs_doc = sw_com.set_ref_geometry_doc(
                    doc, {k: False for k in ref_kinds})
            except Exception as exc:  # noqa: BLE001
                notes.append("文档级参考几何隐藏失败:%s" % exc)
            ref_changed = [k for k, st in old_refs.items()
                            if st.get("before") != st.get("after")]
            ref_changed += ["doc:" + k for k, st in old_refs_doc.items()
                            if st.get("before") != st.get("after")]
            if not ref_changed:
                # 两级开关本就为关却仍有基准面/原点入镜：多为参考面默认边线。
                # SW2024 类型库已无 EditHide/EditShow，无法按名隐藏单个参考面。
                notes.append(
                    "参考几何全局与文档级开关本就为关；若仍有基准面/原点边线入镜，"
                    "属默认边线，SW2024 无 EditHide 自动化接口，需在特征树手动隐藏"
                )
        except Exception as exc:  # noqa: BLE001
            notes.append("隐藏参考几何失败:%s" % exc)

    raw = os.path.splitext(out_path)[0] + ".bmp"
    box = None
    clipped = False
    rounds = 0
    zoom_hit, zoom_missing, zoomed = [], [], False
    look_state = {"prefs": {}, "bodies": [], "bgApplied": None, "inspected": 0}
    try:
        if bg is not None or inspection:
            _capture_phase("single.look", _started)
            look_state = _apply_capture_look(doc, app, bg, bool(inspection), notes)
        _capture_phase("single.switch_view", _started, "view=%s" % view)
        _switch_view(doc, view, notes)
        _capture_phase("single.zoom_fit", _started)
        if zoom_names:
            zoom_hit, zoom_missing, zoomed = _zoom_to_selection(doc, zoom_names, view, notes)
        if not zoomed:
            try:
                sw_com._value(doc, "ViewZoomtofit2")
                time.sleep(ZOOM_SETTLE_SEC)
            except Exception as exc:  # noqa: BLE001
                notes.append("%s zoomfit失败:%s" % (view, type(exc).__name__))

        for _ in range(max(0, int(zoom_out))):
            try:
                sw_com._value(doc, "ViewZoomout")
                time.sleep(ZOOM_SETTLE_SEC)
                rounds += 1
            except Exception as exc:  # noqa: BLE001
                notes.append("zoomout失败:%s" % type(exc).__name__)
                break

        if fast_mesh:
            # 大网格降级：不做换背景/按行量轮廓（每轮要 2+ 次 SaveBMP），
            # 只拍 1 张降分辨率整帧再缩放到目标画布，避免 300 s 操作超时。
            _capture_phase("single.fast_save", _started, "%dx%d" % (width, height))
            _save(doc, raw, width, height)
            _capture_phase("single.fast_png", _started)
            notes.append(
                "大网格降级抓拍：跳过轮廓测量与贴边退档，仅拍 1 张 %dx%d 整帧"
                "（%s）" % (width, height, degrade_reason or "fast_mesh=true"))
            box = None
        else:
            _capture_phase("single.measure_initial", _started)
            box = _measure(doc, raw, width, height, notes, app=app)
            _capture_phase("single.measure_initial_done", _started,
                           "box=%s" % (list(box) if box else None))

            for _round_i in range(0 if zoomed else max(0, int(margin_rounds))):
                if box is not None and not _touches_edge(box, width, height):
                    break
                try:
                    sw_com._value(doc, "ViewZoomout")
                    time.sleep(ZOOM_SETTLE_SEC)
                    rounds += 1
                except Exception as exc:  # noqa: BLE001
                    notes.append("zoomout失败:%s" % type(exc).__name__)
                    break
                _capture_phase("single.measure_round_%d" % (_round_i + 1), _started)
                box = _measure(doc, raw, width, height, notes, app=app)
                _capture_phase("single.measure_round_%d_done" % (_round_i + 1), _started)

        if box is not None and _touches_edge(box, width, height):
            if zoomed:
                # 特写只看局部，周边零件延伸到画面边缘是正常的；目标已由
                # ViewZoomToSelection 完整入镜，不当作裁切失败，也不再自动退档
                # （自动退档会把特写又拉回中景，还多花几轮 SaveBMP 时间）。
                notes.append("特写模式：周边零件延伸到画面边缘（正常）；"
                             "目标特征已完整入镜，如需留白可加 zoom_out")
            else:
                clipped = True
                notes.append("零件仍贴边，可能被裁切；建议加大 zoom_out 或输出更宽的比例")

        _capture_phase("single.write_png", _started, "crop=%s" % bool(crop and box))
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        if fast_mesh:
            Image.open(raw).convert("RGB").resize(
                (out_width, out_height), Image.LANCZOS).save(out_path, "PNG")
        elif crop and box:
            _cell_image(raw, box, out_width, out_height, out_path)
        else:
            Image.open(raw).convert("RGB").save(out_path, "PNG")
    finally:
        _capture_phase("single.cleanup", _started)
        try:
            _restore_capture_look(doc, app, look_state, notes)
        except Exception:  # noqa: BLE001
            pass
        if old_refs and app is not None:
            try:
                sw_com.restore_ref_geometry(app, old_refs)
                if old_refs_doc:
                    sw_com.restore_ref_geometry_doc(doc, old_refs_doc)
                sw_com._value(doc, "GraphicsRedraw2")
            except Exception:  # noqa: BLE001
                pass
            # 2026-12-27 实机定位：真正置脏的是旧测量里的 Body2.HideBody（已改为
            # 换应用级背景色差分）；文档级参考几何开关与 FloorShadows 还原后不置脏。
            # 仍保留脏标记结构化字段，出现意外脏状态时在 return 前如实提示。
        try:
            if os.path.exists(raw):
                os.remove(raw)
        except OSError:
            pass

    dirty_after = None
    try:
        dirty_after = bool(sw_com.is_dirty(doc))
    except Exception:  # noqa: BLE001
        dirty_after = None
    dirty_fields = dirty_state_fields(dirty_before, dirty_after, "capture")
    if dirty_fields.get("dirtyNotice") and dirty_fields["dirtyNotice"] not in notes:
        notes.append(dirty_fields["dirtyNotice"])
    ret = {
        "path": out_path,
        "width": out_width,
        "height": out_height,
        "box": list(box) if box else None,
        "clipped": clipped,
        "zoomRounds": rounds,
        "zoomMode": bool(zoomed),
        "zoomFeatures": zoom_hit,
        "zoomMissing": zoom_missing,
        "bgApplied": look_state.get("bgApplied"),
        "inspection": bool(inspection),
        "inspectedBodies": look_state.get("inspected", 0),
        "refChanged": ref_changed,
        "refToggles": old_refs,
        "bytes": os.path.getsize(out_path) if os.path.exists(out_path) else 0,
        "degraded": bool(fast_mesh),
        "degradeReason": degrade_reason or ("fast_mesh=true" if fast_mesh else ""),
        "renderWidth": width,
        "renderHeight": height,
        "notes": notes,
    }
    ret.update(dirty_fields)
    return ret


def capture_window(doc, out_path: str, app=None, scope: str = "window",
                   status_height: int = 140, settle_ms: int = 300,
                   notes: list | None = None) -> dict:
    """截 SolidWorks 主窗口整窗或底部状态栏（真实桌面抓取）。

    用于验收右下角“完全定义/欠定义”等界面状态；不会进入/退出草图编辑态。
    通过枚举标题含 SOLIDWORKS 的可见顶层窗口定位主窗，激活目标文档后
    把窗口置前，再按实际 DPI 缩放映射窗口矩形，从全屏桌面抓图里裁剪。
    """
    scope = str(scope or "window").strip().lower()
    if scope in ("whole", "full", "screen"):
        scope = "window"
    if scope in ("status", "status_bar"):
        scope = "statusbar"
    if scope not in ("window", "statusbar"):
        raise sw_com.SwError("BAD_REQUEST：scope 只支持 viewport/window/statusbar")
    notes = notes if notes is not None else []
    try:
        import win32con
        import win32api
        import win32gui
        from PIL import ImageGrab
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "WINDOW_CAPTURE_UNAVAILABLE：桌面窗口截图需要 pywin32 和 Pillow（%s）"
            % type(exc).__name__
        )

    doc_title = ""
    try:
        doc_title = sw_com.doc_title(doc) or ""
    except Exception:  # noqa: BLE001
        doc_title = ""
    activated = False
    if doc_title:
        try:
            activated = bool(sw_com._activate_doc(doc, doc_title))
        except Exception:  # noqa: BLE001
            activated = False
        if activated:
            time.sleep(0.15)

    cands = []

    def _enum(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        if win32gui.GetWindowTextLength(hwnd) <= 0:
            return True
        title = win32gui.GetWindowText(hwnd) or ""
        cls = win32gui.GetClassName(hwnd) or ""
        if "SOLIDWORKS" not in title.upper() and "SOLIDWORKS" not in cls.upper():
            return True
        score = 0
        if doc_title and doc_title.lower() in title.lower():
            score += 100
        if "SOLIDWORKS" in title.upper():
            score += 20
        if cls.upper().startswith("SOLIDWORKS"):
            score += 10
        cands.append((score, hwnd, title, cls))
        return True

    win32gui.EnumWindows(_enum, None)
    if not cands:
        raise sw_com.SwError("WINDOW_NOT_FOUND：没找到可见的 SolidWorks 主窗口")
    cands.sort(key=lambda x: x[0], reverse=True)
    score, hwnd, win_title, win_cls = cands[0]
    title_matched = bool(doc_title and doc_title.lower() in win_title.lower())
    if doc_title and not title_matched:
        notes.append("窗口标题未包含目标文档名 %r（当前标题 %r），仍按唯一 SolidWorks 主窗抓取"
                     % (doc_title, win_title))

    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.BringWindowToTop(hwnd)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:  # noqa: BLE001
            pass
    except Exception as exc:  # noqa: BLE001
        notes.append("窗口置前失败（%s: %s），按当前桌面叠放抓取" % (type(exc).__name__, exc))
    if settle_ms > 0:
        time.sleep(settle_ms / 1000.0)

    rect = win32gui.GetWindowRect(hwnd)
    full = ImageGrab.grab(all_screens=True)
    # 进程可能没声明 DPI aware：GetWindowRect 给逻辑像素，ImageGrab 给物理像素。
    # 用逻辑虚拟屏尺寸与实际图像宽高的比值得出缩放，避免 2x 屏只截到左上角。
    vx = win32api.GetSystemMetrics(76)
    vy = win32api.GetSystemMetrics(77)
    vw = win32api.GetSystemMetrics(78)
    vh = win32api.GetSystemMetrics(79)
    scale_x = (full.width / vw) if vw > 0 else 1.0
    scale_y = (full.height / vh) if vh > 0 else 1.0
    x1 = int(round((rect[0] - vx) * scale_x))
    y1 = int(round((rect[1] - vy) * scale_y))
    x2 = int(round((rect[2] - vx) * scale_x))
    y2 = int(round((rect[3] - vy) * scale_y))
    x1 = max(0, min(full.width - 1, x1))
    y1 = max(0, min(full.height - 1, y1))
    x2 = max(x1 + 1, min(full.width, x2))
    y2 = max(y1 + 1, min(full.height, y2))
    img = full.crop((x1, y1, x2, y2))
    full_w, full_h = img.width, img.height
    status_crop = None
    if scope == "statusbar":
        try:
            sh = max(1, int(status_height))
        except (TypeError, ValueError):
            sh = 140
        top = max(0, img.height - sh)
        img = img.crop((0, top, img.width, img.height))
        status_crop = {"top": top, "height": img.height, "requestedHeight": sh}
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    img.save(out_path)
    return {
        "path": out_path,
        "width": img.width,
        "height": img.height,
        "scope": scope,
        "window": {
            "hwnd": int(hwnd),
            "title": win_title,
            "className": win_cls,
            "titleMatched": title_matched,
            "logicalRect": list(rect),
            "physicalRect": [x1, y1, x2, y2],
            "scale": [round(scale_x, 4), round(scale_y, 4)],
            "windowSize": [full_w, full_h],
            "activated": activated,
        },
        "statusbar": status_crop,
        "bytes": os.path.getsize(out_path) if os.path.exists(out_path) else 0,
        "notes": notes,
    }


def _cell_image(raw_path: str, box, cell_w: int, cell_h: int, out_path: str):
    """按轮廓裁掉背景，等比缩放进格子、居中摆放。

    裁的时候四周留 CROP_PAD（按长边的比例），零件不会顶到格子上；等比缩放
    保证形状不变形；居中摆放顺带治了 SW"缩放不居中"的毛病。
    """
    Image, _, _ = _pil()
    im = Image.open(raw_path).convert("RGB")
    # 画布底色取样：优先用整幅图里占显著比例的主色（纯色背景时稳），
    # 否则回退左上角。曾遇到 SaveBMP 左上角 (2,2) 是灰边、主体背景是深灰，
    # 导致裁后补边出现一圈异色相框（2026-12-20 右翼特写）。
    bg = im.getpixel((2, 2))
    try:
        from collections import Counter
        sw_, sh_ = max(1, im.size[0] // 8), max(1, im.size[1] // 8)
        sm = im.resize((sw_, sh_))
        mc, cnt = Counter(sm.getdata()).most_common(1)[0]
        if cnt >= sw_ * sh_ * 0.15:
            bg = mc
    except Exception:  # noqa: BLE001
        pass

    if not box:
        canvas = Image.new("RGB", (cell_w, cell_h), bg)
        scale = min(cell_w / float(im.size[0]), cell_h / float(im.size[1]))
        new = (max(1, int(im.size[0] * scale)), max(1, int(im.size[1] * scale)))
        canvas.paste(im.resize(new, getattr(Image, "Resampling", Image).LANCZOS),
                     ((cell_w - new[0]) // 2, (cell_h - new[1]) // 2))
        canvas.save(out_path, "PNG")
        return

    x0, y0, x1, y1 = box
    bw, bh = max(1, x1 - x0), max(1, y1 - y0)
    pad = int(max(bw, bh) * CROP_PAD)
    crop = im.crop((max(0, x0 - pad), max(0, y0 - pad),
                   min(im.size[0], x1 + pad), min(im.size[1], y1 + pad)))

    canvas = Image.new("RGB", (cell_w, cell_h), bg)
    scale = min(cell_w * CELL_FILL / crop.size[0], cell_h * CELL_FILL / crop.size[1])
    new = (max(1, int(crop.size[0] * scale)), max(1, int(crop.size[1] * scale)))
    canvas.paste(crop.resize(new, getattr(Image, "Resampling", Image).LANCZOS),
                 ((cell_w - new[0]) // 2, (cell_h - new[1]) // 2))
    canvas.save(out_path, "PNG")


def _facts_text(facts: dict) -> str:
    if not facts:
        return ""
    parts = []
    vol = facts.get("volume_mm3")
    if vol is not None:
        parts.append("体积 %.1f mm³" % vol)
    area = facts.get("surface_area_mm2")
    if area is not None:
        parts.append("表面积 %.0f mm²" % area)
    box = facts.get("bbox") or {}
    size = box.get("size_mm")
    if size and len(size) == 3:
        parts.append("包围盒 %.1f×%.1f×%.1f mm" % (size[0], size[1], size[2]))
    return " ｜ ".join(parts)


def _compose(cells, out_path, fmt, title, subtitle, cols, total_w, quality):
    """拼看板：每格上方一条抬头写视角名（画在图像外面，不压零件），底部写数字。"""
    Image, ImageDraw, _ = _pil()

    gap = max(10, total_w // 150)
    grid_w = int((total_w - gap * (cols + 1)) / cols)
    grid_h = int(grid_w * CELL_ASPECT)
    head_h = max(20, int(grid_w / 26) + 12)
    rows = int(math.ceil(len(cells) / float(cols)))

    pad = gap
    title_font = _font(max(15, int(grid_w / 22)))
    foot_font = _font(max(11, int(grid_w / 30)))
    label_font = _font(max(12, int(grid_w / 26)))
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))

    title_h = title_off = 0
    if title:
        tb = probe.textbbox((0, 0), title, font=title_font)
        title_h = (tb[3] - tb[1]) + 10
        title_off = -tb[1]
    foot_h = foot_off = 0
    if subtitle:
        fb = probe.textbbox((0, 0), subtitle, font=foot_font)
        foot_h = (fb[3] - fb[1]) + 10
        foot_off = -fb[1]

    W = total_w
    H = pad + title_h + rows * (head_h + grid_h + gap) + foot_h + pad
    canvas = Image.new("RGB", (W, H), (28, 30, 34))
    draw = ImageDraw.Draw(canvas, "RGBA")

    if title:
        draw.text((pad, pad + title_off), title, font=title_font, fill=(235, 238, 242))

    for idx, cell in enumerate(cells):
        row, col = divmod(idx, cols)
        x = pad + col * (grid_w + gap)
        y = pad + title_h + row * (head_h + grid_h + gap)

        draw.rectangle([x, y, x + grid_w, y + head_h], fill=(44, 48, 54))
        lb = draw.textbbox((0, 0), cell["label"], font=label_font)
        draw.text((x + 8, y + (head_h - (lb[3] - lb[1])) // 2 - lb[1]),
                  cell["label"], font=label_font, fill=(235, 238, 242))

        img = Image.open(cell["path"]).convert("RGB")
        if img.size != (grid_w, grid_h):
            img = img.resize((grid_w, grid_h), getattr(Image, "Resampling", Image).LANCZOS)
        canvas.paste(img, (x, y + head_h))
        draw.rectangle([x, y, x + grid_w, y + head_h + grid_h], outline=(90, 96, 104))

    if subtitle:
        draw.text((pad, pad + title_h + rows * (head_h + grid_h + gap) + foot_off), subtitle,
                  font=foot_font, fill=(170, 178, 188))

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    if fmt in ("jpg", "jpeg"):
        canvas.save(out_path, "JPEG", quality=quality, optimize=True)
    else:
        canvas.save(out_path, "PNG", optimize=True)
    return {"width": W, "height": H, "cellWidth": grid_w, "cellHeight": grid_h, "cols": cols}


_QUALITY_PRESETS = {
    "high": 95, "max": 95, "ultra": 95, "高": 95, "high_quality": 95,
    "medium": 88, "normal": 88, "中": 88, "标准": 88,
    "low": 72, "draft": 72, "低": 72,
}


def parse_quality(value, default=88):
    """JPEG 质量归一化：接受 60~95 数值或 low/medium/high 预设。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        q = int(round(float(value)))
    else:
        text = str(value).strip().lower()
        if text in _QUALITY_PRESETS:
            q = _QUALITY_PRESETS[text]
        else:
            try:
                q = int(round(float(text)))
            except Exception as exc:  # noqa: BLE001
                raise sw_com.SwError(
                    "BAD_REQUEST：quality 应是 60~95 的整数或 low/medium/high，收到 %r" % (value,)
                ) from exc
    return max(60, min(q, 95))


def _resolve_out_path(out_path) -> tuple[str, str]:
    """解析 view 看板输出路径与格式；空路径先落默认 shots 目录再校验后缀。"""
    raw = str(out_path or "").strip()
    out_path = ""
    if raw:
        # sw_forge_runtime 只在 forge_server 进程里存在（它把自己挂成这个别名），
        # 单独跑 shot.py 自测时按同样口径兜底。
        try:
            from sw_forge_runtime import _abs_path
            out_path = _abs_path(raw)
        except Exception:  # noqa: BLE001
            out_path = os.path.abspath(os.path.expanduser(raw))
    if not out_path:
        # 不能把空字符串直接送 os.path.abspath：那会变成 cwd，后缀检查再报
        # “输出只支持 .png / .jpg，收到 ''”，看起来像扩展名错误，实际是没给路径。
        out_path = os.path.join(shots_dir(), "look-%s.png" % time.strftime("%Y%m%d-%H%M%S"))
    ext = os.path.splitext(out_path)[1].lower().lstrip(".")
    if ext not in ("png", "jpg", "jpeg"):
        raise sw_com.SwError(
            "BAD_REQUEST：输出只支持 .png / .jpg，收到 %r（path=%r）" % (ext, out_path))
    return out_path, "jpg" if ext in ("jpg", "jpeg") else "png"


def look(doc, out_path: str = "", views=None, total_w: int = 1400, cols: int = 2, app=None,
         title: str = "", facts: dict = None, quality=88,
         keep_bmp: bool = False, annotate: bool = True) -> dict:
    """主入口：逐视角切图取景 → 拼看板 → 返回路径与数字。"""
    _pil()  # 早失败：PIL 不在就别让 SW 白跑四遍

    chosen = parse_views(views)
    cols = max(1, min(int(cols or 2), len(chosen)))
    total_w = max(600, min(int(total_w or 1400), 2400))
    quality = parse_quality(quality, 88)
    out_path, fmt = _resolve_out_path(out_path)

    if os.path.exists(out_path):
        try:
            os.remove(out_path)
        except OSError as exc:
            raise sw_com.SwError("FILE_LOCKED：看图目标删不掉 %s（%s）" % (out_path, exc))

    started = time.time()
    _t_start = time.perf_counter()
    _timing = {"views": [], "composeMs": 0.0, "shadowMs": 0.0}
    tmp_dir = tempfile.mkdtemp(prefix="swforge-look-")
    cells, notes, failed = [], [], []

    gap = max(10, total_w // 150)
    cell_w = int((total_w - gap * (cols + 1)) / cols)
    cell_h = int(cell_w * CELL_ASPECT)
    # 抓图尺寸比格子大一圈：裁完之后还要缩，抓小了会糊
    cap_w, cap_h = int(cell_w * CAPTURE_ZOOM), int(cell_h * CAPTURE_ZOOM)

    # 关掉落影再量：影子和零件贴在一起，会把"占多少画面"量虚。
    _t = time.perf_counter()
    shadow_old = _floor_shadows(doc, False)
    _timing["shadowMs"] += round((time.perf_counter() - _t) * 1000.0, 1)
    try:
        for view in chosen:
            raw = os.path.join(tmp_dir, "raw-%s.bmp" % view)
            _tv = time.perf_counter()
            try:
                fill, box = _framed_capture(doc, view, raw, cap_w, cap_h, notes, app=app)
                _tc = time.perf_counter()
                cell_path = os.path.join(tmp_dir, "cell-%s.png" % view)
                _cell_image(raw, box, cell_w, cell_h, cell_path)
                _timing["views"].append({
                    "view": view,
                    "captureMs": round((_tc - _tv) * 1000.0, 1),
                    "cellMs": round((time.perf_counter() - _tc) * 1000.0, 1),
                })
                cells.append({
                    "view": view,
                    "label": VIEWS[view][1],
                    "path": cell_path,
                    "fill": round(fill, 3),
                })
            except Exception as exc:  # noqa: BLE001
                failed.append({"view": view, "error": str(exc)})

        if not cells:
            raise sw_com.SwError(
                "VIEW_FAILED：%d 个视角一张都没截出来（%s）"
                % (len(chosen), failed[0]["error"] if failed else "未知原因")
            )

        subtitle = _facts_text(facts) if annotate else ""
        _t = time.perf_counter()
        lay = _compose(cells, out_path, fmt, title or "", subtitle, min(cols, len(cells)),
                       total_w, quality)
        _timing["composeMs"] = round((time.perf_counter() - _t) * 1000.0, 1)
    finally:
        if shadow_old is not None:
            _t = time.perf_counter()
            _floor_shadows(doc, shadow_old)
            _timing["shadowMs"] += round((time.perf_counter() - _t) * 1000.0, 1)
        if keep_bmp:
            keep_dir = shots_dir()
            os.makedirs(keep_dir, exist_ok=True)
            for name in os.listdir(tmp_dir):
                if name.startswith("raw-"):
                    try:
                        shutil.move(os.path.join(tmp_dir, name), os.path.join(keep_dir, name))
                    except Exception:  # noqa: BLE001
                        pass
        shutil.rmtree(tmp_dir, ignore_errors=True)

    data = {
        "ok": True,
        "path": out_path,
        "bytes": os.path.getsize(out_path),
        "format": fmt,
        "width": lay["width"],
        "height": lay["height"],
        "cellWidth": lay["cellWidth"],
        "cellHeight": lay["cellHeight"],
        "views": [{"view": c["view"], "label": c["label"], "fill": c["fill"],
                   "labelVerified": False} for c in cells],
        "viewNote": VIEW_LABEL_NOTE,
        "facts": subtitle,
        "elapsedMs": int((time.time() - started) * 1000),
        "timing": dict(_timing, totalMs=round((time.perf_counter() - _t_start) * 1000.0, 1)),
    }
    if failed:
        data["failed"] = failed
    if notes:
        data["notes"] = notes
    return data
