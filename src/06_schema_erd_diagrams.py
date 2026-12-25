"""
    06_schema_erd_diagrams.py
    -------------------------
    Reproducible Vector ERD & Data-Lineage Diagram Generator (Case Part 1 + Mental Map)
    
    Generates 4 publication-grade architectural figures (pure Matplotlib — zero GUI/Graphviz):
      1) erd_01_bronze_4_microservices   : All 37 raw Bronze tables across 4 microservice DBs + DQ traps
      2) erd_02_silver_gold_target_model : Slide-ready Silver (10 tables) -> Gold BI/Research -> FHIR R4 ERD
      3) erd_03_dual_fall_grain_bridge   : Patient MPI resolution & Dual-"Fall" M:N bridge deep-dive
      4) erd_04_bronze_to_gold_lineage   : End-to-end 37 Bronze -> 10 Silver -> Gold -> Deliverables map
    
    Outputs (.svg & .pdf) are written to `<repo>/outputs/figures/` and automatically mirrored
    to OneDrive (`Figures/`) via `db_utils.mirror_to_onedrive()` when available locally.
"""

#%% Cell 1: Imports, Output Paths & Color Themes
import sys
from pathlib import Path
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Rectangle

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from db_utils import FIG_DIR, mirror_to_onedrive

FIG_DIR.mkdir(parents=True, exist_ok=True)

# Set to ("light",) if you only want slide-ready light versions in outputs/figures/
EXPORT_THEMES = ("light", "dark")

plt.rcParams["svg.fonttype"] = "none"   # Preserve crisp editable text in SVG
plt.rcParams["pdf.fonttype"] = 42       # Embed TrueType fonts in PDF
plt.rcParams["font.sans-serif"] = ["DejaVu Sans", "Arial", "Segoe UI"]

THEMES = {
    "light": {
        "bg": "#FFFFFF", "title": "#0F172A", "subtitle": "#475569",
        "panel_bg": "#F8FAFC", "panel_border": "#CBD5E1",
        "box_bg": "#FFFFFF", "box_border": "#94A3B8",
        "text_main": "#0F172A", "text_muted": "#475569", "text_key": "#1E3A8A",
        "arrow": "#475569", "arrow_emph": "#1B4F72", "arrow_warn": "#B03A2E",
        "warn_bg": "#FDEDEC", "warn_border": "#C0392B", "warn_text": "#922B21",
        "ok_bg": "#E8F8F5", "ok_border": "#117A65", "ok_text": "#0E6251",
        "reg_hdr": "#1B4F72", "reg_bg": "#EBF5FB",
        "clin_hdr": "#117A65", "clin_bg": "#E8F8F5",
        "obs_hdr": "#B7791F", "obs_bg": "#FEF9E7",
        "fin_hdr": "#922B21", "fin_bg": "#FDEDEC",
        "dim_hdr": "#334155", "dim_bg": "#F1F5F9",
        "brg_hdr": "#6C3483", "brg_bg": "#F5EEF8",
        "gold_bi_hdr": "#B7791F", "gold_bi_bg": "#FEF5E7",
        "gold_hf_hdr": "#7D3C98", "gold_hf_bg": "#F5EEF8",
        "fhir_hdr": "#C0392B", "fhir_bg": "#FDEDEC",
        "card_pill_bg": "#FFFFFF",
    },
    "dark": {
        "bg": "#0F172A", "title": "#F8FAFC", "subtitle": "#94A3B8",
        "panel_bg": "#1E293B", "panel_border": "#334155",
        "box_bg": "#0F172A", "box_border": "#475569",
        "text_main": "#F1F5F9", "text_muted": "#94A3B8", "text_key": "#38BDF8",
        "arrow": "#94A3B8", "arrow_emph": "#38BDF8", "arrow_warn": "#FB7185",
        "warn_bg": "#3B151D", "warn_border": "#FB7185", "warn_text": "#FDA4AF",
        "ok_bg": "#0D332B", "ok_border": "#34D399", "ok_text": "#6EE7B7",
        "reg_hdr": "#2563EB", "reg_bg": "#172554",
        "clin_hdr": "#0D9488", "clin_bg": "#134E4A",
        "obs_hdr": "#D97706", "obs_bg": "#451A03",
        "fin_hdr": "#DC2626", "fin_bg": "#450A0A",
        "dim_hdr": "#475569", "dim_bg": "#1E293B",
        "brg_hdr": "#9333EA", "brg_bg": "#3B0764",
        "gold_bi_hdr": "#D97706", "gold_bi_bg": "#451A03",
        "gold_hf_hdr": "#9333EA", "gold_hf_bg": "#3B0764",
        "fhir_hdr": "#E11D48", "fhir_bg": "#4C0519",
        "card_pill_bg": "#1E293B",
    },
}


#%% Cell 2: Shared Drawing Primitives (Panels, Table Cards, Mini Boxes & Arrows)
def setup_canvas(figsize, title, subtitle, t):
    fig, ax = plt.subplots(figsize=figsize, dpi=160)
    fig.patch.set_facecolor(t["bg"])
    ax.set_facecolor(t["bg"])
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis("off")
    ax.text(1.5, 97.4, title, fontsize=14.5, fontweight="bold", color=t["title"], va="top", ha="left")
    ax.text(1.5, 93.8, subtitle, fontsize=9.2, color=t["subtitle"], va="top", ha="left")
    return fig, ax


def draw_panel(ax, x, y, w, h, title, hdr_color, bg_color, t, subtitle_right="", title_size=9.5):
    hdr_h = 3.6
    ax.add_patch(FancyBboxPatch(
        (x, y), w, h, boxstyle="round,pad=0.0,rounding_size=0.9",
        facecolor=bg_color, edgecolor=hdr_color, linewidth=1.4, zorder=1,
    ))
    ax.add_patch(FancyBboxPatch(
        (x, y + h - hdr_h), w, hdr_h, boxstyle="round,pad=0.0,rounding_size=0.9",
        facecolor=hdr_color, edgecolor=hdr_color, linewidth=0.8, zorder=2,
    ))
    ax.add_patch(Rectangle((x, y + h - hdr_h), w, hdr_h * 0.45, facecolor=hdr_color, edgecolor="none", zorder=2))
    ax.text(x + 1.0, y + h - hdr_h / 2.0, title, fontsize=title_size, fontweight="bold", color="#FFFFFF", va="center", ha="left", zorder=3)
    if subtitle_right:
        ax.text(x + w - 1.0, y + h - hdr_h / 2.0, subtitle_right, fontsize=7.8, color="#E2E8F0", va="center", ha="right", zorder=3)


