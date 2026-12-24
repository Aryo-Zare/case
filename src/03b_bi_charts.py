"""
    03b_bi_charts.py
    ----------------
    PHASE 3 (Part B): Reusable BI Metric Rollup & Plotly Visualization Module (Case Part 3)
    
    PURPOSE:
      1) Load `gold.v_monthly_bi_kpis` from PostgreSQL (with automatic fallback to
         `outputs/gold_monthly_bi_kpis.csv` if PostgreSQL is offline).
      2) Recompute all ratio KPIs strictly from additive sums (SUM(num) / SUM(den))
         so multi-month or hospital-level rollups NEVER suffer the average-of-averages bug.
      3) Provide clean Plotly chart functions shared by BOTH:
           - Our 1-click offline HTML report (`outputs/bi_monthly_report.html`)
           - Our interactive Streamlit app   (`app/bi_monthly_report.py`)
      4) When executed directly in Spyder, export the standalone HTML report + vector figures.
                                                        
    
    cell-192
"""

#%% Cell 1: Imports & shared styling constants
import sys
from pathlib import Path
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap, TwoSlopeNorm


# Ensure C:\code\case\src is on sys.path whether run from Spyder or from Streamlit (app/)
SRC_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SRC_DIR.parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

# Pull central database engine AND the shared OneDrive Figures directory from db_utils.py
from db_utils import FIG_DIR, OUT_DIR, get_engine, mirror_to_onedrive

# Local pipeline folder (holds gold_monthly_bi_kpis.csv fallback and text audit logs)
CSV_FALLBACK = OUT_DIR / "gold_monthly_bi_kpis.csv"

# Consistent executive color palette across all 4 Nordstadt hospitals
HOSPITAL_COLORS = {
    "Klinikum Nordstadt-Mitte": "#1B4F72",      # Deep navy (600 beds)
    "Klinik am Hafen": "#117A65",               # Teal (400 beds)
    "Kreisklinik Lindenau": "#D68910",          # Amber (250 beds)
    "Stadtkrankenhaus Birkenfeld": "#B03A2E",   # Brick red (200 beds — highlights LOS outlier)
}


#%% Cell 2: Data loader (PostgreSQL primary + CSV offline fallback)
def load_monthly_bi_data(prefer_db: bool = True) -> tuple[pd.DataFrame, str]:
    """
    Load monthly hospital x department KPI building blocks from PostgreSQL
    `gold.v_monthly_bi_kpis`, falling back automatically to the exported CSV
    snapshot if PostgreSQL is unavailable (e.g., on a reviewer's machine).

    Returns:
        (df, source_label) where df has clean dtypes and excludes the 1 unlinked
        billed case that lacks a discharge_month / department (tracked separately).
    """
    source_label = "PostgreSQL (gold.v_monthly_bi_kpis)"
    df = None

    if prefer_db:
        try:
            engine = get_engine()
            df = pd.read_sql("SELECT * FROM gold.v_monthly_bi_kpis", engine)
        except Exception as exc:
            print(f"[Info] PostgreSQL unavailable ({exc}); falling back to CSV snapshot.")

    if df is None:
        if not CSV_FALLBACK.exists():
            raise FileNotFoundError(
                f"Neither PostgreSQL nor fallback CSV ({CSV_FALLBACK}) is available. "
                "Run src/03_build_gold_bi.py first."
            )
        df = pd.read_csv(CSV_FALLBACK)
        source_label = f"CSV snapshot ({CSV_FALLBACK.name})"

    # Ensure numeric columns are true floats/ints (SQLAlchemy numeric can load as Decimal)
    numeric_cols = [
        "n_cases", "sum_case_mix", "sum_los_days", "sum_mean_los", "sum_revenue_eur",
        "n_emergency_cases", "n_billed_cases", "n_in_hospital_deaths", "n_fzf_cases",
        "n_short_stay_ugvd", "n_long_stay_ogvd",
    ]
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)

    # Normalize discharge_month to clean YYYY-MM string for filtering/sorting
    df["discharge_ym"] = df["discharge_ym"].astype("string")

    return df, source_label


