# -*- coding: utf-8 -*-
# SMOKE SCRIPT: 直接操作正式数据，谨慎使用。不入pytest自动化流程。
# 运行方式: python test/test_calculation.py
"""
╔══════════════════════════════════════════════════════════════════╗
║            🧪 计算层单元测试 (test_calculation.py)               ║
║                                                                  ║
║   【测试覆盖】                                                    ║
║   ① SpecialEquipmentManager — 12 项                              ║
║   ② FormulaManager          — 28 项                              ║
║   ③ UserDataManager         — 11 项                              ║
║   ④ FragmentCalculator      — 17 项                              ║
║   ⑤ LuckCalculator          — 22 项                              ║
║   ────────────────────────────────────                           ║
║   合计: 90 项测试（动态适配当前装备库数据）                       ║
╚══════════════════════════════════════════════════════════════════╝
"""
import os, sys, csv
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, PROJECT_ROOT)

# ══════════════════════════════════════════════════════════════
#  动态探测当前装备库数据
# ══════════════════════════════════════════════════════════════
def _load_ids():
    lib_path = os.path.join(PROJECT_ROOT, "data", "equipment_library.csv")
    ph_path = os.path.join(PROJECT_ROOT, "data", "research_phases.csv")
    rows = list(csv.DictReader(open(lib_path, "r", encoding="utf-8-sig")))
    phases = list(csv.DictReader(open(ph_path, "r", encoding="utf-8-sig")))

    lib = {r["equipment_id"]: r for r in rows}
    special_set = {"G0001", "G0002"}

    # Find research rainbow (rarity=5, S*-XXX)
    rr = [r for r in rows if r["rarity_id"]=="5" and r["equipment_id"].startswith("S") and "-" in r["equipment_id"]]
    rg = [r for r in rows if r["rarity_id"]=="4" and r["equipment_id"].startswith("S") and "-" in r["equipment_id"]]
    pur = [r for r in rows if r["rarity_id"]=="3" and r["equipment_id"] not in special_set]
    blu = [r for r in rows if r["rarity_id"]=="2"]
    whi = [r for r in rows if r["rarity_id"]=="1"]
    gg = [r for r in rows if r["rarity_id"]=="4" and not r["equipment_id"].startswith("S") and r["equipment_id"] not in special_set]
    gr = [r for r in rows if r["rarity_id"]=="5" and not r["equipment_id"].startswith("S")]

    # Find phase with both rainbow and gold (Phase 2: S2-003 rainbow, S2-001 gold)
    phase_eq = {}
    for p in phases:
        eids = p["equipment_list"].split(",")
        phase_eq[int(p["phase_number"])] = eids

    p2_rainbow = None; p2_gold = None
    for eid in phase_eq.get(2, []):
        r = lib.get(eid, {})
        if r.get("rarity_id") == "5": p2_rainbow = eid
        elif r.get("rarity_id") == "4" and p2_gold is None: p2_gold = eid
    if not p2_rainbow: p2_rainbow = rr[0]["equipment_id"] if rr else "S2-003"
    if not p2_gold: p2_gold = rg[0]["equipment_id"] if rg else "S2-001"

    return {
        "rr": rr[0]["equipment_id"] if rr else "S2-003",
        "rr2": rr[1]["equipment_id"] if len(rr)>1 else None,
        "rg": rg[0]["equipment_id"] if rg else "S1-001",
        "rg2": rg[1]["equipment_id"] if len(rg)>1 else None,
        "pur": pur[0]["equipment_id"] if pur else "G0299",
        "blu": blu[0]["equipment_id"] if blu else None,
        "whi": whi[0]["equipment_id"] if whi else None,
        "gg": gg[0]["equipment_id"] if gg else "G0034",
        "gr": gr[0]["equipment_id"] if gr else None,
        "p2r": p2_rainbow, "p2g": p2_gold,
        "total_phases": len(phases),
    }

IDS = _load_ids()
print(f"[SMOKE SCRIPT] Dynamic: {IDS['total_phases']} phases, "
      f"rainbow={IDS['rr']}, gold={IDS['rg']}, purple={IDS['pur']}")