def draw_table_card(ax, x, y, w, h, name, grain, lines, hdr_color, t, name_size=8.4, line_size=6.8):
    hdr_h = 4.2 if "\n" in name else 2.8
    ax.add_patch(FancyBboxPatch(
        (x, y), w, h, boxstyle="round,pad=0.0,rounding_size=0.6",
        facecolor=t["box_bg"], edgecolor=hdr_color, linewidth=1.25, zorder=4,
    ))
    ax.add_patch(FancyBboxPatch(
        (x, y + h - hdr_h), w, hdr_h, boxstyle="round,pad=0.0,rounding_size=0.6",
        facecolor=hdr_color, edgecolor=hdr_color, linewidth=0.5, zorder=5,
    ))
    ax.add_patch(Rectangle((x, y + h - hdr_h), w, hdr_h * 0.4, facecolor=hdr_color, edgecolor="none", zorder=5))
    ax.text(x + 0.7, y + h - hdr_h / 2.0, name, fontsize=name_size, fontweight="bold", color="#FFFFFF", va="center", ha="left", zorder=6)

    top_y = y + h - hdr_h - 0.55
    if grain:
        ax.text(x + 0.7, top_y, grain, fontsize=line_size - 0.2, style="italic", color=t["text_muted"], va="top", ha="left", zorder=6)
        ax.plot([x + 0.5, x + w - 0.5], [top_y - 1.85, top_y - 1.85], color=t["panel_border"], linewidth=0.7, zorder=5)
        cur_y = top_y - 2.35
    else:
        cur_y = top_y - 0.2

    if lines:
        avail_h = max(1.0, cur_y - (y + 0.45))
        step = min(2.05, avail_h / max(len(lines), 1))
        for txt, is_key in lines:
            col = t["text_key"] if is_key else t["text_main"]
            wt = "bold" if is_key else "normal"
            ax.text(x + 0.7, cur_y, txt, fontsize=line_size, fontweight=wt, color=col, va="top", ha="left", zorder=6)
            cur_y -= step


def draw_mini_table(ax, x, y, w, h, name, count_str, sub_note, border_col, t, highlight_warn=False):
    bg = t["warn_bg"] if highlight_warn else t["box_bg"]
    ec = t["warn_border"] if highlight_warn else border_col
    lw = 1.25 if highlight_warn else 0.95
    ax.add_patch(FancyBboxPatch(
        (x, y), w, h, boxstyle="round,pad=0.0,rounding_size=0.45",
        facecolor=bg, edgecolor=ec, linewidth=lw, zorder=4,
    ))
    ax.text(x + 0.55, y + h - 0.75, name, fontsize=7.2, fontweight="bold",
            color=t["warn_text"] if highlight_warn else t["text_main"], va="top", ha="left", zorder=5)
    ax.text(x + w - 0.5, y + h - 0.75, count_str, fontsize=6.6,
            color=t["warn_text"] if highlight_warn else t["text_muted"], va="top", ha="right", zorder=5)
    if sub_note:
        ax.text(x + 0.55, y + 0.5, sub_note, fontsize=6.1,
                color=t["warn_text"] if highlight_warn else t["text_muted"], va="bottom", ha="left", zorder=5)


def draw_arrow(ax, p1, p2, color, lw=1.2, ls="-", rad=0.0, label=None, label_pos=0.5, t=None, label_offset=(0, 0), zorder=7):
    ax.add_patch(FancyArrowPatch(
        p1, p2, arrowstyle="-|>,head_length=4.5,head_width=2.6",
        connectionstyle=f"arc3,rad={rad}", color=color, linewidth=lw, linestyle=ls, zorder=zorder,
    ))
    if label and t is not None:
        mx = p1[0] + (p2[0] - p1[0]) * label_pos + label_offset[0]
        my = p1[1] + (p2[1] - p1[1]) * label_pos + label_offset[1]
        ax.text(
            mx, my, label, fontsize=6.3, fontweight="bold", color=color, ha="center", va="center",
            bbox=dict(facecolor=t["card_pill_bg"], edgecolor=color, linewidth=0.6, boxstyle="round,pad=0.18"),
            zorder=zorder + 2,
        )


def draw_orth_arrow(ax, pts, color, lw=1.2, ls="-", label=None, label_xy=None, t=None, zorder=7):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    if len(pts) > 2:
        ax.plot(xs[:-1], ys[:-1], color=color, linewidth=lw, linestyle=ls, zorder=zorder)
    ax.add_patch(FancyArrowPatch(
        pts[-2], pts[-1], arrowstyle="-|>,head_length=4.8,head_width=2.7",
        color=color, linewidth=lw, linestyle=ls, zorder=zorder,
    ))
    if label and label_xy and t is not None:
        ax.text(
            label_xy[0], label_xy[1], label, fontsize=6.4, fontweight="bold", color=color, ha="center", va="center",
            bbox=dict(facecolor=t["card_pill_bg"], edgecolor=color, linewidth=0.6, boxstyle="round,pad=0.18"),
            zorder=zorder + 2,
        )