#%% Cell 3: Exact additive KPI rollup engine (prevents average-of-averages bug)
def compute_kpis_from_sums(df: pd.DataFrame) -> dict[str, float]:
    """
    Compute exact top-line KPIs across ANY filtered subset of rows by summing
    raw additive numerators and denominators FIRST, then dividing ONCE.

    Interview talking point:
      Averaging monthly CMI values across departments or months weights small
      departments equally to large ones and gives the wrong CMI. Summing
      `sum_case_mix / n_cases` guarantees exact G-DRG controlling math.
    """
    n_cases = float(df["n_cases"].sum())
    sum_cm = float(df["sum_case_mix"].sum())
    sum_los = float(df["sum_los_days"].sum())
    sum_mvwd = float(df["sum_mean_los"].sum())
    sum_rev = float(df["sum_revenue_eur"].sum())
    n_emerg = float(df["n_emergency_cases"].sum())
    n_billed = float(df["n_billed_cases"].sum())

    return {
        "n_cases": int(n_cases),
        "cmi": round(sum_cm / n_cases, 3) if n_cases else 0.0,
        "avg_los": round(sum_los / n_cases, 2) if n_cases else 0.0,
        "avg_mvwd": round(sum_mvwd / n_cases, 2) if n_cases else 0.0,
        "los_index": round(sum_los / sum_mvwd, 3) if sum_mvwd else 0.0,
        "rev_per_case": round(sum_rev / n_cases, 0) if n_cases else 0.0,
        "total_rev_m": round(sum_rev / 1_000_000.0, 2),
        "emergency_pct": round(100.0 * n_emerg / n_cases, 1) if n_cases else 0.0,
        "billed_pct": round(100.0 * n_billed / n_cases, 1) if n_cases else 0.0,
    }


def aggregate_by(df: pd.DataFrame, group_cols: list[str]) -> pd.DataFrame:
    """
    Group monthly rows by any dimension (e.g., ['clinic_name'], ['discharge_ym'],
    or ['clinic_short_name', 'department_name']) and recompute exact ratio KPIs.
    """
    agg = (
        df.groupby(group_cols, as_index=False, dropna=False)
        .agg(
            n_cases=("n_cases", "sum"),
            sum_case_mix=("sum_case_mix", "sum"),
            sum_los_days=("sum_los_days", "sum"),
            sum_mean_los=("sum_mean_los", "sum"),
            sum_revenue_eur=("sum_revenue_eur", "sum"),
            n_emergency_cases=("n_emergency_cases", "sum"),
            n_billed_cases=("n_billed_cases", "sum"),
            n_short_stay_ugvd=("n_short_stay_ugvd", "sum"),
            n_long_stay_ogvd=("n_long_stay_ogvd", "sum"),
        )
    )
    # Exact ratio calculations on aggregated sums
    agg["cmi"] = (agg["sum_case_mix"] / agg["n_cases"]).round(3)
    agg["avg_los"] = (agg["sum_los_days"] / agg["n_cases"]).round(2)
    agg["drg_mvwd"] = (agg["sum_mean_los"] / agg["n_cases"]).round(2)
    agg["los_diff_days"] = (agg["avg_los"] - agg["drg_mvwd"]).round(2)
    agg["los_index"] = (agg["sum_los_days"] / agg["sum_mean_los"]).round(3)
    agg["rev_per_case"] = (agg["sum_revenue_eur"] / agg["n_cases"]).round(0)
    agg["emergency_pct"] = (100.0 * agg["n_emergency_cases"] / agg["n_cases"]).round(1)
    agg["billed_pct"] = (100.0 * agg["n_billed_cases"] / agg["n_cases"]).round(1)
    return agg


