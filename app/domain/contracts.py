PROFILE = {
    "title": "砾桥机协·加工询价台",
    "summary": "砾桥机协的采购员把小批机加工单按图面装夹、精度和证书匹配给外协商。扩召工艺需供应商能力证明，可用评估分钟会随锁定、取消和停接事件实时调整。",
    "direction": "多路召回与能力、报价容量联动",
    "object": "机加工询价图纸要求、外协商能力证明与报价产能",
    "outcome": "带匹配证据、装夹方式及有限报价窗口凭证的外协询价单",
    "workflow": [
        "07:55 收到连接座外协图，登记最大毛坯和 20 微米要求。",
        "08:05 查询直接铣削、可换轴和批准工艺三类供应商。",
        "08:10 查看证书有效期和该日报价评估分钟。",
        "08:15 锁定供应点的报价产能，避免双份询价占同一窗口。",
        "09:00 供应点停接时从询价候选中移除，采购员改查次选。",
        "09:30 取消不用的报价窗口，仍有效的分钟随取消归还。",
    ],
}

RECORDS = [
    {"id": "V-MILL", "kind": "vendor", "process": "mill", "capacity": [125, 85, 55], "rotatable": True,
     "materials": ["al6061", "brass"], "certificates": {"inspection": 220}, "tolerance_um": 12, "site": "wing-a",
     "sequence": 3, "state": "quoting", "days": {"ops-42": 78, "ops-43": 130}, "setup": 22, "units_per_minute": 4},
    {"id": "V-ROT", "kind": "vendor", "process": "mill", "capacity": [85, 120, 45], "rotatable": True,
     "materials": ["al6061"], "certificates": {"inspection": 210}, "tolerance_um": 16, "site": "wing-b",
     "sequence": 1, "state": "quoting", "days": {"ops-42": 150, "ops-43": 120}, "setup": 28, "units_per_minute": 3},
    {"id": "V-ROUTE", "kind": "vendor", "process": "router", "capacity": [200, 200, 90], "rotatable": True,
     "materials": ["al6061"], "certificates": {"inspection": 188}, "tolerance_um": 20, "site": "wing-c",
     "sequence": 8, "state": "quoting", "days": {"ops-42": 130}, "setup": 18, "units_per_minute": 5},
    {"id": "V-EXPIRE", "kind": "vendor", "process": "mill", "capacity": [250, 250, 120], "rotatable": True,
     "materials": ["al6061"], "certificates": {"inspection": 150}, "tolerance_um": 9, "site": "wing-d",
     "sequence": 4, "state": "quoting", "days": {"ops-42": 160}, "setup": 15, "units_per_minute": 5},
    {"id": "V-NOQUOTE", "kind": "vendor", "process": "mill", "capacity": [250, 250, 120], "rotatable": True,
     "materials": ["al6061"], "certificates": {"inspection": 250}, "tolerance_um": 9, "site": "wing-e",
     "sequence": 2, "state": "suspended", "days": {"ops-42": 160}, "setup": 15, "units_per_minute": 5},
]

POLICY = {"alternate_processes": {"mill": ["router"]}, "hold_for_minutes": 12,
          "sites": ["wing-a", "wing-b", "wing-c", "wing-d", "wing-e"], "disabled_vendors": []}
OTHER_POLICY = {**POLICY, "hold_for_minutes": 8}
JOB = {"process": "mill", "material": "al6061", "dimensions_mm": [110, 60, 35], "tolerance_um": 20,
       "quantity": 112, "certificates": ["inspection"], "allow_alternatives": True, "axis_locked": False,
       "window": "ops-42", "minute": 160}
DEMOS = [(JOB, "V-MILL"), ({**JOB, "dimensions_mm": [150, 100, 60]}, "V-ROUTE"),
         ({**JOB, "dimensions_mm": [150, 100, 60], "allow_alternatives": False}, None),
         ({**JOB, "tolerance_um": 10}, None), ({**JOB, "window": "ops-43"}, "V-MILL")]
COMMANDS = {"hold_quote_window": "锁定一个通过当前过滤的报价窗口，输出短期询价凭证。",
            "cancel_quote_hold": "释放本账号锁定的报价窗口，防止多次退款式归还。",
            "suspend_intake": "按供货点流水号停止接新询价，既有凭证保留查询。",
            "resume_intake": "按新流水号恢复外协报价服务。"}
VIEWER_COMMANDS = ("hold_quote_window", "cancel_quote_hold")
PUBLISHER_COMMANDS = ("suspend_intake", "resume_intake")