#%% Cell 3: Diagram 1 — 4-Microservice Bronze Mental Map (All 37 Tables)
def make_erd_01_bronze(theme_name="light"):
    t = THEMES[theme_name]
    fig, ax = setup_canvas(
        (16.8, 10.2),
        "Bronze Layer Mental Map: 4 Isolated Avelios Microservice Databases (37 Raw Tables)",
        "Intra-DB foreign keys exist only inside each island; red/highlighted boxes mark audited Data Quality traps bridged in Silver.",
        t,
    )

    # 1. bronze_registry (11 tables)
    draw_panel(ax, 1.5, 53.0, 46.5, 37.5, "1. bronze_registry  (Master Patients, Org Tree & Stays)", t["reg_hdr"], t["reg_bg"], t, "11 tables")
    reg_org = [
        ("org_unit", "68", "PK: id  |  4 clinics, 20 depts, 34 wards", False),
        ("org_unit_parent", "66", "FK: unit_id -> parent (2 wards multi-dept!)", True),
        ("org_unit_external_id", "12", "FK: unit_id  |  hospital IK & LocNr", False),
        ("org_unit_category", "20", "FK: unit_id  |  §301 Fachabteilung code", False),
    ]
    for i, (nm, cnt, note, wflag) in enumerate(reg_org):
        draw_mini_table(ax, 2.7, 79.8 - i * 6.2, 21.0, 5.1, nm, cnt, note, t["reg_hdr"], t, wflag)
    for x, y, w, h, nm, cnt, note, wflag in [
        (25.2, 81.2, 21.6, 4.7, "person", "2,044", "PK: id | 56 merged; 4 age >110", True),
        (25.2, 75.7, 10.5, 4.7, "person_name", "2,044", "FK: person_id", False),
        (36.3, 75.7, 10.5, 4.7, "address", "2,044", "FK: person_id", False),
        (25.2, 70.2, 10.5, 4.7, "person_merge", "56", "src -> tgt", False),
        (36.3, 70.2, 10.5, 4.7, "person_identifier", "4,038", "3 dup KVNRs!", True),
        (25.2, 62.6, 21.6, 5.0, "stay", "2,990", "PK: id | FK: person_id (2,469 inpat.)", False),
        (25.2, 55.4, 21.6, 5.0, "stay_unit_movement", "3,026", "FK: stay_id -> org_unit (dept/ward)", False),
    ]:
        draw_mini_table(ax, x, y, w, h, nm, cnt, note, t["reg_hdr"], t, wflag)
    draw_arrow(ax, (36.0, 70.2), (36.0, 67.6), t["reg_hdr"], lw=1.0)
    draw_arrow(ax, (36.0, 62.6), (36.0, 60.4), t["reg_hdr"], lw=1.0)
    ax.text(2.9, 55.2, "Key Anchor:\n• Authoritative patient MPI\n• Physical inpatient stays\n• 4 Nordstadt hospital IKs",
            fontsize=6.8, color=t["text_muted"], va="bottom", ha="left", zorder=5)

    # 2. bronze_finance (10 tables)
    draw_panel(ax, 52.0, 53.0, 46.5, 37.5, "2. bronze_finance  (Billing Cases, §301 Coding, DRGs & Payers)", t["fin_hdr"], t["fin_bg"], t, "10 tables")
    for x, y, w, h, nm, cnt, note, wflag in [
        (53.2, 81.0, 22.0, 5.0, "finance_case", "2,904", "PK: id | 52 stale person_id; Storno=4", True),
        (53.2, 74.5, 22.0, 5.0, "finance_case_stay", "2,825", "Bridge: 65 stays missing! 11 FZF", True),
        (53.2, 68.0, 22.0, 5.0, "drg_grouping", "2,857", "FK: finance_case_id | filter is_current", False),
        (53.2, 61.5, 22.0, 5.0, "coded_diagnosis", "6,165", "§301 ICD-10-GM (HD/ND) | clean format", False),
        (53.2, 55.0, 22.0, 5.0, "coded_procedure", "2,459", "OPS codes | laterality 1=R, 2=L!", True),
        (76.8, 81.0, 20.5, 5.0, "coverage_assignment", "2,822", "FK: finance_case_id, coverage_id", False),
        (76.8, 74.5, 20.5, 5.0, "coverage", "2,277", "FK: insurer_id | 61 stale person_id", False),
        (76.8, 68.0, 20.5, 5.0, "insurer", "14", "PK: id | German IK (1 dup IK!)", True),
        (76.8, 61.5, 20.5, 5.0, "icd_catalog", "78", "Lookup: ICD-10-GM descriptions", False),
        (76.8, 55.0, 20.5, 5.0, "ops_catalog", "34", "Lookup: BfArM OPS descriptions", False),
    ]:
        draw_mini_table(ax, x, y, w, h, nm, cnt, note, t["fin_hdr"], t, wflag)
    draw_arrow(ax, (75.2, 83.5), (76.8, 83.5), t["fin_hdr"], lw=1.0)
    draw_arrow(ax, (87.0, 73.0), (87.0, 74.5), t["fin_hdr"], lw=1.0)
    draw_arrow(ax, (87.0, 79.5), (87.0, 81.0), t["fin_hdr"], lw=1.0)
    draw_arrow(ax, (76.8, 64.0), (75.2, 64.0), t["fin_hdr"], lw=0.9, ls=":")
    draw_arrow(ax, (76.8, 57.5), (75.2, 57.5), t["fin_hdr"], lw=0.9, ls=":")

    # Central Cross-DB Logical Keys Bus
    ax.add_patch(FancyBboxPatch(
        (1.5, 43.0), 97.0, 7.6, boxstyle="round,pad=0.0,rounding_size=0.8",
        facecolor=t["panel_bg"], edgecolor=t["arrow_warn"], linewidth=1.5, linestyle="--", zorder=3,
    ))
    ax.text(3.0, 48.7, "LOGICAL CROSS-DATABASE JOIN KEYS  (No Physical Foreign Keys Across Microservices — Resolved in Silver)",
            fontsize=8.3, fontweight="bold", color=t["arrow_warn"], va="center", ha="left", zorder=5)
    for kx, ktitle, ksub in [
        (3.0,  "person_id  →  silver.person_id_map", "2,067 stale pre-merge refs across 9 tables"),
        (27.5, "stay_id  →  silver.bridge_stay_finance_case", "65 unlinked stays rescued via ±48h fallback"),
        (53.0, "finance_case_id  →  silver.fact_lab_result", "Labs link via case OR ±24h temporal fallback"),
        (78.5, "hospital_ik / clinic_id", "Links hospitals across registry & finance"),
    ]:
        kw = 22.8 if kx < 75 else 18.8
        ax.add_patch(FancyBboxPatch(
            (kx, 43.8), kw, 3.6, boxstyle="round,pad=0.0,rounding_size=0.4",
            facecolor=t["box_bg"], edgecolor=t["panel_border"], linewidth=0.9, zorder=4,
        ))
        ax.text(kx + 0.5, 46.5, ktitle, fontsize=6.8, fontweight="bold", color=t["text_key"], va="top", ha="left", zorder=5)
        ax.text(kx + 0.5, 44.3, ksub, fontsize=5.9, color=t["text_muted"], va="bottom", ha="left", zorder=5)

    for cx in (24.0, 75.0):
        draw_arrow(ax, (cx, 53.0), (cx, 50.6), t["arrow_warn"], lw=1.3, ls="--")
        draw_arrow(ax, (cx, 40.6), (cx, 43.0), t["arrow_warn"], lw=1.3, ls="--")

    # 3. bronze_clinical (10 tables)
    draw_panel(ax, 1.5, 3.0, 46.5, 37.6, "3. bronze_clinical  (EHR Diagnoses, Surgeries, Medications & Allergies)", t["clin_hdr"], t["clin_bg"], t, "10 tables")
    for x, y, w, h, nm, cnt, note, wflag in [
        (2.7, 30.8, 21.5, 5.0, "condition_detail", "7,170", "Parent detail + free_text (dropped in FHIR)", False),
        (2.7, 24.3, 21.5, 5.0, "condition_entry", "7,170", "Revision chains + is_deleted | 109 stale pid", True),
        (2.7, 17.8, 21.5, 5.0, "condition_code", "9,299", "383 malformed ICD strings (missing dots!)", True),
        (2.7, 4.8,  21.5, 5.0, "allergy", "249", "FK: person_id (9 stale pre-merge refs)", False),
        (25.6, 30.8, 10.2, 5.0, "surgery_class", "9", "PK: id", False),
        (36.6, 30.8, 10.2, 5.0, "surgery_class_ops", "6", "OPS map", False),
        (25.6, 24.3, 21.2, 5.0, "surgery", "1,003", "Laterality 1=L, 2=R (SWAPPED vs fin!)", True),
        (25.6, 17.8, 21.2, 5.0, "drug_product", "27", "PK: id | German ATC + PZN codes", False),
        (25.6, 11.3, 21.2, 5.0, "medication_order", "10,435", "108 stale pid | route (oral/i.v./s.c.)", False),
        (25.6, 4.8,  21.2, 5.0, "medication_admin", "48,527", "531 stale pid | FHIR MedAdmin (status 4)", False),
    ]:
        draw_mini_table(ax, x, y, w, h, nm, cnt, note, t["clin_hdr"], t, wflag)
    draw_arrow(ax, (13.4, 30.8), (13.4, 29.3), t["clin_hdr"], lw=1.0)
    draw_arrow(ax, (13.4, 24.3), (13.4, 22.8), t["clin_hdr"], lw=1.0)
    draw_arrow(ax, (30.7, 30.8), (30.7, 29.3), t["clin_hdr"], lw=1.0)
    draw_arrow(ax, (36.2, 17.8), (36.2, 16.3), t["clin_hdr"], lw=1.0)
    draw_arrow(ax, (36.2, 11.3), (36.2, 9.8),  t["clin_hdr"], lw=1.0)
    ax.text(2.9, 11.5, "Clinical vs. Finance:\n• Clinical ICDs have revisions &\n  missing dots -> unified in Silver\n• Meds feed FHIR R4 directly",
            fontsize=6.5, color=t["text_muted"], va="bottom", ha="left", zorder=5)

    # 4. bronze_observation (6 tables)
    draw_panel(ax, 52.0, 3.0, 46.5, 37.6, "4. bronze_observation  (Vital Signs & Dual-Lab Results)", t["obs_hdr"], t["obs_bg"], t, "6 tables")
    for x, y, w, h, nm, cnt, note, wflag in [
        (53.2, 29.8, 21.2, 6.0, "obs_parameter", "12", "PK: id | Fake LOINC 'VEIOS-NRS-01'\nBlutdruck parent -> Sys/Dia children", True),
        (53.2, 21.3, 21.2, 6.0, "obs_value", "105,636", "1,119 stale pid | status=2 ACTIVE\nOutliers: weight ×1000, temp ÷10, HR=0", True),
        (76.2, 30.3, 21.1, 5.5, "lab_report", "5,324", "66 stale pid | Berlin local collected_at\nvs UTC received_at (+1h/+2h offset!)", True),
        (76.2, 23.3, 21.1, 5.5, "lab_panel", "11,278", "FK: lab_report_id  |  Panel grouping", False),
        (76.2, 14.8, 21.1, 6.8, "lab_result", "41,512", "Superseded 10× errors; '>35000' text\nHafen lab: wrong units (umol/L, ng/L)", True),
        (76.2, 6.8,  21.1, 6.2, "analyte", "14", "DUPLICATE IDs across 2 labs!\nMVZ Labor Hafen missing LOINC codes", True),
    ]:
        draw_mini_table(ax, x, y, w, h, nm, cnt, note, t["obs_hdr"], t, wflag)
    draw_arrow(ax, (63.8, 29.8), (63.8, 27.3), t["obs_hdr"], lw=1.0)
    draw_arrow(ax, (86.7, 30.3), (86.7, 28.8), t["obs_hdr"], lw=1.0)
    draw_arrow(ax, (86.7, 23.3), (86.7, 21.6), t["obs_hdr"], lw=1.0)
    draw_arrow(ax, (86.7, 13.0), (86.7, 14.8), t["obs_hdr"], lw=1.0, ls=":")
    ax.add_patch(FancyBboxPatch(
        (53.2, 6.8), 21.2, 11.8, boxstyle="round,pad=0.0,rounding_size=0.5",
        facecolor=t["ok_bg"], edgecolor=t["ok_border"], linewidth=1.0, zorder=4,
    ))
    ax.text(54.0, 17.6, "Why Silver Harmonization\nWas Mission-Critical:", fontsize=7.3, fontweight="bold", color=t["ok_text"], va="top", ha="left", zorder=5)
    ax.text(54.0, 13.5, "• Rescued 102 HF stays (21.3%)\n  from MVZ Labor Hafen\n• Converted Creatinine µmol/L→mg/dL\n• Kept 4 '>35,000' assay ceilings\n• Fixed Berlin vs UTC timestamps",
            fontsize=6.4, color=t["ok_text"], va="top", ha="left", zorder=5)

    ax.text(1.5, 0.9, "Legend:  Solid arrows = intra-DB Parent → Child (1:N)   |   Dotted arrows = catalog lookup   |   Dashed red arrows = logical cross-DB keys   |   Highlighted = DQ traps",
            fontsize=7.3, color=t["text_muted"], va="bottom", ha="left")
    return fig


