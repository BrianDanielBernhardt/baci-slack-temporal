#!/usr/bin/env python3
"""Build a self-contained, interactive Slack trade-network research atlas.

Run at the root of BrianDanielBernhardt/baci-slack-temporal:
  python build_slack_atlas.py
  python build_slack_atlas.py --fresh --output slack_atlas.html

Only Python 3.9+ standard library is needed. No BACI raw data or network requests.
All empirical values are read from the specified CSV result directories.
The HTML/CSS/JavaScript template and public-domain Natural Earth geometry
are embedded below for a portable single-file generator.

Map: Natural Earth 1:110m admin-0 countries, public domain.
Source: https://github.com/nvkelso/natural-earth-vector/blob/master/geojson/ne_110m_admin_0_countries.geojson
Blob SHA: 1e6ab74c7042f97013be69ceec798be8e1aff27d.
Geometry preprojected to equirectangular SVG coordinates, Antarctica omitted;
representative locations supplied for Gibraltar and Singapore.
BACI code 490 ("Other Asia, nes") deliberately left unlocated.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
import subprocess
import zlib

# All the public numerical result sets displayed/available for download.
# Files in "results" come from reference_outputs/results (or outputs/paper_results).
# Files in "robustness" come from reference_outputs/robustness (or outputs/robustness).
RESULTS = {
    "annual": "A_observed_by_year.csv",
    "quantity": "D_value_vs_quantity.csv",
    "extended": "extended_observed.csv",
    "shapley": "shapley.csv",
    "correlations": "concentration_correlations.csv",
    "within": "within_sector_correlations.csv",
    "cutoffrob": "reweighting_robustness.csv",
    "quota": "quota_sensitivity.csv",
    "cutoffcoverage": "cutoff_coverage.csv",
    "cases": "exporter_cases.csv",
    "sector_shares": "sector_shapley_shares.csv",
    "absolute_shares": "shapley_absolute_shares.csv",
}
ROBUSTNESS = {
    "fixedannual": "01_constant_unit_values/annual_indicators.csv",
    "fixedshares": "01_constant_unit_values/contribution_shares.csv",
    "coverage": "01_constant_unit_values/coverage.csv",
    "fixed_sectors": "01_constant_unit_values/sector_shares.csv",
    "fixed_transitions": "01_constant_unit_values/shapley_transitions.csv",
    "reference_units": "01_constant_unit_values/reference_unit_values.csv",
    "validation_price": "01_constant_unit_values/baseline_validation.csv",
    "common": "02_extreme_exporters/2024_common_links.csv",
    "bottom": "02_extreme_exporters/bottom_five_exporters.csv",
    "tailshares": "02_extreme_exporters/contribution_shares.csv",
    "minimum": "02_extreme_exporters/minimum_exporter_by_year.csv",
    "persistence": "02_extreme_exporters/minimum_exporter_persistence.csv",
    "minimum_transitions": "02_extreme_exporters/minimum_exporter_transitions.csv",
    "tail_sectors": "02_extreme_exporters/sector_shares.csv",
    "tail_transitions": "02_extreme_exporters/shapley_transitions.csv",
    "validation_extremes": "02_extreme_exporters/baseline_validation.csv",
    "loo": "03_shapley_sensitivity/leave_one_out.csv",
    "looranges": "03_shapley_sensitivity/leave_one_out_ranges.csv",
    "nulldist": "03_shapley_sensitivity/null_distribution.csv",
    "nullsummary": "03_shapley_sensitivity/null_summary.csv",
    "null_observed": "03_shapley_sensitivity/observed_shares.csv",
    "null_transitions": "03_shapley_sensitivity/observed_transitions.csv",
    "validation_null": "03_shapley_sensitivity/baseline_validation.csv",
}

def cell(value: str):
    """Convert CSV scalar types; preserve names and arbitrary text."""
    if value == "":
        return None
    if value.lower() in ("true", "false"):
        return value.lower() == "true"
    if re.fullmatch(r"[+-]?(0|[1-9][0-9]*)", value):
        return int(value)
    try:
        # Keep leading-zero product identifiers as strings.
        if re.fullmatch(r"0[0-9]+", value):
            return value
        n = float(value)
        return n if math.isfinite(n) else None
    except ValueError:
        return value

def read_csv(path: Path, root: Path) -> dict:
    raw = path.read_bytes()
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    cols = next(reader, None)
    if not cols:
        raise ValueError(f"Empty CSV: {path}")
    cols = [c or f"Unnamed: {i}" for i, c in enumerate(cols)]
    if len(set(cols)) != len(cols):
        raise ValueError(f"Duplicate CSV columns: {path}")
    data = []
    for line, vals in enumerate(reader, 2):
        if not vals:
            continue
        if len(vals) != len(cols):
            raise ValueError(f"{path}:{line} has {len(vals)} values, expected {len(cols)}")
        data.append(dict(zip(cols, map(cell, vals))))
    if not data:
        raise ValueError(f"No data rows: {path}")
    try:
        relative = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        relative = path.as_posix()
    return {"path": relative, "columns": cols, "rows": data,
            "sha256": hashlib.sha256(raw).hexdigest()}

def validate(t: dict) -> None:
    """Check core schemas, coverage, signed additivity and benchmark consistency.

    Deliberately fail on missing/inconsistent inputs instead of filling new
    results with old reference numbers. Does not rerun the underlying study.
    """
    required = {
        "annual": "year sector theta n_sources n_targets n_edges value_bn min_source min_slack q05_slack median_slack p_piv p_edge p_source_any_edge",
        "extended": "year sector cutoff min_slack p_piv p_value mean_hhi mean_max_share weighted_hhi weighted_max_share max_product_share min_source main_hs6 main_portfolio_share main_product_share",
        "shapley": "sector cutoff from_year to_year metric exit reweighting entry total persistent_value_share",
        "quantity": "year sector basis value_coverage min_slack q05_slack p_piv p_edge",
        "bottom": "year sector name source slack dominance rank",
        "minimum": "year sector name min_slack dominance",
        "persistence": "sector n_transitions n_representative_changes",
        "fixedannual": "year sector scenario min_slack q05_slack p_piv p_edge bottom3_slack bottom5_slack max_dominance",
        "fixedshares": "scenario metric exit reweighting entry",
        "tailshares": "scenario metric exit reweighting entry",
        "coverage": "year sector original_edges matched_edges retained_edge_fraction retained_nominal_value_fraction quantity_covered_fraction omitted_no_reference",
        "loo": "metric exclusion_type excluded reweighting",
        "common": "sector scenario metric change",
        "nullsummary": "metric observed_pct valid_reps null_mean null_q025 null_q975 p_upper p_lower p_two_sided",
        "nulldist": "replication min_slack q05_slack p_piv p_edge",
        "cases": "min_source sector year main_hs6 min_slack dominance main_portfolio_share main_product_share source_share",
    }
    for k, cols in required.items():
        missing = set(cols.split()) - set(t[k]["columns"])
        if missing:
            raise ValueError(f"{t[k]['path']} is missing columns: {sorted(missing)}")
    a = t["annual"]["rows"]
    ref = [r for r in a if math.isclose(r["theta"], .7)]
    if not ref:
        raise ValueError("The dashboard requires the reference quota 0.7.")
    keys = {(r["sector"],r["year"]) for r in ref}
    if len(ref) != len(keys):
        raise ValueError("Duplicate reference sector-year rows in annual results")
    years = sorted({r["year"] for r in a})
    sectors = {r["sector"] for r in a}
    quotas = {r["theta"] for r in a}
    if len(a) != len(years) * len(sectors) * len(quotas) or len({(r["sector"],r["year"],r["theta"]) for r in a}) != len(a):
        raise ValueError("Annual results do not form a complete unique sector/year/quota grid")
    for k in ("minimum", "bottom", "fixedannual", "coverage", "quantity"):
        if {(r["sector"],r["year"]) for r in t[k]["rows"]} != keys:
            raise ValueError(f"{k} and the reference annual results cover different sector-years")
    baseline = [r for r in t["extended"]["rows"] if r["cutoff"]==0]
    if {(r["sector"],r["year"]) for r in baseline} != keys:
        raise ValueError("Extended baseline does not cover reference sector-years.")
    reference_min = {(r["sector"],r["year"]):r["min_slack"] for r in ref}
    for r in baseline + t["minimum"]["rows"]:
        if not math.isclose(r["min_slack"], reference_min[(r["sector"],r["year"])], abs_tol=1e-8):
            raise ValueError("Baseline minimum Slack disagrees across result files; check output versions.")
    shp = t["shapley"]["rows"]
    for r in shp:
        if not math.isclose(sum(r[k] for k in ("exit","reweighting","entry")), r["total"], abs_tol=1e-9):
            raise ValueError("Signed Shapley contributions do not sum to the reported change.")
    for m in ("min_slack","q05_slack","p_piv","p_edge"):
        rs = [r for r in shp if r["metric"]==m and r["cutoff"]==0]
        if len(rs) != len(sectors)*(len(years)-1):
            raise ValueError(f"Unexpected number of baseline Shapley transitions: {m}")
        den = sum(abs(r[k]) for r in rs for k in ("exit","reweighting","entry"))
        if den <= 0:
            raise ValueError(f"Absolute share undefined for {m}")
        observed = 100*sum(abs(r["reweighting"]) for r in rs)/den
        for k, sc in (("fixedshares","nominal_all"),("tailshares","baseline"),("null_observed","observed")):
            rr = next((r for r in t[k]["rows"] if r["metric"]==m and r["scenario"]==sc),None)
            if rr is None or not math.isclose(rr["reweighting"], observed, abs_tol=1e-6):
                raise ValueError(f"Observed Shapley share differs in {k}: {m}")
        rr = next((r for r in t["nullsummary"]["rows"] if r["metric"]==m), None)
        if rr is None or not math.isclose(rr["observed_pct"], observed, abs_tol=1e-6):
            raise ValueError(f"Observed Shapley share differs in null summary: {m}")
    for r in t["nullsummary"]["rows"]:
        vals = [d.get(r["metric"]) for d in t["nulldist"]["rows"]]
        vals = [v for v in vals if isinstance(v,(int,float))]
        if len(vals) != r["valid_reps"] or not math.isclose(sum(vals)/len(vals), r["null_mean"], abs_tol=1e-7):
            raise ValueError(f"Null distribution and summary disagree: {r['metric']}")

def git_ref(root: Path) -> str:
    try:
        return subprocess.check_output(["git","-C",str(root),"rev-parse","HEAD"],text=True,stderr=subprocess.DEVNULL).strip()
    except (OSError,subprocess.CalledProcessError):
        return ""

def build(root: Path, results_dir: Path, robustness_dir: Path, output: Path, release: str, ref: str):
    tables = {}
    file_groups = [(results_dir, RESULTS), (robustness_dir, ROBUSTNESS)]
    missing = [str(d/p) for d, group in file_groups for p in group.values() if not (d/p).is_file()]
    if missing:
        raise FileNotFoundError("Required result files are missing (run the full baseline and robustness analyses, or point to deposited reference outputs):\n  "+"\n  ".join(missing))
    for directory, group in file_groups:
        for key, path in group.items():
            tables[key] = read_csv(directory/path,root)
    validate(tables)
    null_design_path=robustness_dir/"03_shapley_sensitivity/null_design.json"
    null_design=json.loads(null_design_path.read_text()) if null_design_path.is_file() else {}
    payload = {
        "meta":{"release":release,"ref":ref,"null_design":null_design},
        "tables":tables,
        "map":json.loads(zlib.decompress(base64.b85decode(MAP_COMPRESSED)).decode("utf-8")),
        "small_locations":{"GIB":[(180-5.35)*1000/360,(85-36.14)*1000/360],
                           "SGP":[(180+103.82)*1000/360,(85-1.35)*1000/360]},
    }
    # Escaping '<' protects the HTML script element from CSV text containing
    # literal closing tags. JSON is parsed as text, never evaluated as code.
    serialized = json.dumps(payload,ensure_ascii=False,separators=(",",":"),allow_nan=False).replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026")
    html = HTML_TEMPLATE.replace("__DATA__", serialized, 1)
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(html,encoding="utf-8")
    print(f"Validated {len(tables)} CSV tables ({sum(len(t['rows']) for t in tables.values()):,} rows).")
    print(f"Created {output.resolve()} ({output.stat().st_size/1024:,.0f} KiB).")

def main():
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root",type=Path,default=Path.cwd(),help="replication repository root (default: current directory)")
    parser.add_argument("--fresh",action="store_true",help="read newly generated outputs/paper_results and outputs/robustness, rather than reference_outputs")
    parser.add_argument("--results-dir",type=Path,help="override baseline result CSV directory")
    parser.add_argument("--robustness-dir",type=Path,help="override robustness result directory")
    parser.add_argument("--output",type=Path,default=Path("slack_trade_atlas.html"),help="destination HTML file")
    parser.add_argument("--release",default="HS17 V202601",help="data release caption (change only to match data used)")
    parser.add_argument("--source-ref",help="commit SHA or provenance label; otherwise use HEAD for deposited reference results, leave empty for local regenerated outputs")
    args=parser.parse_args()
    root=args.root.expanduser().resolve()
    results=args.results_dir or root/("outputs/paper_results" if args.fresh else "reference_outputs/results")
    robustness=args.robustness_dir or root/("outputs/robustness" if args.fresh else "reference_outputs/robustness")
    custom=args.fresh or args.results_dir is not None or args.robustness_dir is not None
    ref=args.source_ref if args.source_ref is not None else ("" if custom else git_ref(root))
    try:
        build(root,results.expanduser().resolve(),robustness.expanduser().resolve(),args.output.expanduser(),args.release,ref)
    except (ValueError,FileNotFoundError,KeyError) as e:
        parser.exit(1,f"Cannot build dashboard: {e}\n")

# The full standalone template and compressed public-domain map follow.

MAP_COMPRESSED = (
    'c-oA;Tel{+ai;lKxO833l{f=^N6|X9cgY@6vb(F-'
    'Tx?0zQjMu%HxG7Ov*y1~#`6X;Ba8B^xgn!+<3l2WKp+r@H~#zo{gV&hee;w5{F9&mmtXzl%};*#c#^s1ll=Jlm-'
    'qJk!~gZ+{MY~f_n-Xd|GrlJyuQh^ecu1iH$VB~`PaAUIF8Sc^V#wFc)9+OKTj`f&CfIRJn8;<JL&Ryg-'
    '$##Cp~zcXfx?NecoSUukYU4Yv=iodcI<<#xE+r?mnCZZ9h2Q^J47_^g8MM`GD@wjrR82;{DW@(Eq!)$LF2*_Lqa<r?Zp$qwa6L+P'
    '(Y9|MO-~;&0!5u_tksdQal-K7RQA{U1O3&HMlP!|%WT@Q2U7`5&MC_VwdmUq60$-E-'
    'T{sW_*l<<Hli+jfrY9737r>==E%u&i?s{iya$)#k(Kb<+L(rhZIlwHem_?5;td-'
    '`6V77th;+p8L0L(0<uxwsSqM=ZkkO>!&Aso|3ic=Lk<aJ3XJYx9{}RZOmQ$H~Z9+u8iO4Y5g48zW1c<TavBqNssf}r?+1x%{rgY('
    '@8hl8!t4ic`u(ICtY|~=DEgc9M<Nd&%^qegEq%Go;KmmlRkfYa!2KR%O`YU9vb~*dsnk>ZzqEc=DG9S<}La2v(GyHd53QFV{12{w'
    'T}IMZ$1Be(be0Wb65*wh6ie943Sp*O#8<3!`n1?M&HulCF^JU^W!D(SY+g{zWC*4<WYh&_~-ZEegFR3kDq<@`sdegFW#-'
    ')m@xJAdE2~ON3%!F-'
    'A%VmGuNB8d8{XwOz5=fk$7(7GrFF1IlnE9bBpjiowV)o+6rw%XWE<`4?TF^q31;#e;Zw)>q$5IKe^$gHHO6V!^YoFiE)l?KzHl^9'
    'Ld?gaWM4RXP?lF^ZeC-KKmKTY5VqK@4aZv!(tvf^n`9dnzs_y=F2aBz1Jq?AY{IL{rLLFYfW-Gr{m2zs%uHoxuMS~Fv<F2biHUB*'
    '0Qfl&320k=$B+{`R3$~b&|$MCOje6n`I+SHJ!6^ZmCmT8@s)k^iWKqBVvuLZ*1Q@NfRiO&P38#vE>}bk*Qd}_USJvn}8bpERS<I!'
    '?sz<w(W<_V#>Cg249iSsWkFzo9yHnydpI<I1i_EuGyQDN9#$ROY;WVl1}+njO>v0jq!<-'
    'Y^X>k<G*t&p0krqVf2O_YA>E|5XLr~VhwDN#wX{`&ZmV2g>SRztBEf@w}X+1ndBAcoSn_8J?%_&dQ%Uc+FDdQlu|R^(imD*+YHGo'
    '3M-qfvvVF!&VfAJ_N?KYZP{J+o|iNjZ-unur?TAVGA#d~$rr;9=hO4WCbtrDtC|Q-%S3jy-Ih3^Don8K@Tn$i@^R>C<LR)@&bKW'
    '--Zou6h5j<KoTQx#CwZKtG0aJhmz)m0BA+DV9oB#~u6AtXY{xod$hk){Yv?&od-1u+UUD&Bul**M^-!2T`Ypz1PVx#nU2-'
    'uA02Ab5Lf%#kGQTO)8?-m2L)xsL<T-'
    '|FZO;a0XXopumfM8+?##{vt)`R4_I8?NdwPC+YkGRNZB+|!4!tou#>#eTF(pRYv83rcNjS>LF7o`$Ve+lo9?GNY+YZR;Ycc4-'
    '<fuI@HoxZwA*!lr0Cw)SH_h17j@@p%<s7=5u5UQ@I9%Uw8fF-'
    '=F&xI*x;3y<^G!3}$?XuC`S{~a<AbX0tWIauUeS4*vH2UMu9l@U$YM;}P2bVFo#U^xO-'
    '5<~kR_E_KV`{a)=fqY)|ew=FotHQ=zt#>FG`?3=se8NdFW+Ju8g#ww!5<lA|n^%A=zi-'
    '*_O{_`W7EF>@%0iGgBS2k>?mtAx@c^{ON@4hY2S1TvI)VNl$BQY;^v>$f5Bj$ZQ{!X>fjV<rOvt&BHX2c}|o)Js15AXPN2a$D6+U'
    'JxQi-+D7m2<T9zzO;lt%39P|6GL&{sy>i&>oX2B6N&AX!JD{NJbyLNS>?U64Niypu<;uCGeTB-YFD4srJ;|=8>m;XS_1PdF>f!7x'
    '+Zk??e3Hi1qw;iVHP4@Ao3mj@Qem4;oApwvR_N@^bRL_@^JmorDf)jgf&AuF0>??(?3~k?PST_iOK4=VB|L}D=3RUR2jDWHTZ(<L'
    'sh}rm%E;p5v+b5O7_ZHw-B<Xwy2+-e=Xeu8n@p-'
    'Lz~bW%JHFDvfDaRM=`e{_j>=Kqy!ok}9Eo|eF)t<{+2dtfs$_JK!%jhaeCkby?NFQAWB0=Gna(vj+vLidjJ0fbt-YO<r6k&zG_v_'
    'kv~PU!qK(b_VT#4Mz?FW^k=c!aF`RwcSNaUt(VSUyYf~A$iEL}%X@Ag9;d$SErb0jZ7Jb*EAJL6A=yB&9+3ZaF?O|fbIB@X1FteT'
    '6tjy-v<3Eb`Iroff46wJ4fx8Jx#JL$X{^Z-'
    '`xM(}{jqYsE$+wHvJlL+(cU9k(>7vs$CngaRb5)@mw4Pg^95WMrGa=A8$4vvOF652gvdMIn!Z}bj-'
    'O+y&qM@_aX(8b@ouLQ)<lRr|F8U_pNzhvBLI0X7I~(}+!z2K=Ht520&G`X+Ty#e<<(TWt?SZK8+6l<G-e^DQ-'
    'z1y0nH)*lAv&Hi>pnRR6YFkg>ta0Bk0tGe#ktgc7ulh3@Z1jI<ZUMB#(>s&UZE?e%;dL?(|<uHPO5`_w~s2LO>eMuUo1<p&kCee@'
    '|@L+=;Kn=Gq-N14{kbA;ko@fJ-ff@K&!jjjC%EHI^YOb0lyZ!dz<+~=lnMP*iPSqUcf;t6`>g^b}4>3*m<(a-'
    'NV`2u#H|g?}mxc!gO)PDeBF1(Zbm{O#l|=aGDBGbS~LpU&?ic6||z6FLI!5Ns-xavo~}5DSnW0v`rc(BNycK5f45T?id_xm7jGrm'
    '@ju{XU7#2&~Qb>Oh~Mq3}g1Yk}z+fKw@uVs}z|Sc)HYsG12bq?AWg9Z|p8X$H~Y=7t6>2d9LenW*VEcy_pYZJ@sI{C9cHiqozeAX'
    '{mMvvV#E*+g)U?vFvn|W^HsE>>J4xu3?GocJ+I{qhZEDT5v1L>(Xwsv^wl0e1DZ`<kF9Gr8m3nWNCGn+gKVdfI0EhBty<VSINl9-'
    'fNpQR#6Xj^{{>?!)f-'
    'm%3fv+rf<r0<Z7x}l;GE@wiCH!COFrR`+kZg4FNM`(uCP$(S%b>+0M+WX*xz8yaKYm+!OWgZCaeO%Qr2nVOOJ~Wj^mt)3`BnFO-'
    'evuuGd6GqrMe57rwJ*o0zQ2qfLakYAJDSld9Fo@8AVE$H3DySJw1bW><LdeEszG}Ij1Y-?QF(Xy$qw#%MYo-UJNM%p_TibI`}Y^Q'
    '$E?Cf7Q_|gsp5~@^_LSuYx^g^84^Wq{p@m$BWx+yN+OI^1z)HouK!my+aNyC#MwBxc=iT6eu9Wf}6wYY*c(Fpg^P>RI6iLO#4I87'
    's#qG#hwv}yZWiXC%nF-'
    'f);7RpUE&bTIYn%+2kTr2x5YQ|0U8n3tJ2lV0hrD0;R4ZldVH*H=bR97cNR%7c8lz0vYj^MWZgin6s;&5#`-)(4}i-'
    'Z}Zylor$S@$iXS6~-w-P@i$6nZEk2Ycx7t6sN>v%~b|{-E>YOcQ@o&=jUEuO#-e?=0-'
    'o#Zz_}CQ03zjcMMLfdYoihqbUt*TdDmV%KWZ5^WF|O1**fOB)aOc~gC-F3`m!#+ybDnQN-_Rg)kM9?Uj9t+^t7*cVk^G3=r%-'
    '7{I+19fxQL`aM8TEmk3&fCy;yRBhC&8}J^>$lorbTG)JqgF#V10`3ZrBl}$Ox?+(Bx5JFwnO(fo1Nh&G;^j`9JbFJl6`gY(L_y6H'
    'nIwtH8Lrnw*Kg!(;5sGtJ}v9j^b%#XN7oLShsE;U-'
    'nZ}1AITStt@O6TFt)KLSvA92kU#?uPAPnm~L^=^>@jPB~7>LF73vxV;eKFOY=hpHrXF4r>JqMkqv#W8XL)=Qrvvgj*B$2it(h{cG'
    'p9&wH5m9JVn8?tz=5g;^{E1mg;$_I>w&TZ-(vqQhlEedxcbe?F&1zZ716~=!a-'
    'QK{pqIb#Y)1LBZKJ4s9Z|g(B6WX+JHFR#c=0$#@dFz_5O$L+EYqune0c!YqD)>_x|He=*a3mU3b?!@9|#r)EAhZAonhUJZM*nd*~'
    '~1C7&sQ+E3FtP{6{x1ED9jnHo4GLvFRF*B)s$DCM>5ti6Hxzamn%J*C};2w`Hmusl`crYTbH#i3EX|jI%%l)=<;t%d09QG+=#>d!'
    '*4nEw%nCuiiC-eLow6K8*vKx6W2eL;EaJK3GrF$q>8N0Yxzw70Gn@xQ8+rl}8Z67DY?eKOqHY~o}>CO5+ba4=wbSj&nxEPr+A7?v'
    'zhFg+Xb5nlZPmNh*;74b}4v}DV4s&+~U>Y}Pm+TN>oadnXrSBvTl+5IFIu+eCOx6^!h#fv=i+M?SISLkW)TAONGx=;6qD`W~G<bS'
    'p+P2G5L2bccSXfDIWAPB|E!#I6D_!4VO76=&UR&y0Gdzk^(gVY@IrnUb9DEVNQEpagRBbD@2^oc6moTNF04KTiV7+NVA!7&U;*eP'
    '+d_S2*(q56(eMtcxsAs6f-'
    'HqzGyCof+RXSpls%yjPQh?KvFAr6Y&MHISpJ|_Lg1unRgA0rK+cG}hB8Iec5znCUag)!%*uTjWVI=Z((xA(iVGgEh!usqtxs^J>^'
    'VOv}#w!kFyQ_Lz`=YG2riNx2w-c8;&I3(l-'
    'P5yV2v4Xv91S?=+=+sRtl|p7bXpTPU~iC^)#09#$rv_+Rw)pP`>d0;>CiCrHdK&=0#<N#m}gqrNJ767|8Y5HQf&-'
    '}v3TQceuquCf=hKBd`K#r;?2{=MPNv-Yj#S#d?W?U4>K!r-PU{U)l8D><K<rCbG@;gX_4_#6%NsybiKCgT-'
    'E)%bF*uHK5+qKr`m<E`#FP1)v?C4OykL29FyoQX?vQK+>VdLZ67WW$qnrqnQ^7vcuHdMLnmB^6^9KX^R)O0hl@xD*!45}(5}sM;N'
    'dZEJ0CiAa~pg|@w+;v<IIRr1M_gko_;H5n7SNdMAZc~O_4eSioI>$k~8yjjls_Ef?18p#405x5k@afF@9~-5Ds{(iRS-'
    'b)?lG<H0z;pSv`Ly-NV=})l2tCd|cz4!PX@|_ry=)r_Xji=}anecrzUAdfj!1Vx4tHmN&@(SKX9RZ46t7ux~RHh)Ey4&6Z2P920N'
    'TM_b>>e21xsn*jQ)JCN3!;i}Q8Z@R1L)Ss;#KE{SM2(28IPtPiv<hhs8?+ee8+se1To#>@-'
    'M03+ax97fSOaDe1IBsjya+76TC~!h>d1JwsEBIYYSaf1%yc}6;QPF1G8yRVJljjpAmrHaB#9PAjz@eeVT8GRrhugVio<+}=TA}EY'
    '!|e^#Yylk-'
    '1*>@5oZV>V2SMi0&DCwUhfWo@LcqYSOD~(Q1gin|&5W|z=z%TS+%z$G+TOTLnDg%NezOmqLstq<8&a7Hiw}DaE{Ye^Vs)zS9&B&$'
    '2iUa~UY7x-ypg3Gxtg*Yf~%3mzrweO%+G8mtk`=yohlIA>3n*!?6R+{Y>R2vqe=rTrE+W%9#i=Utn#&c+boZ@^-'
    '$aky^?M;da8bH`{x}UU}|>pqft+ryP>E1lNBAnJRq5H-Dd(D<QUFFr&&QTC%^t6jpe|--uCWoAp&6ycbg2wauhrMO_Mu(AFSoq-Q'
    'tD{LMr5E%0+G0%iWoEoZX17U9}DECClhO=y14UKDk%U4EdQh1zHZMd9{~8z56ZO`;P%Gzx(QrqN~S`qUgT*{`LF!-'
    '&qXZ7k_#G?T0_yAurjM%OWqz-;8;QM(=10k4ExnJP$_oXl#EN;iGXr8ttPoKic?%<v%(EqN5-'
    '<5Taw@;cy6!i0GhrI4+_?BRV>Q10*^|9uAY}NQn-Xr{m>z$V5j?bl^nCPIUM@9YL3aC_0WF4yC7~>2g3t$J8edtLVtO99+@y^>Bz'
    'qM_F*7MaSAF4!7utyB&1VaTgtW(a{$jfWa{s9fl7_;_YCJj>o4%GCC@w12Z}{qr)>gLW6@eI!+%B)#zxA4%q7BRQrQ(Ip{M(FW#H'
    '^_Q}{ZhZVZ`+-'
    '{mv`Cu)w>{rd#D?uNuqn<D5v0dbNK)ioECxt5q!CBbBj7FR;2?_QTaY{)CEWxBnCm|*@d%pPX{hYOs61dnS`L=u|c`pb)O*&k!Hk'
    '0S)nB`JfIMOp(^I~rEK3NiU+S-F|qT-FKz4f_|AETGIImb}YE+_o2s{v*^qr2-'
    ';)@Hbdm9kF1;p3?uR+6~NTAPFR#Scr2DLhX+pSvI37AAUTDgG`y$*a>gw%z~vuELm!I!WBV<o~l!xa9`Obea6l@#tLTew93I3AMS'
    '(MT2atvXZm!bk+}P9@3?F-Xu>NwB!kE+J^UO^tP*a59pMQ-Rxlnx)P`=_oW4Qb~oxRXgS{7^_=&*dr<+P)g9^T|B_2>xlEgkq4V6'
    '7Ny%R3Q2v3=cv`s~<}JHPzVm!SC+P0RNo%8kF*83U*X<V1w}o>*N6T&dPNI1$ZV<IT(?v_Q<Q$io*q=9#@ap?{-Q&-'
    'kUss#j{96XMqD1?H+sVQ6>Yh#imLl_6^|(FFPeC^ttYh=LEN8!8aV@wuU39*knp#t}*SaX+rAtlYERY*HE5?~Uo{>?COv{>c6w1u'
    'LZk%xnV3C<UEuV+RoxJbw;?lY4;&al`FbeIbTW5Su4rG_sQ8Ko1qbJHL)kS;cm<L~KFUaS|96o4yA^Ap<2FxbWH;n;ad&(>r$@f~'
    ')8HaO)Fl*?BM%AGQbY`E*JW|=q0}D%nu2@he`+b|234_JRl935A4t8jJ&iu=ML+qi251;St%z5FxO>zd)kggg<;jy}F9Bxl6E=z5'
    ';C6l{H(<ZL{a3=D9LhIbAv`L&<vNh^l8{2ft4N+E8J1h0PxCb)1K1OhGW3BOava*-'
    'icV7A%;qv^}%&hPy=dyp7|2Bkf=;ky{R%2dG#4i$~VdQ$jshCJ;>FAhbw0K*4W!H7ocDDqK-'
    '7a4gjBnEU1sgtgG$R|GL3T)fmiCL)_PCx}z{Lx3BAE4F?(v>uM~;rE-YVqTm{}z#T#Ba}RBxMa@@inF*51AC@pAWjzN30#KzWgRY'
    'XbhI7yn%|GDFg_w>^KyJ{}~=!1}}NMbex}IS>O9PAWMo^6-'
    '3vWn_i4v=;BdvSxO_@7^{|i=8QLcs@chQZ34htU<#Bg80{V+l%hPgZ!7Phx6Jt6ft=!Sp>P*Q9|@YM`6M~gGyy<*a;S_YImwT`?v'
    '4j5*N%sFfA|+4nOl`z2IwR-i8VPVSAA+P3i>)mxV~!Uzh#%q;`Mr-u?&i_0ItO9hM)0^<xNs2<*SZ{X-'
    'H!ObrML10jvzPA&*32Qd*Lq$h-'
    '=g}<HE5Xh#sa$XT8eBh?))^Fp*=?#pSu(S^44w!r!JENc}Ce~z4wn1thnt!p~mW({b%|SRXo|41YxV~UeCZ`Isg<Zp5FhO<W`RT#'
    '6?PU_SWn95+g=`l~z<WdP&6uL*3vn;J4~GSrTbR>r@9P(4;<I*1e}!dC_&9seU)4JG7jz$3xbu#t-9F!tpVOP>XKE7-'
    '@|Tv@!kM0oL5x&pTz^6TAfu4@k6Fl`F^eR*MW)S|s`;WoUz=lMRuF3FBFHqNhFEW8@+3FRgTm_z$rK0}ZqSkwL|C(%v*MAHiIJ&5'
    '^nQrJ82wPZGfwGIw2!OW*_m(8s=c?{v*QKZ)-X|w`wyxvg+I3!+|?G%|AKdzwd9N7_nNhb#|xn--6WwXq7kN6tC)1?ijgy|+d>hN'
    '{dQUK!1>Hpf&4gTQkhCi@dW*aSR9*(msS*0a=Z}3Lj-~TYBQw2n!qs4QZX$=2BFjvy=4;5-'
    'nO3+e1JJ==vkGdQdot_Ym`OvUA;l=MQbGe02|4s4&@=V<7!73hJRa@;SYx?X%5vBRgjC*tbW<%3OnBPcD7OLl|DnT6PFa$1C<3kI'
    '0_3ZjSCYl=E4JK<1FD^MuAa?fQ<!L6u-c+&M(GLf5!`Y7cmUe6NAp(eJI)?z2Kn4UZ{8r)QKa>4`#BV?Xmt%*=y!Yn=rJ-'
    'su&=<PiSfFcBW?*q^$rJv$)$9CrN^^N<}${Rm{FCMl!3V9W&hV%$%k8r2V#N_xt-V-fg>IS@X90{r&4-U;pLL-'
    '+ll3aa;O27h*GAZbRQN1ykYfquw!QgJcm|(1tuQSUm=YIEB8ClKlBed${|89v*gnE{Gxk5`AX01A+wX`G8)~%dHp#cbn1YNr{&!5'
    'pFj)wq!*b9Bi^=jdZwXd7NiwcZ-spqx)SII(eUcq3P0R$1h@ZgI1eU4_eYnVL`VzBxvRbpK;gC9E(Pmr2wtBOZ#^kX8_i;ZYkV>?'
    'mqrL54U`s;#(<<Si3qIMfNSH?xP!QGBMbt2%25#q|w39n0wEjdT{oS?3J~vOT*6So6?xE;PjT=(s%Yxc!1`=*Wu64-'
    ';#PIi&C$ee>S7y0FyMy=4)hh_U|%HQ5H87*u5;b)+OlS8h<CsFX59gy17-'
    'ZBaw|h7*DyL54VPo{ro_sB;83djlFKmc;#J(TVs3K*46X9rTOy-UHrDtOYxhA>9on?7|-'
    '82Z!_oR(00+|W#l;mLW~!KA?R^QMJD^D@p<Hj>PvAiaLy^dv-;XhZ%Zs8IWZk=*~zBpNL%Z!pBbARicmRU%pK8;Xfz<;XTm$#a-'
    '{5nV6te!ErTE)6IvZJ??m&)iaeP{F0KFsbo3SSeL8vIfDve4pgDAlYgHnbb`)t?gZxE$7+59=P#TA)2{m?WH}c$|T;YK!80NQ9q|'
    'qR)X`&V5LpEpONt&9lYz&e!e7uRGu8A7TBciRMosa>n|3cgp4+c6%Ms^&*K(`!xcvRl~^zx|m=u!FW@8AE+hlga<mEO$aTeLp+Uf'
    '7dyuRiv0+}mN#M_CYMM3fy5nG$79ltEE8MVS?3S(I@P*%xJEl$FCR$_H(_TaI0}s(;B`LbC@U35kHWPTWl*bjR8kXfafRuJkFZaO'
    'Zj9x7H^6I1k1-'
    'Xg?W$l`D&HOwcByhg&Z;8>g)E;BZTAqJ72UYjexH2m$dqyy!*y&L+ujMebxBdY_~F7;No|f7fEy>D#qiFIn8D)19rWIX`?GCxQ};'
    'XBKkSHuB+XVb}NR@_Ipcx7G*Vi~RhLzy8JM=N2`Ee|-I)KfHeS>-Ycm*)M+h@bUfS8Jvqi4>M?PuAa;`aTqUC@Fdu@){y{Eu&-'
    'W6aS(@7trBPjN~6(@?#|~)NdvZmMhj@8oo%LrL`-OlF9U=G+aBKUlP&~$+0I(T7U!-$3H-'
    'PHb<#wOb@fl2n#E<FG<}k*vWP@9kDS^M=mDLe58gGd_J{wrFt)MZb$~%aRQSTL;^RDs<0MYlrc%$-'
    'Nl!xPYz3#_TL3+n1RH1UtW&@x*h(kK2Kru~e{7jyE#AFdnJ5DgO;*;V+i|zDP%g|Sun1wo>;JOboAg`wu`~JI3zaQnkX+oTg{WbZ'
    ')p(gr1SvB(7gjzTY2#e5oE%}L($Auw^b*Eq13g$tfNV%u-CRJ}QPT?)Stz<VB+EK!<--'
    '7!lL+_Y+TvV5hV>%Sn^=v#s&*Ho{{(%%E8QI7T)Dh`;bStBRrtttO_pFu29pIRlGDG4pTS;Fo4otX$33?D+ifBiFSZ-vDxp!yzBS'
    'GtE7gaX@l_Og$&41g08E|&R*TwX?O50nzkVi0e`R6TFcJ5Aqj31u-'
    '(C0^B_4La`uN9hKED6%hTIwCKZAYpx23|9Lod$7vz56QO+m-'
    'tt(oLzXR_F*L&RWYnfmlWdmwAL)K0;(VEwl?iD^4`&j6anZpkOzTmqS~2FU?Lz#L*|c4SxFr)eWo2}rdEy3wYy)@GoZoXHu8h&hr'
    '!KcEF8W9^kpmHoFFNSX5+yWneV`X`tYHhqIO1^VE(7HBm1mhA8{1-'
    'd&N%~TXQn{DEC!w+=Q)5m7>#+(CXV{?@+THlhO6+mwK#Y2kBDpAG{xTyQ$k^66=>0Ash0}_K%X=}LYCPokd4tSmsxkgv-XT5~}&z'
    'B9N3t{3pvaf39E49l-ci-g`OBm4_7Y!HO{hXa<Mv7W7xlQAada>t5o9$(ix|a#-'
    'oCTJ^`8pN(Nap3tTAD_Cg)6cgXrLK8!py~|?(F9h3k5p6ES_YJJDVj0KMtXpy3;2c=-'
    '|R)GSg;PqY)R#(|Jsn#pgH=u@)<EG#}5||G`WbzEN@7IFIKc7P13vKWBR$LdVi?IWzn@;nPHsPK>6c95SA3t|Wd5I-'
    'LYJ0P(?hsh`33R_Me$SR|h2@bGmp8g|8jWb1WY^tF!XqPFFHzt}(3VZ3JF2iN(*JzWRaY<mx%AJ!BhZkLLQXK6o&Iq-'
    '^y{_SP?It`~%BEds3`rrrWAizcP6>G)Spz#uZYaMa)qFqj`m6>o|9})gGqcx=mv{<h0(UJN!n?R`eO5*yR74exFZG9?zq%%0uB8l'
    'yvtvai#A0LnH^yDud?9j2-weG#qpx0hw?fRmfUYwt-'
    '4Qr|AW$&5uWhBjd8&6opie5DB*yhUceKnCDoi?JYqqa>hX)Z36_)DPuBoQZ9NvFe?*!q;1ZZ46MBfB}xX*)4>5eP~9#`C$qMaKpv'
    'FdgUnU5t~IMX3VzEpu~6(SBy1lzQ(^<v45qm+A_z(Ru6EC!KseiRbkiLvkHzBB$o2b%JX<C~+DarO`qtTf2W8ynFsDeTr$af8((k'
    '<>rTzIrIS%<r0u!m`tLaiGSN4gN8lH>CB{k&(i!z=r5rk>r@ID(y45Gyw02JRtBnY=MJCI>9}+I#T=%h^;^A6s`TBz9Rr9<(le)$'
    'q)GNPdeKoq#Ekud++0&Ju`W<N(anF`IR@rMk6VMe-*vuN2z-'
    'sTIiw1)H*`rLkYf@^CS*aAqdL4Qa&&H$M`s0o0h5t+t4O%*Y|uvU!4>)$yNwV8rD~D9Vgnt>d-'
    'd5F+uE0t<M8*6m$7t#!3im(Ko003L`byHq00$c=J3l5>~S1^D36yg5AWWN3B$6X2X}Nb@lJZ{PW_~d(~B1jKkSS?T*n?t_(r!JBy'
    '>A1Xg<{2L39)m{V!t{-=OA}+j@>U+;p(wq*Hb}?u9WV<S;-'
    'H>q<i4NlT)d!Z4)ok;pZO2(Yl^^S4A~W|E`^Q5WPsK%adQT{p1Z5#w_9!=z&a7-Y+2>>q=utW56xP$m=y<rvEk>yw_@CArZO-kEQ'
    'd0A}8%4qxoybGV+Fcz&(Ly)N-'
    '8@WpQ~JHZiQ48QpHPwzi||Ka0x6;Rx?f!*YN6%ejYnH#XEo^<g*M@xQb1VECqhV@T?J4Jv&q!E<4Ja@N3cMq5>q$pa_f!a6H7;2#'
    'Xz3<)@qJfK|Aq6bPS`@G+3Mp%w1_7xk<A;ull8p|}Pe0pmQWr#1Ar)20>V@o4WvdruTjMh=MUXy=1Sj$zgmcE_xgfkPu{{&{J)sX'
    'G!q0xHV1+tuhR2)RbHNHJ1(q-'
    'bF4#slqR%sJnnM*8WoeU*21)=C<d*wK&c6Rv&kKE4&+@Rm+U9UW)}}kKl=Y(w59SK#Sd^vYbRnTO-;0FR#M)TO91-'
    'w|xdle6a5pbPt4f6&#^h16mbq9Rq{%#gFwMbx$M8tmbKZtLYpewhZEN44D;Qb}`tWGfB51OuK9?uT8%+c@Hc0D#M-'
    'LYwHZu0eGKB1fcXB9MTfaU0xuxL)_oR0@q!;ta*(uPk(v#<%+jB+VCgz#7!)#vgC)#tH^Ktj7+;Z%xr4?^K_BtMc2lTEAHW!vT=Q'
    'kpTjSsU&`j&b)NS1hb5lP(O?R3%b4F0uJ6h#fK{c;GRhKva%)MfQ=Cn}ly(3UW#Z|TrNKO;3z&{bS^?7wrb;~{<{JCI2CO;_hPqq'
    'FnR`Mrk#0#Htcn;|=rpf}hHS=bx0?KsRAHitDl`=UZC5oAFxAiVUh3T#(_Uf^1E#<SS(Hs<a!$HqgS1+O#-'
    'Hw6W@C?^X4yMH@KY5VyA+~;sKkU~Gg?&#17Ob^Y;*mNR#+q2#oXB9}0U^EKP;mKPzKHyP*`EtRdwjlGr{PTye-'
    '(RUB;(1dx|E9c;@;J)rhx{%s<Hz2*=5*Nddx;%~KQA7r?q`B6HuQyYfip=62?ZaM!1s!f1wr2{0N42z1!hoz|JGiC|BL5`<HHp~`'
    '3g{)g(#%w*&;~hSsgJW0h2wU4a{gd{~GTc{$opb&i=v1gJjtu=dz>DMV@`~^3CIs_rsp}WUt(NDD17ro{M`i?$PJoz4vt7>rn<o*'
    '$`z$lqFHdMA;K%Qj}Fs8MbBHr!sHL!cS#nl%2Osjj}e%;HPZfGCRuhPi6cq`{S7q&x&}4#Ixl-bK+U_Jfq^-'
    'HP|G{W#_mUQCZc+=UEKh_k0QglhpPyiGn7+Wp9Q^OBqvU2XjJ<ow6#*P{za&z6*XEYOi^lj%bpYH)T)Q+-'
    'eMLu&#^`5DpZXzmS)T`sU&weZ=Qe5%L;mQ`V<`+dXrn!Vh`3sr#(%=uLV)kxvcU(y;;P!AXrKxaWr~Yh}2&uBSP~U+8?2v-'
    '63eBP{2)y5%T_G|*<C8?srMIA<H;1+<Scj{PD7+e$8I3<hg>hR#BU)R!Pz9<uo#{_c{^GnnT8?)_iB`NOxb-'
    '+%bS10(<YKfnL%%WppZ>6;5ApJX%=moJd~Pk`1V0DA;xzX97Lko$iG_Fk{cc$+e@7+1BiucH(CaKBd5jRuUl1}+ULttXB3j=<X8h'
    'EPI{c_>Uw0A&kcc5KH$pf>VeoK~M`l})!if-'
    '&2We^29)<zmu?+agh+4SZUF$xfPYAqcd|JAek;x{TtcQM4{&x$T4|cn_zWf0wl{{(PKt_UG28-'
    'er=a5eqHDc~cfL8g=U$!{KcXzuq^Zq~%xKbSF3x6YfQ4H!(EX3@=(&`m;~j3_+`E0K>~n&}8VeT>6ui50-'
    ')gZNK+?UZ>ka&hM3@fI!4nWiPQE)xhGGkGECv3_+Y_xJ}>a?z9C2?lwkmTmRXo%!){XcA3)_v>aUe?e_FppUGXGO$H@=(ap_x@V^'
    'iMFM7L3TRogU`*%~~<Xg5?!9rfE8-'
    'EwHtjL{jR6&8Y=K=JjMieJt%qP9vL|>p2_FK`7o4e@hX4(dB0DuzAf58gTSeJxpJ?%BhTKD88^vXI~$~%P~$j1Pk=cM6PB0d_?1T'
    'w$3ez--VZeAsdp^+bz(Gr}W)u&rIith_qHWvFumJr(uasjZ`L;ahSZ1T`y328)3WFkiz`DWhFfPb>&#_)HoEl)_*Z{Q$gatKXU9J'
    '`I=gT^+urR6I6pt<^lZp>|`$c3yfDmF3P3gm?(K;meE6Tni`+&QZLWrAhD&+JyFn@0XjS-=R<p6T))njBkKaf-v;L&wzy-neD>qX'
    '@-6yuFH09Q{5mzWU}buV3G8+@AH7{kGloB)2IcJV_=m!UAQNBzdxfJWS60Ne`d=a?;cNI47O8poGliZ3@c-'
    '${9$bElLMdE0YA<<r6pvV{w{yIo&*j&rlR9;dz^`Kcd$~3k_87;t)BAj+2d_WT7s2%?DjPUT^Z=bkT$n$``?P%=$5q2||HD2eI$6'
    '5J3)tbcY&dh2#`%K*p94H~=H{ycx`%XW#5Lx6AGKg*l(@1L^Xw;Ytqc^#}<5+2zTvN2ql1_wPUc`@Q^9O-yWF%l{~Z6AR?rg>zy-'
    'olgtxB)2xURox{tC_GcJPTF%>AxRZbIV1378d@8i$ZwmoQByn&(PCcAChND$t*GUqiIhW|%j6ArZXTO%Zlz5W)R`AOE=#L@`{Db)'
    'AKR*XE-hD7S#^85t+YKM>wO!<EfKd$+(OT-B~SdK@Xzv4nx2w}(iG_Gu~jyPzSklhZVk_|aM5G`-'
    '+>$>udx4r_~RY0C^=$KQsYtyNg<?I1S*ViG&vPgVZh>PB#ePp1zp*-`J$zU6yGsYc^W$@Uo@goV0P@tO>-QP8e$Ml2S<=-J-'
    '3~ATx}Aew@t`CYmga2U?sruMjt1wF%WFNl=?*w^pZ+NpdJ_V)`j4k0<EkWf(4b+(s#|9t=>Al()C<yw`qd^lw5b@JN@n;U00cZ3Q'
    'kvitx`}GcFRQ|DH>Pl{8RmqZ8vw_CmY-H_a>Heu?-gAyQl}1nTLbthE9X3yCe}=Q-U~c{u^6vvPRmvTD!SxMj-'
    '{gW)uOeO{LAmC)aa{fa4Qd?<Hd5KxGzQoA_iUm)zxg9_mnuH^^R)v~Hy8gKz~sH!pEf&4-'
    'Rh)KcIztZr3e3~L|b;Pl&ZT^LW>R|@g4u0-'
    'CR?RV%3f=Wnmx~m}<U3MEVyN$N|!Z0U8{Eu28h(};Onu3Wi7B&SL9s8=W_85F`CReXSuYJ|Pa2WRQqqy3a_vNw9XxMxG<0TD*31k'
    'a(OM~Z*xOYn2L2+k2cig=b;|_i9+<Qkqcls>>qGX5?BTAAeVfMML3sYhBCyMR03cB<Virs{Ei0QNm@mf+2h-'
    'I7Aw3Tbp7fb;^$Cj#JXl&-Cq^r;BihsFi={RbWy?ujLKLh&UU3Qs(69@rsu3s>of^H?wDa$2op-qSG{I>30R?EHP<kvrRK@q2+NP'
    '2rXr)sW_>(Y||qt<(Uy_{Bd8Yw=jUt>!oH|QJF+!v;X1S^cEBSi;ul1Wc)KF%~|pof3U@+{ycxHa-'
    '0TUGTktzGj};u@uQ<osX$_NvWTq8sy<uOGhu5KY>Z?CgG<v=NjuxmD=k&+@P+r~AS;Q6Urw+}Yf6H2G|qs1KeuM`25Dq3hv!bwPh'
    '%?aJOy#v7hg$i~}Ox0>m|*jB~eX873BMP~;O)?p*-'
    '+h7?c{Z!9z58oT7@9*w=#L23`>h#TDK79P}hu4pn(dlvr3q;4RK%dTKcgts-'
    'r#OH2y#9E;_d29&yyeQycYGVZ&oOP>6DXF*mpkF6JMY?{(TR+flHz!luS0XMV{&W1Qudo$?Z)+dAKcrDp4=*1LK`rt-'
    '2Fht!W?c1KbW5xc_*&JZ+`dHUWZ=Gy$-'
    '+m;k)nRb*`!+&}HIN_0Tf!!k~qEVonnT4o)hDiM#c?x1Xj<33O_4hpD8i6z(urDi_hn0xRmOcB51jrCKS4>_Hb#MM?bjN<|?K%2O'
    'e{f9`~NdYZ}E28cILMakU(kPKO%-06H-Ku~0idIcR)C(>{rrGyebNUP~6+r@#hx&tybuK-'
    '$i>e{iZ@+7pXwbRn@A9=c(m`*8b$4*P@DC!#&YSXIp**#sYKo<uX>kc$kT;Z<{qu-OD_OsI&5Q{y2M7EQv1v-@8B-'
    'Ik6;^yN;ba(i0b-'
    '!MLfGn~I0a+I|3U8SL==o)BIVQiJHkEa1AknYGl`u+o9j=e9!__pZK{Yfp$oeEnDVNoSEOe@v0{k^O%D`d5qbOZ)s<i2$q_RwBNf'
    'oKo@8pC6A{falYxR^-sH>(`;_39<c+5Ab=8gP(<;j!kqZD`57ei|is)H=YL%H_}?QaUhp^=3=m{egwU@0Tp-'
    ';L5kU<>O(V)~KATSZu=|7?@k;(NVnu=eaKE+uAEEwy^WId&=l>`kXlmJU9=hgRIsG=%9dWtc!KnbnA!YG4--%P8l7+o8NZ-'
    'g=Tt`P9q#0b8hw($?zN+NHXCc7p~4azIi{K&+fqAfO{|TlOnNRt~yu2Tjb?RY4#@E<x+7A}}#@9hV@uLLK=Fw2|&mP5UCLL__x5T'
    'HE(+>PYB%Uc3Rm+gAO;zupkW*@-'
    'G>l2}=_4Y~^>#@h+I0W+wR^{kI4DTG*`PV^wD2VIzzWRa;PBW46FL|C)C63V&dDW(7L%vB0YHY`z1c$>X0<=#&+O})fnCqe*cYX|'
    'm_x&q1#rlM|F^~*+bXxVxEN;(D7vx6Q;XkOnnF%PoXylAEp;A-'
    '|9MM^R%HP4Gsc2&Pb!ir%KdLoObDgt1g$;6xDC?znG^6%ulQvR@;tKXuxRlz6cm*Ku<@=vqM1~kt~ECO9g>a2SMjIsI|q4&xrC(3'
    'smMYR|#+m+&r35XzP+CmTI4T(R4dwWx74w-'
    '7hnOdR6)Aa_k&N#eiX5(j+6wSQ2sv7FRAV6gAz<xk5^*H21<tv7&988{0)p;68&T?LX585`v0Jzs-6b=;-'
    'X(ZV<l@%Ena1D+5B)jHU$+zaICsAJkC6H5K*p`RegqFQ?Yk|xgiuEO4QeG4ifOStI0a#^_$Pktbg7{0y4dZkeN|Pa~u{%z6CO~rv'
    'nRkq}>luwHgB=l&MHP|i4s;}5QWi{*Rb)|M2~|g&C0t${Ndc{nmF@W#kg0AY`Y8*zf_J;1uorQ>MF94essY%2CiB7qJ1po|DBX(T'
    'l}njWU~kZg?5!$>F)8DRqhSgOTye>31A$vev)9|0)ptPk7<zm~Q&B`pH^_qepPq%l7MV@qedHi?@x%GFdv%YqGrT+Ki4#XBl?NvH'
    'qKeobUTz?ff3$?wF+uwGr&F-'
    '(&6B_MHqaVj+NDs!Mh4$dXPL~w^#&jQ!js3IUo~ks=TmAcfgG~9WrC8nNHao!tab?ecbp{1`o<ayi-Qsvxjd2zwMfgwx3a(@R3;<'
    'ISo#?z9C8j8)*_-i7itGJRTkGRRTP$<tzyTbL8*)MB5(=(mbJ2~$JkQ@2T6s?kwHvX2Z@Mu#|0P-8I&-q(p-'
    'tqrWolWPZ<qi32?}^(HdR?cJg^y<w5P6l8S~d-~uQZzl704vSbGY$4;;X(i%?mMHv|V478d-?jkudKx-'
    '`_@YvQ^)S4iYWPx^r{<Lr*PdekQ;)1qtY)&#i!8qi)xNx&hGKw*bVD(&_b|4)rB5VOuSmmm_y|`$gJT6r^$(~4=q_{2I%%gh`U65'
    'Og5IJDOmhgc{<Rk!3a|YrNPW=TKq-LE&Al&r}gPLZY5>}d2Y$93~5*L(uoG)lGrGbJSrCi;iM9xD9P!p22)3cNbhFHKR=x5wN8Sh'
    '+8pk0YA=dfdw@bXFO0sd01yi<q|Y<ptnxsXnrqTFk3|2i_mB*Knhz6r~r>DyLrc0rhsR8~nOeI^HznM$6=IyYzWx~cYD03-'
    '*Ao850*ixj`^H#AG!Tn;oc1$*f9@S3R0lPq=Xn|(v$&i|kE2B9f`lSZm{-'
    '2gW|9D;cE4d<IZp;O>D(_xnNUEFN3_bSy<(7{S?RKc_<cvY&}C{a~#h0|f5k?Os8QMJn01eQHLfo<_A@Froa6Tn1js!ja=7EX1Np'
    'k>fC2F<xV*Q;u)D5-NQTWblXV~~zRVc+bzUGq-BS$r>hX(_3y?6PeWkT`CZ6I2y~ag~9&ls!{blBbau2#ES5U9fmtg2pKgJn@`S$'
    '!8uH{>nVOd|vl6cImkFOR=5vOH*>H2V4}EvRmpd>NCK-'
    '&{M#BF<lRiuhl$}r0M!Q?h@34OB<g#VAiE%jwA#ZgQ3cLo6<e9aODRl4nf9)5DJW{gD9W{9vn~(dNI`ngmQwuj)8sDE^Kr|E-'
    'Auv$}bNvryJTN0G>n`lmLzrAX9E2l>o02L04`lmH^NaVOwr6mjLk+fnNd~%moq?pkp3@GB?aj0H2AFG&fL9fUk+5HUaA92Ed81I5'
    '${MfY1rRIstAcg7DnXJOQvL!uZ_aJ^}J4009Mfpa>dtLkUHIp$F{HjYbquiXP}i5!EQ79bIO<cW;Noh&Vqsm4O%nDcN~Z)a+>Rc~'
    '?=>L0nwgyi2W$hOVAf$zupKzd(BR6Vu@L+bkIj(<zL;<Q8Q&CRO$5WIbh-'
    '(HL@5!!7fwhjI7t?yb%!rF*ZU8^ZvC#EX_LCAT5X+2({@=tQIn?UYYX$CcMxO)q!9@7}JYpgd09sp?h@jkT$G)xv0q(|;-'
    '0V1N<QRRXoX+&$Qcm3ZV>3CR_Dt|dxIN4--vwdxijNLB8LlzjlhmBM*-'
    '_U>&L!W!G90Bj>J5lX+4Q&m8m7m@>X(bjOgimL7`kB1?XpckRrxJ7qrNxN!&vLj{xCDca6B)Ga4!LNG|kVf|Its=<K>Kf{#lT~tK'
    ';n~U30Gs7(3KUfS#aTS4U^n1=p4$<qehswNtN#fKhZ<y)?b%eqsCU0|N?I%xLFx(^#ekrA*X#gEMYUc!xS+YX<-'
    '*H`+0UA4CrO6DOMTZ*8$k1TX~RyOB^lBh4hi}lY|OITW?l3<F@fB=?1QQ*Ep`<-'
    'R16YnT>V08lW7BQBnA(YLRmGU?kPDrkXyw>k>UQJqa0Ft0iG*tzy|Ciu;fIGAv^PwPwL?MxMb4q7w@{Fqf$RO_{F`dYcf~$+87DC'
    'ZH304A5Kr%u_xg~Ywz&lDh3ra=k&28*I3bc@!U)zk2o9d?|t`HR!6XKDP}65Yt<(;*lPXN0MKQ01H>`O3`uPkvUV}wsgfs@Y68pB'
    'YPB5gf`_xkhR&r<c1@tb-Hvz)I(3p>ye?>aahOgcy3jW%MM|AIwW%-'
    'H?eV%^I`F2|DfEwf_ZIt%X$6<F=kfp@suy^UonU|CDKZR<jpPH;`|aoFeqE|Dyu&xTJ2;x~zT}AZl~$YXNZyA#5RyVIF1p}j=$F$'
    'ZIUd^Fp)2X|XtCwkk%}%$Nj`_{*l2P(WZKBpkX`j|!Z9N!rmf-?b!0sDZ;2kZpZ@alupKpcI)D4;_n-ar_0O+=dHwEk7whP;nDy;'
    'v%Zdf+$!owa=;jrB9q!&~6{0$v9xvgyR_(X=kB?n9qN`jLGcBC`*&JJcd1-'
    'g*G``%wErGW3YEu=Zy4Miy(3wIjMpNiaw9;Jk;}MEWDAj|Y)zm2qclQ~m@#impe>sdxh&1{6>(~GC_3Ot!e)g;H?0?r>7UHqVJh|'
    'M(oLdF^fG64wCFLU1#`1)^%Ja07Y{5D%MHya7+$HH0M-'
    'C}USD#qhlvs1WD}KeV|KT_LEB@08;d8(K=G%XJ{r4+kh74U(2(N${Y@7H%n~qW7itEsMI0)GuDiPOIO-QjRS;fDW$8IM@Pbl`sBk'
    'H|anPMlXm(m1Jkvw{1sNQ)KKC6P=z2v+B40FJ9wyHt#9<K53p`Y75dUI}fPjmtuGP4zTaDkL-'
    '0Zl{Zur}P?qmU%r9Euhkf&y+R&sAsrQuS$NDR}j-'
    '23U&ThBAQdy<uCzXVT=`7#@eyH)&@KR(3_zc$R?UAuFE6g|$DOo<^`_ZfjVEKtF15AN5L<PXJQ4QW3g>W0EXG78`R2fchL+c8u|}'
    'ZN}=w2XQtChh7Nmd@-nHN@q##(lZF_t^(JY9;U-ZqgPRGrBNnLZZGZ=q=_pA2@slw-'
    'mSI3E>M$4=sW7MBE=N9OT2wis*OLbxb)V>V=i*(rQql@=zT9fH&}Wq^X45K#uBNZL-Xb2Cb3gUL{?S6At9klQ_LO;CP6QI4nbI|a'
    'HT|{{o;3T#a`Ml3J>E$8yn`}bxT$FI!`I_sPHjr31&}QNbBNN>nuuxU;O4ui!Cvh`WN56fB(^>*(J;tyKvnCfwV!DQPl3SFc3=P5'
    'kSJ#r-Cs~vYer1gCUJVz>YM<sZzKFtZ$+n>;SL$3<jv*lySCpC@f%>ldNnjT2b<iu`8Uvpmb~-B)9AZ0DIewi-HFfd7z=n3)(c+R'
    '<|Z!$qizCDg~6e091*#0-'
    'm~x>{ws8c!<2HO8Ge;ryMlJdqA_UMd9xLbm<ybl|?grM!N1*m0E>p)>Vi=i{X^*e5!(B$V|qRBgOE}tFB6or-'
    '$mrR@DJ#yv0k>Hs&zN0ag(YRFSR4ofw_*q9IKhbZr*vp~*2(5xV4i)Z#i=XAP(JV=Z;Vj91_%fFZA-?En-'
    '}0cpS!Tk$wq#Z%UPI7$3c6;6GVH~3^Rba(XCB3C%I#fT@P6cD-'
    '8QeF#j79@Q+N!Bj<24aU3^bLrV1qA>lq$olGSbXk2q|6m6Ra3m6U?u26g$L1Gq^%G(Z%e^N$ephM(F)uefG4Cv7g!FonQ}wXTdw<'
    'hBghNf3(6EGM@`7{q`eU}UvMP~T7!D&IFSojT2(KuI(rKJ`mC4g&YVFeK2mUzeD7*>QF(hl6Bin(7^NwtoTsj7S9-'
    '|ukQKNZUzok(5T9AvbCJWY5ZqWcOu&?7LFfV48-'
    'N&5ed{8aM^adE%977yd8tjN5EXdM)o~keTrLkh%c{tVca_jOs#l{*6vEU|JCswO?(A9QWx;Wogb8wObisq9de^fnp49GTc~x6B39'
    '3Xz6&?NLyk&xyV6(>y?4)_43FFLUp)&Py&n~ILC0?SQ1#E{E(Pj`tL>30qJHOpR_<?Wp+n-;GYJ|G{`M2*s{^8G`ef7-`-'
    '~ajjw;w+<o%M^4-'
    '@ktQ2TQSiiMng2)*u<+SNe=fQx5?qOLrw6!fd+G731asy?CAhIuX$P0bPk`SXUcWkH&g)_y36Re!0T~b4d64+3R=TfA-rCfBELy3'
    '(mJL&mp}+T|dQpY|z;q0}jNAFUygo+D4g5co)X=`SsiRH*q7Mc#<0jGJMOsFRq0d>4>Ro=Zbvx#s7$9OQld6>-'
    'Ad&$7}8})?8{6>X$=mRM)HvDcs2uEtSqK&7@p9`GoGSya+nM=|h?;E2&HaOu$9a{8S<m9E0pzB^@4*F1iw@t~SYI=!>q=cms+u7C'
    'KlIo<#!(Df^-ihXko)3p9rZQ4*#97H^ZFNR(+%l+l5=sVHuKC{4Xw84D!9qtj2IC=~ZLfk07q#JXtiA!~Y4WajymEQ#-_;YYDPC-'
    'mT5qVpan5LJZOddQ!DmpLN$cg^ll7uDZYJQG8)CdZ|&7G*@pAWB}LvP8U%U<;f+Xp^1J@P@KV#1Dr@BbGEgGVy?(9xPa-GIAL=_>'
    '7L8+<*+|T#*VeQw^=U0yCA+T?MP5Wb+DiR&x!yDB)CVR}Np_1%05NHfSZ4x9fTFHapX)P_Ru`%;L$y8^&t5US5=tCkv$0NGw7_S`'
    '&naXy#4t71T^QJOTWE7j&L}HJiXFjO%&#HfGe;e&nXEgkPirpjDsH*Iu?u>ER0_Gy!eM;X#qUfk$^-'
    'lLA8@yCY&Vi>}JVUKU*whOF#_a#D@9=%T>=w&<onhV5p8YYb6jy?pf#SF&Xkzc25<`{w&U-'
    'w+H#Y&k=QP5h`&UUUy23@i@#@gea8<A=uyi4zqj@Na+A+n@c{>!W74^}K!mzd!up`lg&zyEEK*p5+WfnZsEA@KF{qluL|d6d&akW'
    '7);K9Ahlg_$=QT%R0t#kFgA7C=VISMn1|(#xj$!{A4Ig8Ov2Z%2>woma*(*EQcA(WQOvYS6R(+JqP$JPq)~Ku4KhjXv>5FNJVWZI'
    '_G6OsSTFp528L`R)qdk*=%L$&`&9z8Zo`%cEYhj()vzap&*{8pK!}cQ)No4)0tB8iGBtpOP8l!fN8ql%O%jp(<yPP3W9T&O%;HS3'
    'f7R}10E%`6|iSbDGX@z&J@Zj>qw4eZo6XQ<hR|^LcFB6Qe#vHkZNWCUw8^fmbpUT)vBj(h*pY-'
    '^{G@HjV)ifngCfq=RoTl=S2_y?M+Xgx8tHIVrb_Vb0vC0D{Z$zPw2MibM2Dn>7ubaui|Tz$<`}8-'
    '#MbY&0gQ(nSL4I#DurS%f~KCYs>MsFf|i9ke2u-c_vtg_a<$`=Ng;wYV$nR#2!g}*I-'
    'XAzWv&3faBz(dYG)W_M_%DiErU^?cb?VuhX-+&Tl_7hm>trb_I4~GA*GK&lfzS=iM{VHq9C-'
    '7nevjqpR1B%!dkXvX>8Kukl?<ZR#o+JH5Q|Dfi?gv0`S>hnGW6x@qALNcgW*YBwnbjH+@;j&e|36PgUgSznThw_q1cq&y@7{F92G'
    'Ak&h{r~{>v+;eUki_=`8*{#UWb3C%{*XeRQBV(<f!`rO=9RC<Q%S#<2NsyEFTU>iU%_PNsVQFBOLFa2c0~)vgMXQ{%y=%BE)pup)'
    '<Q%_>xA<IPHUxAysUS?}d;y3mb)7HS<)^hlwx~SjQYIlaFO@FG9nRN?yH~;;X=^RIUNkZjD=<5S<FK+Wll~K9u8g5ViwEjnBV0N5'
    'y#xASuH-kGdkz6yPM1GPYjkYhP^s^x^1~_}z1L`5&$G|x0lmCDwy&x9WUQ-'
    '<bQ<$2UyU?ot*u;fbKc0Ybn&BT(r^CTRWzvuFVOG4{ozkP+zymdtHZC}2GfYzS_A5qH^qK~MX+QcvP!ka*x>4Ab6ZTN>tmxM=IK@'
    '*q17(hZ<V-6?IaZ1kr+#M)I_Pui}7srxR8Ro=_gw3jUpS-Wh3frM5FziNQ^)I%@>z9as-X?r{BK*^~2ZK{Phihb<f}9`{H-'
    'U`3UnA=kGDEalXSkJk}>5N<NS#0|I44ri_S{5y|p_a5??Td(b9xRjn7Dea%G|)-7GnyVHYjnSPxu#1NB-3w>~H-'
    'RPUT&K9L$bDb@Ma?x|vDsy-i?8t^|mw8@5audq$v5_8S!xjRhQmQ%R<)n1PNWsz&e_Mn>HL=gipXZKAuG-'
    '3b<xtIIx|OVdLX$VDf-ytLqomJcNP;U*nsq@j-'
    '1Kmav<b?ou+z*Qr}!8wfr9X%ZmwNL3Rq}D1@2&#Rp?Beq~a#P4B{V#7U<!~zS)t01@7J)wRdBoDGxUbA(#VM*lCWQ*M}qK9asD6b'
    '&@uEuJtd(#Rh$NezUOCgb<kJCtt&BM`cF{l#we7cZP#BuU&1XU37Ch=yD7*?-'
    'Sd)P#;y52+r|x0z$CNb$ZV7;We?8zl>_U(f`Q#66#~Fha*4=BPwrHK>Q9u??gSnXc>I@t<b4aUUI44&+zgcLhm#>U9=3qg8mo!@<'
    'tYKtX;m^6z}I?eO3CSgRndId(&{l^o<zp?@}2l;-'
    '7>Vu2Lc3D>@!fQHdx_8bu{m^78h=;u22^Gw4F_%|gpQ9ENJ{cgYBzv(t<I$JJiQSItqko8y5M+_;(WE=~r=D#M84SY<^JR+uh|$|'
    '}g7uHsCYc`nuI3Eg?u4nz>%(EhE?3gNLKw{h;OUPlqM6&|bNr82Vn1g<%xE-'
    '_cSEq}C*3JM?rOQ__z$dQ3;(VPprPVe#(AgsHG889BT$)JzR8>e-tg8o`A!_`KzeL6C|&KhCVm6p8E?j96DUV-'
    'llo!uehYu)Nqx~H^$uW1_>rd@HoI^<qkKK_Yw>Ehd-yrfU2P4<!`@+1gvuL!N59JeBXBZBUVfL8F~$;%)Jt|EXJ?bFe{^3nmF9sf'
    '@*-z-1UtX?d}TxZj(&Ln(t30x;DIj??rFY$D$LRP^&P!X@{_2lpq9x8%Ck!97}Lta(kUQti39+J1{FUoI|j9u-'
    '*&MZr*YMiG_X9_&8%3V4~@O9+D+Hv{F!fH?j20{7@ct<z}TuQQFol$H}x@Kr0Z6C~u&Rp|CvKJQPQDp|vqq_;&=C(Q#vOGQubMnC'
    '&b<FUYwJUCh*P1$tww_}WE;6epzRR4M7{YAbaT#MQ6Q30AYm5ZN`HkNa=vhdu_>o@u(BuB$3LQ9lP=tT_&DS6P^+TwkprGV))^E^'
    '^cnF5WF&>(a!!#bU@$ij@^7F8chxm24$3y?23`8X%Di1-ah|0!835m+dQ)#)CnWvI-'
    'D?d>wdMZn|5*3uIPn51p8T&*@yOp=7)QL_WJ!Zd^K;{s{`hw+tGd4B5O*u>#UHx#mVB;Tf@)2e}z|Tim`UhNnganUJ;Q>NCLW@5j'
    '$0HPZgeZSPmsjR?xmVXWIDjX%7Q-'
    '>n^N`{JFOBZNDUG#OKLb8lj+358a@cU^;YSJ5pIy;)J;u}g<NI%axFLDQX19AsL^Ua@Pf@M9)vc(8J=L?QwncR=s(DfUd#Z)Ex){'
    '~Ss9r|3^HxWrn)*~<qgor)-'
    '6#R#tj5`XuEM=Kan+uyd9QL@{m2y&j5>l;qYgPF4k}rICdv*kghU#OC`D?q)2)YrG|=<Rm<Qpj6KSKU)8usov+^<UE9bGi?CaSEP'
    'g*9DFRS>WBCv(AM(Myjnit+Y`%%#z3V2$Z;nn%Fis}$Zn1$O$@N^#Ci$m6n#vXYUmduP{dUY-'
    'v=i%_c%zzi4%rpD3zC7+%6;!h@=m>Vq>+r&ib<bN7K)Te7?qKZIRTM!(=?ah?YI8cMyDFu1c=B+_SV2Rnn390;RUxc+ncnR1M1q?'
    'Y$b9wcuJ*ipF-'
    '+%yy006)2cO{Ncj1T;eD+^{^Yu4>`Tc#)34O}6wcB9vxJbkcM!a~$3rV=B#0$*hViPYs&x_D~L5dfrc%h0Ht#|>87qcjd;_Sp(d('
    'P%P%W?MaRf((hT*bJ$an&O?L@o*3qx=-&)-'
    'skx)ql+ME;7iTzn)iDlqXy}{34eHq+E97diVKvjwg31&wWXooBK()$@s+aNzwoCQdz$9^B%+S%Ui}9C@^Zpq-'
    'T8V3UtRu!1D>dZrkI;U!SE=;>Y*zO4Z+0q0{wS1<bb#;WR65fl$*-qH|7)e_xKfw*q~5X#}BRW=F1UzDq}-'
    'mm_Hkge@NeZ4(w@@m*RR#nMkN8LcF3y@Wt^oW9H0aTEtl+xW)9u-osQKDNskaSW%Eqh2buD-#4NusC5Ls>FrRBvl4OxP$_-6K-'
    '?X<s|KInT~1bV@S=*DkRorI0%~2b)Rrax(IxjmX`st-_F}GM0xX~a?g0ei-'
    '2;~UNRvct_M#C26sJ422Ir`g~wDzB`b99qSw`ax||Vx>C?IZ-!kf<$9(bYyOes0rPNR2mU#m>)f5V-Kl$#-'
    'kC9Jr{*8Pc`8_+fWZru&6+e9@^l?3B4d=#|)Crp%12YRioirOiVF~p0lTrPQ?zr7Lc`LL|PpyA~J~l7tQcQ|x9(&Cbr|{%kDs<c5'
    's3O1mMiu|{{^55*jPtm0II~jrKA{J6a|B~7<9y4w+GKA(9d|sB<3d%<LSEHAa1>VL**F|6wlM}FzKZVG9A@t`U*jj@Km{epz03l$'
    'rwo*9FQhqf>)G-~Ye9UIYe8UsW)-#2cxJk=(v_bhG-'
    'hr?`&(`vdz{q2`PE%UBqG6n^WFEapZzAp)@9WxwBU)0Z{s|~`HA!P$$Vb({K@>sb-CATIu5F}9~b^=RxttZXE=82Ikz1xj`(!D)y'
    '``?)#s-|564GE4|jB5^l(SkrPRirXR=8%WtAv$3T@w;yr1Kuk*VGWkF*R;pe5%X&II{sKzqm-9E={&^J>%l+~|B)+VZ=zr-'
    '%Wh{K)m&>8Qn-Io!CfVT~RcO~3l`l2y?o_v>@TzkU7F4`JDLejPzvJzg7!6NedxA3rO8Zk&cVJ;w#vpJl@X_Am?miHd7f9N{=@9t'
    'dJXEYO0dowO00u!29-<{&7f&_)3w16uv3Kp#NcE+2#7iV0`k&->x<x5-'
    '%`fv%7p(s=k%Z`k8ZD5oHDGZ4idV4<XzwOJrRi#6&F$bg0Id1Y=ZbYspB=mb43dN>U8gf$X$g*6W7#&aP&i+%K4ZM(%dtFzVq7J^'
    'Oy3%C9S+uXf>K?QF*Y|Vq?MYV8_;$u_kg$bP;wmHkT>O64q*aN=z*B5Ygso`Sr%WppZ@rQ3iN+xI-OykY9&o94cB+gWv!8o&V#^X'
    'vnSLj~3xT4RMzBwRrM&y{tNs+?>=S7bEgi~)0j+`AiKJEmC@GK8^O04dJE?57}$JU_h9;ZT|G|r}P*Yo1=@{@3<?f~G~@x)P76b2'
    '=3!xQcE58$?kBQ?z-'
    'N^#SiXAi~74lbRQP_}mHRu8n=UtwR1gTvV(`wm~5_Ib{}77CS;ggSP(lLMRQu#=M?7VB!i$0nZX7fqPY+6P(TyUMk@wxZ(v`Ka9R'
    '@=sS@LJok{Kl}Q#uU^0Y*VjMZvHVm+Vg;}KgHI>@UW~X%aq;4!#>I|I5Sb$~O>@!PuYS-'
    'B{9VfzTkWlXp^EQ#zX5&hxHzK6vDRJVR4T0E{j^Amsk^@Mk)`+B3#z*0AS!<G!|V6&|ML3veZo~SMZHswpW$yYEbbXDcZbo%@VXd'
    'w_YB92VS0D?UJUDdhWq7D=pTg*#&ANXr|+Y5?S<mt{G!*jcdEBZpX{%=@8W)Z?$dk!MizT6%e`D-'
    '8RPOkmVKWzjd@UkfXdvepGR2Y!>jW0?((X{(Bz-K|N6sU-^cCInV@oSj~~z94%58DH)B|54EKD7feuFj-'
    '=U(L77F;H&D<f3O$g<~*I_WMOV0Tk5=ynCy{Nzf3U$+Yl76(dam}B+;NKYM?4Ry}K(hzA@=xzSzW?hF@4x=k7nMRysHgKgI>m#tJ'
    'UY=I&h_YYkIwk$q>s+~=+u8Y`|lut7#t9T24XNl3^EA82Qet&5v&k{7@juC+YS)z1JP~}?FrG&5bY1qE)ne&(T?%7Z`^i|U=N9Ql'
    '85~y+Et>x<+j5_`^?jB6YV)qJI`(ZiFToAFM8UMZu?TSJ4JicZKsO%tEXKnc?FtuwW<C*`6WZ3`MZDF<#y@qJvOtO9X__5);PU{='
    'j6BJva>a}18?QDsNmJHOW_W$M&tHjs?@kAMznl##|~`jUUx*bjyK)?^3>oxRe4ca>f!fN_rD&)OR;Yoqw%>aDph=t$uD6l2d{e|8'
    '8?1kEqPat8D6?Nr;UEm+`i*}R+XGqz=}$l$`_le2f=jb6QyWovQ>5)JVQl1HavhP!=IBBRq<_)0W^<O`*;8CKDB2&wg3I~<7-3-'
    '(T}f7=`)BW2DgNumlzE52$G4xGcl+p2HV6SoEV%FgLYytPYm*j!9Ou5C<Y6~Afg~&A9EJw@-'
    'fG8?w@ONuT@;bxVFu0gPMo7?X^Gz?mi_C;HkRD&^-'
    'Xw#&+c=t30j(CUf>VFW2|(dVtf*o@W5mit6u4UaFoR`EX%PA1d+hE`RZem%y)n`1S*22q%^s;V$Fy2uq6LN-'
    '>NnhBrOKo?<xE9VQhyFOEKbRruOC3y;|evleIbG0WQnl019dIYYU#Ny+Gkm&H>U*6>oBMffouwz9{Q2+wMqss*}iZocR0f#`FGBA'
    ';qqOq728_=jum+o6>19wJyCAzLw&D~5Q*(61O07DL5C2w4m*`y}M-{*Lf{kM9oi5$7q+pO;b97>bu3RruMpi|_Ax_qL@WNYC-'
    'o&@2e(Xj$;CBxj<;B&;G0q_CtUSd^Zma%X851WC}-i-WWz94%7z61EB@#3sSP4#$-'
    '_Httr!lB1;Jw4rD7?q3*L1e+w_`I=JK0PXOxDG65nD^)P%t4K;agxN*9BDLiWBKLe32dB~YJY6uo?bwjL^QBVZF_BPRg#?G7s#JJ'
    'PASG2*Cn6ELQanNhQ>xM`D2!66aglJCRmytUJfHMB9Hg%BuEv}nyvu=Kt7@5mN`{KWC8GiDuL5SI3oRgc1Sm^!KaP1-'
    'L!m5$ie6F1Lb=djy>oGHsF9%43d9FI-kVEKj>&=$2Cyf0pXUzUDQaUp)4T|dtr0dSB^Y~w8`$mcCvMlDefhh)VpBL!fA)tT9<~Fo'
    'OS^7a`Dxrij7PZQ6k`0sBd#IFJH$AM5FZiaCLZw=G0q~!Up(V7?s$#qp7pl9Pc?f?$Mn!k_q5<~H+oQNv+vlDvfQJU_czMBRT#g<'
    'R<=h=Q3A*I%#`Au@7p6DJ>}7Z9zE;P;~qWn!9#z~|HI38du)0M^7kKqc>nG9-<ZqhO2#c|Uqx>)HRb0{g#`{zk`r>r-'
    '1V)J5+VUlNzH3fWxx6;@lN3wUiV4~vfk&_e;o9G`QkRlL^soadHu_4^fAqSUmmw_lx!zmvjLm3KWhfp&OlX`o37~IM)3~K>&<PS>'
    '3*KQpXNSOztRimZti%2_Tvxv@^?SI{ADX#o4@?w_u(s;Cu6_cQznSq<lf8$z2LKS(aL`%;$vVW8R8+;4=s)vs9ZzA{taHE*{I|x<'
    '~<vtl@CX~QAI1LvYsLoJlA$<JQ$<auF9tvq`6DO&2{Go&w1xi`m73`uz5c_f+LOT9_n4uFDpmQ$D=BK-'
    '963|I<v<zxs}^1YTvu?s19g(TCe%R(`t0a+oincw2k~~-<8u@-'
    'J90vKVzg#(Ayj6dD1fY4><^w^H<zipvr@DyG({;&EdI#$4gl22ad@<|Ln#w2`OCfKK$kPufPAdTXRy_+l&|{4-'
    'Acntr0OdA{Ix)=nxu~$~FndgX*ng$EO|_U9MVH7C$;2z%P@H+n8}=6?7&Fu<xSnWJ!CWc9qqlnna$$8$tSF25VzS7OJ9D@`yvB8Y'
    'pV8$+xZAkn;{SZ}Mjk;cOsTr;1cDKTc!AQDH7sd!5M(h0Wc+2dt~QZSrxdn(W{k4~GlQWF>pWS(PkvOt<V6$I6~74{%3KyVvVsru'
    '^rS#Fu06_xIoZTe#hNF;`o@n*+j%Ml_ZON=rm<iKs3S?IohX1az2)8uLJti6}D>eI}yPM6{ZSViVA9BI?Zp4JV@HMD(19s)HqK?W'
    '(QfW+Cb9DCX7=Uqw};t(yzG@VGV3;oLbvPDvNNJdQPg!p)J(BlpK$5qC@6MbF)J?Yg)d?=^jR=I^7jMLF^7*S~xSp_5H0O6EqonB'
    '+&3wjqilbWwmbicm)n2&4#&6d{u$loHS|gyA$n>!swSWxMBe3W?I0hYK))Yffh`A-'
    'jC5G@v*elT*RsOiW+`Yg1csLLW@N{T7{7<z$sQ0N8}VbS}~Y`u;6|4o#*V;f3q6EtGId#wd7M@HF0!0IX0G1e)n0tXFS8DKk5Fd)'
    '1**Kh9LuH`m2r55|iO85uP)aA54n@Q;lUH^{{U50lAl?e8-'
    '%)mQI7zW>wfl|Wntonf=SnX1ZbLQ+n3w~ujeC3!bdNTgnFqVclZXK1b@<WE$0+mf{8u3D1@wM}<zoL4i4=7e^atSx$V*K2Yx%8Gl'
    'c14o(NEnoZgN@nQAnC-WBphCR@6$bR-0VLIf4HD102Qb+4=0PSCx_B@{?Zs((SGwv{*QQG8Tr=D5N8f(a<%;91muIxoW?Zyz_7-'
    '#7ef&lb|E|tlrTv_$T$@gpSJmjlJ+;;*UF#?mk4c}?y}zCQ^F{Zt?iUX{5P@E<o5(q90TJl+>#LM<T^9(<#Zix$k1G;aDz4yjW$z'
    'UqSHOi<5OfUsZ0=yM6zzbaPg>4=5J`tz<zQ-'
    '#;_c5iLcMmnIo64uU)<<AIAi0Uo5;kfq_PQ@#|#d`^+Y#@4DfWlL@=7lf#Cw(Stf-'
    'fO@&f@!l02+L8Xs34On_Qd}n27IsO)XcK>!WX-xm#rc%QMzciH>#=ud9our++wjVrU8QH-'
    'yRoE6d!>jHJICb3!<CYZ4j$r4g0$ryhK%LXqaX^b>D~6h}cLcYzOv#d}3LEGxnsbGU+4IA_AXRn-yfszPj(AF{Oc>}SRazrnkg7;'
    '@jAM0fFVWdX_J@m3(8e3XJt*gQ$%bHNAf6xYwW^9{C9<!MJM68>hCu3J9osWxeKrqyD$vEFw<~xVE>%W#DKX*6U5UMpUGe^$AL$`'
    '@p{mkPNqMY_ti&T_blJbvk)+>(@O;z02Om57H^04h^q6r+|M2aH?_WRO>PMxD5pW{+Ns%2ZXKu*`22)jFl+(gS$^JZZPpa(e=@=_'
    'cckS8c7%usuIUV9&d+fouH{+gt?&WKb$G!iM2~k!A84_j7L*_(T6lGLAt>P&bPPcgKJx;@TO2*SOo~rc<BymJ$@RD@mBvgz2oNsK'
    '^WzM*sZ#3t`-Tin8>-f06+$uyq9zhl#KYYB+{@wT5W%ietljFJ_J89#<%-'
    'Y<+B$KOxpWC6JWr@fgpgR#~hi}WKtY@}mJF+`kJ8hb8zx`VoZ<|LS+Hbo@kuK;3oe-'
    'TDjak>)+nAR}qjsJ*ceL&{T$7TLKY$NcaxTHxO^KE`oF$q8sk-QT9RtkI;~H=$MYb59@#_zNdjD;#I8ccr33#W;EfgIEd?TTm!hS'
    'fC)uypZE2L>GSL(Z4c3RDDJ1fu?E>nqs=^;d|438+w*Ygo*mbog*OZbhNCT@gMx{t#Z@QO65{B{TSHb)p^oJCpyx6HDm%NC0NvHL'
    'GOqHF<<zr!C}o|mrF@(vcRnAMLxhMc_pf$Ky1*Vrx;r*HkMrFQ8}EoG;5O7D}fDIc3UIgP5j(ixxZ71-'
    '{<j!!l{T(8tg?&J4Uoo}b!u%h+aaa<u;@w9(x0Z}^$T0_((9$H4!KB88F8wZJ^+61!Vsa8T#)dQggf_&WYc*>d?c=f^hzxd*2{r('
    'B-'
    'hZ``J0oiDOTh=`H*uD4So(y|6?%_}N_O<6fkp<TxJ{C7FdSr&kB$0U{Qw3&=O!#2V$h47}Ba;W_kDKDLS>h&&n=5X*xEaGHt%s{5'
    '4LZ9T;x~KATm@Ae-'
    '79NswM*qjvTFV)z=E1Ttti<EW1w#EDg;3lJ0%D;4^TnY>&8zYQ==GOb{`su9`Z>lFy`{7i8r$Q(>ASw1G_v&#|^xFvl)<d`A%~#E'
    ')Y8I-'
    'r_F3P0OXtoFuul4`27=;z=dFZ2tTka{tS>m)uV=Z1v0Yf8T!d&3)2(d`Sr>Z4|FHT?(XZGQKJ`U13Q&29zeU+fQHJ?kO^R)x{apH'
    '=OJ_)zh22e^Q!MWJMujO@R^eAajIdw;d&)k#hCJ2`^3(fUTbA?8iptQ?K#kv^RREj9UNG11wst9ws=h@;Ew*>Xnk(>JH~AUg}06L'
    'QNq;`Q8=YUYtsBLGw_c!);LA0~4Bu?Wi_O_kN7Vo=cHAd3ZB;AuWqzFnBr_vPRB@#XY<?M@CMK92_}2a(vhcafdv1PTWy(r^Ou@c'
    'V^tNaVN(e9(I0|2%kubOM*O(|DYD!{QLm7|HXx_JR*k5Z@>A|4Xu3Wvr<ru9(rQbAERCw_06Xq8uim#Z;kqFzQS>gF4sO!KHCfW+'
    '65krSp1MKo&efBkP*(gf*L1R_2mJ7&4VC!KmJ{hK)PSvVLH*{`inmYPeWCJrtQ#sn(nTjuS{W@o<qEc{`{o-'
    'Q{xoGskx_2)`v{>30WT$7gvS0!RD_kdxTVm&K`|ZSGq)OUCDD`J8hQd68djpR#`6GI^eXd8{K0+8)I14^LZt(h531i?O*-'
    'V?cff#qhI~&H{bsIXJ3Bv`rY@}q|fS6c9-'
    'S;X>y3Bh+v|Kri+J3Bbqv*2_%|EqRAwhQe>`BpF3D|Vyf9mr!wIva8#xpoea+jjT0RgATCT?u(*&r)UE7y5%^dYS_1l{k6-'
    'PT>?($k12M}~u+QaV&zt)3HkcU{vOyiF>WRwB%{I$}sNI}H9Fv=HVBG3S&U}|AGlR6{NzR+j%tO2SEN(i=p2%9q4xH8)x(DKV`$J'
    '<Go@jbRbJSyh|LWIwplmEc^}~mc?;mEGtcc;;{2C0_4?}h|a7V*;G>At-`O}OWO-r}QDVm~!i7J||9wx15>WU_?Xc~(qvuH|-'
    'CbnpLdz$3Z-!$PpO?%Pgckj!%CeO9H*YLTv_nQBh7mAx2Z{CSK)jU{tKxg<)-'
    '(D}e_{n|EPugbg<p2V{{3KRaPfpML_V7Udb<xS`t<_b^%`1_-Dp~tjzK+T7Nix&lbl!48-Ym%yq321KDEXQ*wf5qP;T6-'
    'E+6+u%Ys;9v<xO!jnaePt_7ON=+ZN8t&1YFLg5E}EyRC&JH@)fJR(o>0km$Mjrzhv(dO3J9zrFU(V=w;tr+2xXAMM5e^wSUDefRp'
    'q?PFUzc_8}OZl6%}74-*w`Ia7A_&K~d?D#qNXU5MD(-NoaF^#%nR`+9-t4+NUvo{Spwc_J>__`kDF@AboacYcUd-'
    '?GDc)vFWA5v@Yb29Fcr#y~wI?C@`u19$v&w+S8#B(E_C&NRw5BB5XVcIUQh{deq@DS{@<sry{m27Gy-'
    '_*Vw5JT<DwP)krjC(fj<+#V6d;gXRQC375a?RT_xAY20>MQW=S0CPg`|ayzFYmwkc!ecZIjd8Sj=Z>o<IavdK1zZpA)@4n5+z8QD'
    '1knaOi^OplI$truGx*V{#cE;O5@V%eat|W)V`rsDiW(X^ho&jhmri}U)(_F(MbNoxBv3t<LhTXfBo*8Tlww|PjK0<p1Rr7{dK#=q'
    'Pr}*(V}}TxZR>V?%}43?z`yLi|)SY28`~(+imzXFg^{Bw?Q%*Dx(228aAWBGurE;9Y5Ol<9#k(T5e_isl-'
    'R+J}Uk3G7xpzpzB5*_@Ns|ojK~#*E&8f33n;86cbmzeE;$LZ(qOmVrCyd`_23R`NQwO{_uzEHrw{4{=TLS*&`JA)m(zD9fF6}tN<'
    '^i6nS71lC4P-BW1H`Kgen&SQYi7{Y>#q1$(*ur7H;n=X94wuNarZ>AK@oRMx3=|81hQRN6M3mfgm25R-J-behJ@mD3Y9FeiJ(V`6'
    '1$^W>5IBb!dN_1rd~Xd8+)qi9QtHl`ojo`OxvZB@~R6>VG9Z$E``N(OZ=#k=W!auvRDZ7X%V;fz|#7u-#2x-'
    'w&HYsKv^it!o_H`JO^DwhYt6;Cm2eRFze?XKO^i{BJgO0N1%anq`P+x%S$1k8I3x)JEg?=rM_%+rQ)+BDzj5J}w&11nWcyxO+KMA'
    '|!PuYtFppn|`+K?Q?FWAB#FzWE=YegEh8=Vkk2Fa(JwN-WA9S<Lf$rq_}#o>$bWprey7Q6+|dY?ds0>5`-'
    'DwW?fz;h}VcJOWjso(>(|lw(HiP#aeD+yrOgx=pf^9EV+jTR9PKE~_$2E~l$|Q$R4l>^3i2xeqc|vRvN2d7srC0K!I9k!wrSmlti'
    '4bCI`sPzAPy;9C*O3cahv9SMWnis^N;Ew@4*yXpvr?ntP`L;jS1G5D^;{LF271;Nlm0ZYHzt0J9HdrS7h=F77){ToYiv*c~I4d&c'
    'v=6#rdqX>zjC5oINif;aSTmruM>0LlHc&&c%`uk|LSAN?FQJc|f{IDiRD|56yKdsX7v+wDM(-'
    'f!gIjz@pf3ghM@;sI;E@xckxcreVp6qh7QDCpkSz3`8vWx?MsT?N(Z8m{UQ%1K@Dk@V)*XZdfH1dPn7A;uYizoE^+!jTDUi19CyZ'
    's+GzDg{W`oDg7{r;QtI`Z{rPm_xK-'
    '*U*5dKmj3%NbrDhxHh)K0^lntDi^az}t(nW>nMPy+$lmKlx+UNfUlx!$3c~S8`PyOI2oV#I0B8wd35WGSrr8$*}aRIIei%c>{$wK'
    '_B3R*Zmxv@J7`>(C~<n7ifImeUi=5WYQx`<r&u><NaeEK*$e>c>|Apf|zFz^ABQPLWuBw1m?zo-'
    '5AIl1AJrPuY!Y%N4n3Qb0G7@kP^k%h7QW^*y*Adb0xYmhhw+z!{1vS?YRj&>!KTNq`b}DUM97^qtzRIPQHBt?5|3YZLgQE$sInG*'
    '=peG7}x<u@~V@<bziJY3-m4)pemL2+sbb{&ntaS-nDk0;u&wFi23FGrZrVX;px>bg{tj&9&LGDS?A|R)Y?Daaj5aq_4f7a*MGYrQ'
    '5&VxEcxmdy$^oJ+F+1$CtU;YqxevHu?g9l3SRzPbEfB1TWs=OIE{E4T$6<7JG#^2>q46hz4&b*FJ;oda#!>&p>&I0>>ITiSD)2!^'
    'tE4?BY!{k++#1sJsS7!kM^|h^`{KD=jWQk$C~`Z1<BKn7)kieUrlQLuOBYMLKnz}!GPZD66cxA1eNo;d`j$<esK9P0Iicoeo(K#y'
    'JLU!WACSS(yBmhT3?q--tt-gKWXi`1G@Nr>ZCub27=KxpLVSEw8ih*za`?g69OXHU}I2OhqJx#qe)WeNAaQ==evYgGEtD%@_eKQZ'
    '%mRPD*V=|OOT)|c_0UE2AL+AdApJVoJKb2daQ(tr5en~)xIdyg9?S9r9d~bijwnZQCd1x2@Bwj4VMo^<#!!rWfGAq<;fsRnL*Rfn'
    'Y&JNsK-'
    '22><d1B)Pa81hmLil?|RZPM=s=I#T>0i?$$G>>(2FxIbbn2EaZ&ET(U=wS<F3)IcYIhEuMAZ41Da<xPRlmj{E&72cmqq<wlezQO-'
    'p96XjBrS5b~d`Sv5Z*FQmj|LULL-S`|~@4x@*-'
    '(J7}@bQ+&b0>lYjpfM=ch&A#%{x~4j@7?oRq$9XJXR5Za@Eak*L&lad~t^w9MQ1<#d*WL5we;<CG0rAmHHpuxtbJtR<j)*M$)`4K'
    '@)OJ%N{v*-^Jn`E#BR({@=azMy+_RRHY-'
    '`6!Jw6r>p02ZJH&d;DujS+qSo;$c0LCHwrE^F3A<T?2AxiGRZO9&#{d*CSUFVihR1gqBXZ&Oz27yU=H*_`-'
    '&=6KcQu#VCy#7D5UlrZiAX$Xrl>|w-={%jIC|6>fP-'
    'jyL67*H+uh(>h)ulY^!Qfg^Q})t@1@xFsg`Abqp$H%rSf9o`syWn5*{4VT-wKG3PDj!o?i9?4m(Yb%U`f+HN3L>Sjt0=j4`0kq+l'
    'Eg%~UDXDBxh@z<AM;IkjSM(?sj&W9BB@Ec{<IN=AWf(6mm_pMfH;o8sJ@b-'
    '1{jNpt~@msU+g@;}K?{1jusE+*fhi`xQ_{R^Q<X+qUxFu5cnhX=!t?TXDx+rKDn`SVoT~J|oAwg8-'
    'VP{9d*p=PgQbQIzActG;t=03nix&uM3gw_iL>N!}z+ZiJ`P51*5c;d{zI}cF^{oS|gzj-WaZLVaDz+Ba2U6{Rb_}oD-'
    'l%M26@R<yA*!(6ydpcBUakTvvP+jp`aY`PBw3==rd2;XhF4G5nUW+e|3jKAe9hn56=$WBH^y^Z<EcKj2A!e%MbGe@ICW}rG%E8vY'
    '3UDpesZA8)1P^TV$=xH`tttwuODyQk7;)H1u0%Y;!ERT=6^W&P8T}F*GV6)G@e~sEmoA|d_5;_xSBH1Rf4)^{}6xgLuvoJU)&d|B'
    'VMHb`1+^U@BZ+5B_8xF&2-$pt1iGWE)iXYvygmUwkVW`F6l)n_b$u2fw%B{p}-'
    '7iDJPwN+E%0`MS!XB=axVXUAzcb7l4_R>N33Wmp$)Zu<KOXWxHBxuZpi+B1-mZvDW55HLwlcDQHGHnUhvUS(88=yOfmPP9ZPK#+-'
    'EW)cXWoJw3k@&#eMqMrSYZ)rGIQ^e${>V9nn2InG?XK-'
    'q$BuB_U7mlyTY7;H%n=zTKuEIf&P|8^!H|8zyM%OGXt1x|W6efYQAoG<3&Ua#z>r3Q0YxC9kwDUgYIPG0b>m*%HpyJ#*%MW^fX^>'
    'Y4sz}<ZHUoZRIXtAiq*YCeOwaFVd1Lf5OLAtkBltWQIJ>^!EXHm}G@-NCo(c`*T(f`Awc-'
    '!l8tbX*1hrO;kCU*>Pc;s5g{M(q98}oHT9&gO=edPVdeBh8L9P@`CdBri`IOZY8{N$Lo{5NxhfBU;jCXN_>`r98qe)#UgC&pA0N-'
    'Y{wtz>=jDCf+?D>lEfAT!Wu<Ehn+S+<aO!d&afM72Nrl&w4Ci!Sy5ZS32c^tg>B{|bM=Yy|F?M_JObWRa4NF7}!c`!EvcP;*Riv?'
    'J19`PXkFGXWHa(#F0On?3z?<5DOTvNHEGV^l50u!CwTXjj+~_w#6^;Qo0`GHfEP$Nkt0%Py+Dpxt59NAvmg(R_YI6Y&0E?2hl6M='
    'w4l<+K~xB+Tb?@e5rGVMnsL%)uVex!g_!3~H!_ns&Aw_sPpmQsT{G_R*WO_{L${6tm|!>N9C0gSYLt?1CCjYShOCRvk704hcH*JX'
    'Ftk$#K|@q83V^l8*>yW8(ln!zMzwszDMmBR&<8%5@Bw1lwzMPl_-ACFvZCPN?J2SxxsBb>aX%&`v@)d!7X%1LdJAruyy3!jU<^Dv'
    'Cnd97w+E`l>dQjc?)o$KX5%tsTsJklVp;Cxx9Xb`sgiWhWiHP3EBt-ZN*B(~Z8H1I(jOS$<H_?-'
    'kdtc7u*#4jd1hAc)3F);&e_x)}?MXSOk*PfJyy(x~a}Pb<l6g_*59vlVH!e*UPdxApe64u99@+q(Uu#(0nIgVyY;jbwAi)Bok+@z'
    't#f{NRoU-Mw9z_KLD2@B(zahx~8h6a%+jL7|$*xo{!TA`Z|Bfi+m+M&`3<t`rn347<S&nok9V4<5RR%%(CLS8$l~ULAAVt7e|T=Z'
    '@sh2;Z)V`mQ67^3CSHvgr8l-`>Bwd-d$2$J-yCefsnL<L$e<CE-yrX|xPHs(^IHGY?BD_<}DdML*6R3Mupl<m<BWmb8(i8TJ*LWU'
    'rBSeK{+r3&Jld7(getP~`ynxg~RiBe%;+>}5N=Lxr8!^U>lAYiKjv$*fLC7$+NHXr2sa<68i~g0AlPuC%^ueY<Vh|NQ8?%?4;%_C'
    'IgmnP@%D3VFAi5)J}+jRGu-M{0lA6-'
    '{uxB1?cvR1>o~(t0gK#0d^}XsEz;n!x7y_I1Db+a?(B=5@b#|F7HoRUuL09GPkFF7W#t#K=pG|Msv8?23ppV{vJUP=`GtSFD(s(R'
    'r6ci_hoJARWJ-'
    'e{8G2S*OF%)*5~Oc>BNiUWkjfp*T6GtC_|=YR`7P37Him_Cg+Xd7zjq9`pfNN(xB98HW_|z=C3u@x2F0^@!;mmWha%o^eY@OdqgR'
    '1;p|EEynZ#OIyJ`4a-NF_b0dv){-'
    'X1?p$6oS~6(ab*qJ)_EFK;39ct=ujO+z_pk>|%iA6aNp6VkKzEaIpu)gBTUTg%>Z=!9e9y)$U;S(xaqeOhTwtJc8rtb;r>&jNcAB'
    '5lf4c?iE)aduWs&FsN3Nwz?{+;0m^#m$b1~Cj<b-'
    'h6rO3|9#`s?Zh7Es9Ldb$=W|aGn`_WS%W*ooEa{uv6M6=x8QC$cU+r!Qxj40ePH2f}=hGbVMVbFF`xsclg&1Rv31!y@7RV$!=F>U'
    'O+sVdT@i>^|wC{#`X$y!NVxbdD;25Iy$Xe;DA<wBV?;P2LK`t<7GmoHAAe){@?sHMSX)Z*54tdRR}4;hW`mqW|;tmCh@Z{Od(TcH'
    '0=MY(Y%K1W_x=68g%oycea8anH6+86;{Okg8qG55cG(OI|yltiaO9paa1kC>%XY7LAJ!!Amm^b(b9$<NJm4mbVT;-'
    'K@EgYM&N2mA19?*ghsPyJq4s-'
    'UmKP1TmP#qF0}Bn?w8o8{?a0jWJKnV8y>WM8g(nByDz+LzsQPleqDVXmwh#Q9%c+NutJ>jm$vEIUJaNR?jeaD%l~mGu|A8#O4d_u'
    '21%>}Pj5Wi4jm`tGOO`!~05U#%8tPP7VZF*v@^e)-WNwxw(f66Eah#!l5Bv}aL&ty7k5*i}^`!!Ck>Uia6$%DXF}mN-'
    '8f_a~`WRu((}ep-pJ0i?AuD-CFTWmbCZUM_pqXEa=IfNzd>^Q*Xm&A|eU@%*e3<SK>Bv45*7(!ldqQAfplIzjlW)Ii4!9d?kCL9I'
    'd8JM1oqY9;Cg$``eo(V(I)eq&yx#%vQ3Ce)h6H&*eSDg0LJWY6IHRPp*$=!laggYQX}j7pB$!SsCDPHe&**U31X^v>L$jOWm1n`F'
    '2%hqm%^-xb>D<m?$X_cI-B9<l%7*r;Mjo_0k)^4&7}D=l^xjYCj8R{+|_J>z;4CG_>X9ec}$Ht7_3!uaV?;%Xgs5F?-'
    '&^GBxqqpx=OXT0U}+lOEG3?eO2*m=Bj{#(Cb{e|@-'
    '_D$>?+BY{}WWV%i0oyXR#cWI37Pc*Kdc^kB(Sx>Un;4T5{?=<D*K>do;4B+9Jws9uP+Qdgp~8D4EPj1{3!mAYcDV`d5X9zOf&cTs'
    'GF0eXd*D+l8KQB}INCYPZ{#@)7^-S-l0ECN>G-<!*T?aKp|-'
    'FLQZIhHef#s?tyG0KMsVtEC_6Rml(AFEPO)?9?I~%e>N$n?)IO*Db_Lc&oUUWLl+)F07i3*i)FPDe4pD`6b=AJs`JUi`sWr&$2Yg'
    'GBE?uotv+(-f(nZvB{jPK_@jfLj?YAoZ!VzQC!slQBlpu*T58H_(z2>etdA*y76f5-'
    '<5ua2BOQ8I&OdMBySFW=AvhmKS+a#6wu(P7@%EUCtf+`c-NCQ<AF?xUw^_~Db4!a@R4*15X-D@SiT;V&<Y$e-'
    '=c86V*#;O2N`i%D{<r@$Tl~i!KZg&kZVnsdPuq*8GTL?sWy>QGR$_MC7eN^WCwAa|H{996!2QAa2JFi%#D<(CU&aM;~m)ddtiPNy'
    'oWY3)=aQ$+Hc-'
    '2nEzuw=yyUZQo1^sf{5uS;nY;<)*T{arCQQ8^3*{IHXkL^{gx3ONxcqi+%tT(e>&U!!V6%TKDdeJxsBn3ujvzV?1MV3XJg;gB-'
    '7;JrZVw>-eL$KP(9X}>ib8h-'
    'L+>^w`KfcjVht{LEVF7JhBuH3+<l@$7Jf~{nHy6Y;IIc$tD>m3s6~9f)9hlTa6r$LW&nLA{?NcE>XvI{l*!?QZHe=w_rubs#L#?X'
    'x!{fW3o_+D~xMB1SiatIV7L10?h(|#A|6#wp{s7YvMOde8{{S0IP*60Ui=p7C(T$;Ww{eq;BDh8hWE8j!JHfvGmNK%?Gi*!(pzy7'
    'cjS+-'
    'Cjfny%KDCU|gi4aeL;(nZ8tSP%Gy@yeQ&Dl$DE){Mk49NX)DSf0DxoyhxIsp_N27WwDp(pSkvu9}8aK{yjG#uD(UHKp?5gKD*kRq'
    'zV=ss2;5rKE8c4v$dsf&5HlG>sjr=VSJK#AP?Qnfp%Ie#IzhxVy`OYXXY~+&0j-'
    'gR<bnv;YHgUKIE)dFB4YlgCf4yXKs_pk<2Wv9(-fDzBy#H_{BDWunR`k)hN2A-'
    '$u$^Q(&vvTqYz(Y%uyNU4=ZJmT71!a)V%yI_4NS{3Zy50o5q5#iGer-'
    '(D96`O%EqH6H8jpC&37Gv*_Rvl(JhhlsHA&iw)+jSt1}9!6=`^!5LZyecdq||vPco3K%j0CqXqEbSERo>+%94f@J3doLHgV<K_SU'
    '$(e2#Ej<~KT?Ut^Gc|=ZQbp+%1h`_HuquU<tv(uZ896x^;kl|kC%gfD5Jop>sBMN_QT<udSs)6MQpV<J`mI+NLxDznDfuOHJ4hKt'
    'I^OdSn!yIh~ICcYZA)g!Y!(&NnIO5~O0;Q`)7|?hkI0~OH8;L?tr8LwHd6a=SrguS`(s+c-`vL5uWY(|~1=-'
    'd;<9i#^z6e1Z)2~<&#_I%0hc!|ZqPV|#%x$1@8*uR+1*pyAok5W`8e?3?`+yp8$az)R1(IT;!P=7iYQX6a=_-'
    'fj&6v*)9WW)uMi({s0*{rb$agaZHLh2z)Na|+FU-uzcz#iaLD#F(?<RzZW!YG@Jx3~~$*>9+OnGJ-'
    'D8bHb13d`7y^=lGV}Hjfi8icx_Qm*HxB9N8qP`w>l1$lk|C(6GdBm5Wtn-'
    'L$VSaCIR*nbCgU)zwplm>E0$m#bAAzwAm~9|!18f_3+ko5z>NbEs0(%?q+l_$TATV~q=7s5X*=gzSRPju+<<mMdt`uP|Z26+|=8E'
    'eMc0`Y)X;YLM5Y?KPrbq0W5NnNMY4jA&wntC#Imkg#z#Ek!m15Ne{spDr9#t%rt1ONIYNAdOz9kjKjRnu)=|o%C`94`e{<w}2Rk5'
    'K+e(5>Y<djvoev4$D%sj*?({+7g#HtB^SS6?hsdm`_lvSSbgO|GUFsUPMr{`fz9;VuZhu!B!I7AVXj^}%kJ(Xp{trG+Xa<l5Y$QB'
    'B&yP1ddRa76>{l18D<LXmS8bb67D{nwOQvD=D8-'
    'L5^W7FiiNF=U%T+_Ra>vib~R9BQuy8hNpUhQ#DROaV;2cF5Jib6IM5zY&X(4H5f#n2ap8LF}Ey6m8%nsHCmn6J2Aw2vs<vkbzL>p'
    'G%h;2{e43x&@tnrj}<5AzhGBk%y;Vm#kt6B==Uz#JdX;Q<@scD_IG92LYGJdmsOzyJx!P8hcia~2pHwH0tA)ny%O20Vws37-'
    '>mpvb;p&{93V9RSs;1I{@H!u(s3-=f%<<G}-6J?`l`fUI1J68eiGmcSs?zyn46R>(SNj2M$yxS|^7k+8=-0sioM{{UZy@`lQT$-'
    ';TWcE*^DY=4Y@09r?zk9m#u#K}>GHtVn}?2h}(ybcKau-'
    'o*#jF|KE55&;Kxgr#_33N>LyA1XULLMG#@%b5h!)3SmTlAAmR`7_9V}QqyxhQ#3aeO{jI`|nJlMnw-'
    '+($$bDGIYyOVv6OY?9=F+W&biQO<&h|8)EI^_$yQcfbC$)+ugVia8WJ{l85d*@Ti!G-'
    'YK(!)yooN%G%A`>p1=H)k8Bxi{zP3=KK0$k>~Y*DCWJQkNE8!dk#wf&X1!J=X>6+qciRYk^%O&b4E&DR!-~Ymi-'
    '=%$jA_vSW=q*S@_b+O_grL-'
    '*Qh*Ic_6uRc2Z{kwGl@9YWLpMHA(ZXdx{i0h6)S$3b>acak}9oKfen|Wa8$1!j0d}^9!0sYKmUe+dMUXSLU^*#qH`Pa|aNw2L1`|'
    '|FWEud5*{i~5~JE#2V3ZA$Kxent}tgAU(kabPQWm#8txH#+jtV^`6azZT&LV}9xe14v;0C;(#ZEEE5fuW0Xv|*3?o7@7!m8@mRw8'
    'N1y`e>z$vQ?(~`t~39znXzlx)Ua751eBmu?vh@c<h37EL3&@vkTj~;O&LbE|7NN+zYB*XwL=MF3fhpwhOsk;O)Y10s<Q-'
    'w5rK`{T4y82);{0&{lwT;!zVzn3-kf^C?!zQt0XhcL<lAH6k1Aq7haqgMMIDnCZqwqVNPF^EpnVWMEjjK!(?Q@-'
    '&6lncc=nDxe%7$gqGaVA$7t@(7KfL>`Kxu2J8G!pTCR(F6<&#YmS;P~vEFjsYN*7C<;6@X8ZO)WZV977CxD%BG;4R){U?S3xYe2t'
    '@4BUn~!BvhzeyF~J?#cWq^M3ab+!>{|pPW{?_WGpMS_)HDRCL8z{}0L2btn?T@*z;}X?&0IKum;bRcJI-eLKl-oNKi$4PCm1DLhk'
    '*S8NAW0@kTarTWw#A8V@`<hv+i|ILgR*c4<|rmBPQi1>zn|Q69YL_D8CohhCva&Fx!nZTj|VUveDt9A^=(}mjchqZrstJPS^8{)*'
    '~l8odtGCpqlfb%Be)wE_*fl(HXXrcIVknJv;jx1bcAUL1PD#9b|U!*+FRss~yC4aN9v|CWD<M$K<h-%1$;r3C-'
    'lRllGX*c9NUPe>ep?4m`hly<5jUQ8j+LA8OyFG$AbWx(E0y9&e&9vXr)=mDO!%C6DYPc4KuyF6rPhCeOGZ?H}nJIi54V5jzizfzs'
    'x9&ajK}>V=xo7&B(R9N3}1e6g`Z2AcTY?SJ2&i(GY_(Wa{6m}^vXj&Q_W48UBb#UNDm>CDNi-v_oI<DufrqRrhW$nM5?<Jkx2V8w'
    'MhJCFO<P82d1TG)`=FT_~{j(MiTi|(QA=b{)8?K-%afSm{D9p?C0T%*$D+^I8tUfrDU<;mQ%bJosfJID9jw?5(Y71oEGzGeFy>x-'
    '<9vcAjuH0$fE4>Z2f`pn(G$N9ydU+(jZYJk$eJ-+_!-{+XY7Gfk;)|erJA7@_jExzt{AkvBzE6lC3S^%V|qc8l-'
    'efpU<by#fXnajw;RM-'
    'u>^ERIuyw2KIX2>_~yvxkp`nJy9#%?~~Jg6doD;S5&?r?lI1Y||$N8?jDhUvFG&kxsF!cNGHF+29oF=@xD9m95P+cD4QBxO)K-'
    'm}d11f{*&8N{1~r?tV1D@a6`emVTZ7yBr_XIm@x_>Z6Oo~+VLK?hTzUJ^oCoTLq?tXE49IBif540tTB$64_JT2R56L4I6#_yh%p!'
    'YV^Qp}~26flk}tX$tn1IAtx=>jX_^DNWC3h`4@>p(c8`fRT$QsD&AM&~uKJBrdP!H476w>+}R?RARla^~%OuTQ7cickA`-'
    'YG79hyLy;ag}HLB_Jz;E>Iaan-lt$|5D6#e?>fPy<Mbjr<b&7Y>9Oqj{-'
    'X+{>w6pQI6W3PD#z&V6C%x#&U`@th@LqJwli}L9Jy)Es(|0(^)#zwK*L#>``}ng^JJyrnQNr)v3HhDY;gjc3;6ueg7MK^$?(-'
    'ZEf?5j1h%}umL1q~1XHG9%NLHa23zi6%OGrdge{w}<rLOtHJ(%XMVe~`x7qYPydUh5CGdE-'
    '=pEJw=R1U^!W7!GyxN1Iv_O<c>v>FC=U4j#mab<VIXBo%N6{>=*1AO9HO`vk70*`mAj?fS(zrIJbJW?<c#KjzdhMt-qutJeV|LhC'
    'V`kGa%S=pn#Cm58Xk)`2Gn!b^#+WwtJYrI_fju_1cEf8o!ghmfH_moLZ8qA4_k$};r)4Zqz}iyK4lD^TUY?<=s<Ke2Q`f`F433#T'
    'Gh~{HsJI;kT3#uqLXAD7e#RJJC166ieO=`^tjZ-'
    '_!<vH!r_<lR*)goeQ~YL%f(zrgK^pq|^dcvfhNak;EEtxh;$*L|tQMQ?f)r_ExbSaTZC&R5U^*Q(0Ul`<Kw|q=94n`isN$SZ5`~4'
    'L3>RHrMZ2SV%c=T%RBYvC+bS(vy=AMqY_*rE0y~O4ck$;RP>p=_&5NB}_hvu;I0A*;5pq7!6gpY|a`>I9Sg6D1-'
    'eFv)ADOlj#_9BHQP?L3x{4Jq5wj42Xe|6(_2mb>o|)&qBNWAc6}D5nS6DS1rXR10_X<ne13EW!^UmuVPd>6;eVWbw>)U_by}H}fy'
    'r>|`rf`GR{-QY=Lx>DdU>GW0WLy45yhfub%9KvKuDV5sOwuaMHzb$`AJS#keU(aSV`7s545tOyif7b2kt`SMF-<Jfq|-'
    '%~o`u9nm?uy}!5fn=0AMMcn33E&Rq=V}o9snpm2Th&GO)l%4QIfWGWn;5iz4k3fKIuKoxR+UI}`XY7I$L_K{;r~s=*R&+*>E%SiP'
    'y_Ss&YoI%WF&4GHN+8stV~RO5@=Bztx@Er{OA-'
    '_$Pky6Xu=w8HGH<51%HhMe1~z(3u+xqW>9>*mfKAKQ#dQbr((^Yn~3RHS~ReHu6t2jR>OY4%1Tz)hPhgxA%mt7(`W40P8M&^}1Np'
    'rRmSr`|}sH~O=Y2XL$zZPFNCEkVYpF%w!7$)Fo%g?YVB7Y$*&>0TUn%N&lqdvR3x8z8<jf@uKU$v{ZqR}>mR%{rsHs85R4tQ!Vm_'
    'J+c+C@s<rWB=5_+KdCi?!};stCJB8=q!#u{u!#=06Nboa_deEYyJkvR+%U;$Dg$-'
    'Gu$*X!d3QJ!VmYGHo4}@Xm!3>zab?6F!XJTCBz#5Y<C~qA@ltgYsfU4GX4G^kGGa?27CCC=-W(TrrkTutgc-'
    '&ljsdHw6<}zim<Uy-'
    'r1%W2AH}>v1XxTy2|c*77q<@bw%rBFN;YOg3P1?=v9jhaCHfEq<HN(O@#LZX*mS6euB?<JpriX@sJ8TKG#AIcz59mi_0Qnb+GeXY'
    '294SvOs2{7jTngCkh}XZZb!L9wZS-<;cx66-b%*ga%ZG=G?p|=zcG<P`~IN-Fyc^y&dKo6P(og<yH}ZtxP;URTL@#UTzKjeci*(A'
    '~W`mQ<QC0MO@8y@UR<xx3A}eO|TIV#`lc+TfR?U_eZrM3FJK5mVT(B{rOw8`CDB8!TD}MWXu_M#M~vwEQ2Jwz@F2^Q!$oxFU$6@8'
    'z!35c*qQ%0W_p?i0&bHPBsE&s(h9SUi4r<?DO3U0te^C)Yvf&vse;41uY^+D)}1=L8cj{&z-'
    '(td=q77=x*}TwdnJumJ`~p$v7<Q#*A|_E^j+R;~uTkG_KS*SmSn$GoG&EI12r0oiG<$b^G;$tuUpE%E;y}$77wMah1k_8n<ekt#Q'
    'FmTPn*NuU0i}ZF=D7m(^SFc(?&VVwC;KLI*d*DgFjTXc@@wjyVj)6WuV*G^mITfewlYL1Uv&M$$$%mw~?M6were4E$im;W}SE;n%'
    '3x5s3q)jxdnKUUJ7hNCl?Jg+mgdO~DPcB+Wj|FoTmRDub1rzjiIuNudy8fr_uFH*Jc%^c&L5qfTAsXs9-'
    'oS^P9{!wlWn$H#VHSD!m8DD=_$U*B1>Chq-'
    '*i`ZJxNWF3fGP&cTbZU~ZJN_)drYD^`%JQn@{Gf+IL(1zB1wbzrlk6Z)QBMt;=(So*1#jIGx~?xKD|$VqPAJ35R1Q5Lw+8fp+%h<'
    '<mZ9nWsR}+<tns_+e(;^@dznUYljD?s8^xpRNjc5*3aPP)$e`zn^ngyhth^qitL>=<51k-'
    'R7d0WZNV5L4pewu(z#Q3f)VsTE|9`ew)}mz}`0V}L*SC+qS(m{E-OQ7R*R|f*dTFn*P%){w`V<USu2vb-'
    'I$#BK7|*=krCH>uA%56iE56eN(dwy><wP$UQ(g0EjypRB&#}43tR2gCj3ZUT?_%;3z)(&{U1ypLpw;1+*2+ab3HCWFJ-'
    '9OJ+p&J+*;xUbFZRC^@2~FJZGN(DezdDE4yyb&uO9ws^gX!VCew+>l5LlAyTse2--'
    'HA<R5(Hi8(P?q;|xV?h+;#R9n#oP$A&;>XtY8m8%iA^mJPkCLcT1`3O%1Cjuaf%w__*H9G&CtC9RqY({8pSzWM6=wf-'
    'ivS^VbV=UbCp8G#Sq$lKjw`n|Z(#*;^!ISVJ;><H1E^T5qZOe3OLqT<6VY<?6A5)xvwgzFAF9|yaMotlLfV-'
    'abvxwfq5=qP6@xg``fwCMq$VLPwS(VJD&F){*tXR=oFdyAGaPj&dr{lZ-Qx0f*9!+Mp&+gLATV@MlY+L+VCqBcf7Vpki}o)c#e3_'
    'D=#K(YhO4!m<fY788d2j8thmC_-0`tGOq=dc=mHnIwKdaqrp*~^+8?%wyB-LMS@O#orSiog(rSA${{)O(Xa9F-'
    'cB4M3qrV?aJU1BH18xb&v>)$|~f;lyChgm1>Z)BK8~S^m16UO1Q_-u=^R8aZZ&OkQRzmcRjL2r`39ID^KdHg(lZ+}N$YY0CX-'
    '=7sHNn2+0^Y#IUwrTjHa1SX&m7o$X*Q;yOM08%r@1?8T~v5r5(J|1P^02osbPv15_(>B_t->z^k#Avjtetq{~M-q-'
    '8>M@eWTqJ{{HOHu?(ho$knU#YkHDA*<wt2Vx#^yWh*H!+0mwHl7+HUx9HO}_&+Kt8eIs?4{h;at51JkX)_v!~>>8Iaswq2{ccK3L'
    '>?HvQ5vZWjNs14xHuzm*nW(#m`4Ayqx*hFMjCQ?9+SApN9H0ntG-'
    '%y$bxlC?Z0HQ^KAmt#q(}~CfH3{1V?Vyej(}tdBNNPjX9m3ks)`q+$6t*Gq5jxwD+J@TmIRUm`_c&c|lZTYy4^Kx?ACw0wL0dq8K'
    ')7A>$aG<47~qo8FdbLDc5S|}?LD3lr-'
    '@d^Xz@E`iqeu+W!9TUmRxu_a*vJ)+o&ZsB3J6XfMK+e$#;BUi%V>dP8T~8U9H@}Wij!#EMnmKFqB`lEMbCnL!AfcBv9sIjlr{o!V'
    'sm{5{mb4uCV@$L{#Ir<9fTQ+tuDi0VX=IQNs~U*eJtBA7@n30Tp6Kn7|N*X)M*`ikbu>$Yd`8s6;lvCR(wnWh?NAQ&yr0oI<@)-'
    '48M~J%5$=PY>)tDwTQc%=clTqNn}`R(@ZUh06GrzV45*)rJSH_ctG}&6e$zKR@2x{kZeO;u0uELZU{I39}6<k4W*YRn^<mo{6nE?'
    '`Ip3L7K%k5&Nscqk1eXbyj|NNxzY}*!=Fx7iR<7hBXatJL2dd+i_?>3AM(B9MRyx86KByB2C7NhIvoP;#Tl8d;{)^Cs0JJXrRiDi'
    '+@3#5|ReM<QmANwV`5XnVbt<DXoEn@XBd<s(_XvtX{_72BB#vc1vsm^IAj?Dg2CckmO18P5uZRBxhE+@|n5mw<<#5qBB>8z!V|Q6'
    'N~0_Qm1yvlPjS~(3j_+3Ypoq;;k^LQ;I!vkW0Kd3RibboRgn@pXc{*V$SaNqS^BVuIzJUi-WP$qlS{yQk5Qu<Mz<p9H!et_T%u~9'
    '?ILpdV7d(5BKe%{{{n4?}|*_^Lmor34b?BM@_8VJ*l6w^uvbTbYiE!MPiq@86783inPr!Ql)9Adumz0ed<(dywoTRjYHT&6jz&$B'
    'J5~T<APg6&Iuvprb1TMIeR8MdZ0#E6p}AZO#`9;-'
    'Jaj0o%2M1u`e)=2JI@(?gIb}X(GdXlU<&i@1N)X8xLS{0v11D@lq#_YU8VZ7lU;<w8JUcRmQG9O=KcjS$j>2=H$4%1Vs6f6v&i=s'
    'uLJWXUNGIpEx?}0Ig$O?{=hXpZ{rBV>HXH|HH8p%+pP7D1!9>hi9-J!+H|yVY0j>Q}0O#S4wlqql$rra_mtk4NA7hIg-'
    'd|0}S9(o69a!+D&NV%sNEh1WjmjIVO`Tmu%LhQc|6ivU;Yqi!g@kI!F0#lOrek&0kmW)D1-'
    'D<Hv{Fcczh*ShQHBBkySQktR=R^Or|nGb+<lX9Iff6&ZVY{cXneK68+=t1?4*<~5f+=`|==J+DVSv*>h#loZ5MjJT!EJSgKj(g67'
    '^)COVP%*7VbV(7cnS;l7G)brGZ&n$YMjAusVwZn`#$p`ME&REjS63KQ7ddvKl*z_$`aq+lbr5UEoS!_xNQZRg7$DV805zo)-'
    'dJyeKH?~K+vCG?RL!Kn>en0f)KQpkQVqrt~@BV%Fc$~?Fd3q78jLF_9ore|s5W^mB*h7z|mvif$Dn*4nbEm{o@d!J_eMGLE7*!hl'
    '{$R3{bKv?ppcD2{em>I|<!_5NVE825!}o8n_jj=~;6aXEpWO}GUE*q!BNz1j|J*4utDp7$|J?oj!^8W>*Q=d9Ht}}9bM6z@?$PWi'
    '3(pdp1S7bu9)p-'
    'PK>G>D7VOjK8)#P!;Lz*)_do9!iUees7dm#U>)p)nnYW01<0t_Oy}V;iV9Hkz??J91JQo!o5QfUGlkX`1kvRxzgd_1fp!Rr&GM*6'
    '4?)oTpe*VcWcD6)rckh1U(BIf8KFf+*e6aJL`|-6)H+y%pqc<&Q-p{=C{+2)ZSfyt8vGepBgJ!)B-'
    '|S?q+ZqbN*>m^Dckf^C;_g%@RMKzFo22TFHZ?*Jgy>dO;3RIJ19frwVm(W&O8{F@YF+`u&>abi>I1GjMPrEv1%ojPb`~3*bab%3r'
    '`om4puP^#;uY7ks;cz2kvcj~k*LQ#UIb;S&I+Yrx3$wr43>ZpPb5JFiaar0fQUBLydt?o^mKqyRE;7-'
    '%dneR<kW^hmnKHW2)YuJ@rWj;?RC$rQ84X)CQ83vuG`k?fBVbr{Q`U@RmT}Mfb+9WbJ%9G&G)2PZFAdhSl#oa+je)_Za%wz4GTM5'
    'j$venmmPL?IG)4QDHKa}W<v`8wka!=xUujV@0Jxk40~pLhNP0yJqdD2bzRTOwp>%sxt$f_M$OkPxr5TA%)&lK8?Gsiuehhp%?**!'
    'jL}^XK-lB?GvrOZFY?8C9Yd|}4S6E9D2FKv!q~r(drFXga@v5#`MtbOGH8?zC2jr+?ujZRa_GB>_#SQ8Re)&5)mbL<e2aDlTPAa7'
    'ql?5Njb_Fvh@c^|K;<lW*aQYxKn)Y}`J>G9G6S7$z%a-'
    '+jY3?Jkd=gcaU8_)j58pop^e<8u4eh5I?eeG$HMXPX34O}U0>e)>)FS*Z|+{%gNlxWlwgzc9mQtjQiYg7gM@jSVg?|Z>PT-;wXp-'
    'SOlk9ulgI$t!4BOGDk*ksh5}$*9T@2V_*ciqV%kuw)IF3Bj}TN??{h%P%}%Z#^pbBLetvlS?DJobHL^p1XQ&siq+ka{;}FFS*AIe'
    'a6-;U!DDP=ETpyj#6ZPxI&@zAf@<m5PAHWwf{(!2-'
    'R|^0+PG#g_dnqRORF`^kPgLd|dt&pP@lZ6)$g^Glk(ZQmPmtQx4^TcCO_spV4>Wkk&T3o__~Eo(Zas7SK$M<y!bACX5q5w*{vhB@'
    'hd1kp^@sNFWm82o7uj7J(H&(?)T}nozkV!&MQn8a^#_od1XW4Lnaq4pmiYBG7$|m}F?f)-4^Trh&pF2Y%RT0EI>-'
    'FWyIVVzI}#5u8KikfVQ>U0za!ZcQK;0%8PrW2#6*`pnl7S1r-'
    'O)L*jMwy5AAy@{x;)!!!xgs!90y9jOzeyL<r<|fD|Ldj61Ng5u^hh)W;FkH63F05t-'
    ';=hs(xH<8#0~(cu!}ILLb5;WQ$Ou{&fVV#JUDkR&2(n9oUg=2%-I$}T%)+GCgP*Ka|xJz};~vOPJpl}A&K1Xl0-'
    'uCZ2hB<~`sYdZ3m5sWV#1>56$BkoDF9Z;klQHj(+nh+uSIqZh6>d#FdU8AYu9~@?2IEWlsh=(HB5jx1<<EXm5><Sx`47wLFv2i&T'
    '8a@(@l`!nF_>N8;_e8uLuaCJmp5vB{=c5uKW;QPWb}Yml*~bW;uMPxGgmzzt&PN<j4ZP=g=MH<!+la!Ij=&&t&f{D*LbAI9F&k0p'
    '(UHNAsA%f|X2g=@o@r;e@QmkVxbSfu?SRwb$f=D=y@=8n)3zth@!REYV|jveyfqB94avFa4E1FPwmm{es$-'
    'WGAz{~%+>9tT?VinsxiE4RXtt|q!Ri{JGTuQ<FkbB%KiG^#l*Dupf@nB6b_<$e9I&E`u4f`<8C{xTd%Q!yJ$#?>d=43>-'
    '{QP>&&~V41TpdT!(p^}L(OkQHE2T`C?fc5NX<l?d^DsyqS&21CKYUmEJtKm+c;c;ecg|OrC|@2So9;RI2%Z&II&yY6T6|}DkAIOK'
    't2^CnQF7_1XfwMY)sln_E<U#vd4}kH<C1&_wfBGpo~DSA)`FLk#?Q!pnE{346eW!<}<JBWRK?a2YcXU!=WIJHSLj&Y1n^89FaC`-'
    'J{3%g7G#YwbY>D8660kJ;k6qo|z>K9dSM59x~@f+!L0KKJsu(06sNrb|cQ(8_EPDvM9rj5~QB@v)u~b$F1vOkqvu<KUu#OI^PqzJ'
    'K))G$kGH*AvcOd1D!zT-_Xe>jP<*-'
    'zlyF`unaRqsu%+vHra$T#Hky`35BZ3KHOlBF@_idyrL~uiE$U$6tMOflLdm^752~<NBaOyJH)IV#&Cro))?m$zXr)QLkLKdwKN5<'
    '1MCjbtjS6q8rjhCjo|TY42XtjhFzhb)y1kFz_mK<EE4UA>m=Gv62B$^cc@A1?-'
    'at$Vt)_dC2Zj18=71RWZ!Yx0Kx^}gj((r*ABSeAfDdAbnamXFrXI+YBz?-'
    'fXFn8gjKMr<Fqw^F027&6Cgd;Pyi7Mnbgt0h3|lG2QOj6@p3>NUjsy7+<!eEybToWZV<5u5V2@Dp$d?*YZb~`y53}u`@8PHp5NGR'
    '@G}5RQY^kvg9<>TR@oO3&unVXfa_uQ1@<|k-'
    '5l%$yRGNo9T1=dXuURoFe!lE5Qqf8+!{5vWK#?sV+ny*fRIdUXcNHg8Ug}cr!E4(c@1n#0YI~1H~jAP{ynPSJM4h|EwIxZ8#t-'
    'cH-alRfGfFSb2{25ujjyTLk}aM61AanEPw)T+MpUo02HuZw_eo09(G5cj(cW*1=w|t8El*bgh?8hs{+tl4X367psv<2H-QW5j$<-'
    'wk(&bXW07kb+ucRYJBP*6qpc$Bj5e%TPy^cEV^MTy^Q47#_=m2=lEU}hal1D9w|i~}Jr;ZX7OGl0(t-'
    '489c9@8P^^w*Y=EFnN1jkyNssY{v~fqqTiZ<}5QiVWY@B=!UwwT`VBCQqcx10G8{5!;z#2zKvInOQ?8~>~Xr!b1nd?r62zdm{PKS'
    'On*Q^dQ#~2VC$PW6gu@3TgvDV|nxNA-1-'
    '#V@J4)4!3H|e_~@_HSo^fBhu4kP%Eurq>kUattIJ=)D9;C2Y47>F}q8i92{pCX7sY5V9e2HaWwu0R}`CFA}En?ZcSSc<T_#vV5+4'
    'TXUbw2iHE1B3Ml^Jv&(j$lKA%}nDa3bX-D8wt$8q5GwcN8^SHr}quXoCt)+@DBy;Q*ph|xCJ~jigS<{<YuNJSr>sC8TT-'
    'D>iAp6GyK~&V;Cd@BTy*~Y-'
    '$lm6#Bgw=>xN3tq!}+*o^TxkR=U=%@OQht@5|1jL{V<I{5ayY{W2uf)HIc)kp%y64x(}``dF9a~`KQUn~T#Pd3N;c>nDA?c0ACI('
    'qo2F=7^TCnUzlr2yVhN(7RYxlFmhK$$-ffdwy#z$mKcK?xp3EEQZ6UHOtVMEDszc}>@Eou_-NbjI5Qo{xXJe{1wD^CZ_>(jer`Vq'
    '`+TF;sgsl2xEWy@@>>Q7HMefH!U|p_SdFRFrVtOTnlSi-'
    'B4(^II=pJSEhsLbUO_hfSVW)(`Nzi$oi0m<1JO(!k>|a`3hm;qR+XS;_O-RM|pmc@~yLaMM=8HV@$sD_daX46Mw-'
    'A%AenB5b(?E2CiK6|C&SA;(~48jO5{m36Rk4^{@^kcTj`5mrv(keRUZ6I+(T%2k{)7DnE}%3fGGj3+V~OFrX})v$6KMux-'
    '6a~!fAM$W^^d>ry0Ru;s_g;*JpLteznj#xPoD^p_BON^#TorRp-'
    'K~nz&n}p8TKC<GyVvB%c+y*n=U_s{%+AFA_HE65QxZ52ODJotmH3X7`5wG|0XIWu6>gyW@8;%MaKr4s=8p^wRl@^Z<iyN8Ios;NP'
    'SHV~#4-sv02BEg9@#M;RdEuh-'
    'Z+hp^*bb3&Q5nqe&Q)NCR*JwK0p8hZ;I}o{3+$*VKQ)i6{h=<B(Mz&AN{7CZ)m^fBOh%{4>Ng#_PF^@yhwk9fS41yOeyc`~p-'
    '|SYPdZt#FVqrufP_$ue$Vr_$fOOv7iJvB^F4;t#Cx_-'
    ')`_C7D|6u%u5;LN$}W*t3s|!8Tcp|?cGFQGzh%iZQB{L0eJl$%*odYFCQuVA;(el#V<J5^I9+vr;&+i$I_r0f2&QFcW?|q&Gv5t('
    '$jtVcd{qJWSF!asf@P2#Z*i&$IJ^T{(;eP3h-YeKZK&4L=R`-@MZ+>ncKk-'
    'n2X|k{EKtRcSq}=4k8H?f${!A_O3_a19HRe5a_vfyq%86AhP90X<!xOrT1T^3{7;p<t)6$P>RGittHNj1`HX6xRr5Pk{;c|+)mF8'
    'dt5%Ek)M#BYj8>lUkZrVbj#lQ;%0F6JNGlg<WhAY<<Oi~odCG)tnMx~PX;gr$lEV{)hpqfz6(NjLgjJ9@lqD>azh%_7O#6m`-'
    '!k(*QNY;B7?wWY(8*hx`GbDm($ZVHdP8Gx>Fp2NdrOCJ6h*Ak$e}=Dlt~W75~E~tD4bZrdQ0AINWBl<Y0G(ga^Y@{T+5wnIdwne+'
    'ReIW^QKxpRl~Dt`Bx8KR?F9Fcw8;N>kd;7y!qc&xcxs|@0JAl{$HCEl6k`6jn+ZwaBgJ7=i*YPgNk{{af~RTYl08E;1N}Ugd80mX'
    '`$0@BIc{l&GV15`R~^DCN^`z`}w=uHya-xozROLL~3z-mek-NJFp}OmK?#7CNRzbrjNd!_0aV11T=z*%p;?q=dg4*CV@f&D!-'
    'g!h#VOtXK`y020{R*mo8>bNyyvDq9ODzGOU6(r?SvEIkjEuL1hk%CxJ)-'
    'b;;Za1mNk(U>efm?htyJ;8kSwbE<3XX2l;U9Zp63Zj&R8^C9E(S#=!CcI%x<Fpw5o>bR$h|95<Q6GJNN`Si}o33DG+6F9zc7H{d>'
    '<AkVW^eHzB5q-VjE##zQ@e!4_{3NPy6RaB;=LO*<(*)B(Im<)oUieBDUInkeC8RCS`{}3ru7qPundy%>W-'
    'Rv8VnPqBsKt<4Y^lYZS}dx?s9NmmnhP&qjK*~$2+bs@3=^R{aaP05a(?6fu7VFSYQ(6?kmfxxNzbx~YfsPT{xuRUy?*z432v33^q'
    'RxOlofnI5c4@JMH$V`dnV#G&ylEVg(}1?@%XH9tg|3s|JG5j`sHGS54H&4le-'
    '~;{*MhQ&Sb>f^{Te;(3B&ZBE`TW=UHo6(cy5&bz*~2PMz_Q;iguhkb_El2idY}m{ARiP-'
    'k>$zJZ<@d$%?@H<U?7+*?#qjT^|`hr|wK==Q5$T>wYboP1MMRW_y%+4A5uMfK-'
    'a1^4>1qbBc9o2)IEEYA0D@88|MdiKTr+t;rie%^?`#2R?_yFjW9Z8CtT4`5ILM<EbI#y>$Hp%FE=5K%AEs1+XD()Rp`*~tEvNclH'
    'LcS5<2%;DY93<-'
    '2mP=6j*J3BU!V36QIpt%CxJ<XE!)YRPx&@fbIXMxu$ABKu+z|x=zu&#nhG2kjHxjS%iWtx#a?{Nc4><exXH(~;&0y(eL%laT37O?'
    'CUjQkDL2kBi%)Mvyg<S>K)AB(J!3npzA&eTb!<)j)reqtOp%Z$Vg&-Mk^6WbSLPy@x6s79LrbOGWzHI-gBe7qyW9?^eb@v>$UoUY'
    '9$0EkK!FMK?}H$>J!i~(@t-'
    'SbCe@$E+aSvu0se>_ot0Dp~~>>8}diGdM2fuRA!#R(O#8L&j)>3~p3d2E>h@=D+X$HpKbQwN|`!X6W$bON3VJAnkY>5LACpUr4Xg'
    'h&~a0NY&vB@)=EM`({5z$SV%b`p*1buY+_cmrPt4G8wH5gk0=A9R2{UVgg49+u<w-'
    '*=Bc+}{7Up%CXfJ3Q|$Pizb6I_O~QB(aZvIr|c4sbrhf;-v786Ikp(ot-'
    '8zJ`3+jNvlu*vJ$LCVToI;D|9GIb(BrP4e9T~;C4}VZ<=mP-)(8VPrC0-'
    '18(TS4_aSKg=;BtPwHGtsk^CmEd{To<~=EUm)t>^atD3ALl7NrR(LdNhCvCw`{m_}lYiLqp<AAGTPJAwhb=F0JwABz7_a9ai^Zp3'
    't(CVl%M|hO_}Y>uFVOWGRo*MpoJE^SJoG4HWtO*~(6y;LYCZytn_wL9IL0e1hM^com}PJdFVCR+XsIVHXj|5{xa|qsL$>Ekk)|!)'
    'Jc>HAGTa$9GvyWEn1$yqKBxkW^r32#qnP5eO=4)no3DSme{=uKFZXZn7Akh6*TPM3R(Ks*xxlO|cQ?eaaO20!EO#;B8f2y{5F@ky'
    '_T`I4yr^R`7`RZ!95KaWDN~O_VQk4-'
    ';z<(k!2z*DT5E_1tm`<e$6;<mq#BsAB`C%Fl|Bs2%kOs>$St5KJhrIV8wDN+peQg9jfA{w0DQlJNI7`EC=eUis|ksM8s2gJdJejh'
    '2(SQ^j)r2v;5RaCJg3eN0FlG|0OSwZKt8V=V_<F>`%b+ZQ8?JIs1Z@**TAV5h?F8a7<-'
    'XM$g#(1D51#AX(Q(oc(?&Y&4B$!!wL~RCGH)L`@Gsp?RGUH#=TmdFePl7n$8fBFva`{gj^At#FLQ-G_gy9CXMSw31Xfh#^>hw*N<'
    '`2(U@UH#<~HsA+6;mY*K+<a-'
    'UgP(1|M901_Bwml1!=`{#4oyw37YYQm!x$N1*;E=}b*EIqDc2>_QMd&3h0re}7&vzyOk)}S}d6OZe}Wd*!L*7=GjHjIgro);!?+`'
    '~i*zbnHY_X86Gtf22qx+G~umzjZXRlghOX=#MFmW^HOYUhIM?YU`xb_RPdDODc8@HKr1j#`KpmyHu+mvv7?Z%6!X$B6LC0tJ`#V|'
    'xB@9{hoz`Ic}Kkz!Hm($gjqlj_o(pFr90jECbMgoTYLdO4n~=Ww3%`C+orqC~4X&KaQO)bs1z4idq?FNEwB1sW2;+c&qr{b~TRNI'
    '{0stu{Q~9<(Wycr7^o3e2z$<B{PG$Zjwr9uOu~;3Wd;w<}l>0<(bFrUaZURj{82WQZz)<A5-U$F2b@{JdUPhCU#qsSWQF_)Oq@u-'
    'UJ~VgYMW!Gazlv-_AY%#wnveLe>smnvk$o8c6zqA(|*#;jI)Q?D$3k(V{?GdvJqF6oTa!6s0(EgSBO$6=7i3W(<jHVr&l!Z8Y8x)'
    'G?v<0lV*S|sQb-'
    'V5{>4Qb&(5H0FI0}%HO>D&NWu?88hK)^1}q5~?O=HFs{q9}T3I&)@2d%OeRIZse&n4s9vc|7i6XW%H4;_XQFHHx~gZ!c)jIKie6h'
    '2r_JmL~y1ijJSsvL_OR=h$87kA`$T2VX<T9|-V`Y-'
    'h9;Qcd%BF*pK2tE<0`^4={_<hm{IeSH7+?tV{}rjOt7kK>!pZ(VI*+vaGqvn@IBvTdiM#^|r>9ji04VBfxZ_@@>7m=v?kDp#09vS'
    'sBx*m^CC@5!vX8CNYMf~}ahmGrj4-'
    'd5h*ihNtC?|#3s|44G5$?x=Gb^d>RzFH?F(}VwU|MsZN2Qalb%f>Wj097)O(Mc3z82iA~#7cVYN}aBDZnMdSnzPvBvCVE`Kh0EN7'
    '$dEa-'
    'g~UJD2(D0Pz#aaM+)*Ee_)QJ2M#*O%7lYJk{y*U3QpXRL^%Z9ZU%;{BvFIlhr_(;#ETWjR=<g6Drb>L7Um6xiT%Al#XyWih!GCia'
    'w0}#B%>vx7`gmSO5$Lu!>sz@M4Cg-4hSN-Nu*vGPAz%S(UzMu8Ee^D=gioGnl7F*<MtnxNF|6)zFK~?#Zzv{<}Dqvq3pF(z6Zsxr'
    'T(>)z?Lf5QV3gWVM94=sfZ7XVoP0o@<4BX=qf(FJWpZ7A>Cz@x};6cJ>b?!KaGtBz*{0%@8bQ)lXl%Oup3@>!`5y%+zqq)=6g3R@'
    'T<)a0NzgX1lx%p|NHL8pR9Mo9~(jSgLTmmx*M8zL;h|k;SEu|p^x9B@`h^uB%sd+7d@NGG~jMl+uBDj*xs?dW_#1JfLnHOLmF<l#'
    '4X486Jp547im}|4{piDIB9q&4Lhabtn9zXZ@Jq4D7pXU^UY0avYMYh-oJaidnyq&;8-iULe{Q6S-'
    'U#+7k#pPVQ*D{6ZQ=nln%s90D=vXlZgFA1&dY19&Ip(;iRpR>8fi#(jjP4uxANiBTLxhbR;}F_CyJZoP<3TlO<96uYwab<|fE+7B'
    'DBtaK`Ao_@a9fo>`Q?7{A5+T}MKNd%%t)O3<FG5DwUp<#O-^=#WBzSKY&X8Pwt&-`~icjW)EM@|UkSKfGmm`^)Vw=FA<-'
    '85qk}l+$@|T2<;$Bsx58mO427S-^EC`OMZRw%Y`)CLpQ-'
    '9z7M@Si<26<0g$nLR4I{xrd_FNNyBN6vDv?#!HBnN$i)>f;A72M#Vi8w(bDM5xhZAUxLC~1VF9`$ib4E@jgXmHXe}lMy5%?+y&Bu'
    'c;o;9Cb2IPicN;bMi$IiRo2o(BG?++EvnRnR2dF1^r*w?(QZzM-UF&W!5FP|<@YK|N~*XaSpGp$HPc@&UvwgoLE|~<EvksUyGu%3'
    'j`|6wQ|YRj51|7)PoG&w;&uAZ7iz{%N@$LkYk1~*IV3|_zd~B4){}^_3x2EMeX?ptNHJ>O`PySq8j_=f^pOes7|JO^%CiyHM0i~#'
    ')DGL@iXTHr(a8AC!T~}rQ`E=`tGBykL*w)LyGU;AcQ~nH{=T!DmMZ4<@%Hum+XW1XP$mTx!JJbu&hokN90e6BtBXvy0WTYw!59Qb'
    '&m*&wx}J4Cz#e5S9rvKj5@AbBEJqwW%7}#}g7-Wkc^Hw*K-KBGPJ6iYhy^hs=8s4!Mr1t4bDBz4Vq(b(-'
    'XHH4fm}v$#k`J_j|jFiRFLC2{N6mDk5q0%b~WPkWxUU@QTB<DCx)z2oa;Ig`z%wO_6U)p$`QwqjNsWFC56{_v5+6M&9lwN$T011d'
    '-U(0E=9#_Htrt%``yo58?Xc}32{duB{8!F?n~lfno;7#&lhf`@QQ_7tWMQjX4I(Y%T*3iT0BHT5L1+ytI~aSb9KU}&g(Pt$HSinn'
    '>vnb1>@mQ=g|T)d|gKc2`iP?`HEIH;60`tlyMw?>$KuI*nCb}Hdi*dD$raN-<3_AtEk5TYatc|Lx0!>?T~Q4TdOp@4YG-PKDxG0Y'
    'rIjj7hB5VKykcLaNXgZ(~Jms93q=_7`&(HIXqVBu*U%)mIOu_P<+&H5wC@s4;>8RaNCT5V|((^){$sdZ}Rs2tNUjkJ>LFsDs={+)'
    'i#3|1=2Ftc(|&ZC1aX!J<Qk$NZ=6%gsJ38CHL$VE6^rmY7>G{u@QtMhutZ{jKiIP>ltxO!UCF~>lHH&yZ{jKnIjbFB%nj5Dsz#7E'
    'Nv>w79c_cT8^mHhLN6t_H0v`xZrRKj$)|iF16Z{bbTr2CIkim@)e|Z3FIq@h*^vXCOQgdB-SO=vKCYec+@=>oQ4d9?dr)Iq_9gQ@'
    'KEH%JwON-'
    '?(Hg7dvQ<W%r>6Dj*es0*wJK0nH_z{sI;Tij$%8y?Wi}i;mIu7v&YOTq@{f8D}MEjacb4`3&w!cnTMErQI(`a&&I<<uXgY=wg%F>'
    'u>1vexrLQZY&X}0zNX}E$Iy>+tfB_Bu<EJceHiPbW_8$Uswq38pv)?)LS|r&hakCOC$;9xxP$Vm9eej>7a^G?K*$u&o`c7p_3wXx'
    'V*T>raS-FZefIHhzgS&S>J<+7#Gc(wit>Y77$bJsS*r7y(Gv;1MN<Vl9YemzHzyY^HrNdRpk+S)w&^+E*lrS!_o-@MVAn|)-h-'
    'Z>@IGnXv)=h^jjuP;sx6^=(gwuwS-'
    'G4iZIH~n1oJNTy}J3n{T=7`?eDhjakf)lf6IW7qr)k*ui#ED|L^a9@zDaEWvdYS;^Fb(#~&XSfQKZ*$>e1x&lpfQJu89@u!HtD13'
    'cxWj7=bwPvlrD+Pe&35gG^lK7?zHpK(Hx;U{5N0oVyE<5EBX6PF8;hk2rP$WupX54qz2qMtTd!w}FcyU2x$N3M{13>{QR1&FX-wv'
    '+9jC+?p>1(R5a0IHc(FdYl12Ft{54~!EA30y@2BNvM^62;R|c#)8T^q^}<a^XOKvGQ=)9rq9L5i#RH?vb__#V$#19)xLN3md;X>?'
    '*gE0JNg*U{8_v1kq#<s+>fPBnZJL?m>~5O(d^p8*+aso5JhpyTYQM;Q$f~#ncyY7zAb2sQz-'
    '`c&l2jMXfk?0F!<(ky;UsB$39E1r0&{&Rtbn{B=#lavA$tg5Juqt0w6hZ;{wWl6E)o0cxBdIif$W-'
    'Ba`Ckn+>lzy0!V3+vLI$DOiQ_6IA7`~~gi)`~1uE^C)0eIiCp6kI46`W4rsYOKcfj^=BUv>8(<Ni}HN*#0L{jQ5pZ$fSJ)ZI8I$('
    'G4T<UzCoZDzr~c(w|Q0h|FEJjvBfmuDE<tmyc_z3(Im7U9z~_MvM;zsIhW6MTv8zLsFD7x~K!neGauY*Oc5PuNzfgGkmU7ebDfOG'
    'uq7D@$0vo+yw8RkzOVpBv_v^=^#s%tS_TAa`Lmjsep%{(~P>ttcU88+rLiEfA#NCh5n~Cq*6>)Uh9Y7%sBu&@ks3KbAS(qi$t!_W'
    'X(zCDxgHWD&I}-qOyX@v@J`*g3_f?fg^?8JqSFg4ezO86oWpSI+tBR>cCAGc^ARyOOe_Pt5zyd-'
    '(8+k<pU)M%gxd$iuL%}4Ft01Djm%<gBzmFKxrpB>g;t-g-uX+pTmytle!@N8Q!H!=!UCM=4K$xQkRYu%md<04@7aIsFh8peJP7GJ'
    'ZfcA`38S0aV6|3A@O*hI=R+!*qW1kXO_8UC(?UA-;;IasfcjCE8oK-GOwemsB9p$ax(7c$yZr+(YJ>wYm%yT&z8%0;!3QGv94#kq'
    'z_!x(;@!pcc1Ody1~PK`tGOuhhNNA(h;*@POA$ly#rKjhzI0pImH=xa;;Q0QLMfS(ZE!86ikAt@@XU2qI;a66cmo=fN(JUcd!%E*'
    '9kTSJ=(If?)RG9IB1tZ2W{$x2NvGQ_7d*!f|pRZBamaZ6YPfL95|tYETG(a0Pw9U&<-'
    'rB>0x2WGHG_Gf!GOU2@1L+@MKv|cK~{dG|Gt{;?{w{py7Z!06H1(TxJ5rIVEV)^Yh5Vrtxih-=_WTaez4{u*V0-'
    'v4TBru*VSgc;drjiy-W01qi9>SR{Zeg4;m?p~m0x+cU-wQJiZmxvcFb+p1zq8icVMTT-'
    '@Xnd1=Jkp<pFV|9<)qjcsk`;4iW#L6fCegDJ5`*#bsQNU?GKF1(<?bq7F8*`|mH}gt61wI1zvqiEt*TJPf_}Z*lv|Govnr%(n%C_'
    '~_dmbsJEe(EdJimST`S#7dMLaMOINEoE;$vChx!<=lGBsUzwrOLi%I?bS5a?Q-'
    'AFjoAo$XTF)piIRL&G+rX<X$S6FSBVYuBY2Ljd2%RrX~UK{}ZWCGO7SJ=p<4;CcX#@hxe6`|q}o?SSw9yvjkFP5giV`fB=HyVuQx'
    'pY6Raz)o?-'
    'd*i>cxHY8lxfewx&$v#U$@Sgbmy)e4Zu!_i!7ttuu_%FEC{V))G3Nk@1%Xrs=&RzlssLak79~h*y+h~{sxNZcr%jiQx=b8P1r#BS'
    '*l%4Y)0ylfz*SW2H}41F4TTUHwfrGY_Z<OXYl=(9x6GVIpzhLc!$Yt4Zy#;FUXy?L=3hsjuu;bTX7$O@-'
    'uPD3XJ>4U1GYtKKO6&|HkOhUq>p^PJE1Jtiv%1+Qqp%m2V<9LmImq~9BDr7+ui5u-'
    '44Lo=PL+s)k*?B{QCC(_SyBp&px|*{P*4KhkqLWq7gNbZDx;0EBa!^U=EQOD;{G-WvtkY6``@>G*-'
    '06irH9^8zX*WMR5+X9BaqJ<~!6G{PEqWagMT#%&e`a%28O9^*M(vV6)rd$nAXb$)4x+NrLa$i`ySh26G7^hbIW5tw?B<3Qq;YEzo'
    '9#+pM6Q5qdl1pR5GZ2hvEtBcD{aPFCImVB^)}l5LtolKkCn6czO?$7=M=pY{QV*~fo#_sjbq-rWEA?BTzjeS7!#gKeie<s|n&{3C'
    '^Ut0Hf8qphB_)tR>X(?*xt>Qx^))*tFy2MOp|J#4E6xm6-h^~kL%d8$oX70NvpOuO3l<}PI26V~54)etS6Y$-'
    'K$4O}OoX1xQ22YrzUVNjipAZ%3Wq(qn|z*OvXOOmS!+LqTdsjG&CASYd?EST4^|2f(0B(#&$PTKefll+|UTS3bzYpro|OxiCOlq}'
    'ic=*7d^cXw~^UOztUafpdGK6H;mD@|r4%dC`{l{h=4&lXui4q^hUAE;?<l`ZRltYbRcaJQ{(bK4iTk8IzqZ?Wz3#aG|{e)Rao!><'
    'qje6W*LY8|_APDiq}+N_4#huUs)AngHW2c8{}cA(k;YzMX(@OC0RnILQ8*a`JyqHTv~9pUL9!-sk@-'
    '+i|#2dgCm`R?)l?ft9US6F|)d-&n@^}|MhIK{PV>5as(gX#k`+zM&utwcw-RX!qw143p{dBP_0p{m@(JoE6-'
    'pM1LoaGKpNyuX&QZ{NS#@UN`0jbcuqkN9tH_p|bwft(ns2!V@KMMae6B~u7N!ol+%R)l!ziWh9(tAxb^r%+{)z!b9O_MHinhWfO)'
    '?4)E%5EUeW%YmFHg_Mt8i5J>Y$(hlJOuWp3KMLpuKvl*&cy)l@&GFr48lXv7J`m1ctL!P19Jnksrvky5r`A1<`w_<dh#wtM=U`SQ'
    'hX&(yE_IMXnD;mBaXR8}rwu1_vVrQ}t!wYwXN(R=PzFSA*k0#stZ(A+9QR!FdQmQzgDlO|2suM!cg5w=*fwRdQz<sZVpA_RC1X=H'
    'HictTJ7>ygRurB44Z9C<zrSxe_A_goUz6v5{a;C66MO'
)

HTML_TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Slack · Trade Network Atlas</title>
<style>
/* Editorial atlas — a restrained, publication-inspired layout.
   Intentional: empirical SVG colors, markup, data and interactions are unchanged. */
:root {
  --ink: #26302e;
  --muted: #656b63;
  --paper: #f9f8f4;
  --white: #fffefa;
  --line: #d3d5cc;
  --rule: #a4aaa1;
  --nav: #26302e;
  --accent: #8e3f30;
  --gold: #dda64b;
  --red: #c7634d;
  --blue: #497e9a;
  --purple: #7857a1;
  --serif: "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, "Times New Roman", serif;
  --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif;
  --mono: "SFMono-Regular", Consolas, "Liberation Mono", monospace;
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; background: var(--paper); }
body {
  margin: 0 auto;
  max-width: 1800px;
  min-height: 100vh;
  background: var(--paper);
  color: var(--ink);
  font: 14px/1.55 var(--sans);
  -webkit-font-smoothing: antialiased;
  font-variant-numeric: lining-nums;
}
button, select, input { font: inherit; }
button, select { cursor: pointer; }
button:focus-visible, select:focus-visible, input:focus-visible, a:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 3px;
}
a { color: var(--accent); text-decoration-thickness: 1px; text-underline-offset: 3px; text-decoration: none; }
a:hover { text-decoration: underline; }
h1, h2, h3, p { margin: 0; }
h1, h2 { font-family: var(--serif); font-weight: 500; letter-spacing: -.045em; }
h1 { font-size: clamp(36px, 4vw, 61px); line-height: 1.03; }
h2 { font-size: clamp(27px, 2.45vw, 39px); line-height: 1.12; }
h3 { font-family: var(--serif); font-size: 19px; font-weight: 600; line-height: 1.24; letter-spacing: -.02em; }
p { color: var(--muted); }
small, .small { font-size: 12px; color: var(--muted); }
.shell { max-width: 1600px; margin: auto; padding: 0 42px; }

/* Masthead: like the title page of a research report rather than a web hero. */
.hero {
  border-top: 5px solid var(--ink);
  border-bottom: 1px solid var(--rule);
  background: var(--paper);
  color: var(--ink);
  padding: 23px 0 26px;
}
.hero-inner { display: flex; align-items: flex-end; justify-content: space-between; gap: 36px; }
.hero-left { max-width: 960px; min-width: 0; }
.hero .kicker {
  color: var(--accent);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: .15em;
  text-transform: uppercase;
  margin-bottom: 13px;
}
.hero p {
  margin-top: 9px;
  color: #565d55;
  font-family: var(--serif);
  font-size: 16px;
  max-width: 850px;
}
.hero .meta {
  text-align: left;
  border-left: 1px solid var(--line);
  padding: 0 0 2px 23px;
  font-size: 11px;
  color: var(--muted);
  line-height: 1.75;
  min-width: 245px;
  max-width: 350px;
  flex: 0 0 auto;
}
.hero .meta > div { margin-bottom: 2px; }
.hero a { color: var(--accent); text-decoration: underline; text-underline-offset: 3px; }
.hero .period { font-family: var(--serif); font-size: 30px; color: var(--ink); letter-spacing: -.055em; line-height: 1.05; margin-bottom: 6px; }

/* Compact contents rail on large screens, a horizontally scrollable index on smaller ones. */
.nav-wrap { background: var(--paper); z-index: 20; position: sticky; top: 0; border-bottom: 1px solid var(--line); }
.tabs { display: flex; overflow-x: auto; gap: 0; scrollbar-width: thin; }
.tabs button {
  color: #686e65;
  background: transparent;
  border: 0;
  border-bottom: 2px solid transparent;
  padding: 15px 13px 13px;
  white-space: nowrap;
  font-size: 12px;
  font-weight: 550;
  text-align: left;
  transition: color .12s, background .12s;
}
.tabs button:hover { color: var(--ink); background: #eeeee7; }
.tabs button.active { color: var(--accent); border-bottom-color: var(--accent); font-weight: 700; background: transparent; }
.main { padding-top: 31px; padding-bottom: 42px; }
.page { display: none; }
.page.active { display: block; }
.section-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  flex-wrap: wrap;
  gap: 17px 24px;
  margin: 0 0 26px;
  padding: 0 0 17px;
  border-bottom: 1px solid var(--rule);
}
.section-head > div:first-child { flex: 1 1 355px; min-width: 0; }
.section-head p { margin-top: 8px; max-width: 790px; font-size: 13px; }
.controls { display: flex; align-items: flex-end; gap: 11px 15px; flex-wrap: wrap; min-width: 0; }
.control { display: flex; flex-direction: column; gap: 5px; max-width: 100%; }
.control label { color: #636a61; font-size: 10px; font-weight: 700; letter-spacing: .075em; text-transform: uppercase; }
.control select, .control input {
  min-height: 36px;
  max-width: 100%;
  min-width: 0;
  padding: 7px 28px 7px 9px;
  border: 1px solid var(--rule);
  border-radius: 0;
  background: var(--white);
  color: var(--ink);
  font-size: 12px;
}
.control input { padding-right: 10px; }
.btn {
  background: transparent;
  color: var(--accent);
  border: 1px solid var(--rule);
  border-radius: 0;
  padding: 8px 11px;
  font-size: 12px;
  font-weight: 650;
  white-space: nowrap;
  transition: background .12s;
}
.btn:hover { background: #f0ece3; border-color: var(--accent); }
.btn:disabled { opacity: .42; cursor: default; }

/* A continuous ruled statistical ledger, without independent cards. */
.cards {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  border-top: 2px solid var(--ink);
  border-bottom: 1px solid var(--rule);
  gap: 0;
  margin: 0 0 31px;
  background: transparent;
}
.kpi {
  min-width: 0;
  min-height: 127px;
  padding: 15px 20px 17px;
  border-right: 1px solid var(--line);
  position: relative;
}
.kpi:first-child { padding-left: 2px; }
.kpi:last-child { padding-right: 2px; border-right: 0; }
.kpi .klabel { color: #5b6258; font-size: 11px; font-weight: 650; line-height: 1.4; }
.kpi .num {
  font-family: var(--serif);
  font-size: clamp(27px, 2.9vw, 43px);
  font-weight: 500;
  letter-spacing: -.055em;
  line-height: 1.12;
  margin: 7px 0 6px;
  overflow-wrap: anywhere;
  color: var(--ink);
  font-variant-numeric: lining-nums tabular-nums;
}
.kpi .foot { color: var(--muted); font-size: 11px; line-height: 1.5; max-width: 290px; }

/* Figures and tables are grouped by typographic rules, with ample white space. */
.grid { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 24px 29px; margin: 0 0 30px; }
.wide-left { grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr); }
.panel {
  background: transparent;
  border-top: 1px solid var(--ink);
  border-bottom: 1px solid var(--line);
  min-width: 0;
  padding: 13px 0 15px;
  margin: 0 0 28px;
}
.grid > .panel { margin: 0; }
.panel-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.panel-head > div:first-child { min-width: 0; }
.panel-head p { font-size: 12px; line-height: 1.5; margin-top: 5px; }
.panel > h3 + p { margin-top: 5px; margin-bottom: 7px; }
.chart { width: 100%; min-height: 90px; position: relative; }
.chart svg { display: block; width: 100%; height: auto; overflow: visible; }
.chart svg text { font-family: var(--sans); fill: #545d59; font-size: 11.5px; font-variant-numeric: tabular-nums; }
.chart svg .axislabel { font-weight: 600; fill: #545d59; }
.chart svg .gridline { stroke: #dedfd8; stroke-width: 1; }
.chart svg .baseline { stroke: #9da69f; stroke-width: 1; }
.chart svg .mark { cursor: crosshair; }
.chart svg .interactive { cursor: pointer; }
.chart svg .interactive:hover { filter: brightness(.91); }
.legend { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 16px; margin-top: 10px; color: #626963; font-size: 11px; }
.legend b { font-weight: 650; }
.swatch { display: inline-block; vertical-align: -1px; width: 11px; height: 8px; margin-right: 5px; }
.note {
  border-top: 1px dotted var(--rule);
  padding-top: 8px;
  margin-top: 13px;
  color: #686c65;
  line-height: 1.55;
  font-size: 11.5px;
}
.callout {
  border-left: 3px solid var(--accent);
  background: #f0ede5;
  padding: 11px 16px;
  margin-bottom: 26px;
  color: #625c4e;
  font-size: 13px;
}
.callout strong { color: var(--accent); }
.table-wrap { overflow: auto; max-height: 510px; margin-top: 10px; scrollbar-width: thin; }
.table-wrap table { width: 100%; border-collapse: collapse; font-size: 12px; font-variant-numeric: tabular-nums; }
.table-wrap th, .table-wrap td { padding: 9px 10px; border-bottom: 1px solid #dedfd8; text-align: right; white-space: nowrap; }
.table-wrap th {
  color: #4a544d;
  font-weight: 650;
  background: #ebece5;
  position: sticky;
  top: 0;
  z-index: 1;
  border-bottom: 1px solid var(--rule);
}
.table-wrap th:first-child, .table-wrap td:first-child, .table-wrap td.text, .table-wrap th.text { text-align: left; }
.table-wrap tbody tr:nth-child(even) { background: #f1f1eb; }
.table-wrap tbody tr:hover { background: #ecece2; }
.table-wrap tbody tr.selected { background: #e4e9e1; }
.table-wrap tr:last-child td { border-bottom: 0; }
.table-wrap th button { background: transparent; border: 0; font-size: inherit; color: inherit; padding: 0; font-weight: inherit; cursor: pointer; }
.tag { padding: 2px 5px; display: inline-block; font-size: 11px; font-weight: 650; background: #e9eee7; color: #546b5a; }
.tag.risk { background: #f1e4dc; color: #984b37; }
.tag.ok { background: #e2ece3; color: #316548; }
.flat-row { display: flex; justify-content: space-between; align-items: center; gap: 9px; padding: 10px 0; border-bottom: 1px solid var(--line); }
.flat-row:last-child { border-bottom: 0; }
.stat { font-family: var(--serif); font-size: 22px; font-weight: 500; font-variant-numeric: tabular-nums; }
.list-heading { font-size: 10px; font-weight: 650; text-transform: uppercase; letter-spacing: .08em; color: var(--muted); }
.map-box { background: #edf4f2; border: 1px solid #d6dfd8; padding: 5px; }
.map-key { display: flex; flex-wrap: wrap; gap: 9px; align-items: center; margin-top: 9px; font-size: 11px; color: var(--muted); }
.map-key .gradient { width: 112px; height: 8px; background: linear-gradient(90deg,#bd4f35,#e3ad52,#3a8882); }
.tooltip {
  position: fixed;
  z-index: 100;
  pointer-events: none;
  max-width: 300px;
  background: #2b3531;
  border: 1px solid #59615a;
  padding: 9px 12px;
  box-shadow: 0 4px 12px #25332e18;
  color: #fffefa;
  font-size: 12px;
  line-height: 1.45;
  white-space: pre-line;
  display: none;
}
.case-list { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 29px; margin-bottom: 25px; }
.case { border-top: 2px solid var(--ink); border-bottom: 1px solid var(--line); padding: 15px 0; }
.case .case-title { font-family: var(--serif); font-size: 24px; font-weight: 500; letter-spacing: -.04em; }
.case .case-data { display: grid; grid-template-columns: repeat(3,minmax(0,1fr)); gap: 11px; margin: 15px 0; }
.case .case-number { font-family: var(--serif); font-size: 28px; line-height: 1.2; letter-spacing: -.035em; font-weight: 500; display: block; }
.case small { display: block; }
.footer { border-top: 1px solid var(--rule); padding: 17px 0 26px; font-size: 11px; color: var(--muted); }
.foot-links { display: flex; gap: 10px 20px; flex-wrap: wrap; justify-content: space-between; }
.subtle { font-weight: 650; color: var(--accent); }
.empty { padding: 35px; text-align: center; font-style: italic; color: var(--muted); }
.error { border: 1px solid #c98675; padding: 16px; background: #f2e3dd; color: #913b2b; }
.hide { display: none; }
.table-meta { display: flex; gap: 10px 16px; align-items: center; justify-content: space-between; flex-wrap: wrap; margin: 12px 0 4px; }
.footnote { font-size: 11px; line-height: 1.5; color: var(--muted); }
.inline-legend { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.wide-chart { min-width: 0; }
.formula { font-family: var(--serif); font-size: 20px; color: #3a554b; }
#dataHash, #dataPath, #footerRef { font-family: var(--mono); font-size: 10px; overflow-wrap: anywhere; }
#dataFile { min-width: 0; max-width: 100%; }

@media (min-width: 1300px) {
  body { display: grid; grid-template-columns: 220px minmax(0,1fr); grid-template-rows: auto 1fr auto; }
  .hero { grid-column: 1 / -1; grid-row: 1; }
  .nav-wrap { grid-column: 1; grid-row: 2; position: sticky; top: 22px; align-self: start; border-bottom: 0; margin-top: 31px; }
  .nav-wrap .tabs {
    display: flex;
    flex-direction: column;
    padding: 0 13px 0 27px;
    margin: 0;
    overflow: visible;
  }
  .tabs button {
    border-left: 2px solid transparent;
    border-bottom: 0;
    padding: 12px 12px;
    line-height: 1.35;
    white-space: normal;
    font-size: 12px;
  }
  .tabs button.active { border-left-color: var(--accent); border-bottom: 0; background: #eeece4; }
  .main.shell { grid-column: 2; grid-row: 2; width: 100%; min-width: 0; max-width: none; margin: 0; padding: 31px 35px 40px; border-left: 1px solid var(--line); }
  .footer { grid-column: 1 / -1; grid-row: 3; }
  .hero-inner { padding-left: 42px; padding-right: 42px; }
}
@media (max-width: 1299px) {
  .shell { padding-left: 27px; padding-right: 27px; }
  .hero .meta { min-width: 215px; padding-left: 16px; }
  .tabs button:first-child { padding-left: 0; }
  .main { padding-top: 24px; }
}
@media (max-width: 940px) {
  .cards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .kpi { padding: 14px 16px; min-height: 108px; }
  .kpi:nth-child(odd) { padding-left: 2px; }
  .kpi:nth-child(even) { border-right: 0; padding-right: 2px; }
  .kpi:nth-child(-n+2) { border-bottom: 1px solid var(--line); }
  .kpi .num { font-size: 36px; }
  .grid, .grid.wide-left { grid-template-columns: 1fr; }
  .hero-inner { gap: 20px; }
  .hero .meta { white-space: normal; max-width: 270px; }
}
@media (max-width: 680px) {
  .shell { padding-left: 15px; padding-right: 15px; }
  .hero { padding: 20px 0 18px; }
  .hero-inner { display: block; }
  .hero h1 { font-size: clamp(35px, 8.5vw, 46px); }
  .hero p { font-size: 15px; }
  .hero .meta { margin-top: 18px; padding-left: 0; padding-top: 9px; border-left: 0; border-top: 1px solid var(--line); max-width: none; }
  .hero .period { font-size: 25px; }
  .tabs button { padding: 12px 11px 10px; font-size: 12px; }
  .main { padding-top: 21px; }
  .grid, .case-list { grid-template-columns: 1fr; gap: 21px; margin-bottom: 24px; }
  .cards { margin-bottom: 24px; }
  .kpi .num { font-size: clamp(24px, 6.5vw, 33px); }
  .kpi .klabel, .kpi .foot { font-size: 10.5px; }
  .kpi { min-height: 112px; }
  .section-head { margin-bottom: 20px; gap: 13px; }
  .section-head > div:first-child { flex-basis: auto; }
  .panel-head { flex-wrap: wrap; }
  .panel { padding-top: 12px; }
  .chart:not(#mapChart) { overflow-x: auto; }
  .chart:not(#mapChart) svg { min-width: 500px; }
  .chart svg text { font-size: 12px; }
  .case .case-number { font-size: 23px; }
}
@media print {
  html, body { display: block; background: #fff; max-width: none; color: #111; }
  .nav-wrap, .controls, .btn, .tooltip { display: none !important; }
  .page { display: block; break-before: page; }
  .page:first-of-type { break-before: auto; }
  .hero, .hero p, .hero .meta, .hero .period, .hero a { color: #111; background: #fff; }
  .panel, .kpi, .case { break-inside: avoid; }
  .shell, .main.shell { padding: 0 10px; border-left: 0; }
  .main { padding-top: 12px; }
  .table-wrap { max-height: none; overflow: visible; }
  .chart { overflow: visible !important; }
  .chart svg { min-width: 0 !important; }
}
</style></head>
<body>
<header class="hero"><div class="shell hero-inner"><div class="hero-left"><div class="kicker">International trade · research atlas</div><h1>Slack &amp; trade network fragility</h1><p>Temporal dynamics of exporter–product dependence: link turnover versus weight reallocation.</p></div><div class="meta"><div class="period" id="period"></div><div id="release"></div><div>Brian Daniel Bernhardt · Mario Rosario Guarracino</div><a id="repoLink" href="https://github.com/BrianDanielBernhardt/baci-slack-temporal" target="_blank" rel="noopener">Replication repository ↗</a></div></div></header>
<nav class="nav-wrap" aria-label="Dashboard sections"><div class="shell tabs" id="tabs">
<button class="active" data-page="overview" aria-selected="true">Overview</button>
<button data-page="atlas" aria-selected="false">Exporter atlas</button>
<button data-page="decomp" aria-selected="false">Shapley decomposition</button>
<button data-page="robust" aria-selected="false">Sensitivity</button>
<button data-page="null" aria-selected="false">Randomization</button>
<button data-page="concentration" aria-selected="false">Concentration</button>
<button data-page="data" aria-selected="false">Data &amp; methods</button>
</div></nav>
<main class="shell main">
<noscript><div class="error">This dashboard requires JavaScript enabled in your browser. The underlying data are embedded in this HTML.</div></noscript>
<section class="page active" id="overview">
<div class="section-head"><div><h2>Network dynamics</h2><p>Compare the annual weighted Slack of exporters and quota-based pivotality across sectors.</p></div><div class="controls">
<div class="control"><label for="overviewTheta">Retention quota θ</label><select id="overviewTheta"></select></div>
<div class="control"><label for="overviewYear">Snapshot year</label><select id="overviewYear"></select></div></div></div>
<div class="cards" id="overviewCards"></div>
<div class="grid wide-left"><div class="panel"><div class="panel-head"><div><h3>Evolution by sector</h3><p>Choose an indicator. Click a point to inspect its year and sector.</p></div><div class="control"><label for="trendMetric">Indicator</label><select id="trendMetric"></select></div></div><div class="chart" id="trendChart"></div><div id="trendLegend" class="legend"></div><div class="note" id="trendNote"></div></div>
<div class="panel"><div class="panel-head"><div><h3 id="snapshotTitle">Sector snapshot</h3><p>Weighted Slack below one indicates aggregate pivotality.</p></div></div><div class="chart" id="snapshotChart"></div><div class="note">Select a sector in the chart to open its exporter profile.</div></div></div>
<div class="grid wide-left"><div class="panel"><div class="panel-head"><div><h3>Pivotality heatmap</h3><p>Share of active exporters classified as pivotal, by sector and year.</p></div></div><div class="chart" id="heatChart"></div><div class="note">Percentages use each year's active exporter set; dark cells indicate larger fractions.</div></div><div class="panel"><h3>Quota sensitivity</h3><p class="small">All sector-years, for each evaluated quota.</p><div id="quotaTable" class="table-wrap"></div><div class="note">Quota changes rescale continuous Slack but alter threshold classifications. Quotas are illustrative, not empirically estimated.</div></div></div>
<div class="panel"><div class="panel-head"><div><h3>Annual network structure</h3><p id="networkSnapshotLabel"></p></div><button class="btn" id="overviewDownload">Download snapshot CSV</button></div><div class="table-wrap" id="networkTable"></div></div>
</section>
<section class="page" id="atlas">
<div class="section-head"><div><h2>Exporter dependence atlas</h2><p>Explore the exporters with the lowest weighted Slack and the products behind the minimum.</p></div><div class="controls"><div class="control"><label for="atlasYear">Year</label><select id="atlasYear"></select></div><div class="control"><label for="atlasSector">Sector</label><select id="atlasSector"></select></div><div class="control"><label for="atlasRank">Ranking</label><select id="atlasRank"><option value="5">Bottom five</option><option value="3">Bottom three</option><option value="1">Minimum only</option></select></div></div></div>
<div class="grid wide-left"><div class="panel"><div class="panel-head"><div><h3>Geography of low Slack</h3><p>Reference quota θ = 0.7 · selected rankings, not all exporters.</p></div></div><div class="map-box"><div class="chart" id="mapChart"></div></div><div class="map-key"><span class="gradient"></span> Slack: 0.30 or lower → 1.00 → 1.43 or higher <span><i class="swatch" style="background:#dce5e2"></i>Not displayed</span></div><div class="note" id="mapNote"></div></div>
<div class="panel"><div class="panel-head"><div><h3>Low-Slack exporters</h3><p id="rankTitle"></p></div><button id="rankDownload" class="btn">CSV</button></div><div class="table-wrap" id="rankTable"></div><div class="note">The ranking uses exporter portfolio-weighted Slack, not total exports. A country can appear in more than one sector.</div></div></div>
<div class="grid wide-left"><div class="panel"><div class="panel-head"><div><h3>Observed exporter–product links</h3><p>Each selected sector's minimum-Slack exporter connected to its largest portfolio product (HS6).</p></div></div><div class="chart" id="networkChart"></div><div class="legend"><span><i class="swatch" style="background:#007d78"></i>Exporter</span><span><i class="swatch" style="background:#dda64b"></i>HS6 product</span><span>Link width: product share in exporter portfolio</span></div><div class="note">A real but highly filtered bipartite subgraph from the reported main-product records. It is not the complete trade graph, and does not show importer destinations.</div></div><div class="panel"><h3>Minimum-Slack identity</h3><p class="small">Count of transitions in which the representative minimum changed.</p><div class="chart" id="persistenceChart"></div><div class="note" id="persistenceNote"></div></div></div>
<div class="panel"><div class="panel-head"><div><h3>Minimum-Slack exporters over time</h3><p>Minimum-Slack exporter by sector-year. Hover for weighted Slack; select a cell to inspect the ranking.</p></div></div><div class="table-wrap" id="identityTable"></div></div>
<h3 style="margin:5px 0 12px">Two cases in the manuscript</h3><div id="cases" class="case-list"></div>
</section>
<section class="page" id="decomp">
<div class="section-head"><div><h2>Link turnover versus reweighting</h2><p>Shapley attribution at θ = 0.7: entry, exit and weight changes on persistent links.</p></div><div class="controls"><div class="control"><label for="decompMetric">Indicator</label><select id="decompMetric"></select></div><div class="control"><label for="decompCutoff">Minimum link value</label><select id="decompCutoff"></select></div></div></div>
<div class="cards" id="decompCards"></div>
<div class="grid wide-left"><div class="panel"><div class="panel-head"><div><h3>Absolute contribution shares</h3><p>Pool the absolute signed contributions, then normalize; shares sum to 100%.</p></div></div><div class="chart" id="stackChart"></div><div class="legend opLegend"></div><div class="note">Not an arithmetic average of transition-level percentages, nor a percentage of the signed net change.</div></div><div class="panel"><h3>Across indicators</h3><p class="small">Pooled over all sector-year transitions for the selected cutoff.</p><div class="chart" id="metricStack"></div><div class="legend opLegend"></div></div></div>
<div class="panel"><div class="panel-head"><div><h3>Signed annual contributions</h3><p>See whether each operation increased or decreased the selected statistic; diamonds mark the net change.</p></div><div class="controls"><div class="control"><label for="decompSector">Sector</label><select id="decompSector"></select></div><button class="btn" id="decompDownload">Download CSV</button></div></div><div class="chart" id="signedChart"></div><div class="legend opLegend"></div><div class="table-wrap" id="signedTable"></div><div class="note">Signed components add to the observed change exactly (up to numerical precision). A lower Slack value means higher dominance; pivotality fractions have the opposite interpretation.</div></div>
</section>
<section class="page" id="robust">
<div class="section-head"><div><h2>Robustness &amp; coverage</h2><p>How sensitive is the main result to sample support, valuation, extreme exporters and the final year?</p></div><div class="controls"><div class="control"><label for="robMetric">Indicator</label><select id="robMetric"></select></div><div class="control"><label for="robSector">Sector for time paths</label><select id="robSector"></select></div></div></div>
<div class="grid wide-left"><div class="panel"><div class="panel-head"><div><h3>Reweighting share under alternative specifications</h3><p>Shares in percent; compare the nominal baseline with each applicable check.</p></div></div><div class="chart" id="robBars"></div><div class="note">Quantity matching changes sample support. Fixed-unit-value weights additionally change valuation on that same support. Exclusion of case exporters changes rankings only, not the underlying links.</div></div><div class="panel"><h3>Extreme-tail sensitivity</h3><p class="small">Minimum versus averages of the lowest three and five exporters.</p><div class="chart" id="tailBars"></div><div class="legend"><span><i class="swatch" style="background:#007d78"></i>Baseline ranking</span><span><i class="swatch" style="background:#dda64b"></i>Exclude Guinea &amp; Chile from rankings</span></div><div class="note">These are absolute Shapley reweighting shares, not Slack levels.</div></div></div>
<div class="grid"><div class="panel"><h3>Value, quantity &amp; fixed-unit-value paths</h3><p class="small">Nominal and fixed-unit-value scenarios; separate matched quantity-share exercise below.</p><div class="chart" id="fixedChart"></div><div class="legend" id="fixedLegend"></div><div class="note">Reference unit values pool 2017–2019 matched observations. They are proxies for prices, so the exercise is not a pure price/volume decomposition.</div></div><div class="panel"><h3>Matched value vs quantity target shares</h3><p class="small">Identical matched links; portfolio weights remain value-based.</p><div class="chart" id="quantityChart"></div><div class="legend" id="quantityLegend"></div><div class="note" id="quantityNote"></div></div></div>
<div class="grid"><div class="panel"><div class="panel-head"><div><h3>Leave-one-out sensitivity</h3><p>Reweighting share after omitting a sector or annual transition period.</p></div><div class="control"><label for="looType">Omit</label><select id="looType"><option value="sector">Sector</option><option value="transition_year">Transition year</option></select></div></div><div class="chart" id="looChart"></div><div class="note">Sensitivity to observed sample composition; not sampling confidence intervals.</div></div><div class="panel"><h3>Final-year persistent-link check</h3><p class="small">Compare 2023→2024 endpoint changes using all links versus common links.</p><div class="chart" id="commonChart"></div><div class="legend"><span><i class="swatch" style="background:#007d78"></i>All links</span><span><i class="swatch" style="background:#dda64b"></i>Common links</span></div><div class="note">Available for the published four baseline indicators. No causal inference about data coverage.</div></div></div>
<div class="panel"><div class="panel-head"><div><h3>Quantity-match coverage</h3><p>Retained nominal value and retained edge fractions by year and sector.</p></div><div class="control"><label for="coverageYear">Year</label><select id="coverageYear"></select></div></div><div class="table-wrap" id="coverageTable"></div></div>
</section>
<section class="page" id="null">
<div class="section-head"><div><h2>Conditional randomization benchmark</h2><p>Observed reweighting shares versus within-product growth-factor permutations, with persistent product totals and endpoint topologies preserved.</p></div><div class="controls"><div class="control"><label for="nullMetric">Indicator</label><select id="nullMetric"></select></div></div></div>
<div class="cards" id="nullCards"></div>
<div class="callout" id="nullCallout"></div>
<div class="grid wide-left"><div class="panel"><div class="panel-head"><div><h3>Randomized distribution</h3><p>Histogram, observed statistic and central 95% randomization reference interval.</p></div><div class="control"><label for="histScale">Horizontal scale</label><select id="histScale"><option value="all">Observed + null</option><option value="zoom">Null distribution detail</option></select></div></div><div class="chart" id="histChart"></div><div class="legend"><span><i class="swatch" style="background:#007d78"></i>Randomizations</span><span><i class="swatch" style="background:#c7634d"></i>Observed</span><span><i class="swatch" style="background:#dfece7"></i>Central 95% reference interval</span></div><div class="note" id="nullZoomNote"></div></div><div class="panel"><h3>Observed versus null mean</h3><p class="small">All available indicators; interval endpoints are quantiles of the randomization distribution.</p><div class="chart" id="nullCompare"></div></div></div>
<div class="panel"><div class="panel-head"><div><h3>Monte Carlo summary</h3><p>Upper-tail comparison is primary for minimum Slack; reverse and two-sided comparisons are descriptive/exploratory.</p></div><button class="btn" id="nullDownload">Download null distribution CSV</button></div><div class="table-wrap" id="nullTable"></div><div class="note">Neither reference intervals nor Monte Carlo probabilities quantify sampling uncertainty. No multiple-testing adjustment was applied. The comparison does not imply causal or predictive validity.</div></div>
</section>
<section class="page" id="concentration">
<div class="section-head"><div><h2>Slack &amp; conventional concentration</h2><p>Compare portfolio-weighted dominance with product-level concentration and materiality, at θ = 0.7.</p></div><div class="controls"><div class="control"><label for="concMetric">Concentration measure</label><select id="concMetric"></select></div><div class="control"><label for="concY">Vertical axis</label><select id="concY"><option value="min_slack">Minimum Slack</option><option value="p_piv">Pivotal exporter fraction</option></select></div><div class="control"><label for="concSector">Sector</label><select id="concSector"></select></div></div></div>
<div class="grid wide-left"><div class="panel"><div class="panel-head"><div><h3>Concentration and dependence</h3><p id="rhoText"></p></div></div><div class="chart" id="scatterChart"></div><div class="legend" id="scatterLegend"></div><div class="note">Each point is a sector-year. Spearman rank correlations are descriptive: years within sectors are not independent.</div></div><div class="panel"><h3>Published pooled correlations</h3><p class="small">All sector-years, rank correlation ρ.</p><div class="table-wrap" id="corrTable"></div><div class="note">A negative correlation with minimum Slack indicates that greater concentration tends to coincide with lower Slack.</div></div></div>
<div class="grid"><div class="panel"><h3>Within-sector rank correlations</h3><p class="small">Minimum Slack versus equal-weight mean product HHI.</p><div class="chart" id="withinChart"></div><div class="note">Only the observed years within each sector; interpret cautiously.</div></div><div class="panel"><div class="panel-head"><div><h3>Economic materiality of pivotal exporters</h3><p>Numerical fraction of exporters versus share of sector trade value.</p></div><div class="control"><label for="materialYear">Year</label><select id="materialYear"></select></div></div><div class="chart" id="materialChart"></div><div class="legend"><span><i class="swatch" style="background:#007d78"></i>Pivotal exporters (%)</span><span><i class="swatch" style="background:#dda64b"></i>Share of trade value (%)</span></div><div class="note">Trade value associated with pivotal exporters is not the value of unmet demand after disruption.</div></div></div>
</section>
<section class="page" id="data">
<div class="section-head"><div><h2>Data, methods &amp; reproducibility</h2><p>Inspect the embedded replication outputs and download the tables that power this atlas.</p></div></div>
<div class="grid"><div class="panel"><h3>Slack and pivotality</h3><p style="margin:8px 0">For exporter <i>i</i> and product <i>p</i>, α is its share of total global exports of that product; β is the product's share of the exporter's portfolio.</p><p class="formula">Edge Slack = (1 − α<sub>ip</sub>) / θ</p><p class="formula">Weighted Slack = (1 − D<sub>i</sub>) / θ</p><p class="small" style="margin-top:8px">D<sub>i</sub> = Σ<sub>p</sub> β<sub>ip</sub>α<sub>ip</sub>. Slack adds a quota-relative interpretation to dominance, not an independent continuous ranking. Pivotal if Slack &lt; 1.</p></div><div class="panel"><h3>Scope &amp; interpretation</h3><p style="margin:8px 0">Annual weighted bipartite exporter–HS6 product graphs from CEPII BACI, aggregated over importers. Shapley contributions average the six operation orders, then pool absolute magnitudes.</p><p>Results describe observed trade dependence under hypothetical source removal. They do not measure actual shortages, substitution, causal shocks or future fragility. Only summarized network links are publicly deposited.</p></div></div>
<div class="panel"><div class="panel-head"><div><h3>Embedded data explorer</h3><p>Search, sort and download source tables. File paths and SHA-256 checksums identify the numerical inputs.</p></div><button class="btn" id="dataDownload">Download selected CSV</button></div><div class="controls"><div class="control"><label for="dataFile">Source table</label><select id="dataFile" style="max-width:min(660px,80vw)"></select></div><div class="control"><label for="dataSearch">Search rows</label><input id="dataSearch" type="search" placeholder="Country, year, sector…"></div><div class="control"><label for="pageSize">Rows per page</label><select id="pageSize"><option>25</option><option>50</option><option>100</option></select></div></div><div class="table-meta"><span id="dataPath" class="small"></span><span id="dataHash" class="small" title="SHA-256 of source file"></span></div><div class="table-wrap" id="dataTable"></div><div class="table-meta"><span id="dataCount" class="small"></span><div class="inline-legend"><button id="prev" class="btn">Previous</button><button id="next" class="btn">Next</button></div></div></div>
<div class="panel"><h3>Provenance</h3><p id="provenance" style="margin:8px 0"></p><p>Geography: Natural Earth, 1:110m admin-0 countries (public domain). Projected country boundaries are illustrative; country labels follow BACI. Some territories are not represented in Natural Earth at this resolution. BACI “Other Asia, nes” is not assigned a geographic position.</p><p style="margin-top:8px">Cite Brian Daniel Bernhardt and Mario Rosario Guarracino, <i>Temporal Dynamics of Slack-Based Fragility in International Trade Networks: Link Turnover versus Weight Reallocation</i>, and Gaulier &amp; Zignago (2010), CEPII BACI. <a href="https://www.cepii.fr/cepii/en/bdd_modele/bdd_modele_item.asp?id=37" target="_blank" rel="noopener">BACI data</a> · <a href="https://github.com/nvkelso/natural-earth-vector" target="_blank" rel="noopener">Map geometry</a>.</p></div>
</section>
</main><footer class="footer"><div class="shell foot-links"><span>Slack-based fragility · replication results viewer</span><span id="footerRef"></span><a href="#top" id="backTop">Back to top ↑</a></div></footer><div class="tooltip" id="tip" role="tooltip"></div>
<script id="data-payload" type="application/json">__DATA__</script>
<script>
"use strict";
const D=JSON.parse(document.getElementById('data-payload').textContent);
const T=D.tables;const rows=k=>T[k]?.rows||[];const $=id=>document.getElementById(id);
const years=[...new Set(rows('annual').map(r=>r.year))].sort((a,b)=>a-b);
const sectors=[...new Set(rows('annual').map(r=>r.sector))];
const quotas=[...new Set(rows('annual').map(r=>r.theta))].sort((a,b)=>a-b);
const cutoffs=[...new Set(rows('shapley').map(r=>r.cutoff))].sort((a,b)=>a-b);
const C=['#197d77','#b97535','#476f9c','#a35152','#7b60a1','#78923e','#3d9bb2','#b4893c'];
const OP=['#668a9e','#dda64b','#23847b'], ops=['exit','reweighting','entry'];
const metrics={min_slack:'Minimum Slack',q05_slack:'5th-percentile Slack',p_piv:'Pivotal exporters',p_edge:'Pivotal edges',median_slack:'Median Slack',p_source_any_edge:'Exporters with pivotal links',bottom3_slack:'Bottom-3 mean Slack',bottom5_slack:'Bottom-5 mean Slack',max_dominance:'Maximum dominance',mean_hhi:'Mean product HHI',mean_max_share:'Mean largest exporter share',weighted_hhi:'Trade-weighted HHI',weighted_max_share:'Trade-weighted largest share',max_product_share:'Maximum product share',p_value:'Trade value of pivotal exporters'};
const baseMetrics=['min_slack','q05_slack','p_piv','p_edge'];
const extendedMetrics=[...baseMetrics,'bottom3_slack','bottom5_slack','max_dominance'];
const isPct=m=>m.startsWith('p_')||m==='max_dominance';
const unit=m=>isPct(m)?'%':(m.includes('slack')?'Slack':'Index');
const scaled=(v,m)=>v==null?null:isPct(m)?100*v:v;
const F=(v,n=2)=>v==null||!Number.isFinite(Number(v))?'—':Number(v).toLocaleString('en-US',{minimumFractionDigits:n,maximumFractionDigits:n});
const P=(v,n=1)=>F(v,n)+'%';const fmt=(v,m)=>isPct(m)?P(scaled(v,m),2):F(v,3);
const short=s=>({ 'Machinery/electronics':'Machinery / electronics','Metals/minerals':'Metals / minerals'}[s]||s);
const color=s=>C[sectors.indexOf(s)%C.length]||'#60727d';
const safe=v=>String(v??'').replaceAll('CÃ´te', 'Côte').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const sum=(a,f)=>a.reduce((s,x)=>s+f(x),0);const mean=a=>a.length?sum(a,x=>x)/a.length:null;
const last=years.at(-1),first=years[0], refTheta=.7;
const labels={nominal_all:'Nominal · all links',nominal_matched:'Nominal · matched links',fixed_unit_values:'Fixed unit values',value:'Value target shares',quantity:'Quantity target shares',baseline:'Baseline',exclude_cases_from_ranking:'Exclude cases from rankings',all_links:'All links',common_links:'Common links'};
function setSelect(id,items,selected){$(id).innerHTML=items.map(x=>{let [v,l]=Array.isArray(x)?x:[x,x];return '<option value="'+safe(v)+'"'+(String(v)===String(selected)?' selected':'')+'>'+safe(l)+'</option>'}).join('')}
function mselect(id,ms,sel='min_slack'){setSelect(id,ms.map(m=>[m,metrics[m]]),sel)}
function legend(id,items){$(id).innerHTML=items.map(([label,col])=>'<span><i class="swatch" style="background:'+col+'"></i>'+safe(label)+'</span>').join('')}
function bind(ids,fn){ids.forEach(id=>$(id).addEventListener('change',fn))}
function card(label,value,foot){return '<div class="kpi"><div class="klabel">'+safe(label)+'</div><div class="num">'+safe(value)+'</div><div class="foot">'+safe(foot)+'</div></div>'}
function table(id,headers,data){$(id).innerHTML='<table><thead><tr>'+headers.map((h,i)=>'<th'+(i===0?' class="text"':'')+'>'+safe(h)+'</th>').join('')+'</tr></thead><tbody>'+data.map(row=>'<tr>'+row.map((v,i)=>'<td'+(i===0?' class="text"':'')+'>'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table>'}
function csvDownload(name,data,columns){if(!data.length)return;columns=columns||Object.keys(data[0]);const quote=x=>'"'+String(x??'').replaceAll('"','""')+'"';const csv=[columns.map(quote).join(','),...data.map(r=>columns.map(c=>quote(r[c])).join(','))].join('\r\n');const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));let a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),2000)}
function svg(id,W,H,content,desc='Interactive chart'){$(id).innerHTML='<svg viewBox="0 0 '+W+' '+H+'" role="img" aria-label="'+safe(desc)+'" xmlns="http://www.w3.org/2000/svg">'+content+'</svg>'}
const line=(x,y,x2,y2,stroke='#e3e9e7',width=1,extra='')=>'<line x1="'+x+'" y1="'+y+'" x2="'+x2+'" y2="'+y2+'" stroke="'+stroke+'" stroke-width="'+width+'" '+extra+'/>';
const rect=(x,y,w,h,fill,extra='')=>'<rect x="'+x+'" y="'+y+'" width="'+Math.max(0,w)+'" height="'+Math.max(0,h)+'" fill="'+fill+'" '+extra+'/>';
const txt=(x,y,val,extra='')=>'<text x="'+x+'" y="'+y+'" '+extra+'>'+safe(val)+'</text>';
const circle=(x,y,r,fill,extra='')=>'<circle cx="'+x+'" cy="'+y+'" r="'+r+'" fill="'+fill+'" '+extra+'/>';
const tip=s=>'data-tip="'+safe(s)+'" tabindex="0" aria-label="'+safe(s)+'"';
const attr=(key,val)=>' data-'+key+'="'+safe(val)+'"';
function empty(id,msg='No applicable records for this selection.'){$(id).innerHTML='<div class="empty">'+safe(msg)+'</div>'}
function extent(v,include=[],zero=false){let a=[...v.filter(Number.isFinite),...include];if(!a.length)return[0,1];let lo=Math.min(...a),hi=Math.max(...a);if(zero)lo=Math.min(lo,0);if(lo===hi){lo-=Math.abs(lo)*.1||.1;hi+=Math.abs(hi)*.1||.1;}let pad=(hi-lo)*.085;return[lo>=0&&zero?0:lo-pad,hi+pad]}
function niceTicks(lo,hi,n=5){let raw=(hi-lo)/Math.max(n,1);if(raw<=0)return[lo];let pow=10**Math.floor(Math.log10(raw));let step=[1,2,2.5,5,10].map(x=>x*pow).find(x=>x>=raw)||pow*10;let ticks=[];for(let t=Math.ceil(lo/step)*step;t<=hi+step*1e-8;t+=step){ticks.push(+t.toPrecision(10));if(ticks.length>20)break}return ticks}
function lineChart(id,series,{height=290,yLabel='',threshold=null,focusYear=null,zero=false,click=false}={}){
 let val=series.flatMap(s=>s.points.map(p=>p.y));if(!val.some(Number.isFinite)){empty(id);return}
 const W=720,H=height,L=57,R=20,Tp=18,B=40,ww=W-L-R,hh=H-Tp-B;
 let [lo,hi]=extent(val,threshold==null?[]:[threshold],zero);let X=y=>L+(y-first)/Math.max(1,last-first)*ww,Y=v=>Tp+(hi-v)/(hi-lo)*hh;
 let out='';for(let t of niceTicks(lo,hi,5)){out+=line(L,Y(t),W-R,Y(t))+txt(L-8,Y(t)+4,F(t,Math.abs(hi-lo)<.25?2:1),'text-anchor="end"')}
 out+=line(L,Tp+hh,W-R,Tp+hh,'#b3c5c2')+txt(L,11,yLabel,'class="axislabel"');
 if(focusYear!=null)out+=line(X(focusYear),Tp,X(focusYear),Tp+hh,'#86a9a4',1.2,'stroke-dasharray="3 4"');
 if(threshold!=null)out+=line(L,Y(threshold),W-R,Y(threshold),'#bd694e',1.4,'stroke-dasharray="5 4"')+txt(W-R-2,Y(threshold)-5,'Threshold = '+threshold,'text-anchor="end" style="fill:#a4523b;font-size:10px"');
 for(let y of years){out+=txt(X(y),H-13,y,'text-anchor="middle"')}
 for(let s of series){let pts=s.points.filter(p=>Number.isFinite(p.y)).sort((a,b)=>a.x-b.x);if(!pts.length)continue;
 // Break lines for missing annual records.
 let path='';pts.forEach((p,i)=>{path+=(i&&p.x-pts[i-1].x===1?'L':'M')+X(p.x)+','+Y(p.y)});out+='<path d="'+path+'" stroke="'+s.color+'" stroke-width="2.25" fill="none" stroke-linejoin="round" stroke-linecap="round"/>';
 pts.forEach(p=>{out+=circle(X(p.x),Y(p.y),p.x===focusYear?5.2:3.8,s.color,'stroke="white" stroke-width="1.2" class="'+(click?'interactive':'mark')+'" '+tip(p.tip||s.label+' · '+p.x+'\n'+F(p.y,3)+(yLabel==='%'?'%':''))+(click?attr('year',p.x)+attr('sector',s.label):''))})}
 svg(id,W,H,out,yLabel+' over time');
}
function hBars(id,data,{max=null,min=null,width=670,height=null,labelWidth=204,format=v=>P(v,1),axis='%',reference=null}={}){
 if(!data.length){empty(id);return}const W=width,H=height||Math.max(144,54+data.length*29),L=labelWidth,R=63,Tp=12,B=32;
 let vals=data.map(d=>d.value).filter(Number.isFinite);let lo=min??Math.min(0,...vals),hi=max??Math.max(1,...vals)*1.12;if(hi<=lo)hi=lo+1;
 let X=v=>L+(v-lo)/(hi-lo)*(W-L-R),step=(H-Tp-B)/data.length,out='';
 for(let x of niceTicks(lo,hi,5)){out+=line(X(x),Tp,X(x),H-B)+txt(X(x),H-11,F(x,Math.abs(hi-lo)<=3?2:Math.abs(hi-lo)<10?1:0),'text-anchor="middle"')}
 if(lo<0&&hi>0)out+=line(X(0),Tp,X(0),H-B,'#76908d',1.3);
 if(reference!=null&&reference>=lo&&reference<=hi)out+=line(X(reference),Tp,X(reference),H-B,'#9b553c',1.5,'stroke-dasharray="4 3"');
 data.forEach((d,i)=>{let y=Tp+step*(i+.5);out+=txt(L-10,y+4,d.label,'text-anchor="end"');if(!Number.isFinite(d.value))return;let xx=X(d.value),base=X(Math.max(lo,Math.min(hi,0)));out+=rect(Math.min(xx,base),y-8,Math.abs(xx-base),16,d.color||'#197d77','rx="2" class="'+(d.sector?'interactive':'mark')+'" '+tip(d.tip||d.label+'\n'+format(d.value))+(d.sector?attr('sector',d.sector):''));out+=txt(xx+(d.value<0?-5:5),y+4,format(d.value),'text-anchor="'+(d.value<0?'end':'start')+'" style="font-size:10.5px;font-weight:600"')});
 svg(id,W,H,out,axis+' bar chart');
}
function stackChart(id,data,labWidth=180){if(!data.length){empty(id);return}const W=700,H=Math.max(150,44+data.length*40),L=labWidth,R=27,Tp=6,B=30,ww=W-L-R,X=v=>L+v/100*ww;let out='';
 [0,25,50,75,100].forEach(t=>{out+=line(X(t),Tp,X(t),H-B)+txt(X(t),H-10,t+'%','text-anchor="middle"')})
 let step=(H-Tp-B)/data.length;data.forEach((d,i)=>{let y=Tp+(i+.5)*step,acc=0;out+=txt(L-9,y+4,d.label,'text-anchor="end"');ops.forEach((op,k)=>{let v=d[op]; if(v==null)return;out+=rect(X(acc),y-11,ww*v/100,22,OP[k],'class="mark" '+tip(d.label+'\n'+op+': '+P(v,2)));if(v>12)out+=txt(X(acc+v/2),y+4,P(v,1),'text-anchor="middle" style="font-weight:700;fill:'+(k===1?'#493519':'#fff')+';font-size:11px"');acc+=v})});svg(id,W,H,out,'Share of absolute Shapley contributions');}
function grouped(id,data,{labelWidth=180,format=v=>P(v,1),min=null,max=null}={}){if(!data.length){empty(id);return}let all=data.flatMap(d=>d.values).filter(Number.isFinite);let lo=min??Math.min(0,...all),hi=max??Math.max(.0001,...all)*1.13;if(hi<=lo)hi=lo+1;if(min==null&&lo<0)lo-=.14*(hi-lo);let W=700,H=42+data.length*46,L=labelWidth,R=65,Tp=8,B=30,X=v=>L+(v-lo)/(hi-lo)*(W-L-R),step=(H-Tp-B)/data.length,out='';
 niceTicks(lo,hi,4).forEach(t=>{out+=line(X(t),Tp,X(t),H-B)+txt(X(t),H-8,F(t,hi-lo<1?2:hi-lo<=3?1:0),'text-anchor="middle"')});if(lo<0)out+=line(X(0),Tp,X(0),H-B,'#76908d',1.3);
 data.forEach((d,i)=>{let y=Tp+(i+.5)*step;out+=txt(L-8,y+4,d.label,'text-anchor="end"');d.values.forEach((v,k)=>{if(!Number.isFinite(v))return;let yy=y-14+k*15,x=X(v),b=X(Math.max(lo,0));out+=rect(Math.min(x,b),yy,Math.abs(x-b),12,['#007d78','#dda64b'][k],'rx="2" class="mark" '+tip(d.label+'\n'+(d.names?.[k]||'Series '+(k+1))+': '+format(v)));out+=txt(x+(v<0?-4:4),yy+10,format(v),'text-anchor="'+(v<0?'end':'start')+'" style="font-size:10px"')})});svg(id,W,H,out,'Grouped comparison');}
function share(data){let a=ops.map(op=>sum(data,r=>Math.abs(r[op]))),tot=sum(a,x=>x);return Object.fromEntries(ops.map((op,i)=>[op,tot>0?100*a[i]/tot:null]));}
function byAnnual(data,groupKey,metric,groups,cols){return groups.map((v,i)=>({label:labels[v]||v,color:cols?.[i]||color(v),points:data.filter(r=>r[groupKey]===v).map(r=>({x:r.year,y:scaled(r[metric],metric),tip:(labels[v]||v)+' · '+r.year+'\n'+metrics[metric]+': '+fmt(r[metric],metric)}))}))}
function page(p){if(!$(p))return;document.querySelectorAll('.page').forEach(e=>e.classList.toggle('active',e.id===p));document.querySelectorAll('#tabs button').forEach(e=>{e.classList.toggle('active',e.dataset.page===p);e.setAttribute('aria-selected',e.dataset.page===p?'true':'false')});location.hash=p;window.scrollTo({top:0,behavior:'instant'})}
function atlasJump(s,y){$('atlasSector').value=s;$('atlasYear').value=y;renderAtlas();page('atlas')}
function sectorClick(id,fn){$(id).addEventListener('click',e=>{let t=e.target.closest('[data-sector]');if(t)fn(t.dataset.sector,t.dataset.year?+t.dataset.year:null)})}
function init(){
 $('period').textContent=first+'–'+last;$('release').textContent='BACI '+D.meta.release+' · '+sectors.length+' sectors';
 $('footerRef').textContent='Source revision '+(D.meta.ref?D.meta.ref.slice(0,12):'local output snapshot');
 $('provenance').textContent='Data: '+D.meta.release+' · '+first+'–'+last+' · '+sectors.length+' sectors. '+(D.meta.ref?'Git revision: '+D.meta.ref+'. ':'Local result files. ')+'All visual values are read or calculated from the embedded CSV outputs. Each table includes its source path and SHA-256. CSV downloads are reserialized from embedded rows. No remote data requests are made.'+(D.meta.null_design.seed?' Conditional randomization seed: '+D.meta.null_design.seed+'.':'');
 setSelect('overviewTheta',quotas.map(x=>[x,F(x,1)]),quotas.includes(.7)?.7:quotas[0]);['overviewYear','atlasYear','coverageYear','materialYear'].forEach(id=>setSelect(id,[...years].reverse(),last));
 setSelect('atlasSector',[['all','All sectors'],...sectors],'all');mselect('trendMetric',[...baseMetrics,'median_slack','p_source_any_edge']);mselect('decompMetric',baseMetrics);
 setSelect('decompCutoff',cutoffs.map(c=>[c,c===0?'All positive links':'USD '+F(c*1000,0)]),0);setSelect('decompSector',sectors,'Metals/minerals');mselect('robMetric',extendedMetrics);setSelect('robSector',sectors,'Metals/minerals');mselect('nullMetric',rows('nullsummary').map(r=>r.metric));mselect('concMetric',['mean_hhi','weighted_hhi','mean_max_share','weighted_max_share','max_product_share'],'weighted_hhi');setSelect('concSector',[['all','All sectors'],...sectors],'all');setSelect('looType',[...new Set(rows('loo').map(r=>r.exclusion_type))].map(x=>[x,x==='sector'?'Sector':'Transition year']),'sector');
 document.querySelectorAll('.opLegend').forEach(e=>e.innerHTML=ops.map((o,i)=>'<span><i class="swatch" style="background:'+OP[i]+'"></i>'+o[0].toUpperCase()+o.slice(1)+'</span>').join(''));
 bind(['overviewTheta','overviewYear','trendMetric'],renderOverview);bind(['atlasYear','atlasSector','atlasRank'],renderAtlas);bind(['decompMetric','decompCutoff','decompSector'],renderDecomp);bind(['robMetric','robSector','looType','coverageYear'],renderRobust);bind(['nullMetric','histScale'],renderNull);bind(['concMetric','concY','concSector','materialYear'],renderConc);
 document.querySelectorAll('#tabs button').forEach(b=>b.onclick=()=>page(b.dataset.page));sectorClick('trendChart',(s,y)=>{if(y)atlasJump(s,y)});sectorClick('snapshotChart',s=>atlasJump(s,+$('overviewYear').value));sectorClick('heatChart',(s,y)=>atlasJump(s,y));sectorClick('identityTable',(s,y)=>atlasJump(s,y));
 $('overviewDownload').onclick=()=>csvDownload('annual_snapshot.csv',rows('annual').filter(r=>r.theta===+$('overviewTheta').value&&r.year===+$('overviewYear').value));
 $('rankDownload').onclick=()=>csvDownload('bottom_exporters.csv',rankRows());$('decompDownload').onclick=()=>csvDownload('shapley_signed.csv',selectedSigned());$('nullDownload').onclick=()=>csvDownload('null_distribution.csv',rows('nulldist'));
 renderOverview();renderAtlas();renderDecomp();renderRobust();renderNull();renderConc();initData();if(location.hash.slice(1)&&document.querySelector('.page#'+CSS.escape(location.hash.slice(1))))page(location.hash.slice(1));
 $('backTop').onclick=e=>{e.preventDefault();window.scrollTo({top:0,behavior:'smooth'})};
}
function renderOverview(){
 const q=+$('overviewTheta').value,y=+$('overviewYear').value,m=$('trendMetric').value;const a=rows('annual').filter(r=>r.theta===q),s=a.filter(r=>r.year===y),base=rows('shapley').filter(r=>r.cutoff===0&&r.metric==='min_slack'),pers=rows('persistence');const n=sum(pers,r=>r.n_transitions),same=n-sum(pers,r=>r.n_representative_changes);let below=a.filter(r=>r.min_slack<1).length;
 $('overviewCards').innerHTML=card('Networks below Slack threshold',below+' / '+a.length,'Across all years and sectors at θ = '+F(q,1))+card('Mean pivotal exporters',P(mean(a.map(r=>r.p_piv))*100,2),'Equal-weight mean across sector-years at selected quota')+card('Reweighting share · minimum Slack',P(share(base).reweighting,1),'Absolute Shapley contributions, θ = 0.7, all links')+card('Minimum exporter unchanged',same+' / '+n,'Consecutive sector-year transitions, θ = 0.7');
 lineChart('trendChart',byAnnual(a,'sector',m,sectors),{yLabel:unit(m),threshold:m.includes('slack')?1:null,focusYear:y,zero:isPct(m),click:true,height:306});legend('trendLegend',sectors.map(v=>[short(v),color(v)]));$('trendNote').textContent=m.includes('slack')?'Below 1 means the quota is breached under the corresponding Slack definition; the dashed line is the threshold.':'Percentages are fractions of active exporters or links, depending on the selected indicator.';
 $('snapshotTitle').textContent='Minimum Slack · '+y;let d=s.map(r=>({label:short(r.sector),value:r.min_slack,color:r.min_slack<1?'#c7634d':'#197d77',sector:r.sector,tip:r.sector+' · '+y+'\n'+r.min_source+'\nSlack '+F(r.min_slack,3)}));hBars('snapshotChart',d,{max:Math.max(1.05,...d.map(r=>r.value))*1.13,labelWidth:166,width:550,format:v=>F(v,3),axis:'Slack',reference:1});
 heat(a,q);
 table('quotaTable',['Indicator',...quotas.map(q=>'θ '+q)],[
 ['Minimum < 1',...quotas.map(q=>{let a=rows('annual').filter(r=>r.theta===q);return a.filter(r=>r.min_slack<1).length+' / '+a.length})],
 ['5th percentile < 1',...quotas.map(q=>{let a=rows('annual').filter(r=>r.theta===q);return a.filter(r=>r.q05_slack<1).length+' / '+a.length})],
 ['Mean pivotal exporters',...quotas.map(q=>P(mean(rows('annual').filter(r=>r.theta===q).map(r=>r.p_piv))*100,2))],
 ['Maximum pivotal exporters',...quotas.map(q=>P(Math.max(...rows('annual').filter(r=>r.theta===q).map(r=>r.p_piv))*100,2))]
 ]);
 $('networkSnapshotLabel').textContent=y+' · θ = '+F(q,1)+' · value in billion US dollars';
 table('networkTable',['Sector','Exporters','HS6 products','Links','Trade value (USD bn)','Min. Slack','5th percentile','Pivotal exporters','Pivotal links','Minimum exporter'],s.map(r=>[safe(short(r.sector)),F(r.n_sources,0),F(r.n_targets,0),F(r.n_edges,0),F(r.value_bn,1),F(r.min_slack,3),F(r.q05_slack,3),P(r.p_piv*100,2),P(r.p_edge*100,2),safe(r.min_source)]));
}
function heat(a,q){const W=790,L=165,Tp=30,R=14,B=35,H=Tp+sectors.length*34+B,ww=(W-L-R)/years.length,mx=Math.max(.0001,...a.map(r=>r.p_piv)),mix=(t)=>{let z=Math.max(0,Math.min(1,t));return 'rgb('+[232-192*z,243-113*z,238-110*z].map(Math.round).join(',')+')'};let out='';
 years.forEach((y,i)=>out+=txt(L+(i+.5)*ww,21,y,'text-anchor="middle"'));
 sectors.forEach((s,j)=>{out+=txt(L-8,Tp+j*34+21,short(s),'text-anchor="end"');years.forEach((y,i)=>{let r=a.find(r=>r.year===y&&r.sector===s);if(!r)return;let v=r.p_piv,ratio=v/mx;out+=rect(L+i*ww+2,Tp+j*34+2,ww-4,30,mix(ratio),'rx="3" class="interactive" '+tip(s+' '+y+'\n'+P(v*100,2)+' pivotal exporters')+attr('sector',s)+attr('year',y));out+=txt(L+(i+.5)*ww,Tp+j*34+21,F(v*100,2),'text-anchor="middle" pointer-events="none" style="font-size:10px;fill:'+(ratio>.65?'white':'#294a50')+'"')})});out+=txt(L,H-10,'0%','style="font-size:10px"');for(let i=0;i<30;i++)out+=rect(L+29+i*4,H-20,4,10,mix(i/29));out+=txt(L+155,H-10,P(mx*100,2),'style="font-size:10px"');svg('heatChart',W,H,out,'Pivotal exporter fraction heatmap, theta '+q)}
function rankRows(){let y=+$('atlasYear').value,s=$('atlasSector').value,k=+$('atlasRank').value;return rows('bottom').filter(r=>r.year===y&&(s==='all'||r.sector===s)&&r.rank<=k).sort((a,b)=>a.slack-b.slack||a.rank-b.rank)}
const codeOverrides={'251':'FRA','579':'NOR','842':'USA','292':'GIB','702':'SGP','490':null};
function mapISO(code){let c=String(code);if(c in codeOverrides)return codeOverrides[c];return D.map.find(f=>+f.un===+code&&+code>0)?.iso||null}
function geoColor(s){let v=Math.min(1.43,Math.max(.3,s)),stops=[[189,79,53],[227,173,82],[58,136,130]],a=v<1?(v-.3)/.7:(v-1)/.43,i=v<1?0:1;return 'rgb('+stops[i].map((x,j)=>Math.round(x+(stops[i+1][j]-x)*a)).join(',')+')'}
function mapChart(data){
 let by=new Map();data.forEach(r=>{let k=mapISO(r.source);if(k){if(!by.has(k))by.set(k,[]);by.get(k).push(r)}});const W=1000,H=411;let out=rect(0,0,W,H,'#edf4f2','rx="6"');
 for(let lon=-150;lon<180;lon+=30){let x=(lon+180)*W/360;out+=line(x,0,x,H,'#e0eae7',.8)}
 for(let lat=-60;lat<85;lat+=30){let y=(85-lat)*W/360;out+=line(0,y,W,y,'#e0eae7',.8)}
 let markers=[];
 for(let f of D.map){let list=by.get(f.iso),best=list?.reduce((a,b)=>a.slack<b.slack?a:b),fill=best?geoColor(best.slack):'#dce5e2';let tt=best?best.name+'\n'+list.map(r=>short(r.sector)+' · #'+r.rank+' · Slack '+F(r.slack,3)).join('\n'):f.name+'\nNot shown in selected rankings';
 out+='<path d="'+f.d+'" fill="'+fill+'" stroke="#fff" stroke-width=".7" fill-rule="evenodd" '+(best?'class="interactive" '+tip(tt)+attr('iso',f.iso):'')+'/>';
 if(best&&f.xy)markers.push([f.xy,best,tt,f.iso]);}
 // Representative point locations for very small territories not drawn at 1:110m.
 for(let [iso,xy] of Object.entries(D.small_locations)){if(by.has(iso)&&!D.map.some(f=>f.iso===iso)){let list=by.get(iso),b=list.reduce((a,b)=>a.slack<b.slack?a:b);markers.push([xy,b,b.name+'\n'+list.map(r=>r.sector+' · #'+r.rank+' · Slack '+F(r.slack,3)).join('\n'),iso])}}
 for(let [xy,b,tt,iso] of markers)out+=circle(xy[0],xy[1],5.2,geoColor(b.slack),'stroke="#fff" stroke-width="1.8" class="interactive" '+tip(tt)+attr('iso',iso));
 svg('mapChart',W,H,out,'Geographic distribution of selected bottom-ranked exporters');
 let unmapped=data.filter(r=>!mapISO(r.source)||(!D.map.some(f=>f.iso===mapISO(r.source))&&!D.small_locations[mapISO(r.source)]));
 const names=[...new Set(unmapped.map(r=>r.name))];$('mapNote').textContent='For all sectors, a country’s colour reflects its lowest displayed Slack; hover for each selected sector. Gray does not mean safe or absent. '+(names.length?'Not mapped (no verified geographic match): '+names.join(', ')+'. ':'')+'Natural Earth boundaries are illustrative.';
}
function mainLinks(data){
 if(!data.length){empty('networkChart');return}const W=750,pad=30,leftX=217,rightX=496,ex=[...new Set(data.map(r=>r.min_source))],ps=[...new Set(data.map(r=>String(r.main_hs6).padStart(6,'0')))],H=Math.max(210,Math.max(ex.length,ps.length)*56+80),ypos=(i,n)=>n===1?H/2:58+i*(H-108)/(n-1);let out=txt(leftX,19,'EXPORTERS','text-anchor="end" style="font-size:11px;font-weight:700;letter-spacing:1px"')+txt(rightX+15,19,'HS6 PRODUCTS','style="font-size:11px;font-weight:700;letter-spacing:1px"');
 for(let r of data){let hs=String(r.main_hs6).padStart(6,'0'),y1=ypos(ex.indexOf(r.min_source),ex.length),y2=ypos(ps.indexOf(hs),ps.length),col=color(r.sector),tt=r.min_source+' → HS6 '+hs+'\n'+r.sector+' · '+r.year+'\nProduct share in portfolio: '+P(r.main_portfolio_share*100,2)+'\nExporter share of world product: '+P(r.main_product_share*100,2)+'\nWeighted Slack: '+F(r.min_slack,3);
 out+='<path d="M'+leftX+','+y1+' C'+(leftX+110)+','+y1+' '+(rightX-110)+','+y2+' '+rightX+','+y2+'" stroke="'+col+'" stroke-opacity=".62" stroke-width="'+(2+r.main_portfolio_share*13)+'" fill="none" stroke-linecap="round" class="mark" '+tip(tt)+'/>';
 }
 ex.forEach((v,i)=>{let y=ypos(i,ex.length);out+=circle(leftX,y,7,'#007d78','stroke="white" stroke-width="1.5"')+txt(leftX-13,y+4,v,'text-anchor="end" style="font-size:12px;font-weight:650"')});
 ps.forEach((v,i)=>{let y=ypos(i,ps.length),r=data.find(r=>String(r.main_hs6).padStart(6,'0')===v);out+=rect(rightX-5,y-7,10,14,'#dda64b','rx="2"')+txt(rightX+13,y-1,v,'style="font-size:12px;font-weight:700"')+txt(rightX+13,y+14,short(r.sector),'style="font-size:10px"')});
 svg('networkChart',W,H,out,'Main portfolio product links of minimum-Slack exporters');
}
function renderAtlas(){const y=+$('atlasYear').value,s=$('atlasSector').value,k=+$('atlasRank').value,a=rankRows();
 mapChart(a);$('rankTitle').textContent=y+' · '+(s==='all'?'All sectors':short(s))+' · '+(k===1?'minimum':'bottom '+k)+' · '+a.length+' records';
 table('rankTable',['Exporter','Sector','Rank','Slack','Dominance'],a.map(r=>[safe(r.name),safe(short(r.sector)),F(r.rank,0),'<span class="tag '+(r.slack<1?'risk':'ok')+'">'+F(r.slack,3)+'</span>',P(100*r.dominance,1)]));
 mainLinks(rows('extended').filter(r=>r.cutoff===0&&r.year===y&&(s==='all'||r.sector===s)));
 const pers=rows('persistence').filter(r=>s==='all'||r.sector===s);hBars('persistenceChart',pers.map(r=>({label:short(r.sector),value:r.n_representative_changes,color:color(r.sector),tip:r.sector+'\n'+r.n_representative_changes+' of '+r.n_transitions+' transitions changed'})),{max:Math.max(1,...pers.map(r=>r.n_transitions)),labelWidth:164,width:550,format:v=>F(v,0),axis:'Transitions'});
 let n=sum(pers,r=>r.n_transitions),same=n-sum(pers,r=>r.n_representative_changes);$('persistenceNote').textContent=same+' of '+n+' consecutive comparisons retain the same minimum-Slack exporter.';
 let id=rows('minimum');let html='<table><thead><tr><th>Sector</th>'+years.map(y=>'<th>'+y+'</th>').join('')+'</tr></thead><tbody>';
 for(let sec of sectors){html+='<tr><td class="text">'+safe(short(sec))+'</td>';years.forEach(yr=>{let r=id.find(r=>r.sector===sec&&r.year===yr);html+='<td '+(yr===y&&(s==='all'||s===sec)?'style="background:#edf5f2"':'')+'>'+(r?'<button class="btn" style="font-size:11px;padding:4px 6px;border:0;background:transparent;color:'+(r.min_slack<1?'#ab513d':'#236d65')+'" '+tip(r.name+' · '+sec+' '+yr+'\nSlack '+F(r.min_slack,3)+'\nDominance '+P(r.dominance*100,1))+attr('sector',sec)+attr('year',yr)+'>'+safe(r.name)+'<span style="display:block;font-size:10px;color:#60727d">'+F(r.min_slack,3)+'</span></button>':'—')+'</td>'});html+='</tr>'}html+='</tbody></table>';$('identityTable').innerHTML=html;
 $('cases').innerHTML=rows('cases').map(r=>'<article class="case"><div class="case-title">'+safe(r.min_source)+' · '+r.year+'</div><small>'+safe(short(r.sector))+' · main HS6 '+String(r.main_hs6).padStart(6,'0')+'</small><div class="case-data"><div><span class="case-number">'+F(r.min_slack,3)+'</span><small>Minimum Slack</small></div><div><span class="case-number">'+P(r.main_product_share*100,1)+'</span><small>World product share</small></div><div><span class="case-number">'+P(r.main_portfolio_share*100,1)+'</span><small>Portfolio share</small></div></div><p>Portfolio-weighted dominance '+P(r.dominance*100,1)+'; exporter represents '+P(r.source_share*100,2)+' of sector trade value.</p><button class="btn" style="margin-top:12px" data-case-year="'+r.year+'" data-case-sector="'+safe(r.sector)+'">Inspect case</button></article>').join('');
 $('cases').querySelectorAll('button').forEach(b=>b.onclick=()=>atlasJump(b.dataset.caseSector,+b.dataset.caseYear));
}
$('mapChart').addEventListener('click',e=>{let t=e.target.closest('[data-iso]');if(!t)return;let r=rankRows().find(r=>mapISO(r.source)===t.dataset.iso);if(r){$('atlasSector').value=r.sector;renderAtlas()}});
function selectedSigned(){return rows('shapley').filter(r=>r.cutoff===+$('decompCutoff').value&&r.metric===$('decompMetric').value&&r.sector===$('decompSector').value).sort((a,b)=>a.to_year-b.to_year)}
function renderDecomp(){let m=$('decompMetric').value,c=+$('decompCutoff').value,a=rows('shapley').filter(r=>r.cutoff===c),b=a.filter(r=>r.metric===m),g=share(b),signed=selectedSigned();
 $('decompCards').innerHTML=card('Link exit',P(g.exit,1),'Absolute contribution share')+card('Weight reallocation',P(g.reweighting,1),'Persistent exporter–product links')+card('Link entry',P(g.entry,1),'Absolute contribution share')+card('Persistent trade value',P(Math.min(...b.map(r=>r.persistent_value_share))*100,2),'Minimum later-year value share across '+b.length+' transitions');
 stackChart('stackChart',[{label:'Pooled',...g},...sectors.map(s=>({label:short(s),...share(b.filter(r=>r.sector===s))}))]);
 stackChart('metricStack',baseMetrics.map(x=>({label:metrics[x],...share(a.filter(r=>r.metric===x))})),160);
 signedPlot(signed,m);
 table('signedTable',['Transition','Exit','Reweighting','Entry','Net change','Persistent value'],signed.map(r=>[r.from_year+' → '+r.to_year,...[...ops,'total'].map(op=>F(scaled(r[op],m),isPct(m)?3:4)),P(r.persistent_value_share*100,2)]));
}
function signedPlot(a,m){if(!a.length){empty('signedChart');return}const W=950,H=292,L=61,R=24,Tp=18,B=36,ww=W-L-R,hh=H-Tp-B,vals=a.flatMap(r=>[...ops,'total'].map(k=>scaled(r[k],m))),[lo,hi]=extent(vals,[0],false),Y=v=>Tp+(hi-v)/(hi-lo)*hh,step=ww/a.length,bw=Math.min(32,step/4.5);let out=txt(L,11,isPct(m)?'Percentage-point change':'Slack change','class="axislabel"');
 niceTicks(lo,hi,5).forEach(t=>{out+=line(L,Y(t),W-R,Y(t))+txt(L-8,Y(t)+4,F(t,Math.abs(hi-lo)<.1?3:2),'text-anchor="end"')});out+=line(L,Y(0),W-R,Y(0),'#789392',1.3);
 a.forEach((r,i)=>{let x=L+step*(i+.5);ops.forEach((k,j)=>{let v=scaled(r[k],m),y=Y(v);out+=rect(x+(j-1)*bw-bw/2,y<Y(0)?y:Y(0),bw-2,Math.max(.5,Math.abs(y-Y(0))),OP[j],'class="mark" '+tip(r.from_year+'→'+r.to_year+' · '+k+'\n'+F(v,4)+(isPct(m)?' pp':'')))});
 let yy=Y(scaled(r.total,m));out+='<path d="M'+x+','+(yy-5.5)+' L'+(x+5.5)+','+yy+' L'+x+','+(yy+5.5)+' L'+(x-5.5)+','+yy+'Z" fill="#263e4b" stroke="#fff" stroke-width=".8" class="mark" '+tip(r.from_year+'→'+r.to_year+'\nNet change: '+F(scaled(r.total,m),4))+'/>';out+=txt(x,H-12,r.from_year+'→'+r.to_year,'text-anchor="middle" style="font-size:11px"')});
 svg('signedChart',W,H,out,'Signed entry, exit, reweighting contributions and net change')
}
function renderRobust(){let m=$('robMetric').value,s=$('robSector').value;const robust=rows('cutoffrob'),fix=rows('fixedshares').filter(r=>r.metric===m),tail=rows('tailshares').filter(r=>r.metric===m),base=fix.find(r=>r.scenario==='nominal_all');let bars=[];
 if(baseMetrics.includes(m))robust.forEach((r,i)=>bars.push({label:r[Object.keys(r)[0]],value:r[m],color:i===0?'#007d78':'#668a9e'}));
 else if(base)bars.push({label:'All positive links',value:base.reweighting,color:'#007d78'});
 for(let sc of ['nominal_matched','fixed_unit_values']){let r=fix.find(r=>r.scenario===sc);if(r)bars.push({label:labels[sc],value:r.reweighting,color:'#dda64b'})}
 let ex=tail.find(r=>r.scenario==='exclude_cases_from_ranking');if(ex)bars.push({label:'Exclude cases from rankings',value:ex.reweighting,color:'#7b60a1'});
 hBars('robBars',bars,{max:100,labelWidth:220,format:v=>P(v,1),height:Math.max(200,45+bars.length*34)});
 const td=rows('tailshares');grouped('tailBars',['min_slack','bottom3_slack','bottom5_slack'].map(m=>({label:metrics[m],values:['baseline','exclude_cases_from_ranking'].map(sc=>td.find(r=>r.metric===m&&r.scenario===sc)?.reweighting),names:['Baseline','Exclude cases']})),{max:100,labelWidth:165});
 let a=rows('fixedannual').filter(r=>r.sector===s),scs=['nominal_all','nominal_matched','fixed_unit_values'],cs=['#607f9e','#007d78','#dda64b'];lineChart('fixedChart',byAnnual(a,'scenario',m,scs,cs),{yLabel:unit(m),threshold:m.includes('slack')?1:null,zero:isPct(m)});legend('fixedLegend',scs.map((x,i)=>[labels[x],cs[i]]));
 let qa=rows('quantity').filter(r=>r.sector===s);if(baseMetrics.includes(m)){let qsc=['value','quantity'],qcs=['#007d78','#dda64b'];lineChart('quantityChart',byAnnual(qa,'basis',m,qsc,qcs),{yLabel:unit(m),threshold:m.includes('slack')?1:null,zero:isPct(m)});legend('quantityLegend',qsc.map((x,i)=>[labels[x],qcs[i]]));$('quantityNote').textContent='Matched nominal value coverage in '+s+': '+P(Math.min(...qa.map(r=>r.value_coverage))*100,2)+' to '+P(Math.max(...qa.map(r=>r.value_coverage))*100,2)+'.'}else{empty('quantityChart','The original matched target-share exercise does not report this indicator.');$('quantityLegend').innerHTML='';$('quantityNote').textContent='Use a baseline indicator to inspect this test.'}
 let typ=$('looType').value,loo=rows('loo').filter(r=>r.metric===m&&r.exclusion_type===typ);hBars('looChart',loo.map(r=>({label:String(r.excluded),value:r.reweighting,color:'#668a9e'})),{max:100,labelWidth:165,format:v=>P(v,1),reference:base?.reweighting});
 let common=rows('common').filter(r=>r.metric===m);
 if(common.length){let d=sectors.map(sec=>({label:short(sec),values:['all_links','common_links'].map(sc=>scaled(common.find(r=>r.sector===sec&&r.scenario===sc)?.change,m)),names:['All links','Common links']}));grouped('commonChart',d,{labelWidth:190,format:v=>F(v,isPct(m)?3:4)+(isPct(m)?' pp':'')})}else empty('commonChart','This check reports only the four baseline indicators.');
 let cy=+$('coverageYear').value;table('coverageTable',['Sector','Original links','Matched links','Edges retained','Nominal value retained','Quantity coverage on retained links','Missing reference'],rows('coverage').filter(r=>r.year===cy).map(r=>[safe(short(r.sector)),F(r.original_edges,0),F(r.matched_edges,0),P(r.retained_edge_fraction*100,2),P(r.retained_nominal_value_fraction*100,2),P(r.quantity_covered_fraction*100,2),F(r.omitted_no_reference,0)]));
}
function renderNull(){let m=$('nullMetric').value,r=rows('nullsummary').find(r=>r.metric===m),a=rows('nulldist').map(x=>x[m]).filter(Number.isFinite),zoom=$('histScale').value==='zoom';
 $('nullCards').innerHTML=card('Observed reweighting share',P(r.observed_pct,2),'Across observed sector-year transitions')+card('Randomized mean',P(r.null_mean,2),r.valid_reps+' valid realizations')+card('Central 95% reference',F(r.null_q025,2)+'–'+F(r.null_q975,2)+'%','Randomization quantiles, not a confidence interval')+card('Upper-tail probability',F(r.p_upper,3),'Primary comparison for minimum Slack only');
 $('nullCallout').innerHTML='<strong>'+safe(r.observed_pct<r.null_q025?'Observed share below the central reference interval':r.observed_pct>r.null_q975?'Observed share above the central reference interval':'Observed share inside the central reference interval')+'.</strong> '+(r.observed_pct<r.null_mean?'The benchmark yields a larger mean reweighting share. In relative terms, entry and exit account for more of the observed attribution than in this conditional benchmark.':'Compare the observed statistic with the reference distribution under the chosen randomization design.')+' '+(m==='min_slack'?'The primary upper-tail probability is '+F(r.p_upper,3)+'.':'This indicator is exploratory.');
 hist(a,r,zoom);$('nullZoomNote').textContent=(zoom?'Scale restricted to the randomized distribution; observed marker appears only if it lies within this range. ':'Full axis includes the observed statistic. ')+'Equal-width bins of the simulated statistics.';
 nullCompare(rows('nullsummary'),m);
 table('nullTable',['Indicator','Observed (%)','Null mean (%)','2.5%','97.5%','Upper-tail','Lower-tail','Two-sided','Reps'],rows('nullsummary').map(x=>[safe(metrics[x.metric]),F(x.observed_pct,2),F(x.null_mean,2),F(x.null_q025,2),F(x.null_q975,2),F(x.p_upper,3),F(x.p_lower,3),F(x.p_two_sided,3),F(x.valid_reps,0)]));
}
function hist(a,r,zoom){if(!a.length){empty('histChart');return}let min=Math.min(...a),max=Math.max(...a),step=(max-min||.1)/24;let bins=Array.from({length:24},(_,i)=>({lo:min+i*step,hi:min+(i+1)*step,n:0}));a.forEach(v=>bins[Math.min(23,Math.max(0,Math.floor((v-min)/step)))].n++);let lo=Math.min(min,zoom?min:r.observed_pct),hi=Math.max(max,zoom?max:r.observed_pct),pad=(hi-lo||.1)*.06;lo-=pad;hi+=pad;
 const W=720,H=315,L=52,R=23,Tp=22,B=44,hh=H-Tp-B,ww=W-L-R,top=Math.max(...bins.map(b=>b.n))*1.13,X=v=>L+(v-lo)/(hi-lo)*ww,Y=n=>Tp+(top-n)/top*hh;let out=rect(X(r.null_q025),Tp,X(r.null_q975)-X(r.null_q025),hh,'#e3eee8')+txt(L,12,'Count','class="axislabel"');
 for(let n of niceTicks(0,top,5)){out+=line(L,Y(n),W-R,Y(n))+txt(L-8,Y(n)+4,F(n,0),'text-anchor="end"')}
 for(let x of niceTicks(lo,hi,5)){out+=txt(X(x),H-18,F(x,hi-lo<3?2:1)+'%','text-anchor="middle"')}
 for(let b of bins){out+=rect(X(b.lo),Y(b.n),Math.max(.3,X(b.hi)-X(b.lo)-.8),Y(0)-Y(b.n),'#007d78','class="mark" '+tip(F(b.lo,3)+'–'+F(b.hi,3)+'%\n'+b.n+' randomizations'))}
 if(r.observed_pct>=lo&&r.observed_pct<=hi){let x=X(r.observed_pct);out+=line(x,Tp,x,Y(0),'#c7634d',2.4,'stroke-dasharray="6 3"')+txt(Math.min(W-R-2,Math.max(L+3,x+4)),Tp+12,'Observed '+F(r.observed_pct,2)+'%','style="font-size:11px;font-weight:700;fill:#b85b45" text-anchor="'+(x>W-150?'end':'start')+'"')}else out+=txt(L+4,Tp+12,'Observed '+F(r.observed_pct,2)+'% (outside scale)','style="font-size:11px;fill:#b85b45;font-weight:700"');
 svg('histChart',W,H,out,'Histogram of randomized reweighting share')
}
function nullCompare(a,m){let W=650,H=45+38*a.length,L=165,R=30,Tp=10,B=28,X=v=>L+v/100*(W-L-R),step=(H-Tp-B)/a.length,out='';
 [0,25,50,75,100].forEach(t=>out+=line(X(t),Tp,X(t),H-B)+txt(X(t),H-10,t+'%','text-anchor="middle"'));
 a.forEach((r,i)=>{let y=Tp+step*(i+.5);if(r.metric===m)out+=rect(0,y-step/2+2,W,step-4,'#eff6f2','rx="3"');out+=txt(L-7,y+4,metrics[r.metric],'text-anchor="end"')+line(X(r.observed_pct),y,X(r.null_mean),y,'#9fb5af',2)+line(X(r.null_q025),y,X(r.null_q975),y,'#007d78',5,'stroke-linecap="round"')+circle(X(r.observed_pct),y,4.7,'#c7634d','class="mark" '+tip(metrics[r.metric]+'\nObserved '+P(r.observed_pct,2)))+circle(X(r.null_mean),y,4.7,'#007d78','stroke="white" stroke-width="1" class="mark" '+tip(metrics[r.metric]+'\nNull mean '+P(r.null_mean,2)+'\n95% '+F(r.null_q025,2)+'–'+F(r.null_q975,2)+'%'))});svg('nullCompare',W,H,out,'Observed and randomized means on common percentage scale');}
function ranks(values){let z=values.map((v,i)=>[v,i]).sort((a,b)=>a[0]-b[0]),out=[];for(let i=0;i<z.length;){let j=i+1;while(j<z.length&&z[j][0]===z[i][0])j++;for(let k=i;k<j;k++)out[z[k][1]]=(i+1+j)/2;i=j}return out}
function spearman(a,b){if(a.length<3)return null;let x=ranks(a),y=ranks(b),mx=mean(x),my=mean(y),dx=x.map(v=>v-mx),dy=y.map(v=>v-my),den=Math.sqrt(sum(dx,v=>v*v)*sum(dy,v=>v*v));return den?dx.reduce((s,v,i)=>s+v*dy[i],0)/den:null}
function renderConc(){let x=$('concMetric').value,y=$('concY').value,s=$('concSector').value,a=rows('extended').filter(r=>r.cutoff===0&&(s==='all'||r.sector===s)&&Number.isFinite(r[x])&&Number.isFinite(r[y])),rho=spearman(a.map(r=>r[x]),a.map(r=>r[y]));
 $('rhoText').textContent=(rho==null?'Correlation undefined':'Spearman ρ = '+F(rho,3))+' · '+a.length+' sector-years · '+(s==='all'?'all sectors':short(s));
 scatter(a,x,y);legend('scatterLegend',(s==='all'?sectors:[s]).map(v=>[short(v),color(v)]));
 table('corrTable',['Product measure','Min. Slack','Pivotal exporters'],rows('correlations').map(r=>[safe(metrics[r[Object.keys(r)[0]]]||r[Object.keys(r)[0]]),F(r.min_slack,3),F(r.p_piv,3)]));
 hBars('withinChart',rows('within').map(r=>({label:short(r[Object.keys(r)[0]]),value:r.spearman_rho,color:r.spearman_rho<0?'#668a9e':'#dda64b'})),{min:-1.1,max:1.1,labelWidth:185,format:v=>F(v,2),axis:'Spearman correlation'});
 let yr=+$('materialYear').value,aa=rows('extended').filter(r=>r.cutoff===0&&r.year===yr);grouped('materialChart',sectors.map(sec=>{let r=aa.find(r=>r.sector===sec);return {label:short(sec),values:[r?.p_piv*100,r?.p_value*100],names:['Pivotal exporters','Trade value']}}),{labelWidth:180});
}
function scatter(a,x,y){if(!a.length){empty('scatterChart');return}let W=740,H=330,L=60,R=24,Tp=24,B=57,ww=W-L-R,hh=H-Tp-B,[lo,hi]=extent(a.map(r=>r[x])),[yl,yh]=extent(a.map(r=>scaled(r[y],y)),y==='min_slack'?[1]:[0],false);let X=v=>L+(v-lo)/(hi-lo)*ww,Y=v=>Tp+(yh-v)/(yh-yl)*hh,out=txt(L,13,metrics[y]+(isPct(y)?' (%)':''),'class="axislabel"');
 for(let t of niceTicks(lo,hi,6)){out+=line(X(t),Tp,X(t),H-B)+txt(X(t),H-B+17,F(t,2),'text-anchor="middle"')}
 for(let t of niceTicks(yl,yh,5)){out+=line(L,Y(t),W-R,Y(t))+txt(L-7,Y(t)+4,F(t,2),'text-anchor="end"')}
 if(y==='min_slack')out+=line(L,Y(1),W-R,Y(1),'#c7634d',1.3,'stroke-dasharray="5 3"');
 a.forEach(r=>out+=circle(X(r[x]),Y(scaled(r[y],y)),5.6,color(r.sector),'opacity=".87" stroke="#fff" stroke-width=".9" class="mark" '+tip(short(r.sector)+' · '+r.year+'\n'+metrics[x]+': '+F(r[x],3)+'\n'+metrics[y]+': '+fmt(r[y],y)+'\nMinimum exporter: '+r.min_source)));out+=txt(L+ww/2,H-9,metrics[x],'text-anchor="middle" class="axislabel"');svg('scatterChart',W,H,out,'Sector-year scatter plot, Slack versus concentration');}
let dataPage=0,dataSort=null,dataAsc=true;
function initData(){setSelect('dataFile',Object.entries(T).map(([k,t])=>[k,t.path.replace(/^reference_outputs\//,'')]),'annual');['dataFile','pageSize'].forEach(id=>$(id).onchange=()=>{dataPage=0;dataSort=null;renderData()});$('dataSearch').oninput=()=>{dataPage=0;renderData()};$('prev').onclick=()=>{dataPage--;renderData()};$('next').onclick=()=>{dataPage++;renderData()};$('dataDownload').onclick=()=>{let t=T[$('dataFile').value];csvDownload(t.path.split('/').pop(),t.rows,t.columns)};renderData()}
function renderData(){let t=T[$('dataFile').value],term=$('dataSearch').value.toLowerCase(),a=t.rows.filter(r=>!term||Object.values(r).some(v=>String(v??'').toLowerCase().includes(term)));if(dataSort)a.sort((a,b)=>{let x=a[dataSort],y=b[dataSort];let d=typeof x==='number'&&typeof y==='number'?x-y:String(x??'').localeCompare(String(y??''));return dataAsc?d:-d});let n=+$('pageSize').value,max=Math.max(0,Math.ceil(a.length/n)-1);dataPage=Math.max(0,Math.min(max,dataPage));let start=dataPage*n,subset=a.slice(start,start+n);
 $('dataPath').textContent=t.path;$('dataHash').textContent='SHA-256 '+t.sha256.slice(0,16)+'…';$('dataHash').title=t.sha256;$('dataCount').textContent=(a.length?start+1:0)+'–'+Math.min(start+n,a.length)+' of '+a.length+' matched rows ('+t.rows.length+' total)';$('prev').disabled=dataPage===0;$('next').disabled=dataPage===max;
 $('dataTable').innerHTML='<table><thead><tr>'+t.columns.map(c=>'<th><button data-sort="'+safe(c)+'">'+safe(c||'(index)')+(dataSort===c?(dataAsc?' ↑':' ↓'):'')+'</button></th>').join('')+'</tr></thead><tbody>'+subset.map(r=>'<tr>'+t.columns.map(c=>'<td>'+safe(typeof r[c]==='number'?Number.isInteger(r[c])?r[c]:Number(r[c].toPrecision(8)):r[c]??'')+'</td>').join('')+'</tr>').join('')+'</tbody></table>';document.querySelectorAll('#dataTable th button').forEach(b=>b.onclick=()=>{if(dataSort===b.dataset.sort)dataAsc=!dataAsc;else{dataSort=b.dataset.sort;dataAsc=true}dataPage=0;renderData()})
}
const tooltip=$('tip');function showTip(el,x,y){if(!el?.dataset.tip)return;tooltip.textContent=el.dataset.tip;tooltip.style.display='block';let w=tooltip.offsetWidth,h=tooltip.offsetHeight;tooltip.style.left=Math.min(window.innerWidth-w-12,Math.max(5,x+12))+'px';tooltip.style.top=Math.max(5,Math.min(window.innerHeight-h-8,y+12))+'px'}
document.addEventListener('pointerover',e=>{let el=e.target.closest('[data-tip]');if(el)showTip(el,e.clientX,e.clientY)});document.addEventListener('pointermove',e=>{let el=e.target.closest('[data-tip]');if(el)showTip(el,e.clientX,e.clientY)});document.addEventListener('pointerout',e=>{if(e.target.closest('[data-tip]'))tooltip.style.display='none'});document.addEventListener('focusin',e=>{let el=e.target.closest('[data-tip]');if(el){let r=el.getBoundingClientRect();showTip(el,r.left,r.bottom)}});document.addEventListener('focusout',()=>tooltip.style.display='none');document.addEventListener('keydown',e=>{if(e.key==='Escape')tooltip.style.display='none';if((e.key==='Enter'||e.key===' ')&&e.target.matches('svg .interactive')){e.preventDefault();e.target.dispatchEvent(new MouseEvent('click',{bubbles:true}))}});
try{init()}catch(e){console.error(e);let b=document.createElement('div');b.className='error';b.textContent='Unable to initialize dashboard: '+e.message;document.querySelector('main').prepend(b)}
</script></body></html>
"""

if __name__ == "__main__":
    main()
