# -*- coding: utf-8 -*-
"""T15/T17 双钩船锚逐特征实机重放夹具（测试侧，不接入默认 op）。

用途：在真实 SolidWorks 上从空白零件逐特征重放双钩船锚，验证 T17：
  - 每步用 rebuild_sync 替代固定 sleep + 全树扫描；
  - 关键步骤落 ReplayCheckpoint，失败可定位并可续跑；
  - 末尾用 probe_doc_facts + build_replay_report 组合 T15 对比门与 T17 耗时汇总。
不修改用户已有文档：只新建临时零件、保存到 SW_FORGE_WORK\tests，结束后关闭。

环境变量：
  REPLAY_WAIT_MODE=sync|legacy  等待模式（默认 sync；legacy 仅用于 A/B 对比）
  REPLAY_OUT=<SLDPRT 输出路径>  默认 %LOCALAPPDATA%\\sw-forge\\tests\\
  REPLAY_RESULT_PATH / REPLAY_REPORT_PATH / REPLAY_FACTS_PATH / REPLAY_CKPT_DIR
  STOP_AFTER=<阶段名>            只跑到指定阶段并保留现场（调试用）
"""
import json, math, os, sys, traceback, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (ROOT / "packages" / "core" / "py", ROOT / "packages" / "surface" / "py"):
    _p = str(_p)
    if _p not in sys.path:
        sys.path.insert(0, _p)
import sw_com as sw
import forge_server  # noqa: F401  注册 sw_forge_runtime / op 环境
import ops_surface as ops
import semantic_select as ss
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from replay_compare import build_replay_report, write_report  # T15/T17 联合报告
from replay_sync import (ReplayCheckpoint, ReplaySyncError, probe_doc_facts,
                         rebuild_sync)  # T17
import pythoncom
from win32com.client import VARIANT
EMPTY_VAR = VARIANT(pythoncom.VT_EMPTY, None)
DATA = json.loads((HERE / "replay_fixtures" / "anchor_curves_model.json").read_text(encoding="utf-8"))
TEMPLATE_PATH = HERE / "replay_fixtures" / "anchor_template_facts.json"
_LOCAL = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
_WORK = Path(os.environ.get("SW_FORGE_WORK") or str(Path(_LOCAL) / "sw-forge"))
OUT = Path(os.environ.get("REPLAY_OUT", str(_WORK / "tests" / "双钩船锚-逐特征重放_T16T18.SLDPRT")))
RESULT_PATH = Path(os.environ.get("REPLAY_RESULT_PATH", str(OUT.with_suffix(".result.json"))))
REPORT_PATH = Path(os.environ.get("REPLAY_REPORT_PATH", str(OUT.with_suffix(".report.json"))))
FACTS_PATH = Path(os.environ.get("REPLAY_FACTS_PATH", str(OUT.with_suffix(".facts.json"))))
CKPT = ReplayCheckpoint(os.environ.get("REPLAY_CKPT_DIR", str(OUT.parent / "replay_checkpoints")),
                        os.environ.get("REPLAY_CKPT_RUN", "anchor_t16_t18"))
if os.environ.get("REPLAY_CKPT_RESET", "1") == "1":
    CKPT.reset()
STOP_AFTER=os.environ.get("STOP_AFTER","").strip()
T_START=time.perf_counter()
CURRENT_STEP={"id":"init"}
OWN_CREATED=False
RESULT={"ok":False,"steps":[],"features":{},"op_calls":[],"sync":[],"checkpoint":{}}

def log(msg):
    print(msg, flush=True); RESULT["steps"].append(msg)

WAIT_MODE=os.environ.get("REPLAY_WAIT_MODE","sync")
LEGACY_SLEEPS={"sketch":0.25,"saddle_loft":0.4,"root_cap":0.4,"mirror1":0.0,
               "bottom_extrude":0.35,"net_blend":0.5,"fill_side_plus":0.5,
               "fill_side_minus":0.5,"sew":0.0,"arm_loft":0.7,"dome":0.5,
               "mirror2":0.5,"revolve":0.6}
def legacy_sleep_for(step_id):
    for k,v in LEGACY_SLEEPS.items():
        if step_id.startswith(k): return v
    return 0.4

def sync_step(doc, before_tree, expect_type, step_id, timeout_s=3.0, settle_s=0.18, expect_name=None):
    CURRENT_STEP["id"]=step_id
    if WAIT_MODE=="legacy":
        # 仅用于同一台机上做 A/B：复刻旧脚本的固定 sleep + 必要树扫描
        t0=time.perf_counter()
        doc.ForceRebuild3(False)
        time.sleep(legacy_sleep_for(step_id))
        scanned=False
        if expect_name:
            name=str(expect_name); kind=str(expect_type)
            feats=[{"name":name,"kind":kind}]
        elif step_id.startswith("sketch_") or step_id in ("mirror1","sew"):
            last=sw._value(doc.Extension,"GetLastFeatureAdded")
            name=str(sw._value(last,"Name")) if last is not None else "?"
            kind=str(sw._value(last,"GetTypeName2")) if last is not None else "?"
            feats=[{"name":name,"kind":kind}]
        else:
            before_names=set(n for n,k,f in (before_tree if not isinstance(before_tree,set) else [(n,"",None) for n in before_tree]))
            items=sw.tree_items(doc); scanned=True
            new=[(n,k) for n,k,f in items if n not in before_names]
            hit=[(n,k) for n,k in new if k==str(expect_type) or str(expect_type).lower() in k.lower()]
            feats=[{"name":n,"kind":k} for n,k in new]
        ms=int((time.perf_counter()-t0)*1000)
        sr={"ok":True,"elapsed_ms":ms,"polls":0,"tree_scanned":scanned,
            "new_features":feats,"matched_features":feats}
        RESULT["sync"].append({"step_id":step_id,"expected_type":expect_type,"elapsed_ms":ms,
                               "wait_ms":None,"polls":0,"tree_scanned":scanned,"new_features":feats})
        log("  [LEGACY wait] %s +%dms scan=%s new=%s"%(step_id,ms,scanned,feats[:3]))
        return sr
    sr=rebuild_sync(doc, before_tree=before_tree, expect_type=expect_type,
                    step_id=step_id, timeout_s=timeout_s, poll_s=0.04, settle_s=settle_s,
                    expect_name=expect_name)
    RESULT["sync"].append({"step_id":step_id,"expected_type":expect_type,
                           "elapsed_ms":sr["elapsed_ms"],"wait_ms":sr.get("wait_ms"),
                           "polls":sr["polls"],"tree_scanned":sr.get("tree_scanned"),
                           "new_features":sr["new_features"]})
    log("  [T17 sync] %s +%dms polls=%d scan=%s matched=%s"%(step_id,sr["elapsed_ms"],sr["polls"],sr.get("tree_scanned"),sr["matched_features"]))
    return sr