#%% Cell 4: Diagram 2 — Slide-Ready Silver + Gold Target Model ERD
def make_erd_02_silver_gold(theme_name="light"):
    t = THEMES[theme_name]
    fig, ax = setup_canvas(
        (16.8, 10.2),
        "Analytical Target Model ERD: Governed Silver Layer (10 Tables) → Dual-Grain Gold & FHIR R4",
        "Resolves all cross-microservice gaps into one harmonized PostgreSQL schema; cleanly separates Billing-Case grain (BI) from Physical-Stay grain (Research & FHIR).",
        t,
    )

    draw_panel(ax, 1.2, 3.8, 70.6, 86.8, "SILVER LAYER — Integrated, Deduplicated & Harmonized Analytical Model (PostgreSQL silver.*)",
               t["reg_hdr"], t["panel_bg"], t, "10 materialized tables")
    draw_panel(ax, 74.0, 3.8, 24.8, 86.8, "GOLD & SERVING LAYER",
               t["gold_bi_hdr"], t["panel_bg"], t, "BI · Research · FHIR")

    # Silver Row 1: Master Data & Dimensions
    draw_table_card(ax, 2.6, 68.5, 20.8, 16.5, "silver.person_id_map", "Grain: 1 raw person_id  (2,044 rows)", [
        ("PK  raw_person_id", True), ("FK  master_person_id  → dim_person", True),
        ("• resolution_source (56 merges + 3 KVNR)", False), ("• Eliminates 2,067 stale cross-DB refs", False),
    ], t["dim_hdr"], t)
    draw_table_card(ax, 26.2, 68.5, 21.4, 16.5, "silver.dim_person", "Grain: 1 master patient  (1,985 rows)", [
        ("PK  master_person_id", True), ("• sex_code, birth_date, age_at_snapshot", False),
        ("• is_deceased (reconciled w/ 079 deaths)", False), ("• dq_implausible_age (>110y), KVNR, PLZ", False),
    ], t["dim_hdr"], t)
    draw_table_card(ax, 50.2, 68.5, 20.2, 16.5, "silver.dim_org_department", "Grain: 1 Fachabteilung  (21 rows)", [
        ("PK  department_unit_id", True), ("• clinic_unit_id, clinic_name, hospital_ik", False),
        ("• fachabteilung_code_301 (§301 dept)", False), ("• Eliminates multi-dept ward fan-out", False),
    ], t["dim_hdr"], t)

    # Silver Row 2: Core Dual-"Fall" Backbone
    draw_table_card(ax, 2.6, 40.0, 21.2, 19.2, "silver.fact_stay", "Grain: 1 physical stay  (2,990 rows)", [
        ("PK  stay_id", True), ("FK  master_person_id  → dim_person", True),
        ("FK  discharge_dept_unit_id → dim_org", True), ("• admitted_at_utc / discharged_at_utc", False),
        ("• los_hours, los_calendar_days, status", False), ("• is_in_hospital_death, is_right_censored", False),
    ], t["reg_hdr"], t)
    draw_table_card(ax, 26.6, 42.0, 19.6, 15.6, "silver.bridge_stay_finance_case", "Grain: 1 (stay, case) link  (M:N)", [
        ("PK  (stay_id, finance_case_id)", True), ("• link_source: explicit / fallback (±48h)", False),
        ("• Rescues 63 BI cases; flags 11 FZF", False), ("• is_cancelled_case (filters 25 Stornos)", False),
    ], t["brg_hdr"], t)
    draw_table_card(ax, 49.0, 40.0, 21.4, 19.2, "silver.fact_finance_case", "Grain: 1 billing case  (2,904 rows)", [
        ("PK  finance_case_id", True), ("FK  master_person_id  → dim_person", True),
        ("FK  clinic_unit_id / hospital_ik", True), ("• drg_code, effective_weight (CMI)", False),
        ("• drg_los_days, drg_mean_los, revenue", False), ("• coverage_type, insurer_name, insurer_ik", False),
    ], t["fin_hdr"], t)

    # Silver Row 3: Harmonized Clinical Event Facts
    clin_w, clin_y, clin_h = 16.3, 6.2, 21.0
    draw_table_card(ax, 2.4, clin_y, clin_w, clin_h, "silver.fact_diagnosis", "Grain: 1 coded diag row", [
        ("PK (src, rec_id, ord)", True), ("FK master_person_id", True), ("FK stay_id / case_id", True),
        ("• icd_code_clean (383 fix)", False), ("• diag_type (HD / ND)", False), ("• is_heart_failure_i50", False),
    ], t["clin_hdr"], t, name_size=7.9, line_size=6.4)
    draw_table_card(ax, 19.8, clin_y, clin_w, clin_h, "silver.fact_procedure", "Grain: 1 OPS procedure", [
        ("PK procedure_id", True), ("FK master_person_id", True), ("FK stay_id / case_id", True),
        ("• ops_code, ops_version", False), ("• Unified laterality", False), ("• dq_laterality_mismatch", False),
    ], t["clin_hdr"], t, name_size=7.9, line_size=6.4)
    draw_table_card(ax, 37.2, clin_y, clin_w, clin_h, "silver.fact_vital", "Grain: 1 active vital", [
        ("PK obs_value_id", True), ("FK master_person_id", True), ("FK stay_id", True),
        ("• valid_loinc_code", False), ("• clean_numeric_value", False), ("• status=2, outliers fixed", False),
    ], t["clin_hdr"], t, name_size=7.9, line_size=6.4)
    draw_table_card(ax, 54.6, clin_y, 15.8, clin_h, "silver.fact_lab_result", "Grain: 1 final lab result", [
        ("PK lab_result_id", True), ("FK master_person_id", True), ("FK stay_id / case_id", True),
        ("• canonical_loinc (Hafen)", False), ("• value_std + ucum_code", False), ("• >35,000 censor flag", False),
    ], t["clin_hdr"], t, name_size=7.9, line_size=6.4)

    # Gold & Serving Column
    draw_table_card(ax, 75.2, 62.8, 22.4, 22.4, "gold.fact_bi_inpatient_case\n& gold.v_monthly_bi_kpis",
                    "Grain: 1 DRG case (2,274) → 418 mo×dept", [
        ("PK  finance_case_id", True), ("• Attribution: entlassende Fachabteilung", False),
        ("• Additive SUM numerators/denominators", False), ("• KPIs: Fallzahl, CMI, VWD-Index, Erlös", False),
        ("→ Streamlit App, HTML, bi_01–bi_03", False),
    ], t["gold_bi_hdr"], t, name_size=7.7, line_size=6.4)
    draw_table_card(ax, 75.2, 35.2, 22.4, 22.2, "gold.fact_hf_research_cohort",
                    "Grain: 1 completed HF stay (481 → 479)", [
        ("PK  stay_id", True), ("• Confirmed I50% (HD + ND); 0–24h BNP", False),
        ("• CKD-EPI 2021 eGFR, comorbidities, vitals", False), ("• 30d readmission (excl. 15 deaths, 31 Sep)", False),
        ("→ Clustered OLS, Logit, ROC (hf_01–04)", False),
    ], t["gold_hf_hdr"], t, name_size=7.7, line_size=6.4)
    draw_table_card(ax, 75.2, 6.2, 22.4, 23.2, "FHIR R4 Research Export",
                    "Scope: 479 HF stays · 60,524 resources", [
        ("IDs  HMAC-SHA256 (psn-*, enc-*)", True), ("• 8 NDJSON types + 1-patient Bundle", False),
        ("• ICD-10-GM, OPS, LOINC, UCUM, ATC/PZN", False), ("• ±30d date-shift; raw KVNR stripped", False),
        ("• HL7 Validator + DE Basisprofil: 0 errors", False), ("• Re-ID key isolated in outputs/private/", False),
    ], t["fhir_hdr"], t, name_size=7.7, line_size=6.4)

    # Relationships
    draw_arrow(ax, (23.4, 76.8), (26.2, 76.8), t["dim_hdr"], lw=1.3, label="N:1", t=t, label_offset=(0, 2.0))
    draw_orth_arrow(ax, [(33.0, 68.5), (33.0, 64.0), (13.2, 64.0), (13.2, 59.2)], t["reg_hdr"], lw=1.3, label="1:N", label_xy=(22.5, 64.0), t=t)
    draw_orth_arrow(ax, [(41.0, 68.5), (41.0, 64.0), (54.5, 64.0), (54.5, 59.2)], t["fin_hdr"], lw=1.3, label="1:N", label_xy=(47.5, 64.0), t=t)
    draw_orth_arrow(ax, [(60.3, 68.5), (60.3, 61.5), (17.5, 61.5), (17.5, 59.2)], t["dim_hdr"], lw=1.15, ls="--", label="dept 1:N", label_xy=(36.4, 61.5), t=t)
    draw_arrow(ax, (23.8, 49.8), (26.6, 49.8), t["brg_hdr"], lw=1.5, label="1:N", t=t, label_offset=(0, 2.2))
    draw_arrow(ax, (49.0, 49.8), (46.2, 49.8), t["brg_hdr"], lw=1.5, label="1:N", t=t, label_offset=(0, 2.2))

    ax.plot([10.5, 10.5], [40.0, 33.8], color=t["clin_hdr"], linewidth=1.4, zorder=6)
    ax.plot([10.5, 62.5], [33.8, 33.8], color=t["clin_hdr"], linewidth=1.4, zorder=6)
    for tx in (10.5, 27.9, 45.3, 62.5):
        draw_arrow(ax, (tx, 33.8), (tx, 27.2), t["clin_hdr"], lw=1.3)
    ax.text(36.5, 33.8, "stay_id  (1:N clinical events per physical stay)", fontsize=6.8, fontweight="bold",
            color=t["clin_hdr"], ha="center", va="center",
            bbox=dict(facecolor=t["card_pill_bg"], edgecolor=t["clin_hdr"], linewidth=0.7, boxstyle="round,pad=0.22"), zorder=9)
    draw_orth_arrow(ax, [(66.2, 40.0), (66.2, 36.2), (66.2, 27.2)], t["fin_hdr"], lw=1.0, ls=":", label="case_id", label_xy=(66.2, 36.8), t=t)

    draw_orth_arrow(ax, [(70.4, 52.0), (72.9, 52.0), (72.9, 74.0), (75.2, 74.0)], t["gold_bi_hdr"], lw=1.7, label="BI", label_xy=(72.9, 64.5), t=t)
    draw_orth_arrow(ax, [(62.5, 33.8), (72.9, 33.8), (72.9, 46.2), (75.2, 46.2)], t["gold_hf_hdr"], lw=1.7, label="HF", label_xy=(72.9, 40.5), t=t)
    draw_arrow(ax, (86.4, 35.2), (86.4, 29.4), t["fhir_hdr"], lw=1.8, label="479 stays", t=t, label_offset=(5.0, 0))

    ax.text(1.2, 1.0, "Design Note:  All Silver tables carry explicit PRIMARY KEY constraints; Gold BI operates at billing-case grain while Gold Research & FHIR operate at physical-stay grain.",
            fontsize=7.3, color=t["text_muted"], va="bottom", ha="left")
    return fig