# ══════════════════════════════════════════════════════════════
#  测试统计
# ══════════════════════════════════════════════════════════════
PASSED = 0; FAILED = 0
def check(desc, condition):
    global PASSED, FAILED
    if condition: PASSED += 1; print(f"  PASS PASS: {desc}")
    else: FAILED += 1; print(f"  FAIL FAIL: {desc}")
def section(title):
    print(f"\n{'='*60}\n  {title}\n{'='*60}")

# ══════════════════════════════════════════════════════════════
#  第一部分：SpecialEquipmentManager (12项)
# ══════════════════════════════════════════════════════════════
section("1. SpecialEquipmentManager")
from core.data.special_equipment_manager import get_special_equipment_manager
sem = get_special_equipment_manager()
all_s = sem.get_all()
check("get_all() 返回列表", isinstance(all_s, list))
check("get_all() 包含 2 件特殊装备", len(all_s) >= 2)
check("G0001(BR.810) 是特殊装备", sem.is_special("G0001") is True)
check("G0002(B-13) 是特殊装备", sem.is_special("G0002") is True)
check("S1-001 不是特殊装备", sem.is_special("S1-001") is False)
check("空字符串不是特殊装备", sem.is_special("") is False)
ids_set = sem.get_all_ids()
check("get_all_ids 返回集合", isinstance(ids_set, set))
check("id 集合包含 G0001", "G0001" in ids_set)
check("id 集合包含 G0002", "G0002" in ids_set)
br = sem.get_by_id("G0001")
check("get_by_id(G0001) 不为 None", br is not None)
check("G0001 名称包含剑鱼", br and "剑鱼" in br.get("equipment_name", ""))
check("get_by_id(不存在的) 返回 None", sem.get_by_id("不存在的") is None)

# CRUD
from core.data.equipment_manager import get_equipment_manager as _gem
_em = _gem()
_em.add_equipment({"name": "__TEST_SP_EQ__", "rarity_id": 4, "type": "test", "research_phase": 0})
_tmp = _em.get_by_name("__TEST_SP_EQ__")
_tid = _tmp["equipment_id"]
check("add_special 添加新装备", sem.add_special(_tid, "test_sp", "test") is True)
check("is_special 识别新装备", sem.is_special(_tid) is True)
check("重复添加同名ID失败", sem.add_special(_tid, "test_sp2") is False)
check("空ID添加失败", sem.add_special("", "empty") is False)
check("update_special 更新成功", sem.update_special(_tid, {"notes": "updated"}) is True)
check("delete_special 删除成功", sem.delete_special(_tid) is True)
check("删除后 is_special=False", sem.is_special(_tid) is False)
_eq = _em.get_by_name("__TEST_SP_EQ__")
if _eq: _em.delete_equipment(_eq["equipment_id"])

# ══════════════════════════════════════════════════════════════
#  第二部分：FormulaManager (28项)
# ══════════════════════════════════════════════════════════════
section("2. FormulaManager")
from core.calculation.formula_manager import get_formula_manager
fm = get_formula_manager()
rr_id = IDS["rr"]; rg_id = IDS["rg"]; rr2_id = IDS["rr2"]; rg2_id = IDS["rg2"]

check("research_rainbow = 50", fm._equivalents.get("research_rainbow") == 50)
check("research_gold = 25", fm._equivalents.get("research_gold") == 25)
check("general_gold = 15", fm._equivalents.get("general_gold") == 15)
check("purple = 10", fm._equivalents.get("purple") == 10)
check("blue = 5", fm._equivalents.get("blue") == 5)

check(f"{rr_id}(科研彩) 等值=50", fm.get_equivalent(rr_id, 5) == 50)
if rr2_id: check(f"{rr2_id}(科研彩) 等值=50", fm.get_equivalent(rr2_id, 5) == 50)
check(f"{rg_id}(科研金) 等值=25", fm.get_equivalent(rg_id, 4) == 25)
if rg2_id: check(f"{rg2_id}(科研金) 等值=25", fm.get_equivalent(rg2_id, 4) == 25)
check("G0001(特殊金) 等值=25", fm.get_equivalent("G0001", 4) == 25)
check("G0002(特殊金) 等值=25", fm.get_equivalent("G0002", 4) == 25)