def record_checkpoint(doc, step_id, feature_name="", feature_type=""):
    snap=snapshot(doc)
    last_sync=next((s for s in reversed(RESULT["sync"]) if s["step_id"]==step_id), {})
    entry=CKPT.record(step_id, feature_name, feature_type, snap,
                      saved_doc_path=str(OUT), sync_result=last_sync)
    RESULT["checkpoint"]["latest"]=step_id
    log("  [T17 ckpt] %s -> #%d %s"%(step_id,entry["index"],entry["checkpoint_file"]))
    return entry

def pt_mm(p): return [float(x) for x in p[:3]]

def check_stop(name):
    if STOP_AFTER and STOP_AFTER==name:
        raise SystemExit("STOP_AFTER:"+name)

def seg_line(seg, construction=None):
    d={"kind":"line","start":pt_mm(seg["start_model"]),"end":pt_mm(seg["end_model"])}
    if construction is not None: d["construction"]=bool(construction)
    return d

def seg_arc(seg, construction=False):
    return {"kind":"arc","start":pt_mm(seg["start_model"]),"through":pt_mm(seg["through_model"]),
            "end":pt_mm(seg["end_model"]),"center":pt_mm(seg["center_model"]),
            "construction":bool(construction)}

def seg_circle(seg):
    return {"kind":"circle","center":pt_mm(seg["center_model"]),"through":pt_mm(seg["through_model"])}

def draw_sketch_model(doc, plane_name, segs, label):
    sw._clear_selection(doc)
    before_tree=sw.tree_items(doc)
    feat_plane=sw.find_feature(doc, plane_name)
    if not sw.select_plane(doc, plane_name, feat_plane):
        raise RuntimeError("select plane failed: "+plane_name)
    sm=doc.SketchManager
    sw._value(sm,"InsertSketch",True)
    sk=sw._value(sm,"ActiveSketch")
    if sk is None: raise RuntimeError("no active sketch")
    mat=list(sw._value(sk,"ModelToSketchXform"))
    prev=None
    try:
        try: prev=sm.AddToDB; sm.AddToDB=True
        except Exception: prev=None
        made=0
        for ent in segs:
            if ent["kind"]=="line":
                loc=sw._model_to_sketch_local(mat,[ent["start"],ent["end"]])
                (sx,sy,_),(ex,ey,_)=loc
                fn=sm.CreateCenterLine if ent.get("construction") else sm.CreateLine
                seg=fn(sx*sw.MM,sy*sw.MM,0.0,ex*sw.MM,ey*sw.MM,0.0)
                if seg is None: raise RuntimeError("CreateLine failed")
                made+=1
            elif ent["kind"]=="arc":
                loc=sw._model_to_sketch_local(mat,[ent["start"],ent["through"],ent["end"],ent["center"]])
                (sx,sy,_),(tx,ty,_),(ex,ey,_),(cx,cy,_)=loc
                ccw=sw._arc_ccw((sx,sy),(tx,ty),(ex,ey))
                seg=sm.CreateArc(cx*sw.MM,cy*sw.MM,0.0,sx*sw.MM,sy*sw.MM,0.0,ex*sw.MM,ey*sw.MM,0.0,ccw)
                if seg is None: raise RuntimeError("CreateArc failed")
                made+=1
            elif ent["kind"]=="circle":
                loc=sw._model_to_sketch_local(mat,[ent["center"],ent["through"]])
                (cx,cy,_),(tx,ty,_)=loc
                seg=sm.CreateCircle(cx*sw.MM,cy*sw.MM,0.0,tx*sw.MM,ty*sw.MM,0.0)
                if seg is None: raise RuntimeError("CreateCircle failed")
                made+=1
        log("  sketch %s on %s: made %d entities"%(label,plane_name,made))
    finally:
        if prev is not None:
            try: sm.AddToDB=prev
            except Exception: pass
        sw._value(sm,"InsertSketch",True)
    sr=sync_step(doc,before_tree,"ProfileFeature","sketch_"+label,settle_s=0.3)
    last=sw._value(doc.Extension,"GetLastFeatureAdded")
    if last is None: raise RuntimeError("no sketch feature after "+label)
    name=str(sw._value(last,"Name")); kind=str(sw._value(last,"GetTypeName2"))
    log("  -> sketch feature %s (%s)"%(name,kind))
    RESULT["features"][label]=name
    return name

def last_feature(doc):
    f=sw._value(doc.Extension,"GetLastFeatureAdded")
    if f is None: raise RuntimeError("no last feature")
    return f, str(sw._value(f,"Name")), str(sw._value(f,"GetTypeName2"))

def surface_bodies(doc):
    return list(sw._value(doc,"GetBodies2",1,True) or [])
def solid_bodies(doc):
    return list(sw._value(doc,"GetBodies2",0,True) or [])
def body_box_mm(b):
    box=sw._value(b,"GetBodyBox")
    return [round(float(v)/sw.MM,2) for v in box] if box else None

def snapshot(doc):
    sol=solid_bodies(doc); sur=surface_bodies(doc)
    out={"solids":len(sol),"surfaces":len(sur),"solidBoxes":[body_box_mm(b) for b in sol],"surfaceBoxes":[body_box_mm(b) for b in sur]}
    try:
        mp=sw.mass_properties(doc) or {}
        out["volume_mm3"]=round(float(mp.get("volume_mm3") or 0),3)
        out["area_mm2"]=round(float(mp.get("surface_area_mm2") or 0),3)
    except Exception as e: out["massErr"]=str(e)[:100]
    return out

def edge_pts(edge):
    try:
        v1=sw._value(edge,"GetStartVertex"); v2=sw._value(edge,"GetEndVertex")
        p1=sw._value(v1,"GetPoint"); p2=sw._value(v2,"GetPoint")
        return [float(x)/sw.MM for x in p1], [float(x)/sw.MM for x in p2]
    except Exception: return None

def all_edges(doc):
    out=[]
    for typ in (1,0):
        for b in (sw._value(doc,"GetBodies2",typ,True) or []):
            try: eds=list(sw._value(b,"GetEdges") or [])
            except Exception: eds=[]
            for e in eds:
                pv=edge_pts(e)
                if pv: out.append((e,pv[0],pv[1]))
    return out

def match_edge(edges, p1, p2, tol=0.6):
    def near(a,b): return max(abs(a[i]-b[i]) for i in range(3))<tol
    best=None
    for e,a,b in edges:
        d1=max(max(abs(a[i]-p1[i]) for i in range(3)),max(abs(b[i]-p2[i]) for i in range(3)))
        d2=max(max(abs(a[i]-p2[i]) for i in range(3)),max(abs(b[i]-p1[i]) for i in range(3)))
        d=min(d1,d2)
        if best is None or d<best[0]: best=(d,e,a,b)
    if best is None or best[0]>tol: return None
    return best[1]