#%% Cell 5: Diagram 3 — Key Resolution & The Dual "Fall" Architecture
def make_erd_03_dual_fall(theme_name="light"):
    t = THEMES[theme_name]
    fig, ax = setup_canvas(
        (16.2, 9.5),
        "Solving Cross-DB Key Gaps & Defining \"Fall\" by Use Case (Case Part 1 Core Design)",
        "How Avelios's incomplete microservice keys are reconciled without losing cases, double-counting FZF stays, or distorting clinical LOS.",
        t,
    )

    draw_panel(ax, 1.5, 65.5, 97.0, 24.5, "CHALLENGE 1: Patient Identity Resolution Across 4 Microservices (Master Patient Index)",
               t["dim_hdr"], t["panel_bg"], t, "Zero lost records across 9 downstream tables")
    draw_table_card(ax, 3.0, 68.0, 27.0, 16.5, "Raw Microservice Person IDs", "Problem: stale & duplicate IDs", [
        ("• 2,044 raw rows in registry.person", False), ("• 56 officially merged (person_merge)", False),
        ("• 2,067 stale refs in 9 clinical/obs/fin tables", True), ("• 3 unmerged duplicate KVNRs (name typos!)", True),
    ], t["fin_hdr"], t, name_size=8.3, line_size=6.9)
    draw_table_card(ax, 35.5, 68.0, 29.0, 16.5, "silver.person_id_map (MPI Bridge)", "Deterministic 2-step resolution", [
        ("1. Apply 56 official merges (0 chains)", False), ("2. Deduplicate 3 exact-KVNR pairs (DOB match)", False),
        ("   → keeps earliest active master_person_id", False), ("3. Left-join EVERY downstream table through map", True),
    ], t["brg_hdr"], t, name_size=8.3, line_size=6.9)
    draw_table_card(ax, 70.0, 68.0, 27.0, 16.5, "silver.dim_person (Golden Record)", "1,985 unique master patients", [
        ("PK  master_person_id  (100% unique)", True), ("• Reconciles is_deceased w/ 079 hospital deaths", False),
        ("• Flags 4 implausible DOBs (>110 yrs) — kept", False), ("• Feeds BI, HF 30d readmission & FHIR PSN", False),
    ], t["ok_border"], t, name_size=8.3, line_size=6.9)
    draw_arrow(ax, (30.0, 76.2), (35.5, 76.2), t["brg_hdr"], lw=1.8)
    draw_arrow(ax, (64.5, 76.2), (70.0, 76.2), t["ok_border"], lw=1.8)

    draw_panel(ax, 1.5, 4.0, 97.0, 58.5, "CHALLENGE 2: What Is a \"Fall\"? — Dual Grain Architecture Connected by silver.bridge_stay_finance_case",
               t["reg_hdr"], t["panel_bg"], t, "Clinical Research vs. Hospital Controlling")
    draw_table_card(ax, 3.0, 10.0, 27.5, 46.5, "VIEW A: Physical Stay (Aufenthalt)", "Table: silver.fact_stay  |  PK: stay_id", [
        ("USED FOR:  Heart Failure Research & FHIR R4", True), ("", False), ("Definition:", True),
        ("• 1 row = 1 physical inpatient admission→discharge", False), ("• Total: 2,990 stays (2,469 completed inpatient)", False),
        ("• HF cohort: 481 stays → 479 with 0–24h BNP", False), ("", False), ("Why Billing Grain Would Fail Here:", True),
        ("• Fallzusammenführung merges 2 admissions into", False), ("  1 DRG case — hiding the 30-day readmission!", False),
        ("• True admission timestamp is needed for the", False), ("  0–24h NT-proBNP window (actual: 0.3–1.2h)", False),
        ("• Right-censoring depends on discharge date", False),
    ], t["clin_hdr"], t, name_size=8.5, line_size=7.0)

    ax.add_patch(FancyBboxPatch(
        (33.2, 10.0), 33.6, 46.5, boxstyle="round,pad=0.0,rounding_size=0.7",
        facecolor=t["brg_bg"], edgecolor=t["brg_hdr"], linewidth=1.4, zorder=3,
    ))
    ax.text(50.0, 54.4, "silver.bridge_stay_finance_case", fontsize=9.0, fontweight="bold", color=t["brg_hdr"], ha="center", va="top", zorder=5)
    ax.text(50.0, 51.3, "Handles all 4 real-world hospital stay ↔ billing patterns:", fontsize=7.0, color=t["text_muted"], ha="center", va="top", zorder=5)

    sy = 40.3
    for stitle, sbody, scol, sbg in [
        ("1. Standard 1 : 1 Link  (n = 2,700+)", "1 physical stay  ⇄  1 active billing case\nDirect explicit link via finance_case_stay", t["ok_border"], t["box_bg"]),
        ("2. Fallzusammenführung — FZF  (n = 11 cases)", "2 stays  →  1 merged G-DRG billing case\nBI counts 1 DRG case; Research keeps BOTH stays!", t["gold_bi_hdr"], t["box_bg"]),
        ("3. Storno & Re-Bill  (n = 25 stays)", "1 stay  →  2 cases (1 cancelled status=4 + 1 billed)\nFlag is_cancelled_case prevents double-counting", t["arrow_warn"], t["warn_bg"]),
        ("4. Missing Interface Link  (n = 65 inpatient stays)", "NULL in finance_case_stay → Temporal Fallback:\n(master_person_id + hospital_ik + |Δt| ≤ 48h)\n→ Rescued 64/65 stays (63 BI cases, max Δt = 0.65h!)", t["reg_hdr"], t["ok_bg"]),
    ]:
        sh = 9.4 if "4." in stitle else 8.4
        if "4." in stitle:
            sy -= 1.0
        ax.add_patch(FancyBboxPatch(
            (34.7, sy), 30.6, sh, boxstyle="round,pad=0.0,rounding_size=0.5",
            facecolor=sbg, edgecolor=scol, linewidth=1.15, zorder=4,
        ))
        ax.text(35.5, sy + sh - 0.8, stitle, fontsize=7.3, fontweight="bold", color=scol, va="top", ha="left", zorder=5)
        ax.text(35.5, sy + sh - 3.2, sbody, fontsize=6.5, color=t["text_main"], va="top", ha="left", zorder=5)
        sy -= 9.5

    draw_table_card(ax, 69.5, 10.0, 27.5, 46.5, "VIEW B: Billing Case (Abrechnungsfall)", "Table: silver.fact_finance_case  |  PK: case_id", [
        ("USED FOR:  BI Standard-Monatsbericht", True), ("", False), ("Definition:", True),
        ("• 1 row = 1 coded/billed inpatient G-DRG case", False), ("• Total: 2,904 raw → 2,274 active BI cases", False),
        ("• Filter: case_kind=1, status∈(2,3), is_current", False), ("", False), ("Why Physical Stay Grain Would Fail Here:", True),
        ("• DRG revenue (€), effective weight (CMI), and", False), ("  catalogue mVWD exist strictly per billing case", False),
        ("• Counting FZF stays twice would double revenue!", False), ("• Attributed to entlassende Fachabteilung of the", False),
        ("  final linked stay (additive SUM rollups)", False),
    ], t["fin_hdr"], t, name_size=8.5, line_size=7.0)

    draw_arrow(ax, (30.5, 34.0), (33.2, 34.0), t["brg_hdr"], lw=1.8)
    draw_arrow(ax, (33.2, 31.0), (30.5, 31.0), t["brg_hdr"], lw=1.8)
    draw_arrow(ax, (66.8, 34.0), (69.5, 34.0), t["brg_hdr"], lw=1.8)
    draw_arrow(ax, (69.5, 31.0), (66.8, 31.0), t["brg_hdr"], lw=1.8)

    ax.text(1.5, 1.1, "Takeaway:  There is no single \"Fall\" in hospital analytics — modeling both grains cleanly in Silver and linking them via an audited M:N bridge prevents KPI & clinical distortion.",
            fontsize=7.4, color=t["text_muted"], va="bottom", ha="left")
    return fig