#%% Cell 4: Chart 1 — Hospital Benchmark (CMI vs. Verweildauer-Index + Volume)
def make_hospital_benchmark_fig(df: pd.DataFrame) -> go.Figure:
    """
    2-panel executive hospital benchmark:
      - Left panel : CMI (case severity) vs. LOS-Index (efficiency vs. DRG mVWD),
                     bubble size = Fallzahl. Dashed line at 1.00 = DRG benchmark.
      - Right panel: Actual Mean LOS vs. Expected DRG Mean LOS (mVWD) side-by-side.
    """
    hosp = aggregate_by(df, ["clinic_name", "clinic_short_name"]).sort_values("n_cases", ascending=False)

    fig = make_subplots(
        rows=1, cols=2,
        subplot_titles=(
            "Severity (CMI) vs. LOS Efficiency (VWD-Index)",
            "Actual Mean LOS vs. DRG Expected mVWD (Days)",
        ),
        horizontal_spacing=0.14,
    )

    # Panel 1: Bubble scatter (CMI on x, LOS-Index on y, bubble size proportional to Fallzahl)
    for _, r in hosp.iterrows():
        color = HOSPITAL_COLORS.get(r["clinic_name"], "#555555")
        fig.add_trace(
            go.Scatter(
                x=[r["cmi"]],
                y=[r["los_index"]],
                mode="markers+text",
                name=r["clinic_short_name"],
                text=[f"{r['clinic_short_name']}<br>({int(r['n_cases'])} cases)"],
                textposition="top center",
                marker=dict(
                    size=max(18, (r["n_cases"] ** 0.5) * 1.6),
                    color=color,
                    opacity=0.88,
                    line=dict(width=1.5, color="white"),
                ),
                hovertemplate=(
                    f"<b>{r['clinic_name']}</b><br>"
                    f"Fallzahl: {int(r['n_cases'])}<br>"
                    f"CMI: {r['cmi']:.3f}<br>"
                    f"VWD-Index: {r['los_index']:.3f}<br>"
                    f"Erlös/Fall: €{r['rev_per_case']:,.0f}<br>"
                    f"Notfallquote: {r['emergency_pct']:.1f}%<extra></extra>"
                ),
                showlegend=False,
            ),
            row=1, col=1,
        )

    # Horizontal benchmark line at VWD-Index = 1.00 (on DRG target)
    fig.add_hline(
        y=1.00, line_dash="dash", line_color="#444444",
        annotation_text="DRG Benchmark (1.00)", annotation_position="bottom right",
        row=1, col=1,
    )

    # Panel 2: Grouped bar chart comparing Actual LOS vs. Expected DRG mVWD
    fig.add_trace(
        go.Bar(
            x=hosp["clinic_short_name"],
            y=hosp["avg_los"],
            name="Actual Mean LOS",
            marker_color="#1B4F72",
            text=hosp["avg_los"].map(lambda v: f"{v:.2f}d"),
            textposition="outside",
        ),
        row=1, col=2,
    )
    fig.add_trace(
        go.Bar(
            x=hosp["clinic_short_name"],
            y=hosp["drg_mvwd"],
            name="DRG Expected mVWD",
            marker_color="#AEB6BF",
            text=hosp["drg_mvwd"].map(lambda v: f"{v:.2f}d"),
            textposition="outside",
        ),
        row=1, col=2,
    )

    fig.update_xaxes(title_text="Case Mix Index (CMI)", row=1, col=1)
    fig.update_yaxes(title_text="Verweildauer-Index (Actual / mVWD)", range=[0.90, 1.30], row=1, col=1)
    fig.update_xaxes(title_text="Hospital", row=1, col=2)
    fig.update_yaxes(title_text="Days", range=[0, max(10.5, hosp["avg_los"].max() * 1.18)], row=1, col=2)

    fig.update_layout(
        title="Hospital Benchmark: Case Severity vs. Length-of-Stay Performance",
        template="plotly_white",
        height=440,
        barmode="group",
        legend=dict(orientation="h", yanchor="bottom", y=1.08, xanchor="right", x=1.0),
        margin=dict(t=90, b=50, l=60, r=30),
    )
    return fig


#%% Cell 5: Chart 2 — Monthly Trend (Volume, CMI, LOS-Index & Billing Completion)
def make_monthly_trend_fig(df: pd.DataFrame) -> go.Figure:
    """
    2-row time-series chart across discharge months:
      - Top row   : Monthly Fallzahl (bars) + Billing Completion Rate % (secondary line)
                    explicitly flagging the Jan 2025 go-live ramp-up and Sept 2026 billing lag.
      - Bottom row: Monthly CMI & Verweildauer-Index trend lines.
    """
    monthly = aggregate_by(df, ["discharge_ym"]).sort_values("discharge_ym")

    fig = make_subplots(
        rows=2, cols=1,
        shared_xaxes=True,
        vertical_spacing=0.12,
        specs=[[{"secondary_y": True}], [{"secondary_y": False}]],
        subplot_titles=(
            "Monthly Inpatient Volume (Fallzahl) & Billing Completion Rate (%)",
            "Monthly Case Mix Index (CMI) & Verweildauer-Index Trend",
        ),
    )

    # Color boundary months lightly to signal incomplete observation/billing visually
    bar_colors = [
        "#D5D8DC" if ym in ("2025-01", "2026-09") else "#2E86C1"
        for ym in monthly["discharge_ym"]
    ]

    fig.add_trace(
        go.Bar(
            x=monthly["discharge_ym"],
            y=monthly["n_cases"],
            name="Fallzahl (Inpatient Cases)",
            marker_color=bar_colors,
            hovertemplate="Month: %{x}<br>Fallzahl: %{y}<extra></extra>",
        ),
        row=1, col=1, secondary_y=False,
    )

    fig.add_trace(
        go.Scatter(
            x=monthly["discharge_ym"],
            y=monthly["billed_pct"],
            name="Abrechnungsquote (%)",
            mode="lines+markers",
            line=dict(color="#B03A2E", width=2.2),
            hovertemplate="Month: %{x}<br>Billed: %{y:.1f}%<extra></extra>",
        ),
        row=1, col=1, secondary_y=True,
    )

    # Row 2: CMI & LOS-Index trends
    fig.add_trace(
        go.Scatter(
            x=monthly["discharge_ym"],
            y=monthly["cmi"],
            name="CMI",
            mode="lines+markers",
            line=dict(color="#1B4F72", width=2.5),
        ),
        row=2, col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=monthly["discharge_ym"],
            y=monthly["los_index"],
            name="Verweildauer-Index",
            mode="lines+markers",
            line=dict(color="#D68910", width=2.5, dash="dot"),
        ),
        row=2, col=1,
    )
    fig.add_hline(y=1.00, line_dash="dash", line_color="#666666", row=2, col=1)

    fig.update_yaxes(title_text="Cases", row=1, col=1, secondary_y=False)
    fig.update_yaxes(title_text="Billed (%)", range=[0, 112], row=1, col=1, secondary_y=True)
    fig.update_yaxes(title_text="Index Value", range=[0.70, 1.38], row=2, col=1)
    fig.update_xaxes(title_text="Discharge Month (Grey bars = Jan 2025 ramp-up / Sep 2026 billing lag)", row=2, col=1)

    fig.update_layout(
        title="Clinic Group Monthly Performance & Operational Completeness (2025-01 to 2026-09)",
        template="plotly_white",
        height=560,
        legend=dict(orientation="h", yanchor="bottom", y=1.04, xanchor="right", x=1.0),
        margin=dict(t=95, b=60, l=60, r=60),
    )
    return fig