def select_edge_obj(doc, edge, append):
    # fill boundary edges must carry mark=1 via SelectData
    for mark in (1,0):
        try:
            sm=doc.SelectionManager
            sd=sw._value(sm,"CreateSelectData")
            sd.Mark=int(mark)
            ok=sw._value(edge,"Select4",bool(append),sd)
            if ok: return True
        except Exception: pass
    # fallback: SelectByRay at edge midpoint mark 1
    try:
        cv=sw._value(edge,"GetCurve"); mid=sw._value(cv,"Evaluate2",0.5,0.0)
        p=[float(mid[0])/sw.MM,float(mid[1])/sw.MM,float(mid[2])/sw.MM]
        return sw._pick_by_ray(doc,p,type_wanted=1,append=append,radius_mm=0.25,mark=1)
    except Exception: return False

def selected_count(doc):
    try: return int(sw._value(doc.SelectionManager,"GetSelectedObjectCount2",-1) or 0)
    except Exception: return 0

def op_call(func, label, args):
    a=dict(args); a["doc"]=str(OUT)
    log("  OP %s args=%s"%(label,json.dumps(a,ensure_ascii=False)[:500]))
    r=func(a)
    log("  OP %s -> %s"%(label,json.dumps(r,ensure_ascii=False,default=str)[:700]))
    RESULT["op_calls"].append({"label":label,"args":a,"result":r})
    return r

def sketch_segment_names(doc, sketch_name):
    feat=sw.find_feature(doc,sketch_name)
    sk=sw._value(feat,"GetSpecificFeature2")
    segs=list(sw._value(sk,"GetSketchSegments") or [])
    names=[str(sw._value(s,"GetName")) for s in segs]
    log("  %s segments(%d): %s"%(sketch_name,len(names),names))
    return names

def contour_choices(doc, sketch_name):
    feat=sw.find_feature(doc,sketch_name)
    sk=sw._value(feat,"GetSpecificFeature2")
    cs=list(sw._value(sk,"GetSketchContours") or [])
    out=[]
    for i,c in enumerate(cs,start=1):
        try: closed=bool(sw._value(c,"IsClosed"))
        except Exception: closed=False
        try: cnt=int(sw._value(c,"GetSketchSegmentsCount") or 0)
        except Exception: cnt=-1
        out.append((i,closed,cnt))
    log("  %s contours: %s"%(sketch_name,out))
    return out

def pick_closed_contour_index(doc, sketch_name):
    cs=contour_choices(doc,sketch_name)
    closed=[(i,cnt) for i,cl,cnt in cs if cl]
    if not closed:
        raise RuntimeError("no closed contour in "+sketch_name)
    best=max(closed,key=lambda t:t[1])
    log("  choose contour of %s: index=%d segs=%d"%(sketch_name,best[0],best[1]))
    return best[0]

def edge_midpoints_for_pairs(doc, pairs, tol=0.8):
    edges=all_edges(doc)
    log("  edge inventory count=%d"%len(edges))
    mids=[]
    for (p1,p2) in pairs:
        e=match_edge(edges,p1,p2,tol=tol)
        if e is None:
            raise RuntimeError("missing edge %s -> %s"%(p1,p2))
        # 这里 5 条边界均为直边：用端点均值得到真实中点，供 T18 surf_fill 的 point 选择器拾取
        pr=sw._value(e,"GetCurveParams2")
        pt=[round(float(pr[i]+pr[i+3])/2.0/sw.MM,4) for i in range(3)]
        mids.append(pt)
        log("  edge %s..%s -> mid %s"%(p1,p2,pt))
    return mids

def fill_surface_from_sketch(doc, sketch_name, label):
    nm=""
    b0=len(surface_bodies(doc))
    before_tree=sw.tree_items(doc)
    before=set(n for n,k,f in before_tree)
    for attempt in range(3):
        sw._clear_selection(doc)
        ok=sw.select_by_id2(doc,sketch_name,"SKETCH",False,1)
        log("  fill %s attempt %d select sketch %s: %s count=%d"%(label,attempt,sketch_name,ok,selected_count(doc)))
        try:
            r=sw._value(doc.FeatureManager,"InsertFillSurface2",32,0,EMPTY_VAR,EMPTY_VAR,EMPTY_VAR,EMPTY_VAR)
        except Exception as e:
            log("  fill call err: "+str(e)); r=None
        try:
            sr=sync_step(doc,before_tree,"FillRefSurface",label,timeout_s=1.2)
            news=[(m["name"],m["kind"]) for m in sr["new_features"]]
        except ReplaySyncError as e:
            log("  fill %s attempt %d sync: %s"%(label,attempt,e)); news=[]
        b1=len(surface_bodies(doc))
        log("  fill %s attempt %d rc=%s new=%s surfaces %d->%d"%(label,attempt,r is not None,news,b0,b1))
        hit=[n for n,k in news if "Fill" in k or "填充" in n]
        if b1>b0 and hit: nm=hit[-1]; break
    if not nm: raise RuntimeError("fill failed: "+label)
    log("  fill %s -> %s"%(label,nm))
    RESULT["features"][label]=nm
    return nm

def fill_surface_from_edges(doc, pairs, label):
    nm=""
    before_tree=sw.tree_items(doc)
    before=set(n for n,k,f in before_tree)
    b0=len(surface_bodies(doc))
    for attempt in range(3):
        edges=all_edges(doc)
        log("  %s attempt %d edge inventory count=%d"%(label,attempt,len(edges)))
        sw._clear_selection(doc)
        picked=[]
        for (p1,p2) in pairs:
            e=match_edge(edges,p1,p2,tol=0.8)
            if e is None:
                log("  MISSING edge %s -> %s"%(p1,p2)); continue
            before_c=selected_count(doc)
            ok=select_edge_obj(doc,e,append=before_c>0)
            after_c=selected_count(doc)
            log("  edge match %s..%s ok=%s sel %d->%d"%(p1,p2,ok,before_c,after_c))
            if after_c>before_c: picked.append(e)
        if len(picked)!=len(pairs):
            log("  %s attempt %d picked %d/%d"%(label,attempt,len(picked),len(pairs))); continue
        try:
            r=sw._value(doc.FeatureManager,"InsertFillSurface2",32,0,EMPTY_VAR,EMPTY_VAR,EMPTY_VAR,EMPTY_VAR)
        except Exception as e:
            log("  %s fill call err: %s"%(label,e)); r=None
        try:
            sr=sync_step(doc,before_tree,"FillRefSurface",label,timeout_s=1.2)
            news=[(m["name"],m["kind"]) for m in sr["new_features"]]
        except ReplaySyncError as e:
            log("  %s attempt %d sync: %s"%(label,attempt,e)); news=[]
        b1=len(surface_bodies(doc))
        log("  %s attempt %d rc=%s new=%s surfaces %d->%d"%(label,attempt,r is not None,news,b0,b1))
        hit=[n for n,k in news if "Fill" in k or "填充" in n]
        if b1>b0 and hit: nm=hit[-1]; break
    if not nm: raise RuntimeError("fill edges failed: "+label)
    log("  %s -> %s"%(label,nm))
    RESULT["features"][label]=nm
    return nm