#%% Cell 6: Diagram 4 — End-to-End Table Lineage Map (37 Bronze -> 10 Silver -> Gold)
def make_erd_04_lineage(theme_name="light"):
    t = THEMES[theme_name]
    fig, ax = setup_canvas(
        (16.8, 10.0),
        "End-to-End Data Lineage Map: 37 Bronze Tables → 10 Silver Tables → Gold & Deliverables",
        "Complete traceability map showing exactly which source tables feed each analytical layer and final deliverable.",
        t,
    )

    for cx, cw, ctitle, ccol in [
        (1.5,  22.0, "STAGE 1: BRONZE (37 Raw Tables)", t["dim_hdr"]),
        (27.2, 25.8, "STAGE 2: SILVER (10 Cleaned Tables)", t["reg_hdr"]),
        (58.5, 19.5, "STAGE 3: GOLD (Semantic)", t["gold_bi_hdr"]),
        (81.5, 17.0, "STAGE 4: DELIVERABLES", t["fhir_hdr"]),
    ]:
        ax.add_patch(FancyBboxPatch((cx, 86.2), cw, 4.0, boxstyle="round,pad=0.0,rounding_size=0.6",
                                    facecolor=ccol, edgecolor=ccol, linewidth=1.0, zorder=3))
        ax.text(cx + cw / 2.0, 88.2, ctitle, fontsize=8.3, fontweight="bold", color="#FFFFFF", ha="center", va="center", zorder=4)

    b_anchors = {}
    for y, h, title, body, hdr, bg in [
        (73.5, 11.2, "Registry: Persons (5)", "person · person_name · address\nperson_identifier · person_merge", t["reg_hdr"], t["reg_bg"]),
        (61.5, 10.5, "Registry: Org Hierarchy (4)", "org_unit · org_unit_parent\norg_unit_external_id · org_unit_category", t["reg_hdr"], t["reg_bg"]),
        (50.5, 9.5,  "Registry: Stays (2)", "stay (2,990) · stay_unit_movement (3,026)", t["reg_hdr"], t["reg_bg"]),
        (36.0, 13.0, "Finance: Cases, DRG & Payers (8)", "finance_case · finance_case_stay\ndrg_grouping · insurer · coverage\ncoverage_assignment · coded_diag/proc", t["fin_hdr"], t["fin_bg"]),
        (25.0, 9.5,  "Finance: Catalogs (2)", "icd_catalog (78) · ops_catalog (34)", t["fin_hdr"], t["fin_bg"]),
        (13.5, 10.0, "Clinical: EHR & Meds (10)", "condition_{entry,detail,code} · allergy\nsurgery{,_class,_ops} · med_{order,admin} · drug", t["clin_hdr"], t["clin_bg"]),
        (3.0,  9.0,  "Observation: Vitals & Labs (6)", "obs_parameter · obs_value\nanalyte · lab_{report,panel,result}", t["obs_hdr"], t["obs_bg"]),
    ]:
        ax.add_patch(FancyBboxPatch((1.5, y), 22.0, h, boxstyle="round,pad=0.0,rounding_size=0.55",
                                    facecolor=bg, edgecolor=hdr, linewidth=1.15, zorder=3))
        ax.text(2.2, y + h - 0.9, title, fontsize=7.6, fontweight="bold", color=hdr, va="top", ha="left", zorder=4)
        ax.text(2.2, y + h - 3.3, body, fontsize=6.4, color=t["text_main"], va="top", ha="left", zorder=4)
        b_anchors[title] = (23.5, y + h / 2.0)

    s_left, s_right = {}, {}
    for y, h, title, note, col in [
        (78.2, 6.5, "1. silver.person_id_map",         "2,044 → 1,985 MPI (56 merges + 3 KVNR)", t["dim_hdr"]),
        (70.5, 6.5, "2. silver.dim_person",            "Master patients + death/age DQ flags",   t["dim_hdr"]),
        (62.8, 6.5, "3. silver.dim_org_department",    "21 depts + hospital IK (no fan-out)",    t["dim_hdr"]),
        (55.1, 6.5, "4. silver.fact_stay",             "2,990 stays · exact LOS · 30d censor",   t["reg_hdr"]),
        (47.4, 6.5, "5. silver.fact_finance_case",     "2,904 cases · current DRG · revenue",    t["fin_hdr"]),
        (39.7, 6.5, "6. silver.bridge_stay_finance",   "M:N + 63 fallback + 11 FZF + Storno",    t["brg_hdr"]),
        (30.2, 6.5, "7. silver.fact_diagnosis",        "Unified ICD-10-GM (383 dots fixed)",     t["clin_hdr"]),
        (22.5, 6.5, "8. silver.fact_procedure",        "OPS + reconciled L/R laterality",        t["clin_hdr"]),
        (14.8, 6.5, "9. silver.fact_vital",            "Active status=2 · outliers cleaned",     t["obs_hdr"]),
        (7.1,  6.5, "10. silver.fact_lab_result",      "LOINC + UCUM (102 Hafen stays saved)",   t["obs_hdr"]),
    ]:
        ax.add_patch(FancyBboxPatch((27.2, y), 25.8, h, boxstyle="round,pad=0.0,rounding_size=0.5",
                                    facecolor=t["box_bg"], edgecolor=col, linewidth=1.2, zorder=4))
        ax.add_patch(Rectangle((27.2, y + 0.4), 0.7, h - 0.8, facecolor=col, edgecolor="none", zorder=5))
        ax.text(28.5, y + h - 1.0, title, fontsize=7.5, fontweight="bold", color=t["text_main"], va="top", ha="left", zorder=5)
        ax.text(28.5, y + 1.0, note, fontsize=6.4, color=t["text_muted"], va="bottom", ha="left", zorder=5)
        s_left[title] = (27.2, y + h / 2.0)
        s_right[title] = (53.0, y + h / 2.0)

    g_right = {}
    for y, h, title, body, hdr, bg in [
        (56.0, 24.0, "GOLD BI LAYER\n(Billing-Case Grain)", "• gold.fact_bi_inpatient_case\n  (2,274 coded/billed DRG cases)\n\n• gold.v_monthly_bi_kpis\n  (418 hospital × dept × month)\n\n• Additive CMI, VWD-Index, Erlös", t["gold_bi_hdr"], t["gold_bi_bg"]),
        (29.0, 23.0, "GOLD RESEARCH LAYER\n(Physical-Stay Grain)", "• gold.fact_hf_research_cohort\n  (481 → 479 HF stays; 433 elig.)\n\n• 0–24h NT-proBNP, CKD-EPI eGFR\n• Comorbidities, serial labs, vitals\n• 30d readmission flags", t["gold_hf_hdr"], t["gold_hf_bg"]),
        (6.0, 19.0, "FHIR R4 PIPELINE\n(src/05_fhir_export.py)", "• Reads Gold HF Cohort + Silver\n  + bronze_clinical.medication_*\n• HMAC-SHA256 + ±30d date-shift\n• Drops IDAT (names, raw KVNR)", t["fhir_hdr"], t["fhir_bg"]),
    ]:
        ax.add_patch(FancyBboxPatch((58.5, y), 19.5, h, boxstyle="round,pad=0.0,rounding_size=0.6",
                                    facecolor=bg, edgecolor=hdr, linewidth=1.35, zorder=4))
        ax.text(59.3, y + h - 1.1, title, fontsize=7.6, fontweight="bold", color=hdr, va="top", ha="left", zorder=5)
        ax.text(59.3, y + h - 6.3, body, fontsize=6.4, color=t["text_main"], va="top", ha="left", zorder=5)
        g_right[title.split("\n")[0]] = (78.0, y + h / 2.0)

    d_left = {}
    for y, h, title, body, hdr in [
        (58.0, 20.5, "Part 3: BI Prototype", "• Streamlit App (live DB/CSV)\n• Offline HTML report\n• 3 Vector Figures:\n  bi_01, bi_02, bi_03\n• bi_gold_summary.txt", t["gold_bi_hdr"]),
        (31.0, 20.5, "Part 4: HF Study", "• hf_statistical_report.txt\n  (CONSORT, Table 1, 7 sens.)\n• 4 Vector Figures:\n  hf_01 (LOS), hf_02 (Readm),\n  hf_03 (Forest), hf_04 (ROC)", t["gold_hf_hdr"]),
        (6.0,  20.5, "Part 5: FDZ FHIR R4", "• 8 Bulk NDJSON (60,524 res.)\n• sample_patient_bundle.json\n• HL7 Validator: 0 errors\n• Isolated private key CSV\n  (outputs/private/, ignored)", t["fhir_hdr"]),
    ]:
        ax.add_patch(FancyBboxPatch((81.5, y), 17.0, h, boxstyle="round,pad=0.0,rounding_size=0.6",
                                    facecolor=t["box_bg"], edgecolor=hdr, linewidth=1.35, zorder=4))
        ax.add_patch(Rectangle((81.5, y + h - 3.2), 17.0, 3.2, facecolor=hdr, edgecolor="none", zorder=4))
        ax.text(82.2, y + h - 1.6, title, fontsize=7.6, fontweight="bold", color="#FFFFFF", va="center", ha="left", zorder=5)
        ax.text(82.2, y + h - 4.3, body, fontsize=6.4, color=t["text_main"], va="top", ha="left", zorder=5)
        d_left[title] = (81.5, y + h / 2.0)

    for b_k, s_k, col, rad in [
        ("Registry: Persons (5)",            "1. silver.person_id_map",       t["reg_hdr"], 0.04),
        ("Registry: Persons (5)",            "2. silver.dim_person",          t["reg_hdr"], -0.04),
        ("Registry: Org Hierarchy (4)",      "3. silver.dim_org_department",  t["reg_hdr"], 0.0),
        ("Registry: Stays (2)",              "4. silver.fact_stay",           t["reg_hdr"], 0.04),
        ("Finance: Cases, DRG & Payers (8)", "5. silver.fact_finance_case",   t["fin_hdr"], -0.05),
        ("Finance: Cases, DRG & Payers (8)", "6. silver.bridge_stay_finance", t["fin_hdr"], 0.0),
        ("Finance: Catalogs (2)",            "7. silver.fact_diagnosis",      t["fin_hdr"], 0.04),
        ("Finance: Catalogs (2)",            "8. silver.fact_procedure",      t["fin_hdr"], -0.04),
        ("Clinical: EHR & Meds (10)",        "7. silver.fact_diagnosis",      t["clin_hdr"], -0.05),
        ("Clinical: EHR & Meds (10)",        "8. silver.fact_procedure",      t["clin_hdr"], 0.04),
        ("Observation: Vitals & Labs (6)",   "9. silver.fact_vital",          t["obs_hdr"], -0.05),
        ("Observation: Vitals & Labs (6)",   "10. silver.fact_lab_result",    t["obs_hdr"], 0.04),
    ]:
        draw_arrow(ax, b_anchors[b_k], s_left[s_k], col, lw=1.1, rad=rad)

    for s_k, ty in [("3. silver.dim_org_department", 73.5), ("4. silver.fact_stay", 69.0),
                    ("5. silver.fact_finance_case", 64.5), ("6. silver.bridge_stay_finance", 60.0)]:
        draw_arrow(ax, s_right[s_k], (58.5, ty), t["gold_bi_hdr"], lw=1.15, rad=-0.03)

    for s_k, ty in [("2. silver.dim_person", 47.5), ("4. silver.fact_stay", 43.5),
                    ("7. silver.fact_diagnosis", 39.5), ("9. silver.fact_vital", 35.5), ("10. silver.fact_lab_result", 31.8)]:
        draw_arrow(ax, s_right[s_k], (58.5, ty), t["gold_hf_hdr"], lw=1.15, rad=0.03)

    draw_arrow(ax, (68.2, 29.0), (68.2, 25.0), t["fhir_hdr"], lw=1.5)
    for s_k, ty in [("8. silver.fact_procedure", 20.0), ("9. silver.fact_vital", 15.5), ("10. silver.fact_lab_result", 11.0)]:
        draw_arrow(ax, s_right[s_k], (58.5, ty), t["fhir_hdr"], lw=1.0, ls="--", rad=0.02)

    draw_arrow(ax, g_right["GOLD BI LAYER"],       d_left["Part 3: BI Prototype"], t["gold_bi_hdr"], lw=1.8)
    draw_arrow(ax, g_right["GOLD RESEARCH LAYER"], d_left["Part 4: HF Study"],     t["gold_hf_hdr"], lw=1.8)
    draw_arrow(ax, g_right["FHIR R4 PIPELINE"],    d_left["Part 5: FDZ FHIR R4"],  t["fhir_hdr"],    lw=1.8)

    ax.text(1.5, 0.8, "Note:  bronze_clinical.medication_{order,admin} & drug_product are joined directly into 05_fhir_export.py for optional dual-coded (ATC + PZN) MedicationAdministration resources.",
            fontsize=7.2, color=t["text_muted"], va="bottom", ha="left")
    return fig


#%% Cell 7: Export All Vector Figures (.svg & .pdf) + Optional OneDrive Mirror
if __name__ == "__main__":
    BUILDERS = [
        ("erd_01_bronze_4_microservices", make_erd_01_bronze),
        ("erd_02_silver_gold_target_model", make_erd_02_silver_gold),
        ("erd_03_dual_fall_grain_bridge", make_erd_03_dual_fall),
        ("erd_04_bronze_to_gold_lineage", make_erd_04_lineage),
    ]

    for base_name, builder_fn in BUILDERS:
        for theme in EXPORT_THEMES:
            suffix = "" if theme == "light" else "_dark"
            fig = builder_fn(theme)
            for ext in ("svg", "pdf"):
                out_path = FIG_DIR / f"{base_name}{suffix}.{ext}"
                fig.savefig(out_path, format=ext, facecolor=fig.get_facecolor(), bbox_inches="tight", pad_inches=0.2)
                print(f"Exported ERD figure: {out_path}")
            plt.close(fig)

    mirrored = mirror_to_onedrive(FIG_DIR, subdir="Figures")
    if mirrored:
        print(f"Mirrored all ERD vector figures to OneDrive: {mirrored}")