#%% Cell 6: Chart 3 — Fair Department-by-Hospital Heatmap (LOS-Index & CMI)
def make_dept_comparison_fig(df: pd.DataFrame) -> go.Figure:
    """
    Side-by-side horizontal bar chart of Verweildauer-Index by Department x Hospital,
    colored by deviation from 1.00 (green = faster than DRG benchmark, red = slower).
    Allows Management to compare the SAME specialty fairly across hospitals!
    """
    dept = aggregate_by(df, ["clinic_short_name", "department_name"]).copy()
    dept["label"] = dept["department_name"] + " (" + dept["clinic_short_name"] + ")"
    dept = dept.sort_values("los_index", ascending=True)

    fig = px.bar(
        dept,
        x="los_index",
        y="label",
        orientation="h",
        color="los_index",
        color_continuous_scale=["#1E8449", "#F7F9F9", "#B03A2E"],
        color_continuous_midpoint=1.00,
        text=dept.apply(lambda r: f"{r['los_index']:.2f}  (n={int(r['n_cases'])}, CMI={r['cmi']:.2f})", axis=1),
        hover_data={
            "label": False,
            "clinic_short_name": True,
            "department_name": True,
            "n_cases": True,
            "cmi": ":.3f",
            "avg_los": ":.2f",
            "drg_mvwd": ":.2f",
            "los_index": ":.3f",
            "emergency_pct": ":.1f",
        },
        title="Fair Specialty Benchmark: Verweildauer-Index by Department & Hospital",
    )

    fig.add_vline(x=1.00, line_dash="dash", line_color="#333333", annotation_text="DRG Benchmark (1.00)")
    fig.update_traces(textposition="outside")
    fig.update_layout(
        template="plotly_white",
        height=max(520, len(dept) * 28 + 120),
        xaxis_title="Verweildauer-Index (Actual LOS / DRG Mean LOS)",
        yaxis_title="",
        xaxis=dict(range=[0, dept["los_index"].max() * 1.28]),
        coloraxis_colorbar_title="VWD-Index",
        margin=dict(t=70, b=50, l=240, r=40),
    )
    return fig