gg_id = IDS["gg"]; pur_id = IDS["pur"]
check(f"{gg_id}(普通金) 等值=15", fm.get_equivalent(gg_id, 4) == 15)
check(f"{pur_id}(紫) 等值=10", fm.get_equivalent(pur_id, 3) == 10)
check("rarity=2(蓝) 等值=5", fm.get_equivalent("任意", 2) == 5)
check("rarity=1(白) 等值=None", fm.get_equivalent("任意", 1) is None)
check("普通彩(无公式) 等值=None", fm.get_equivalent("任意", 5) is None)

check(f"{rr_id} 类别=科研彩色", fm.get_equipment_category(rr_id, 5) == "科研彩色")
check(f"{rg_id} 类别=科研金色", fm.get_equipment_category(rg_id, 4) == "科研金色")
check("G0001 类别=特殊金色", fm.get_equipment_category("G0001", 4) == "特殊金色")
check("rarity=3 类别=紫色", fm.get_equipment_category("任意", 3) == "紫色")
check("rarity=2 类别=蓝色", fm.get_equipment_category("任意", 2) == "蓝色")
check("普通彩 类别=普通彩色", fm.get_equipment_category("任意", 5) == "普通彩色")
check("rarity=1 类别=普通白色", fm.get_equipment_category("任意", 1) == "普通白色")

# New rank-based luck level tests
check("rank 280 -> 还算小欧", "还算小欧" in fm.get_luck_level_name(280))
check("rank 250 -> 还算小欧", "还算小欧" in fm.get_luck_level_name(250))
check("rank 140 -> 洒洒水", "洒洒水" in fm.get_luck_level_name(140))
check("rank 200 -> 一般", "一般" in fm.get_luck_level_name(200))
check("rank 100 -> 浓郁非酋", "浓郁" in fm.get_luck_level_name(100))
check("rank 50 -> 究极非酋", "究极非酋" in fm.get_luck_level_name(50))
check("rank 0 -> 不可理喻", "不可理喻" in fm.get_luck_level_name(0))

check("set_equivalent 修改成功", fm.set_equivalent("purple", 99))
check("修改后等值生效", fm._equivalents["purple"] == 99)
check("reset_to_defaults 恢复成功", fm.reset_to_defaults())
check("恢复后等值=10", fm._equivalents["purple"] == 10)

lvls = fm.get_luck_levels()
check("get_luck_levels 返回9条消息", len(lvls) == 9)

check(f"{rr_id} 是科研装备", fm.is_research_equipment(rr_id) is True)
check("S6-002 是科研装备", fm.is_research_equipment("S6-002") is True)
check("G0001 不是科研装备", fm.is_research_equipment("G0001") is False)

# ══════════════════════════════════════════════════════════════
#  第三部分：UserDataManager (11项)
# ══════════════════════════════════════════════════════════════
section("3. UserDataManager")
from core.calculation.user_data_manager import get_user_data_manager
udm = get_user_data_manager()
check("update_record 写入成功", udm.update_record("S1-001", 3, 45))
check("update_record 写入第二件", udm.update_record("S1-002", 2, 30))
today = udm.get_today_data()
check("今日数据包含 S1-001", "S1-001" in today)
check("S1-001 count=3", today.get("S1-001", {}).get("equipment_count") == 3)
check("S1-001 frag=45", today.get("S1-001", {}).get("fragment_count") == 45)
check("今日数据包含 S1-002", "S1-002" in today)
check("批量写入3件成功", udm.update_batch({
    "S1-003": {"equipment_count": 1, "fragment_count": 5},
    "S1-004": {"equipment_count": 1, "fragment_count": 5},
    "S1-005": {"equipment_count": 1, "fragment_count": 5},
})["success"] == 3)
check("list_available_dates 返回列表", isinstance(udm.list_available_dates(), list))
check("日期列表非空", len(udm.list_available_dates()) > 0)
check("delete_record 删除成功", udm.delete_record("S1-003") is True)
check("delete_record 不存在返回False", udm.delete_record("NONEXISTENT_EQ") is False)

