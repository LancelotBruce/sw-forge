# -*- coding: utf-8 -*-
"""lookup_api 编排实现（从 ops_lookup.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _bad, _clean_ident, _interface_suggestions, _limit, _load_index, _search, _tlb_read,
        difflib,):
    """lookup_api 主体；依赖由 ops_lookup.py 入口注入以保持测试接缝。"""
    args = args or {}
    interface = _clean_ident(args.get("interface"), "interface")
    member = _clean_ident(args.get("member"), "member")
    query = str(args.get("query") or "").strip()
    if len(query) > 200:
        _bad("query 过长（最多 200 字符）")
    limit = _limit(args)
    if not interface and not member and not query:
        _bad("至少提供 query，或 interface / member 之一")

    index = _load_index()
    notes = []
    if index is None:
        notes.append("未找到可读的 docs/api-index.json，仅使用本机类型库")
    else:
        notes.append("仅离线查证签名/常量，不代表本机运行已验证；本机实测偏差见 docs/SW2024-API-MAP.md")

    # 1) interface + member / interface+query
    if interface:
        idx_item = index["interfaces"].get(interface.casefold()) if index else None
        if query and not member:
            if not idx_item:
                tlb_res, tlb_notes = _tlb_read(interface, None)
                notes.extend(tlb_notes)
                if not tlb_res or not tlb_res.get("interface_found"):
                    return {"ok": True, "mode": "search", "query": query, "interface": interface,
                            "found": False, "candidates": [], "total": 0, "ambiguous": False,
                            "source": "", "offline": True,
                            "suggestions": _interface_suggestions(index, interface),
                            "interface_found": False, "notes": notes}
            res = _search(query, limit, index, interface_filter=interface)
            return {"ok": True, "mode": "search", "query": query, "interface": interface,
                    "found": bool(res["candidates"]), "candidates": res["candidates"],
                    "total": res["total"], "ambiguous": res["ambiguous"], "tokens": res["tokens"],
                    "source": index["source"] if index and idx_item else "local_tlb",
                    "interface_found": True, "offline": True, "notes": notes}

        if member:
            decls = []
            source = ""
            version = ""
            interface_found = False
            member_found = False
            if idx_item:
                interface_found = True
                for m in idx_item["methods"]:
                    if m["name"].casefold() == member.casefold():
                        decls.append({"name": m["name"], "returns": m["returns"],
                                      "params": m["params"], "kind": "method"})
                if decls:
                    source = index["source"]
                    version = index["version"]
                    member_found = True
            if not member_found:
                tlb_res, tlb_notes = _tlb_read(interface, member)
                notes.extend(tlb_notes)
                if tlb_res and tlb_res.get("interface_found"):
                    interface_found = True
                    if tlb_res.get("member_found"):
                        decls = tlb_res["declarations"]
                        source = "local_tlb"
                        version = tlb_res.get("version", "local_tlb")
                        member_found = True
            if member_found:
                for d in decls:
                    d.setdefault("kind", "method")
                return {"ok": True, "mode": "exact", "interface": idx_item["interface"] if idx_item else interface,
                        "member": member, "found": True, "interface_found": True,
                        "member_found": True, "declarations": decls, "source": source,
                        "version": version, "runtime_verified": False, "offline": True, "notes": notes}
            suggestions = []
            if idx_item:
                names = [m["name"] for m in idx_item["methods"]]
                low = member.casefold()
                suggestions = [n for n in names if low in n.casefold()][:5]
                if not suggestions:
                    suggestions = difflib.get_close_matches(member, names, n=5, cutoff=0.55)
            if not interface_found:
                iface_suggestions = _interface_suggestions(index, interface)
            else:
                iface_suggestions = []
            return {"ok": True, "mode": "exact",
                    "interface": idx_item["interface"] if idx_item else interface,
                    "member": member, "found": False, "interface_found": interface_found,
                    "member_found": False, "declarations": [], "source": source or "",
                    "version": version or "", "runtime_verified": False, "offline": True,
                    "member_suggestions": suggestions,
                    "interface_suggestions": iface_suggestions, "notes": notes}

        # interface only
        decls = []
        total = 0
        source = ""
        version = ""
        if idx_item:
            total = len(idx_item["methods"])
            decls = [dict(m, kind="method") for m in idx_item["methods"][:limit]]
            source = index["source"]
            version = index["version"]
        else:
            tlb_res, tlb_notes = _tlb_read(interface, None)
            notes.extend(tlb_notes)
            if not tlb_res or not tlb_res.get("interface_found"):
                return {"ok": True, "mode": "interface", "interface": interface, "found": False,
                        "interface_found": False, "declarations": [], "total": 0,
                        "source": "", "offline": True,
                        "interface_suggestions": _interface_suggestions(index, interface),
                        "notes": notes}
            all_decls = tlb_res["declarations"]
            total = len(all_decls)
            decls = all_decls[:limit]
            source = "local_tlb"
            version = tlb_res.get("version", "local_tlb")
        return {"ok": True, "mode": "interface", "interface": idx_item["interface"] if idx_item else interface,
                "found": True, "interface_found": True, "declarations": decls, "total": total,
                "truncated": total > len(decls), "source": source, "version": version,
                "runtime_verified": False, "offline": True, "notes": notes}

    # 2) member only
    if member and not query:
        exact = []
        fuzzy = []
        if index:
            want = member.casefold()
            for iname, name, returns, params, il, ml, pl in index["records"]:
                if ml == want:
                    exact.append({"interface": iname, "member": name, "returns": returns,
                                  "params": params, "kind": "method", "source": index["source"]})
                elif want in ml:
                    fuzzy.append({"interface": iname, "member": name, "returns": returns,
                                  "params": params, "kind": "method", "source": index["source"]})
        rows = exact or fuzzy
        candidates = rows[:limit]
        return {"ok": True, "mode": "member", "member": member, "found": bool(candidates),
                "candidates": candidates, "total": len(rows),
                "ambiguous": len(candidates) > 1 or (bool(candidates) and not exact),
                "source": index["source"] if index and candidates else "",
                "runtime_verified": False, "offline": True, "notes": notes}

    # 3) query search
    res = _search(query, limit, index)
    return {"ok": True, "mode": "search", "query": query, "found": bool(res["candidates"]),
            "candidates": res["candidates"], "total": res["total"],
            "ambiguous": res["ambiguous"], "tokens": res["tokens"],
            "source": index["source"] if index else "local_tlb",
            "runtime_verified": False, "offline": True, "notes": notes}