#%% Cell 7: Export Interactive Plotly HTML + Pure Matplotlib Vector Figures (.svg & .pdf)
def _save_mpl_vector_figures(df_valid: pd.DataFrame) -> None:
    """
    Generate the 3 executive BI charts natively in Matplotlib and save each
    as BOTH `.svg` (editable vector for PowerPoint/Word) and `.pdf` (print/LaTeX)
    inside OneDrive `FIG_DIR` — with ZERO Kaleido or headless browser dependency.
    """
    # Keep text as real editable fonts in SVG/PDF instead of converting letters to paths
    plt.rcParams["svg.fonttype"] = "none"
    plt.rcParams["pdf.fonttype"] = 42
    plt.rcParams["font.sans-serif"] = ["DejaVu Sans", "Arial", "Segoe UI"]

    # ------------------------------------------------------------------
    #---- FIGURE 1: Hospital Benchmark (CMI vs. VWD-Index + Actual vs. mVWD)
    # ------------------------------------------------------------------
    hosp = aggregate_by(df_valid, ["clinic_name", "clinic_short_name"]).sort_values(
        "n_cases", ascending=False
    )

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.4), dpi=150)
    fig.suptitle(
        "Hospital Benchmark: Case Severity vs. Length-of-Stay Performance",
        fontsize=13, fontweight="bold", y=0.98,
    )

    # Left subplot: CMI (x) vs. LOS-Index (y), bubble area proportional to Fallzahl
    for _, r in hosp.iterrows():
        color = HOSPITAL_COLORS.get(r["clinic_name"], "#555555")
        ax1.scatter(
            r["cmi"], r["los_index"],
            s=r["n_cases"] * 0.85,              # Area scales linearly with case volume
            color=color, alpha=0.88, edgecolors="white", linewidth=1.5, zorder=3,
        )
        ax1.annotate(
            f"{r['clinic_short_name']}\n({int(r['n_cases'])} cases)",
            xy=(r["cmi"], r["los_index"]),
            xytext=(0, 14), textcoords="offset points",
            ha="center", va="bottom", fontsize=8.5, fontweight="bold", color="#1F2937",
        )

    ax1.axhline(1.00, linestyle="--", color="#555555", linewidth=1.1, zorder=2)
    ax1.text(
        hosp["cmi"].max() + 0.035, 1.004, "DRG Benchmark (1.00)",
        ha="right", va="bottom", fontsize=8, color="#555555",
    )
    ax1.set_title("Severity (CMI) vs. LOS Efficiency (VWD-Index)", fontsize=10.5)
    ax1.set_xlabel("Case Mix Index (CMI)")
    ax1.set_ylabel("Verweildauer-Index (Actual / mVWD)")
    ax1.set_xlim(hosp["cmi"].min() - 0.045, hosp["cmi"].max() + 0.045)
    ax1.set_ylim(0.92, 1.30)
    ax1.grid(True, linestyle=":", alpha=0.5)
    ax1.spines[["top", "right"]].set_visible(False)

    # Right subplot: Grouped bar chart comparing Actual Mean LOS vs. Expected DRG mVWD
    x = np.arange(len(hosp))
    bar_w = 0.36
    bars_act = ax2.bar(
        x - bar_w / 2, hosp["avg_los"], width=bar_w,
        color="#1B4F72", label="Actual Mean LOS", zorder=3,
    )
    bars_exp = ax2.bar(
        x + bar_w / 2, hosp["drg_mvwd"], width=bar_w,
        color="#AEB6BF", label="DRG Expected mVWD", zorder=3,
    )
    for bar in list(bars_act) + list(bars_exp):
        h = bar.get_height()
        ax2.text(
            bar.get_x() + bar.get_width() / 2, h + 0.14, f"{h:.2f}d",
            ha="center", va="bottom", fontsize=8, color="#1F2937",
        )

    ax2.set_title("Actual Mean LOS vs. DRG Expected mVWD (Days)", fontsize=10.5)
    ax2.set_xticks(x)
    ax2.set_xticklabels(hosp["clinic_short_name"].astype(str))
    ax2.set_xlabel("Hospital")
    ax2.set_ylabel("Days")
    ax2.set_ylim(0, max(10.5, hosp["avg_los"].max() * 1.18))
    ax2.legend(frameon=False, loc="upper left")
    ax2.grid(True, axis="y", linestyle=":", alpha=0.5)
    ax2.spines[["top", "right"]].set_visible(False)

    fig.tight_layout(rect=[0, 0, 1, 0.93])
    for ext in ("svg", "pdf"):
        out_path = FIG_DIR / f"bi_01_hospital_benchmark.{ext}"
        # pad_inches=0.25 adds breathing room so axis labels/titles never touch the PDF/SVG border
        fig.savefig(out_path, format=ext, bbox_inches="tight", pad_inches=0.25)
        print(f"  Exported Matplotlib vector figure: {out_path}")
    plt.close(fig)

    # ------------------------------------------------------------------
    #---- FIGURE 2: Monthly Trend (Fallzahl + Billing % & CMI / VWD-Index)
    # ------------------------------------------------------------------
    monthly = aggregate_by(df_valid, ["discharge_ym"]).sort_values("discharge_ym")
    months = monthly["discharge_ym"].astype(str).tolist()
    xm = np.arange(len(months))

    fig, (ax_top, ax_bot) = plt.subplots(2, 1, figsize=(13.5, 7.0), sharex=True, dpi=150)
    fig.suptitle(
        "Clinic Group Monthly Performance & Operational Completeness (2025-01 to 2026-09)",
        fontsize=13, fontweight="bold", y=0.98,
    )

    # Top panel: Fallzahl bars (grey for incomplete boundary months) + Billing % on twin axis
    bar_colors = ["#D5D8DC" if ym in ("2025-01", "2026-09") else "#2E86C1" for ym in months]
    b1 = ax_top.bar(xm, monthly["n_cases"], color=bar_colors, width=0.68, label="Fallzahl (Inpatient Cases)", zorder=3)
    ax_top.set_ylabel("Cases")
    ax_top.set_title("Monthly Inpatient Volume (Fallzahl) & Billing Completion Rate (%)", fontsize=10.5)
    ax_top.grid(True, axis="y", linestyle=":", alpha=0.5)
    ax_top.spines["top"].set_visible(False)

    ax_top_r = ax_top.twinx()
    l1 = ax_top_r.plot(
        xm, monthly["billed_pct"], color="#B03A2E", marker="o", linewidth=2.0,
        markersize=5, label="Abrechnungsquote (%)", zorder=4,
    )
    ax_top_r.set_ylabel("Billed (%)", color="#B03A2E")
    ax_top_r.set_ylim(0, 114)
    ax_top_r.spines["top"].set_visible(False)

    # Combine bar and line handles into one clean legend on the top panel
    handles = [b1, l1[0]]
    labels = [h.get_label() for h in handles]
    # Semi-opaque white box keeps legend text crisp on top of the blue bars
    ax_top.legend(
        handles, labels,
        frameon=True, facecolor="white", framealpha=0.9, edgecolor="none",
        loc="lower left",
    )


    # Bottom panel: CMI and Verweildauer-Index trend lines against 1.00 DRG benchmark
    ax_bot.plot(xm, monthly["cmi"], color="#1B4F72", marker="o", linewidth=2.2, label="CMI")
    ax_bot.plot(
        xm, monthly["los_index"], color="#D68910", marker="s", linewidth=2.2,
        linestyle="--", label="Verweildauer-Index",
    )
    ax_bot.axhline(1.00, linestyle=":", color="#555555", linewidth=1.2)
    ax_bot.set_title("Monthly Case Mix Index (CMI) & Verweildauer-Index Trend", fontsize=10.5)
    ax_bot.set_ylabel("Index Value")
    ax_bot.set_ylim(0.72, 1.36)
    ax_bot.set_xticks(xm)
    ax_bot.set_xticklabels(months, rotation=45, ha="right", fontsize=8.5)
    ax_bot.set_xlabel("Discharge Month (Grey bars = Jan 2025 go-live truncation / Sep 2026 billing lag)")
    ax_bot.legend(frameon=False, loc="upper left")
    ax_bot.grid(True, linestyle=":", alpha=0.5)
    ax_bot.spines[["top", "right"]].set_visible(False)

    fig.tight_layout(rect=[0, 0, 1, 0.94])
    for ext in ("svg", "pdf"):
        out_path = FIG_DIR / f"bi_02_monthly_trend.{ext}"
        # Prevents the right-hand "Billed (%)" y-axis label from clipping at the right margin
        fig.savefig(out_path, format=ext, bbox_inches="tight", pad_inches=0.25)
        print(f"  Exported Matplotlib vector figure: {out_path}")
    plt.close(fig)

    # ------------------------------------------------------------------
    #---- FIGURE 3: Specialty Benchmark (Verweildauer-Index by Dept x Hospital)
    # ------------------------------------------------------------------
    dept = aggregate_by(df_valid, ["clinic_short_name", "department_name"]).copy()
    dept["label"] = dept["department_name"].astype(str) + " (" + dept["clinic_short_name"].astype(str) + ")"
    dept = dept.sort_values("los_index", ascending=True).reset_index(drop=True)

    # Diverging green -> light grey -> brick red colormap centered exactly at DRG benchmark 1.00
    cmap = LinearSegmentedColormap.from_list("vwd_div", ["#1E8449", "#EAECEE", "#B03A2E"])
    norm = TwoSlopeNorm(
        vmin=min(0.82, float(dept["los_index"].min())),
        vcenter=1.00,
        vmax=max(1.42, float(dept["los_index"].max())),
    )
    bar_cols = [cmap(norm(v)) for v in dept["los_index"]]

    fig_h = max(6.2, len(dept) * 0.34 + 1.4)
    fig, ax = plt.subplots(figsize=(12.5, fig_h), dpi=150)

    y = np.arange(len(dept))
    ax.barh(y, dept["los_index"], color=bar_cols, edgecolor="#CCCCCC", linewidth=0.5, height=0.72, zorder=3)
    ax.axvline(1.00, linestyle="--", color="#333333", linewidth=1.2, zorder=4)
    ax.text(1.005, len(dept) - 0.35, "DRG Benchmark (1.00)", fontsize=8.5, color="#333333", va="top")

    # Annotate exact VWD-Index, case volume, and CMI to the right of every bar
    for idx, r in dept.iterrows():
        # zorder=5 + white bbox places the numbers cleanly above the dashed 1.00 benchmark line
        ax.text(
            r["los_index"] + 0.015, idx,
            f"{r['los_index']:.2f}  (n={int(r['n_cases'])}, CMI={r['cmi']:.2f})",
            va="center", ha="left", fontsize=8.2, color="#1F2937", zorder=5,
            bbox=dict(facecolor="white", edgecolor="none", alpha=0.85, pad=1.0),
        )

    ax.set_yticks(y)
    ax.set_yticklabels(dept["label"], fontsize=8.8)
    ax.set_xlim(0, float(dept["los_index"].max()) * 1.32)
    ax.set_xlabel("Verweildauer-Index (Actual LOS / DRG Mean LOS)")
    ax.set_title(
        "Fair Specialty Benchmark: Verweildauer-Index by Department & Hospital",
        fontsize=12.5, fontweight="bold", pad=12,
    )
    ax.grid(True, axis="x", linestyle=":", alpha=0.5)
    ax.spines[["top", "right"]].set_visible(False)

    fig.tight_layout()
    for ext in ("svg", "pdf"):
        out_path = FIG_DIR / f"bi_03_department_los_index.{ext}"
        # Gives long German department names ("Frauenheilkunde und Geburtshilfe") clean left margin
        fig.savefig(out_path, format=ext, bbox_inches="tight", pad_inches=0.25)
        print(f"  Exported Matplotlib vector figure: {out_path}")
    plt.close(fig)