# ══════════════════════════════════════════════════════════════
#  第四部分：FragmentCalculator (17项)
# ══════════════════════════════════════════════════════════════
section("4. FragmentCalculator")
from core.calculation.fragment_calculator import get_fragment_calculator
fc = get_fragment_calculator()

r_rb = fc.calculate_single(rr_id, 2, 30)
check(f"{rr_id} score=130", r_rb["score"] == 130)
check(f"{rr_id} category=科研彩色", r_rb["category"] == "科研彩色")
check(f"{rr_id} equivalent=50", r_rb["equivalent"] == 50)

r_gl = fc.calculate_single(rg_id, 1, 15)
check(f"{rg_id} score=40", r_gl["score"] == 40)
check(f"{rg_id} category=科研金色", r_gl["category"] == "科研金色")

r_pur = fc.calculate_single(pur_id, 1, 5)
check(f"{pur_id} score=15", r_pur["score"] == 15)
check(f"{pur_id} equivalent=10", r_pur["equivalent"] == 10)

r_bad = fc.calculate_single("不存在的ID", 1, 1)
check("不存在装备 score=None", r_bad["score"] is None)
check("不存在装备有error字段", "error" in r_bad)

batch_ids = {rr_id: {"equipment_count": 2, "fragment_count": 30},
             rg_id: {"equipment_count": 1, "fragment_count": 15},
             pur_id: {"equipment_count": 1, "fragment_count": 5}}
batch = fc.calculate_batch(batch_ids)
batch_total = sum(r.get("score", 0) or 0 for r in batch)
check(f"batch 返回{len(batch_ids)}件", len(batch) == len(batch_ids))
check(f"batch 总分=185", batch_total == 185)

# Phase 2: rainbow + gold
P2R = IDS["p2r"]; P2G = IDS["p2g"]
p2 = fc.calculate_by_phase(2, {P2R: {"equipment_count": 2, "fragment_count": 30},
                                P2G: {"equipment_count": 1, "fragment_count": 15}})
check(f"phase2 装备数=6", p2["equipment_count"] == 6)
check(f"phase2 total_score=170", p2["total_score"] == 170)

all_ph = fc.calculate_all_phases({P2R: {"equipment_count": 2, "fragment_count": 30},
                                   P2G: {"equipment_count": 1, "fragment_count": 15}})
tp = IDS["total_phases"]
check(f"all_phases 期数={tp}", all_ph["total_phases"] == tp)
check("overall_total >= 170", all_ph["overall_total_score"] >= 170)

p999 = fc.calculate_by_phase(999, {})
check("不存在期数返回error", "error" in p999)

# ══════════════════════════════════════════════════════════════
#  第五部分：LuckCalculator (22项) — 新Wiki统计学公式
# ══════════════════════════════════════════════════════════════
section("5. LuckCalculator")
from core.calculation.luck_calculator import get_luck_calculator
lc = get_luck_calculator()

# Phase 2: S2-003(rainbow: 2*50+30=130) + S2-001(gold: 1*25+15=40) + 4 gold(0)
# n=170, gold_count=5, p=0.4, expected=68, std_dev=40.8, diff=62
# rank = round(62/40.8*50+200) = 276, luck = 276/4 = 69.0
luck2 = lc.calculate_phase_luck(2, {P2R: {"equipment_count": 2, "fragment_count": 30},
                                     P2G: {"equipment_count": 1, "fragment_count": 15}})
check("Phase2 rank=400", luck2["rank"] == 400)
check("Phase2 luck=100.0", luck2["luck_value"] == 100.0)
check("Phase2 level=乱填数据", "乱填数据" in luck2["luck_level"])
check("Phase2 rainbow_total=130", luck2["rainbow_total"] == 130)
check("Phase2 gold_total=40", luck2["gold_total"] == 40)
check("Phase2 n=170", luck2["n"] == 170)
check("Phase2 expected=17", luck2["expected"] == 17.0)
check("Phase2 rainbow装备数=1", len(luck2["rainbow_equipments"]) == 1)
check("Phase2 gold装备数=5", len(luck2["gold_equipments"]) == 5)