def poly_chain_from_segs(segs, label):
    out=[]
    for s in segs:
        if s["construction"]: continue
        if s["kind"]=="arc": out.append(seg_arc(s,False))
        elif s["kind"]=="line": out.append(seg_line(s,False))
    log("  %s -> %d segs"%(label,len(out)))
    return out

# ---------- setup ----------
app=sw.connect(launch=False)
try:
    # 只回收本夹具自己的输出文件；绝不按标题关键字关闭用户文档
    try:
        ad=app.ActiveDoc
        if ad is not None:
            pth=str(sw._value(ad,"GetPathName") or "")
            if pth and os.path.normcase(os.path.abspath(pth))==os.path.normcase(os.path.abspath(str(OUT))):
                t=str(sw.doc_title(ad) or "")
                app.CloseDoc(t); log("closed stale own output "+t)
    except Exception as e: log("stale close skipped: "+str(e))
    tpl=sw.default_template(app,"part")
    doc=app.NewDocument(tpl,0,0,0)
    if doc is None: raise RuntimeError("NewDocument failed")
    OWN_CREATED=True
    try:
        RESULT["open_docs_before"]=[str(sw.doc_title(d) or "")
                                    for d in (sw._value(app,"GetDocuments") or [])]
    except Exception:
        RESULT["open_docs_before"]=[]
    title=str(sw.doc_title(doc) or "")
    log("new blank doc: "+title)
    planes=[n for n,_ in sw.base_plane_feats(doc,3)]
    log("base planes: "+str(planes))
    P_FRONT,P_TOP,P_RIGHT=planes[0],planes[1],planes[2]

    # save target
    if OUT.exists():
        try:
            os.remove(str(OUT)); log("removed stale new output: "+str(OUT))
        except Exception as e:
            log("stale new output remove skipped: "+str(e))
    sr=sw.save_as(doc,str(OUT),backup=False); log("initial save: "+json.dumps(sr,ensure_ascii=False)[:200])
    if not sr.get("ok"): raise RuntimeError("initial save failed: "+str(sr))
    doc=sw.focus_doc(app,str(OUT))

    # template order: 草图1 guide curve on front plane first
    gsegs=[]
    for s in DATA["草图1"]["segments"]:
        if s["kind"]=="arc": gsegs.append(seg_arc(s, s.get("construction",False)))
        else: gsegs.append(seg_line(s, s.get("construction",False)))
    sk_guide=draw_sketch_model(doc,P_FRONT,gsegs,"guide_curve")

    # 基准面1 offset right 225
    r1=sw.ref_plane(doc,on="right",distance_mm=225.0,flip=False); log("plane1 "+json.dumps(r1,ensure_ascii=False))
    P1=r1["name"]
    RESULT["features"].update({"plane1":P1})

    # 1 T16: one combined 草图2 on 基准面1; loft profile = SelectionManager 打开组<1> (arcs 5,1,2), guide = 草图1
    s2all=DATA["草图2"]["segments"]
    s2ents=[]
    for s in s2all:
        if s["kind"]=="arc": s2ents.append(seg_arc(s, s.get("construction",False)))
        else: s2ents.append(seg_line(s, s.get("construction",False)))
    sk_prof=draw_sketch_model(doc,P1,s2ents,"root_group_profile")
    names2=sketch_segment_names(doc,sk_prof)
    if len(names2)<9: raise RuntimeError("combined profile sketch has too few segments: %s"%names2)
    group_names=[names2[5],names2[1],names2[2]]
    log("  T16 sketch_group 打开组<1> = %s (from %s)"%(group_names,sk_prof))
    sk_semi=draw_sketch_model(doc,P_TOP,[seg_arc(DATA["草图3"]["segments"][0])],"semicircle")
    nm_sad=""
    # T18 实机（2026-12-25）：模板 曲面-放样2 的引导线 草图1 必须用 mark=2 选择；
    # 曲面放样引导线用 mark=2 得到 1 个面 58,408.8 mm²（与模板 58,415.9 吻合）。
    # 之前用 mark=4 会把边界裁成 3 个 D 形面，故误判成“无引导才一致”。
    before_sad=sw.tree_items(doc)
    r=op_call(ops.surf_loft,"surf_loft_saddle(T16 group + guide 草图1 mark2)",{
        "profiles":[
            {"kind":"sketch_group","sketch":sk_prof,"segments":group_names,"name":"打开组<1>"},
            {"kind":"sketch","name":sk_semi},
        ],
        "guides":[{"kind":"sketch","name":sk_guide}],
    })
    nm_sad=str(r.get("feature") or "")
    sr_sad=sync_step(doc,before_sad,"BlendRefSurface","saddle_loft",expect_name=nm_sad or None)
    if not nm_sad:
        hit_sad=[m["name"] for m in sr_sad["matched_features"]]
        if hit_sad: nm_sad=hit_sad[-1]
    if not nm_sad: raise RuntimeError("T16 saddle surf_loft did not produce BlendRefSurface")
    log("saddle loft -> %s"%nm_sad)
    RESULT["features"]["saddle_loft"]=nm_sad
    sw.save_as(doc,str(OUT),backup=False)
    log("snap after saddle: "+json.dumps(snapshot(doc),ensure_ascii=False))
    record_checkpoint(doc,"saddle",nm_sad,"BlendRefSurface")
    check_stop("saddle")

    # 2 T18: root cap fill using sketch_contour of 草图2 (no duplicate sketch)
    cs=contour_choices(doc,sk_prof)
    closed=[(i,cnt) for i,cl,cnt in cs if cl]
    if not closed: raise RuntimeError("combined profile sketch has no closed contour: %s"%cs)
    nm_fill1=""
    sr_fill1=None
    root_contour_idx=None
    for ci,cnt in sorted(closed,key=lambda t:t[1],reverse=True):
        before_fill1=sw.tree_items(doc)
        try:
            r=op_call(ops.surf_fill,"surf_fill_root_cap(T18 contour #%d)"%ci,{
                "boundaries":[{"kind":"sketch_contour","sketch":sk_prof,"index":ci}],
                "resolution":1,"optimizeSurface":True,
            })
            nm_fill1=str(r.get("feature") or "")
            if nm_fill1:
                root_contour_idx=ci
                sr_fill1=sync_step(doc,before_fill1,"FillRefSurface","root_cap",timeout_s=1.2,expect_name=nm_fill1)
                break
        except Exception as e:
            log("  surf_fill root contour #%d failed: %s"%(ci,e))
    if not nm_fill1:
        raise RuntimeError("T18 surf_fill root cap failed")
    if sr_fill1 is None:
        sr_fill1=sync_step(doc,before_fill1,"FillRefSurface","root_cap",expect_name=nm_fill1)
    RESULT["features"]["fill_root_cap"]=nm_fill1
    sw.save_as(doc,str(OUT),backup=False)
    log("snap after root cap: "+json.dumps(snapshot(doc),ensure_ascii=False))
    record_checkpoint(doc,"root_cap",nm_fill1,"FillRefSurface")
    check_stop("root_cap")

    # 3 mirror surface bodies about right plane -> left saddle + left root cap
    # original mirror1 mirrored 2 surface bodies (saddle + root cap)
    sw._clear_selection(doc)
    plane_right=sw.find_feature(doc,P_RIGHT)
    sw.select_plane(doc,P_RIGHT,plane_right)
    # set plane mark 2 via clear & SelectByID2
    sw._clear_selection(doc)
    sw.select_by_id2(doc,P_RIGHT,"PLANE",False,2)
    bnames=[str(sw._value(b,"Name")) for b in surface_bodies(doc)]
    log("  bodies before mirror1: "+str(bnames))
    cnt=0
    for bn in bnames:
        ok=sw.select_by_id2(doc,bn,"SURFACEBODY",True,256)
        log("  select surfbody %s -> %s sel=%d"%(bn,ok,selected_count(doc)))
        if ok: cnt+=1
    if cnt==0:
        # try selecting features instead? mirror feature body requires bodies
        raise RuntimeError("no surface bodies selected for mirror1")
    before_m1=sw.tree_items(doc)
    feat=sw._value(doc.FeatureManager,"InsertMirrorFeature2",True,False,False,False,0)
    sync_step(doc,before_m1,"MirrorSolid","mirror1")
    last=sw._value(doc.Extension,"GetLastFeatureAdded")
    nm_m1=str(sw._value(last,"Name")) if last is not None else ""
    log("mirror1 -> %s type=%s"%(nm_m1,str(sw._value(last,"GetTypeName2")) if last is not None else ""))
    RESULT["features"]["mirror1"]=nm_m1
    log("snap after mirror1: "+json.dumps(snapshot(doc),ensure_ascii=False))
    check_stop("mirror1")

    # 4 bottom surface extrude from sketch4 arcs on plane x=225
    sk4=DATA["草图4"]["segments"]
    bot_segs=[seg_arc(sk4[0]),seg_arc(sk4[1]),seg_arc(sk4[2])]
    sk_bot=draw_sketch_model(doc,P1,bot_segs,"bottom_arcs")
    fm=doc.FeatureManager
    nm_ext=""
    for attempt in range(4):
        sw._clear_selection(doc)
        ok=sw.select_by_id2(doc,sk_bot,"SKETCH",False,0)
        log("  bottom extrude attempt %d select %s count=%d"%(attempt,ok,selected_count(doc)))
        before_tree=sw.tree_items(doc)
        before_names=set(n for n,k,f in before_tree)
        try:
            r=sw._value(fm,"FeatureExtruRefSurface3",True,True,0,0.0,0,0,450.0*sw.MM,450.0*sw.MM,
                      False,False,False,False,0.0,0.0,False,False,False,False,False,False,False,False)
        except Exception as e:
            log("  extrude call error: "+str(e)); r=None
        try:
            sr_ext=sync_step(doc,before_tree,"ExtruRefSurface","bottom_extrude_%d"%attempt,timeout_s=1.2)
            news=[(m["name"],m["kind"]) for m in sr_ext["new_features"]]
        except ReplaySyncError as e:
            log("  extrude attempt %d sync: %s"%(attempt,e)); news=[]
        log("  extrude attempt %d rc=%s new=%s"%(attempt,r is not None,news))
        hit=[n for n,k in news if "Extru" in k]
        if hit:
            nm_ext=hit[-1]; break
    if not nm_ext: raise RuntimeError("bottom extrude failed after retries")
    log("bottom extrude -> %s"%nm_ext)
    RESULT["features"]["bottom_extrude"]=nm_ext
    log("snap after bottom extrude: "+json.dumps(snapshot(doc),ensure_ascii=False))
    check_stop("extrude")

    # verify box spans -225..225; if not, delete and retry reverse=False
    ext_box=None
    for b in surface_bodies(doc):
        if str(sw._value(b,"Name")).startswith(nm_ext):
            ext_box=body_box_mm(b)
    log("  extrude body box: "+str(ext_box))
    if ext_box and (ext_box[0] > -200 or ext_box[3] > 230):
        log("  extrude wrong side, retry reverse=False")
        sw._clear_selection(doc)
        f=sw.find_feature(doc,nm_ext)
        if f is not None:
            sw._clear_selection(doc); sw._select(f); sw._value(doc,"EditDelete"); sw._clear_selection(doc)
        doc.ForceRebuild3(False)
        for attempt in range(4):
            sw._clear_selection(doc); sw.select_by_id2(doc,sk_bot,"SKETCH",False,0)
            before_tree=sw.tree_items(doc)
            before_names=set(n for n,k,f in before_tree)
            sw._value(fm,"FeatureExtruRefSurface3",True,False,0,0.0,0,0,450.0*sw.MM,450.0*sw.MM,
                      False,False,False,False,0.0,0.0,False,False,False,False,False,False,False,False)
            try:
                sr_ext2=sync_step(doc,before_tree,"ExtruRefSurface","bottom_extrude_retry_%d"%attempt,timeout_s=1.2)
                news=[(m["name"],m["kind"]) for m in sr_ext2["new_features"]]
            except ReplaySyncError as e:
                log("  extrude retry %d sync: %s"%(attempt,e)); news=[]
            hit=[n for n,k in news if "Extru" in k]
            if hit: nm_ext=hit[-1]; break
        RESULT["features"]["bottom_extrude"]=nm_ext
        log("  retried bottom extrude -> %s"%nm_ext)
        log("snap after bottom extrude retry: "+json.dumps(snapshot(doc),ensure_ascii=False))

    # 5 T18: 边界-曲面1 (NetBlend D1 = two semicircle edges: +X from 曲面-放样2, -X from 镜向1)
    nm_nb=""
    before_nb=sw.tree_items(doc)
    try:
        r=op_call(ops.surf_net_blend,"surf_net_blend(T18 edges +-100,0,0)",{
            "direction1":[
                {"kind":"edge","point":[100.0,0.0,0.0]},
                {"kind":"edge","point":[-100.0,0.0,0.0]},
            ],
            "createSolid":False,
        })
        nm_nb=str(r.get("feature") or "")
    except Exception as e:
        log("  surf_net_blend edge selector failed: %s"%e)
        # fallback: try surface_body selectors for the two saddle bodies
        bnames=[str(sw._value(b,"Name")) for b in surface_bodies(doc)]
        log("  surface bodies available: %s"%bnames)
        raise
    sr_nb=sync_step(doc,before_nb,"NetBlend","net_blend",expect_name=nm_nb or None)
    if not nm_nb:
        hit_nb=[m["name"] for m in sr_nb["matched_features"]]
        if hit_nb: nm_nb=hit_nb[-1]
    if not nm_nb: raise RuntimeError("T18 surf_net_blend did not produce NetBlend")
    log("net_blend -> %s"%nm_nb)
    RESULT["features"]["net_blend"]=nm_nb
    sw.save_as(doc,str(OUT),backup=False)
    log("snap after net_blend: "+json.dumps(snapshot(doc),ensure_ascii=False))
    record_checkpoint(doc,"net_blend",nm_nb,"NetBlend")
    check_stop("net_blend")

    # 6 T18 fill side cheeks from 5 edges each (area edge selectors by midpoint)
    pairs_plus=[
        ([0.0,0.0,100.0],[225.0,-181.286,91.907]),
        ([0.0,0.0,100.0],[-225.0,-181.286,91.907]),
        ([225.0,-181.286,91.907],[225.0,-333.4,56.184]),
        ([-225.0,-181.286,91.907],[-225.0,-333.4,56.184]),
        ([-225.0,-333.4,56.184],[225.0,-333.4,56.184]),
    ]
    mids_plus=edge_midpoints_for_pairs(doc,pairs_plus)
    before_fp=sw.tree_items(doc)
    r=op_call(ops.surf_fill,"surf_fill_side_plus(T18 template resolution=1 optimize=True)",{
        "boundaries":[{"kind":"edge","point":pt} for pt in mids_plus],
        "resolution":1,"optimizeSurface":True,
    })
    nm_f2=str(r.get("feature") or "")
    sr_fp=sync_step(doc,before_fp,"FillRefSurface","fill_side_plus",expect_name=nm_f2 or None)
    if not nm_f2:
        hit_fp=[m["name"] for m in sr_fp["matched_features"]]
        if hit_fp: nm_f2=hit_fp[-1]
    if not nm_f2: raise RuntimeError("T18 surf_fill side plus failed")
    RESULT["features"]["fill_side_plus"]=nm_f2
    sw.save_as(doc,str(OUT),backup=False)
    log("snap after fill z+: "+json.dumps(snapshot(doc),ensure_ascii=False))
    record_checkpoint(doc,"fill_plus",nm_f2,"FillRefSurface")
    check_stop("fill_plus")

    pairs_minus=[
        ([0.0,0.0,-100.0],[225.0,-181.286,-91.907]),
        ([0.0,0.0,-100.0],[-225.0,-181.286,-91.907]),
        ([225.0,-181.286,-91.907],[225.0,-333.4,-56.184]),
        ([-225.0,-181.286,-91.907],[-225.0,-333.4,-56.184]),
        ([-225.0,-333.4,-56.184],[225.0,-333.4,-56.184]),
    ]
    mids_minus=edge_midpoints_for_pairs(doc,pairs_minus)
    before_fm=sw.tree_items(doc)
    r=op_call(ops.surf_fill,"surf_fill_side_minus(T18 template resolution=1 optimize=True)",{
        "boundaries":[{"kind":"edge","point":pt} for pt in mids_minus],
        "resolution":1,"optimizeSurface":True,
    })
    nm_f3=str(r.get("feature") or "")
    sr_fm=sync_step(doc,before_fm,"FillRefSurface","fill_side_minus",expect_name=nm_f3 or None)
    if not nm_f3:
        hit_fm=[m["name"] for m in sr_fm["matched_features"]]
        if hit_fm: nm_f3=hit_fm[-1]
    if not nm_f3: raise RuntimeError("T18 surf_fill side minus failed")
    RESULT["features"]["fill_side_minus"]=nm_f3
    sw.save_as(doc,str(OUT),backup=False)
    log("snap after fill z-: "+json.dumps(snapshot(doc),ensure_ascii=False))
    record_checkpoint(doc,"fill_minus",nm_f3,"FillRefSurface")
    check_stop("fill_minus")

    # 7 sew all 8 surfaces into one solid
    sw._clear_selection(doc)
    bnames=[str(sw._value(b,"Name")) for b in surface_bodies(doc)]
    log("  sewing %d surfaces: %s"%(len(bnames),bnames))
    sel_ok=0
    for i,bn in enumerate(bnames):
        ok=sw.select_by_id2(doc,bn,"SURFACEBODY",i>0,1)
        if ok: sel_ok+=1
    log("  sew selection count=%d (returned ok %d)"%(selected_count(doc),sel_ok))
    before_sew=sw.tree_items(doc)
    sw._value(doc.FeatureManager,"InsertSewRefSurface",True,True,True,0.01,0.1)
    sr_sew=sync_step(doc,before_sew,"SewRefSurface","sew")
    last=sw._value(doc.Extension,"GetLastFeatureAdded")
    nm_sew=str(sw._value(last,"Name")) if last is not None else ""
    typ=str(sw._value(last,"GetTypeName2")) if last is not None else ""
    if not nm_sew and sr_sew["matched_features"]:
        nm_sew=sr_sew["matched_features"][-1]["name"]; typ="SewRefSurface"
    log("sew -> %s (%s)"%(nm_sew,typ))
    RESULT["features"]["sew"]=nm_sew
    log("snap after sew: "+json.dumps(snapshot(doc),ensure_ascii=False))
    if len(solid_bodies(doc))!=1 or len(surface_bodies(doc))!=0:
        raise RuntimeError("sew did not form one solid: "+json.dumps(snapshot(doc),ensure_ascii=False))
    check_stop("sew")

    # 8 arm loft: horn circle on 基准面2, root profile, two guide curves on front plane
    r2=sw.ref_plane(doc,on="top",distance_mm=192.2899,flip=False); log("plane2 "+json.dumps(r2,ensure_ascii=False))
    P2=r2["name"]
    RESULT["features"]["plane2"]=P2
    horn_seg=DATA["草图5"]["segments"][0]
    horn_ent={"kind":"circle","center":pt_mm(horn_seg["center_model"]),"through":pt_mm(horn_seg["through_model"])}
    log("  horn circle center=%s through=%s"%(horn_ent["center"],horn_ent["through"]))
    sk_horn=draw_sketch_model(doc,P2,[horn_ent],"horn_profile")
    # T16 收口：臂放样的根部轮廓直接选单草图 草图2 的闭合轮廓（sketch_contour），
    # 不再另画一张与 草图2 内容重复的 root_profile_loft 草图。
    if root_contour_idx is None:
        cs2=contour_choices(doc,sk_prof)
        cl2=[(i,cnt) for i,cl,cnt in cs2 if cl]
        if not cl2: raise RuntimeError("arm root sketch %s has no closed contour" % sk_prof)
        root_contour_idx=sorted(cl2,key=lambda t:t[1],reverse=True)[0][0]
    log("  T16 arm root profile = %s#轮廓%d (no duplicate sketch)"%(sk_prof,root_contour_idx))
    sk_root_loft=sk_prof
    # guides
    g1_segs=DATA["草图1"]["segments"]
    arc0=g1_segs[0]
    P_A=[225.0,-125.0,0.0]; C_A=[225.0,0.0,0.0]; R=125.0
    endA=pt_mm(arc0["end_model"])
    a0=math.atan2(P_A[1]-C_A[1],P_A[0]-C_A[0]); a1=math.atan2(endA[1]-C_A[1],endA[0]-C_A[0])
    while a1<a0: a1+=2*math.pi
    am=a0+(a1-a0)/2.0
    Tm=[C_A[0]+R*math.cos(am), C_A[1]+R*math.sin(am), 0.0]
    log("  guide upper split arc: start %s through %s end %s"%(P_A,[round(x,4) for x in Tm],endA))
    gu=[{"kind":"arc","start":P_A,"through":Tm,"end":endA,"center":C_A,"construction":False}, seg_arc(g1_segs[1])]
    sk_guide_upper=draw_sketch_model(doc,P_FRONT,gu,"guide_upper")
    P_B=[225.0,-365.0,0.0]; B1=[283.219,-365.0,0.0]
    def rev_arc(seg):
        d=seg_arc(seg); d["start"],d["end"]=d["end"],d["start"]; return d
    gl=[{"kind":"line","start":P_B,"end":B1,"construction":False}, rev_arc(g1_segs[4]), rev_arc(g1_segs[3])]
    sk_guide_lower=draw_sketch_model(doc,P_FRONT,gl,"guide_lower")
    # select profiles(mark1) + guides(mark2, official API mark for guide curves)
    sw._clear_selection(doc)
    nm_arm=""
    before_arm=sw.tree_items(doc)
    for attempt in range(3):
        sw._clear_selection(doc)
        sels=[({"kind":"sketch_contour","sketch":sk_prof,"index":root_contour_idx},1),
              ({"kind":"sketch","name":sk_horn},1),
              ({"kind":"sketch","name":sk_guide_upper},2),
              ({"kind":"sketch","name":sk_guide_lower},2)]
        oks=[]
        for i,(sel,mark) in enumerate(sels):
            log("  arm select %d start %s mark=%s"%(i,sel,mark))
            try:
                info=ss.select(doc,sel,mark=mark,append=i>0,default_kind="sketch")
                oks.append(info.get("via") or True)
                log("  arm select %d done via=%s"%(i,info.get("via")))
            except Exception as e:
                log("  arm loft select %d %s failed: %s"%(i,sel,e))
                oks.append(False)
        cnt=selected_count(doc)
        log("  arm loft attempt %d select=%s count=%d"%(attempt,oks,cnt))
        try:
            # 第二参 KeepTangency=True：模板 放样1 MaintainTangency=True；
            # 旧脚本传 False 会得到 21 个碎面，True 得到与模板一致的臂面+圆顶。
            r=sw._value(doc.FeatureManager,"InsertProtrusionBlend2",False,True,False,1,0,0,0,0,False,False,False,0,0,0,True,True,True,0)
        except Exception as e:
            log("  arm loft call err: "+str(e)); r=None
        try:
            sr_arm=sync_step(doc,before_arm,"Blend","arm_loft_%d"%attempt,timeout_s=1.2)
            news=[(m["name"],m["kind"]) for m in sr_arm["new_features"]]
        except ReplaySyncError as e:
            log("  arm loft attempt %d sync: %s"%(attempt,e)); news=[]
        log("  arm loft attempt %d rc=%s new=%s"%(attempt,r is not None,news))
        hit=[n for n,k in news if "Blend" in k]
        if hit: nm_arm=hit[-1]; break
    if not nm_arm: raise RuntimeError("arm loft failed after retries")
    log("arm loft -> %s"%nm_arm)
    RESULT["features"]["arm_loft"]=nm_arm
    log("snap after arm loft: "+json.dumps(snapshot(doc),ensure_ascii=False))
    check_stop("arm_loft")

    # 9 dome on horn end face at y=192.2899 center x=391.246 z=0
    nm_dome=""
    before_dome=sw.tree_items(doc)
    for attempt in range(3):
        sw._clear_selection(doc)
        # locate horn end face by geometry (planar-ish circular face near y=192.29, x~391)
        dogface=None; fbox=None
        for b in (sw._value(doc,"GetBodies2",0,True) or []):
            for f in (sw._value(b,"GetFaces") or []):
                try:
                    bb=[float(x)/sw.MM for x in sw._value(f,"GetBox")]
                    area=float(sw._value(f,"GetArea"))*1e6
                except Exception: continue
                if bb[1]>170 and bb[0]>340 and 3800<area<4500:
                    dogface=f; fbox=bb; break
            if dogface is not None: break
        if dogface is None:
            log("  dome attempt %d no horn face found"%attempt); continue
        sd=sw._value(doc.SelectionManager,"CreateSelectData"); sd.Mark=1
        okf=bool(sw._value(dogface,"Select4",False,sd))
        log("  dome attempt %d face box=%s select4=%s count=%d"%(attempt,[round(x,2) for x in fbox],okf,selected_count(doc)))
        try:
            r=sw._value(doc,"InsertDome",0.021,False,False)
        except Exception as e:
            log("  dome call err: "+str(e)); r=None
        try:
            sr_dome=sync_step(doc,before_dome,"Dome","dome_%d"%attempt,timeout_s=1.2)
            news=[(m["name"],m["kind"]) for m in sr_dome["new_features"]]
        except ReplaySyncError as e:
            log("  dome attempt %d sync: %s"%(attempt,e)); news=[]
        log("  dome attempt %d rc=%s new=%s"%(attempt,r is not None,news))
        hit=[n for n,k in news if "Dome" in k]
        if hit: nm_dome=hit[-1]; break
    if not nm_dome: raise RuntimeError("dome failed after retries")
    log("dome -> %s"%nm_dome)
    RESULT["features"]["dome"]=nm_dome
    log("snap after dome: "+json.dumps(snapshot(doc),ensure_ascii=False))
    check_stop("dome")

    # 10 mirror arm loft + dome across right plane
    nm_m2=""
    log("  mirror2 prep: tree_items")
    before_m2=sw.tree_items(doc)
    log("  mirror2 prep: snapshot vol")
    vol_pre_m2=snapshot(doc).get("volume_mm3",0)
    log("  mirror2 prep: vol=%.1f"%vol_pre_m2)
    for attempt in range(3):
        log("  mirror2 attempt %d clear"%attempt)
        sw._clear_selection(doc)
        log("  mirror2 attempt %d find plane/select"%attempt)
        f_plane=sw.find_feature(doc,P_RIGHT); okp=bool(sw._value(f_plane,"Select2",False,2))
        log("  mirror2 attempt %d find arm/select"%attempt)
        f_arm=sw.find_feature(doc,nm_arm); oka=bool(sw._value(f_arm,"Select2",True,1))
        log("  mirror2 attempt %d find dome/select"%attempt)
        f_dome=sw.find_feature(doc,nm_dome); okd=bool(sw._value(f_dome,"Select2",True,1))
        log("  mirror2 attempt %d select plane/arm/dome=%s/%s/%s count=%d"%(attempt,okp,oka,okd,selected_count(doc)))
        try:
            r=sw._value(doc.FeatureManager,"InsertMirrorFeature2",False,False,True,False,0)
        except Exception as e:
            log("  mirror2 call err: "+str(e)); r=None
        try:
            sr_m2=sync_step(doc,before_m2,"MirrorPattern","mirror2_%d"%attempt,timeout_s=1.2)
            news=[(m["name"],m["kind"]) for m in sr_m2["new_features"]]
        except ReplaySyncError as e:
            log("  mirror2 attempt %d sync: %s"%(attempt,e)); news=[]
        log("  mirror2 attempt %d rc=%s new=%s"%(attempt,r is not None,news))
        hit=[n for n,k in news if "Mirror" in k]
        if hit: nm_m2=hit[-1]; break
    if not nm_m2: raise RuntimeError("mirror2 failed after retries")
    log("mirror2 -> %s"%nm_m2)
    RESULT["features"]["mirror2"]=nm_m2
    log("snap after mirror2: "+json.dumps(snapshot(doc),ensure_ascii=False))
    vol_post_m2=snapshot(doc).get("volume_mm3",0)
    if vol_post_m2 <= vol_pre_m2 + 1.0:
        raise RuntimeError("mirror2 produced no volume: %.1f -> %.1f"%(vol_pre_m2,vol_post_m2))
    check_stop("mirror2")

    # 11 shaft profile + revolve
    s6=DATA["草图6"]["segments"]
    shaft=[]
    for seg in s6:
        if seg["kind"]=="line":
            shaft.append(seg_line(seg, seg.get("construction",False)))
        elif seg["kind"]=="arc":
            shaft.append(seg_arc(seg, seg.get("construction",False)))
    log("  shaft profile segs=%d"%len(shaft))
    sk_shaft=draw_sketch_model(doc,P_FRONT,shaft,"shaft_profile")
    check_stop("shaft_sketch")
    before_rev=sw.tree_items(doc)
    rev_res=None; nm_rev=""
    for attempt in range(3):
        try:
            rev_res=sw.revolve(doc,sketch_name=sk_shaft,angle_deg=360,flip=False,cut=False,merge=True)
        except Exception as e:
            log("  revolve attempt %d err: %s"%(attempt,e)); rev_res={"ok":False,"error":str(e)}
        log("  revolve attempt %d res=%s"%(attempt,str(rev_res)[:300]))
        try:
            sr_rev=sync_step(doc,before_rev,"Revolution","revolve_%d"%attempt,timeout_s=1.2)
            news=[(m["name"],m["kind"]) for m in sr_rev["new_features"]]
        except ReplaySyncError as e:
            log("  revolve attempt %d sync: %s"%(attempt,e)); news=[]
        log("  revolve attempt %d new=%s"%(attempt,news))
        hit=[n for n,k in news if "Revol" in k or "旋转" in n]
        if hit: nm_rev=hit[-1]; break
        if isinstance(rev_res,dict) and rev_res.get("ok") and rev_res.get("name") and rev_res["name"] not in before_rev:
            nm_rev=str(rev_res["name"]); break
    if not nm_rev: raise RuntimeError("revolve failed after retries")
    log("revolve -> %s"%nm_rev)
    RESULT["features"]["revolve"]=nm_rev
    log("snap after revolve: "+json.dumps(snapshot(doc),ensure_ascii=False))
    sw.save_as(doc,str(OUT),backup=False)
    record_checkpoint(doc,"revolve",nm_rev,"Revolution")
    log("  [T17 ckpt] index="+str(CKPT.index_path))
    check_stop("revolve")

    sr=sw.save_as(doc,str(OUT),backup=False); log("final save: "+json.dumps(sr,ensure_ascii=False)[:200])
    RESULT["elapsed_s"]=round(time.perf_counter()-T_START,3)
    RESULT["sync_total_ms"]=sum(s.get("elapsed_ms",0) for s in RESULT["sync"])
    RESULT["sync_count"]=len(RESULT["sync"])
    RESULT["checkpoint"].update({"run_name":CKPT.run_name,"index_path":str(CKPT.index_path),"resume":CKPT.resume_info()})
    # T15 对比门 + T17 同步/检查点耗时合成到同一份联合报告
    try:
        facts=probe_doc_facts(doc,app=app,name=OUT.stem,source_path=str(OUT))
        FACTS_PATH.parent.mkdir(parents=True,exist_ok=True)
        FACTS_PATH.write_text(json.dumps(facts,ensure_ascii=False,indent=2),encoding="utf-8")
        template=json.loads(TEMPLATE_PATH.read_text(encoding="utf-8-sig"))
        report=build_replay_report(template,facts,sync_events=RESULT["sync"],
                                   checkpoint=CKPT.resume_info(),
                                   elapsed_s=RESULT["elapsed_s"],wait_mode=WAIT_MODE)
        write_report(REPORT_PATH,report)
        RESULT["facts_path"]=str(FACTS_PATH)
        RESULT["report_path"]=str(REPORT_PATH)
        RESULT["verdict"]=report["verdict"]
        RESULT["report_execution"]={k:report["execution"].get(k) for k in
                                    ("sync_count","sync_total_ms","sync_wait_ms","tree_scans","slowest_step","wait_mode")}
        RESULT["report_ok"]=True
        log("T15/T17 report: L1=%s L2=%s sync_total=%dms scans=%d -> %s"%(
            report["verdict"]["L1"],report["verdict"]["L2"],
            report["execution"]["sync_total_ms"],report["execution"]["tree_scans"],REPORT_PATH))
    except Exception as e:
        RESULT["report_ok"]=False
        RESULT["report_error"]="%s: %s"%(type(e).__name__,e)
        log("T15/T17 report failed: "+RESULT["report_error"])
    RESULT["ok"]=True
except SystemExit as e:
    RESULT["stopped"]=str(e); RESULT["ok"]=True
except Exception as e:
    RESULT["error"]=str(e); RESULT["traceback"]=traceback.format_exc()
    try:
        CKPT.fail(CURRENT_STEP["id"], str(e))
        RESULT["checkpoint"]["failed"]=CKPT.resume_info().get("last_failure")
    except Exception: pass
finally:
    RESULT["total_elapsed_s"]=round(time.perf_counter()-T_START,3)
    if OWN_CREATED and not RESULT.get("stopped"):
        try:
            ad=app.ActiveDoc
            own_path=str(sw._value(ad,"GetPathName") or "") if ad is not None else ""
            if own_path==str(OUT):
                own_title=str(sw.doc_title(ad) or "")
                app.CloseDoc(own_title)
                RESULT["closed_own_doc"]=own_title
        except Exception as e:
            RESULT["close_own_doc_error"]=str(e)
    RESULT_PATH.parent.mkdir(parents=True,exist_ok=True)
    RESULT_PATH.write_text(json.dumps(RESULT,ensure_ascii=False,indent=2),encoding="utf-8")
    print("RESULT_WRITTEN", RESULT_PATH, flush=True)

