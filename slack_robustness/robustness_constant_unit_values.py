"""Constant reference unit-value comparison on compatible BACI caches."""
from common import *

def main(args):
    out=args.out/"01_constant_unit_values"; out.mkdir(parents=True,exist_ok=True)
    edges=load_edges(args)
    # Pooled reference unit value: actual quantity-covered nominal value / quantity (2017–2019).
    refs=pd.concat([matched(edges[y]) for y in (2017,2018,2019)]).groupby("hs6")[["v_q","q"]].sum()
    refs["ref_unit_value"]=refs.v_q/refs.q
    refs=refs[np.isfinite(refs.ref_unit_value)&(refs.ref_unit_value>0)]
    save(refs.reset_index(),out/"reference_unit_values.csv")
    nom={}; fixed={}; coverage=[]; annual_rows=[]
    for y,e in edges.items():
        m=matched(e)
        m=m[m.hs6.isin(refs.index)].copy()
        m["ref"]=m.hs6.map(refs.ref_unit_value)
        nom[y]=m.copy(); fixed[y]=m.copy()
        fixed[y]["weight"]=m.q*m.ref
        for sec in SECTORS:
            orig=e[e.sector==sec]; keep=m[m.sector==sec]
            coverage.append(dict(year=y,sector=sec,original_edges=len(orig),matched_edges=len(keep),
                                 retained_edge_fraction=len(keep)/len(orig),
                                 retained_nominal_value_fraction=keep.weight.sum()/orig.weight.sum(),
                                 quantity_covered_fraction=keep.v_q.sum()/keep.weight.sum(),
                                 omitted_no_reference=int((~matched(orig).hs6.isin(refs.index)).sum())))
            for label,d in [("nominal_all",e),("nominal_matched",nom[y]),("fixed_unit_values",fixed[y])]:
                annual_rows.append(dict(year=y,sector=sec,scenario=label,**annual(d[d.sector==sec])))
    save(pd.DataFrame(coverage),out/"coverage.csv"); save(pd.DataFrame(annual_rows),out/"annual_indicators.csv")
    baseline=decomposition(edges,"nominal_all")
    verify_baseline(baseline,out)
    c=pd.concat([baseline,decomposition(nom,"nominal_matched"),decomposition(fixed,"fixed_unit_values")],ignore_index=True)
    save(c,out/"shapley_transitions.csv"); sh=shares(c); save(sh,out/"contribution_shares.csv")
    save(shares(c,("scenario","sector","metric")),out/"sector_shares.csv")
    plot_bars(sh,out/"reweighting_comparison",METRICS[:4],"Nominal versus fixed reference unit values")
    print(sh[sh.metric.isin(METRICS[:4])].to_string(index=False),flush=True)

if __name__=="__main__": main(parser(__doc__).parse_args())
