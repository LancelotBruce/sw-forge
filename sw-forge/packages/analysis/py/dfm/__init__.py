# -*- coding: utf-8 -*-
"""DFM 规则复核子包。

  dfm_review.py     NeutralCadDocument -> DFM 报告（纯标准库，零 COM）
  dfm_profiles.py   工艺档校验、安全装载、按能力交集合并

本包把 SolidWorks 当前零件的实测数据组装成 NeutralCadDocument，
再由规则引擎复核；规则与工艺档数据随包分发，可整目录升级。
"""
