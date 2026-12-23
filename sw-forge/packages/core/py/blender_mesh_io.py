# -*- coding: utf-8 -*-
"""Blender 可选适配器：借用本机 Blender 做 FBX / BLEND / glTF / OBJ / STL / PLY 导入导出。

本文件既能被 Python 侧 op 导入（find_blender / convert_with_blender），
也能作为 `blender --background --python blender_mesh_io.py -- --job job.json`
在 Blender 内部执行（只写 JSON 报告文件，避免解析 Blender 日志输出）。

- 未安装 Blender：find_blender 返回 None，op 侧明确报 BLENDER_NOT_FOUND。
- 只处理静态网格导入/导出；材质/动画/骨骼不保证保留；导出后能用离线内核读的
  格式由 op 回读校验，FBX/BLEND 等需后续再经 Blender 转成通用网格核验。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BLENDER_IMPORT_FORMATS = frozenset({
    ".blend", ".fbx", ".glb", ".gltf", ".obj", ".ply", ".stl", ".dae", ".usd", ".usdz",
})
BLENDER_EXPORT_FORMATS = frozenset({
    ".blend", ".fbx", ".glb", ".gltf", ".obj", ".ply", ".stl",
})
# 输出后可直接回到离线内核读取做回读校验的格式
OFFLINE_READBACK_FORMATS = frozenset({".glb", ".gltf", ".obj", ".ply", ".stl"})


class BlenderAdapterError(ValueError):
    """Blender 适配器输入或执行错误。"""


class BlenderNotFoundError(BlenderAdapterError):
    """本机找不到 Blender 可执行文件。"""


def _candidate_exes():
    for key in ("SW_FORGE_BLENDER", "BLENDER_EXE", "BLENDER_BIN"):
        raw = str(os.environ.get(key) or "").strip().strip('"')
        if raw:
            p = Path(raw).expanduser()
            if p.is_file():
                yield str(p.resolve())
            elif p.is_dir():
                found = sorted(p.rglob("blender.exe"))
                for item in found:
                    yield str(item.resolve())
    roots = [
        Path(r"D:\DevTools\blender"),
        Path(r"D:\blender"),
        Path(r"C:\Program Files\Blender Foundation"),
        Path(r"C:\Program Files\Blender"),
    ]
    for root in roots:
        if root.is_dir():
            for item in sorted(root.rglob("blender.exe")):
                yield str(item.resolve())
    for drive in ("C", "D", "E", "F", "G", "H"):
        for rel in (r"SteamLibrary\steamapps\common\Blender\blender.exe",
                    r"Steam\steamapps\common\Blender\blender.exe",
                    r"Program Files\Steam\steamapps\common\Blender\blender.exe"):
            cand = Path("%s:\\%s" % (drive, rel))
            if cand.is_file():
                yield str(cand)


def find_blender():
    seen = set()
    for exe in _candidate_exes():
        key = os.path.normcase(os.path.abspath(exe))
        if key in seen:
            continue
        seen.add(key)
        if os.path.isfile(exe):
            return exe
    return None


def blender_version(exe, timeout_s=30):
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True,
                             timeout=timeout_s, encoding="utf-8", errors="replace")
        first = (out.stdout or "").splitlines()[0].strip() if out.stdout else ""
        return first or (out.stderr or "").strip()[:120]
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# 以下部分在 Blender 进程内运行
# ---------------------------------------------------------------------------
def _op(name):
    import bpy
    group, attr = name.split(".", 1)
    target = getattr(bpy.ops, group, None)
    fn = getattr(target, attr, None) if target is not None else None
    if fn is None:
        raise RuntimeError("Blender 缺少操作符 %s" % name)
    return fn


def _call_op(name, **kwargs):
    return _op(name)(**kwargs)


def _call_first(names, **kwargs):
    last = None
    for name in names:
        try:
            return _call_op(name, **kwargs)
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise RuntimeError("Blender 操作符均失败 %s：%s" % (names, last))


def _import_into_scene(src, ext):
    if ext == ".blend":
        _call_op("wm.open_mainfile", filepath=src)
        return
    _call_op("wm.read_factory_settings", use_empty=True)
    if ext == ".obj":
        _call_first(["wm.obj_import", "import_scene.obj"], filepath=src)
    elif ext == ".stl":
        _call_first(["wm.stl_import", "import_mesh.stl"], filepath=src)
    elif ext == ".ply":
        _call_first(["wm.ply_import", "import_mesh.ply"], filepath=src)
    elif ext in (".glb", ".gltf"):
        _call_op("import_scene.gltf", filepath=src)
    elif ext == ".fbx":
        _call_op("import_scene.fbx", filepath=src)
    elif ext == ".dae":
        _call_first(["wm.collada_import", "import_scene.collada_import"], filepath=src)
    elif ext in (".usd", ".usdz"):
        _call_op("wm.usd_import", filepath=src)
    else:
        raise RuntimeError("Blender 适配器不支持导入格式：%s" % ext)


def _export_scene(out, ext, mesh_objs):
    import bpy
    for obj in bpy.context.view_layer.objects:
        try:
            obj.select_set(False)
        except Exception:  # noqa: BLE001
            pass
    for obj in mesh_objs:
        obj.select_set(True)
    if mesh_objs:
        bpy.context.view_layer.objects.active = mesh_objs[0]
    if ext == ".blend":
        _call_op("wm.save_as_mainfile", filepath=out)
    elif ext == ".glb":
        _call_op("export_scene.gltf", filepath=out, export_format="GLB",
                 use_selection=True, export_apply=True)
    elif ext == ".gltf":
        _call_op("export_scene.gltf", filepath=out, export_format="GLTF_SEPARATE",
                 use_selection=True, export_apply=True)
    elif ext == ".fbx":
        _call_op("export_scene.fbx", filepath=out, use_selection=True)
    elif ext == ".obj":
        _call_first(["wm.obj_export"], filepath=out, export_selected_objects=True)
    elif ext == ".stl":
        _call_first(["wm.stl_export"], filepath=out, export_selected_objects=True)
    elif ext == ".ply":
        _call_first(["wm.ply_export"], filepath=out, export_selected_objects=True)
    else:
        raise RuntimeError("Blender 适配器不支持导出格式：%s" % ext)


def _run_inside_blender(job_path):
    report = {"ok": False}
    try:
        import bpy  # noqa: F401
        with open(job_path, "r", encoding="utf-8") as fh:
            job = json.load(fh)
        src = job["src"]
        out = job["out"]
        unit_scale = float(job.get("unitScale") or 1.0)
        s_ext = os.path.splitext(src)[1].lower()
        o_ext = os.path.splitext(out)[1].lower()
        _import_into_scene(src, s_ext)
        if unit_scale != 1.0:
            from mathutils import Matrix
            smat = Matrix.Scale(unit_scale, 4)
            for obj in list(bpy.context.scene.objects):
                if obj.parent is None:
                    obj.matrix_world = smat @ obj.matrix_world
        mesh_objs = [o for o in bpy.context.scene.objects if o.type == "MESH"]
        if not mesh_objs:
            raise RuntimeError("导入后场景里没有 MESH 对象（可能只有空物体/曲线/相机）")
        names = [str(o.name) for o in mesh_objs[:30]]
        vertices = sum(len(o.data.vertices) for o in mesh_objs)
        polygons = sum(len(o.data.polygons) for o in mesh_objs)
        _export_scene(out, o_ext, mesh_objs)
        if not os.path.isfile(out) or os.path.getsize(out) <= 0:
            raise RuntimeError("导出结束但未生成有效文件：%s" % out)
        report = {
            "ok": True,
            "src": src,
            "out": out,
            "inputFormat": s_ext.lstrip("."),
            "outputFormat": o_ext.lstrip("."),
            "objectCount": len(mesh_objs),
            "objectNames": names,
            "vertices": int(vertices),
            "polygons": int(polygons),
            "outputBytes": int(os.path.getsize(out)),
            "unitScale": unit_scale,
            "blenderVersion": str(bpy.app.version_string),
        }
    except Exception as exc:  # noqa: BLE001
        try:
            import traceback
            report = {"ok": False, "error": str(exc), "traceback": traceback.format_exc()}
        except Exception:  # noqa: BLE001
            report = {"ok": False, "error": str(exc)}
    finally:
        if len(sys.argv) >= 3 and "--report" in sys.argv:
            idx = sys.argv.index("--report")
            report_path = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else None
            if report_path:
                try:
                    with open(report_path, "w", encoding="utf-8") as fh:
                        json.dump(report, fh, ensure_ascii=False, indent=2)
                except Exception:  # noqa: BLE001
                    pass


def convert_with_blender(src, out, *, blender_exe=None, timeout_s=300.0, unit_scale=1.0):
    """用 Blender 后台模式导入 src 并导出 out，返回 JSON 报告 dict。

    unit_scale 在导出前按世界原点统一缩放场景根节点（默认 1.0）；用于
    输入按 mm 数值建模、而 Blender/glTF 按米解释时的显式换算（如 0.001）。
    """
    src = os.path.abspath(os.path.expanduser(str(src)))
    out = os.path.abspath(os.path.expanduser(str(out)))
    if not os.path.isfile(src):
        raise BlenderAdapterError("源文件不存在：%s" % src)
    try:
        unit_scale = float(unit_scale)
    except (TypeError, ValueError):
        raise BlenderAdapterError("unitScale 必须是正数")
    if not (unit_scale > 0.0) or unit_scale != unit_scale or unit_scale in (float("inf"), float("-inf")):
        raise BlenderAdapterError("unitScale 必须是有限正数")
    s_ext = os.path.splitext(src)[1].lower()
    o_ext = os.path.splitext(out)[1].lower()
    if s_ext not in BLENDER_IMPORT_FORMATS:
        raise BlenderAdapterError("Blender 适配器不支持导入格式 %s（支持：%s）" %
                                  (s_ext, ", ".join(sorted(BLENDER_IMPORT_FORMATS))))
    if o_ext not in BLENDER_EXPORT_FORMATS:
        raise BlenderAdapterError("Blender 适配器不支持导出格式 %s（支持：%s）" %
                                  (o_ext, ", ".join(sorted(BLENDER_EXPORT_FORMATS))))
    exe = blender_exe or find_blender()
    if not exe or not os.path.isfile(exe):
        raise BlenderNotFoundError(
            "找不到 blender.exe；可设置环境变量 SW_FORGE_BLENDER / BLENDER_EXE，"
            "或安装到默认路径/Steam 库")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    temp_dir = tempfile.mkdtemp(prefix="sw_forge_blender_")
    job_path = os.path.join(temp_dir, "job.json")
    report_path = os.path.join(temp_dir, "report.json")
    with open(job_path, "w", encoding="utf-8") as fh:
        json.dump({"src": src, "out": out, "unitScale": unit_scale}, fh, ensure_ascii=False)
    cmd = [exe, "--background", "--factory-startup", "--python", os.path.abspath(__file__),
           "--", "--job", job_path, "--report", report_path]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=float(timeout_s),
                              encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as exc:
        raise BlenderAdapterError("Blender 执行超时（%ss）：%s" % (timeout_s, exc))
    finally:
        pass
    report = None
    if os.path.isfile(report_path):
        try:
            with open(report_path, "r", encoding="utf-8") as fh:
                report = json.load(fh)
        except Exception:  # noqa: BLE001
            report = None
    try:
        for name in os.listdir(temp_dir):
            try:
                os.remove(os.path.join(temp_dir, name))
            except Exception:  # noqa: BLE001
                pass
        os.rmdir(temp_dir)
    except Exception:  # noqa: BLE001
        pass
    if report is None:
        tail = ((proc.stderr or "") + "\n" + (proc.stdout or ""))[-800:].strip()
        raise BlenderAdapterError("Blender 未返回报告（exit=%s）：%s" % (proc.returncode, tail))
    if not report.get("ok"):
        raise BlenderAdapterError("Blender 转换失败：%s" % (report.get("error") or report))
    report["blenderExe"] = exe
    report["blenderReturnCode"] = int(proc.returncode)
    return report


def main():
    # Blender 入口：python blender_mesh_io.py -- --job job.json --report report.json
    args = sys.argv[1:]
    if "--" in args:
        args = args[args.index("--") + 1:]
    job_path = None
    report_path = None
    i = 0
    while i < len(args):
        if args[i] == "--job" and i + 1 < len(args):
            job_path = args[i + 1]
            i += 2
            continue
        if args[i] == "--report" and i + 1 < len(args):
            report_path = args[i + 1]
            i += 2
            continue
        i += 1
    if job_path:
        _run_inside_blender(job_path)
    elif report_path:
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump({"ok": False, "error": "missing --job"}, fh)


if __name__ == "__main__":
    main()