def export_static_bi_artifacts(df_all: pd.DataFrame) -> Path:
    """
    Export all 7 Phase 3 BI visual artifacts into OneDrive (`FIG_DIR`):
      1) `bi_monthly_report.html` — 1-click offline interactive Plotly report (live browser SVG)
      2) 6 static vector figures (`bi_01`–`bi_03` in `.svg` and `.pdf`) via pure Matplotlib.
    """
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    FIG_DIR.mkdir(parents=True, exist_ok=True)

    # Separate the 1 unlinked billed case lacking discharge_month/department
    df_valid = df_all[df_all["discharge_ym"].notna() & df_all["department_name"].notna()].copy()
    n_excluded = int(df_all["n_cases"].sum() - df_valid["n_cases"].sum())

    # --- STEP A: STANDALONE OFFLINE INTERACTIVE PLOTLY HTML REPORT ---
    kpis = compute_kpis_from_sums(df_valid)
    fig1 = make_hospital_benchmark_fig(df_valid)
    fig2 = make_monthly_trend_fig(df_valid)
    fig3 = make_dept_comparison_fig(df_valid)

    html_report = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Klinikgruppe Nordstadt — BI Standard-Monatsbericht</title>
  <style>
    body {{ font-family: 'Segoe UI', Arial, sans-serif; margin: 28px auto; max-width: 1220px; color: #1F2937; background: #F8FAFC; }}
    h1 {{ margin-bottom: 4px; color: #0F2942; }}
    .subtitle {{ color: #4B5563; margin-bottom: 20px; font-size: 14px; }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(6, 1fr); gap: 12px; margin-bottom: 24px; }}
    .kpi-card {{ background: white; border: 1px solid #E5E7EB; border-radius: 8px; padding: 14px; box-shadow: 0 1px 2px rgba(0,0,0,0.04); }}
    .kpi-label {{ font-size: 12px; color: #6B7280; text-transform: uppercase; letter-spacing: 0.4px; }}
    .kpi-val {{ font-size: 24px; font-weight: 700; color: #0F2942; margin-top: 4px; }}
    .kpi-sub {{ font-size: 11px; color: #6B7280; margin-top: 2px; }}
    .card {{ background: white; border: 1px solid #E5E7EB; border-radius: 8px; padding: 16px; margin-bottom: 22px; }}
    .footnote {{ font-size: 12px; color: #6B7280; margin-top: 12px; line-height: 1.5; }}
  </style>
</head>
<body>
  <h1>Klinikgruppe Nordstadt — BI Standard-Monatsbericht (Prototype)</h1>
  <div class="subtitle">Completed Inpatient G-DRG Billing Cases · Discharge Months 2025-01 to 2026-09 · Data Snapshot 01.10.2026 06:00</div>

  <div class="kpi-grid">
    <div class="kpi-card"><div class="kpi-label">Fallzahl</div><div class="kpi-val">{kpis['n_cases']:,}</div><div class="kpi-sub">Inpatient DRG cases</div></div>
    <div class="kpi-card"><div class="kpi-label">Case Mix Index</div><div class="kpi-val">{kpis['cmi']:.3f}</div><div class="kpi-sub">Effective DRG weight</div></div>
    <div class="kpi-card"><div class="kpi-label">Mean LOS vs mVWD</div><div class="kpi-val">{kpis['avg_los']:.2f} d</div><div class="kpi-sub">Expected: {kpis['avg_mvwd']:.2f} d</div></div>
    <div class="kpi-card"><div class="kpi-label">VWD-Index</div><div class="kpi-val">{kpis['los_index']:.3f}</div><div class="kpi-sub">Target benchmark = 1.00</div></div>
    <div class="kpi-card"><div class="kpi-label">Erlös / Fall</div><div class="kpi-val">€{kpis['rev_per_case']:,.0f}</div><div class="kpi-sub">Total: €{kpis['total_rev_m']:.2f}M</div></div>
    <div class="kpi-card"><div class="kpi-label">Notfallquote</div><div class="kpi-val">{kpis['emergency_pct']:.1f}%</div><div class="kpi-sub">Billed: {kpis['billed_pct']:.1f}%</div></div>
  </div>

  <div class="card">{fig1.to_html(full_html=False, include_plotlyjs=True)}</div>
  <div class="card">{fig2.to_html(full_html=False, include_plotlyjs=False)}</div>
  <div class="card">{fig3.to_html(full_html=False, include_plotlyjs=False)}</div>

  <div class="footnote">
    <b>Methodology & Data Notes:</b> Grain = 1 coded/billed inpatient DRG case (<code>case_kind=1</code>, <code>status IN (2,3)</code>, <code>is_current=true</code>),
    attributed to the discharging department (<i>entlassende Fachabteilung</i>) of the final stay. Includes 63 cases recovered via fallback stay-case linkage
    and 11 <i>Fallzusammenführungen</i> counted once. Excludes {n_excluded} billed case without a linked stay/discharge date.
    Note left-truncation ramp-up in 2025-01 and coding/billing lag in 2026-09 (28.1% billed).
  </div>
</body>
</html>
"""
    html_path = FIG_DIR / "bi_monthly_report.html"
    html_path.write_text(html_report, encoding="utf-8")
    print(f"Exported 1-click offline interactive BI report: {html_path}")

    # --- STEP B: NATIVE MATPLOTLIB VECTOR FIGURES (.svg and .pdf) ---
    _save_mpl_vector_figures(df_valid)

    # Mirror all BI visual artifacts (.html, .svg, .pdf) to OneDrive\Figures if present locally
    mirrored = mirror_to_onedrive(FIG_DIR, subdir="Figures")
    if mirrored:
        print(f"Mirrored BI visual artifacts to OneDrive: {mirrored}")

    return html_path



#%% Cell 8: Script entrypoint (runs when executed in Spyder or CLI)
if __name__ == "__main__":
    df_bi, src = load_monthly_bi_data(prefer_db=True)
    print(f"Loaded {len(df_bi)} monthly rows from: {src}")
    export_static_bi_artifacts(df_bi)

# %% out

'''
    Reloaded modules: db_utils
    Loaded 418 monthly rows from: PostgreSQL (gold.v_monthly_bi_kpis)
    Exported 1-click offline interactive BI report: F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\Figures\bi_monthly_report.html
      Exported Matplotlib vector figure: F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\Figures\bi_01_hospital_benchmark.svg
      Exported Matplotlib vector figure: F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\Figures\bi_01_hospital_benchmark.pdf
      Exported Matplotlib vector figure: F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\Figures\bi_02_monthly_trend.svg
      Exported Matplotlib vector figure: F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\Figures\bi_02_monthly_trend.pdf
      Exported Matplotlib vector figure: F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\Figures\bi_03_department_los_index.svg
      Exported Matplotlib vector figure: F:\OneDrive\MultiDimension\COMPUTER\PROGRAMMING\post-gres\case__Resources\Figures\bi_03_department_los_index.pdf
'''

# %%'