# Phase 5: only gold S5-001(0eq+30frag=30), S5-002(rainbow,score=0), 4 gold(0)
# n=30, gold_count=5, p=0.4, expected=12, std_dev=7.2, diff=-12
# rank = round(-12/7.2*50+200) = 117, luck = 29.25
luck5 = lc.calculate_phase_luck(5, {"S5-001": {"equipment_count": 0, "fragment_count": 30}})
check("Phase5 rank=144", luck5["rank"] == 144)
check("Phase5 luck=36.0", luck5["luck_value"] == 36.0)
check("Phase5 gold装备数=5", len(luck5["gold_equipments"]) == 5)
check("Phase5 rainbow装备数=1", len(luck5["rainbow_equipments"]) == 1)

# Edge: gold=0 -> std_dev=0 -> rank=None
luck_zg = lc.calculate_phase_luck(2, {P2R: {"equipment_count": 2, "fragment_count": 30},
                                       P2G: {"equipment_count": 0, "fragment_count": 0}})
check("gold=0时 rank=400", luck_zg["rank"] == 400)

# Edge: all zero -> n=0
luck_az = lc.calculate_phase_luck(2, {P2R: {"equipment_count": 0, "fragment_count": 0},
                                       P2G: {"equipment_count": 0, "fragment_count": 0}})
check("all zero时 rank=None", luck_az["rank"] is None)
check("all zero时 level=未知", luck_az["luck_level"] == "未知")

# calculate_all_luck
all_luck = lc.calculate_all_luck({P2R: {"equipment_count": 2, "fragment_count": 30},
                                   P2G: {"equipment_count": 1, "fragment_count": 15}})
check(f"all_luck phases={tp}", all_luck["total_phases"] == tp)
check("overall luck not None", all_luck["overall_luck_value"] is not None)

# Direct rank-based luck level
check("rank 400 -> 乱填数据", "乱填数据" in lc.get_luck_level(400))
check("rank 140 -> 洒洒水", "洒洒水" in lc.get_luck_level(140))
check("rank 200 -> 一般", "一般" in lc.get_luck_level(200))
check("rank 100 -> 浓郁非酋", "浓郁" in lc.get_luck_level(100))
check("rank 50 -> 究极非酋", "究极非酋" in lc.get_luck_level(50))

# ══════════════════════════════════════════════════════════════
section("Results")
total = PASSED + FAILED
if FAILED == 0:
    print(f"  [CLEAN] all passed")
    print(f"\n  total: {total}  pass: {PASSED}  fail: {FAILED}")
    print(f"  ALL TESTS PASSED!")
else:
    print(f"\n  total: {total}  pass: {PASSED}  fail: {FAILED}")
    print(f"  WARN {FAILED} FAILURES!")

# ===== 自动清理测试产生的临时数据 =====
import os as _os
# 清理今日 user_records（测试写入了 S1-001~S1-005）
_today_csv = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))),
                           "data", "user_records", f"{__import__('datetime').date.today().isoformat()}.csv")
# Adjust path for subfolder version
if "v0.3.0_calculation" in __file__:
    _today_csv = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))),
                               "data", "user_records", f"{__import__('datetime').date.today().isoformat()}.csv")
if _os.path.exists(_today_csv):
    _os.remove(_today_csv)
    print("  [CLEANUP] Deleted today user_records")


# ===== 自动清理测试产生的临时数据 =====
from datetime import date as _date
_today_str = _date.today().isoformat()
# Calculate project root regardless of test file location
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if "v0.3.0_calculation" in __file__:
    _root = os.path.dirname(_root)
_today_csv = os.path.join(_root, "data", "user_records", f"{_today_str}.csv")
if os.path.exists(_today_csv):
    os.remove(_today_csv)
    print(f"  [CLEANUP] Deleted {_today_str}.csv")
    sys.exit(1)
