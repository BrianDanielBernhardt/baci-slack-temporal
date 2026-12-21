"""Leave-one-out and conditional fixed-topology weight-growth randomization."""
from common import *

def main(args):
    out=args.out/"03_shapley_sensitivity"; out.mkdir(parents=True,exist_ok=True)
    edges=load_edges(args)
    base=decomposition(edges,"observed")
    verify_baseline(base,out); save(base,out/"observed_transitions.csv")
    sh=shares(base); save(sh,out/"observed_shares.csv")
    blocks=[]
    for dimension,levels in [("sector",SECTORS),("to_year",YEARS[1:])]:
        for level in levels:
            x=shares(base[base[dimension]!=level])
            x["exclusion_type"]=dimension; x["excluded"]=level
            blocks.append(x)
    loo=pd.concat(blocks,ignore_index=True); save(loo,out/"leave_one_out.csv")
    ranges=loo.groupby(["exclusion_type","metric"]).reweighting.agg(["min","max","median"]).reset_index()
    save(ranges,out/"leave_one_out_ranges.csv")
    if args.reps==0:
        print("Randomization skipped by request; sensitivity tables saved.",flush=True); return
    if args.reps<1: raise ValueError("--reps must be nonnegative")
    # Independent RNG stream by sector and annual transition; fixed product totals.
    # Each replicate aggregates absolute contributions over all 42 randomized transitions.
    sums=np.zeros((args.reps,3,len(METRICS)))
    for si,sec in enumerate(SECTORS):
        e={y:edges[y][edges[y].sector==sec] for y in YEARS}
        for yi,y in enumerate(YEARS[1:]):
            tr=Transition(e[y-1],e[y])
            rng=np.random.default_rng(np.random.SeedSequence([args.seed,si,yi]))
            for b in range(args.reps):
                phi,_=tr.shapley(tr.randomized(rng))
                if not np.isfinite(phi).all(): raise ValueError("Undefined randomized Shapley value")
                sums[b]+=np.abs(phi)
            print(f"[null] {sec} {y-1}->{y}: {args.reps} draws done",flush=True)
    denom=sums.sum(axis=1)
    dist=np.divide(sums[:,1,:]*100,denom,out=np.full_like(denom,np.nan),where=denom>0)
    save(pd.DataFrame(dist,columns=METRICS).assign(replication=np.arange(1,args.reps+1)),out/"null_distribution.csv")
    records=[]; observed=sh.set_index("metric").reweighting
    for j,m in enumerate(METRICS):
        d=dist[:,j]; d=d[np.isfinite(d)]; obs=observed[m]
        if not len(d) or not np.isfinite(obs):
            records.append(dict(metric=m,observed_pct=obs,valid_reps=len(d))); continue
        p_hi=(1+np.sum(d>=obs-1e-10))/(1+len(d))
        p_lo=(1+np.sum(d<=obs+1e-10))/(1+len(d))
        records.append(dict(metric=m,observed_pct=obs,valid_reps=len(d),null_mean=d.mean(),
                            null_q025=np.quantile(d,.025),null_median=np.median(d),null_q975=np.quantile(d,.975),
                            p_upper=p_hi,p_lower=p_lo,p_two_sided=min(1.,2*min(p_hi,p_lo))))
    summary=pd.DataFrame(records); save(summary,out/"null_summary.csv")
    (out/"null_design.json").write_text(json.dumps({"reps":args.reps,"seed":args.seed,
        "null":"shuffle persistent growth factors within HS6, rescale product persistent total to observed; unchanged exits/entries and topology",
        "primary_metric":"min_slack","primary_p_value":"p_upper","other_metrics":"exploratory; no multiplicity correction",
        "p_value":"(1 + count as or more extreme)/(B + 1)"},indent=2))
    fig,axs=plt.subplots(2,2,figsize=(10,7))
    for j,ax in enumerate(axs.flat):
        d=dist[:,j]; d=d[np.isfinite(d)]
        if len(d): ax.hist(d,bins=25,color="#8db7cc",edgecolor="white"); ax.axvline(observed[METRICS[j]],color="#b44437",lw=2,label="Observed"); ax.legend()
        ax.set_title(METRICS[j]); ax.set_xlabel("Reweighting contribution (%)"); ax.set_ylabel("Randomizations")
    fig.tight_layout()
    for ext in ("pdf","png"): fig.savefig(out/f"null_reweighting.{ext}",dpi=220)
    plt.close(fig)
    print(summary.to_string(index=False),flush=True)

if __name__=="__main__":
    p=parser(__doc__); p.add_argument("--reps",type=int,default=499); p.add_argument("--seed",type=int,default=20261221)
    main(p.parse_args())
