# -*- coding: utf-8 -*-
"""DFM 规则复核子包。

vendored 自 cadstudio 的 solidworks-automation-skill：
  dfm_review.py     NeutralCadDocument -> DFM 报告（纯标准库，零 COM）
  dfm_profiles.py   工艺档校验、安全装载、按能力交集合并

改造点只有一个：本包把 SolidWorks 当前零件的实测数据组装成
NeutralCadDocument 喂给它，原脚本一行未改，升级时整目录覆盖即可。
"""
